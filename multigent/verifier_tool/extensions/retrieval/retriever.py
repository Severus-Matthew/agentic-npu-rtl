"""Retrieve reusable verification shapes without weakening the frozen contract.

This is deliberately a deterministic first-stage RAG retriever.  It indexes the
checked-in normalized protocol, lifecycle, and operation pools, filters by
domain, and ranks candidates by structural compatibility before lexical overlap.
The returned entries are analogies only: they never add requirements, change the
request, or claim that an unsupported feature has become code-owned.
"""

from __future__ import annotations

from functools import lru_cache
from collections import Counter
from math import log
import re
from typing import Any, Mapping

from multigent.verifier_tool.pool.feature_plans.catalog import (
    load_lifecycle_feature_catalog, load_operation_feature_catalog,
    load_protocol_feature_catalog,
)
from .relevance import REFERENCE_BOILERPLATE, positive_search_semantics


_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "in", "is", "it", "of", "on", "one", "or", "the", "to", "when",
    "with", "without", "behavior", "feature", "observe", "observed",
}
_STOP |= REFERENCE_BOILERPLATE
_TERM_ALIASES = {'exp':'exponential', 'ln':'logarithm', 'log':'logarithm',
                 'sub':'subtraction', 'scale':'scaling', 'scaled':'scaling',
                 'normalize':'normalization', 'scores':'score',
                 'accumulate':'accumulation', 'multiply':'multiplication',
                 'align':'alignment', 'aligned':'alignment'}
# Representation/adjectival overlap alone is not a mathematical analogy.
_MATH_QUALIFIERS = {'fixed', 'point', 'float', 'floating', 'integer', 'signed',
                    'unsigned', 'sparse', 'dense', 'basic', 'approximate', 'row', 'column', 'attention'}
_TEMPORAL_FAMILIES = {
    "handshake": {"accept", "accepted", "grant", "handshake", "ready", "valid"},
    "stall": {"backpressure", "hold", "remain", "stability", "stable", "stall", "wait"},
    "phase": {"access", "phase", "setup", "sequence", "transition"},
    "pulse": {"onecycle", "pulse", "width"},
    "delay": {"after", "before", "deadline", "delay", "latency", "later", "window"},
    "ordering": {"correlate", "correlation", "id", "order", "ordering", "response", "split"},
    "reset": {"abort", "clear", "release", "reset"},
    "error": {"error", "illegal", "recover", "recovery", "responsecode"},
    "lifecycle": {"active", "busy", "command", "complete", "completion", "job", "retire"},
    "math": {"accumulation", "activation", "golden", "matrix", "operand", "quantization"},
}


def _tokens(value: object) -> set[str]:
    text = _stringify(value)
    words: set[str] = set()
    for raw in _TOKEN_RE.findall(text.replace("_", " ").replace("-", " ")):
        split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw).lower().split()
        words.update(_TERM_ALIASES.get(word,word) for word in split if len(word) > 1 and word not in _STOP)
    return words


def _stringify(value: object) -> str:
    if isinstance(value, Mapping):
        # Schema keys (notably `id`) must not fabricate temporal similarity.
        return " ".join(_stringify(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return " ".join(_stringify(item) for item in value)
    return "" if value is None else str(value)


def _temporal_families(tokens: set[str]) -> set[str]:
    return {
        family for family, vocabulary in _TEMPORAL_FAMILIES.items()
        if tokens & vocabulary
    }


def _document(
    *, identity: str, domain: str, scope: str, source: str,
    description: str, match: Mapping[str, Any] | None = None,
    assertion: Mapping[str, Any] | None = None,
    coverage: Mapping[str, Any] | None = None,
    stimulus: Mapping[str, Any] | None = None,
    search_content: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    template = {
        "match": dict(match or {}),
        "assertion": dict(assertion or {}),
        "coverage": dict(coverage or {}),
        "stimulus": dict(stimulus or {}),
    }
    searchable = {
        **template,
        # Shared obligation templates help wiring but don't discriminate among
        # lifecycle features that all contribute to the same job ledger.
        "coverage": {key: value for key, value in template["coverage"].items()
                     if key != "obligation_templates"},
    } if search_content is None else dict(search_content)
    token_set = _tokens({
        "id": identity, "description": description,
        **searchable,
    })
    return {
        "id": identity,
        "domain": domain,
        "scope": scope,
        "source": source,
        "description": description,
        "template": template,
        "_tokens": token_set,
        "_temporal": _temporal_families(token_set),
        "_roles": set(map(str, (match or {}).get("required_roles", []))) | ({str(match["role"])} if match and match.get("role") else set()),
        "_semantics": set(map(str, (match or {}).get("required_semantic_classes", []))) | ({str(match["semantic_class"])} if match and match.get("semantic_class") else set()),
        "_profiles": {
            str(value)
            for value in (
                [(match or {}).get("protocol_profile")]
                if (match or {}).get("protocol_profile")
                else (match or {}).get("protocol_profiles", [])
            )
        },
    }


@lru_cache(maxsize=1)
def _corpus() -> tuple[dict[str, Any], ...]:
    documents: list[dict[str, Any]] = []
    for domain, filename in (
        ("protocol", "protocol_features.yaml"),
        ("lifecycle", "lifecycle_features.yaml"),
    ):
        raw = (load_protocol_feature_catalog() if domain == "protocol"
               else load_lifecycle_feature_catalog())
        sections = ["features", "derived_features"] if domain == "protocol" else ["features", "operation_features"]
        for name, feature in (
            (name, feature) for section in sections
            for name, feature in raw.get(section, {}).items()
        ):
            if not isinstance(feature, Mapping):
                continue
            documents.append(_document(
                identity=f"{domain}.{name}", domain=domain,
                scope=str(feature.get("scope", "")),
                source=f"pool/feature_plans/{filename}",
                description=str(feature.get("description", name)),
                match=feature.get("match", {}), assertion=feature.get("assertion", {}),
                coverage={
                    **feature.get("coverage", {}),
                    **({"obligation_templates": {
                        obligation: raw["operation_coverage"][obligation]
                        for obligation in feature.get("coverage", {}).get("obligations", [])
                    }} if domain == "lifecycle" and feature.get("coverage", {}).get("obligations") else {}),
                }, stimulus=feature.get("stimulus", {}),
            ))

    operation = load_operation_feature_catalog()
    defaults = operation.get("feature_defaults", {})
    for family_name, family in operation.get("families", {}).items():
        if not isinstance(family, Mapping):
            continue
        concepts: dict[str, Any] = {
            str(name): bins for name, bins in family.get("starter_bins", {}).items()
        }
        for group in family.get("feature_groups", {}).values():
            if not isinstance(group, Mapping):
                continue
            for name, concept in group.get("optional_concepts", {}).items():
                concepts[str(name)] = (
                    concept.get("starter_bins", [])
                    if isinstance(concept, Mapping) else []
                )
        for concept, bins in concepts.items():
            documents.append(_document(
                identity=f"operation.{family_name}.{concept}", domain="operation",
                scope="operation", source="pool/feature_plans/operation_features.yaml",
                description=f"{family_name} {concept}",
                assertion=defaults.get("assertion", {}),
                coverage={**dict(defaults.get("coverage", {})), "bins": bins},
                stimulus=defaults.get("stimulus", {}),
                # Central oracle/classifier defaults are identical across
                # mathematical families and are payload, not ranking evidence.
                search_content={"bins": bins},
            ))

    # Policy descriptions are contract vocabulary, not implementation shapes.
    # They remain in the authoring catalog; don't consume the shape top-k here.
    return tuple(documents)


def _scope_score(request_scope: str, candidate_scope: str) -> float:
    if request_scope == candidate_scope:
        return 18.0
    if request_scope == "interface" and candidate_scope in {
        "channel", "signal", "standard_channel", "standard_group", "protocol_group",
    }:
        return 7.0
    if request_scope == "operation" and candidate_scope in {"signal", "channel"}:
        return 3.0
    return 0.0


def _request_tokens(request: Mapping[str, Any]) -> set[str]:
    """Tokenize behavioral content without scoring schema boilerplate."""

    semantics = positive_search_semantics(request.get("semantics", {}))
    observations = request.get("required_observations", [])
    return _tokens({
        "id": request.get("feature_name", request.get("id", "")),
        "semantics": list(semantics.values()) if isinstance(semantics, Mapping) else semantics,
        "parameters": request.get("parameters", {}),
        "observations": [
            [item.get("name", ""), item.get("kind", ""), item.get("description", "")]
            for item in observations
            if isinstance(item, Mapping)
        ],
        "related": request.get("related_builtin_features", []),
    })


def _has_bound_job_transport(architecture: Mapping[str, Any], interface: Mapping[str, Any]) -> bool:
    """An operation declaration alone does not supply a command transport."""
    signals = [s for s in interface.get('signals', []) if isinstance(s, Mapping)]
    for signal in signals:
        if signal.get('role') == 'payload' and signal.get('semantic_class') == 'command':
            roles = {s.get('role') for s in signals if s.get('channel') == signal.get('channel')}
            if signal.get('channel') and {'valid', 'ready'} <= roles:
                return True
    for operation in architecture.get('operations', []):
        if not isinstance(operation, Mapping):
            continue
        policy = operation.get('lifecycle_policy', {})
        if (isinstance(policy, Mapping) and policy.get('job_acceptance') == 'control_plane_sequence'
                and isinstance(operation.get('lifecycle_control_plane_sequence'), Mapping)
                and any(ch.get('protocol_profile') == 'axi4_lite' for ch in interface.get('channels', []) if isinstance(ch, Mapping))):
            return True
    return False


def _interface_bindings(
    interface: Mapping[str, Any] | None, target: Mapping[str, Any] | None = None,
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    if not isinstance(interface, Mapping):
        return [], []
    target = target or {}
    scope, name = target.get("scope"), str(target.get("name", ""))
    channels = [item for item in interface.get("channels", []) if isinstance(item, Mapping)]
    signals = [item for item in interface.get("signals", []) if isinstance(item, Mapping)]
    if scope == "channel":
        channels = [item for item in channels if str(item.get("name", "")) == name]
    elif scope == "protocol_group":
        channels = [item for item in channels if str(item.get("protocol_group", "")) == name]
    elif scope == "signal":
        signals = [item for item in signals if str(item.get("name", "")) == name]
        channel_names = {str(item.get("channel", "")) for item in signals}
        channels = [item for item in channels if str(item.get("name", "")) in channel_names]
    if scope in {"channel", "protocol_group"}:
        channel_names = {str(item.get("name", "")) for item in channels}
        signals = [item for item in signals if str(item.get("channel", "")) in channel_names]
    return signals, channels


def _interface_context(
    interface: Mapping[str, Any] | None, target: Mapping[str, Any] | None = None,
) -> tuple[set[str], set[str], set[str]]:
    signals, channels = _interface_bindings(interface, target)
    roles: set[str] = set()
    semantics: set[str] = set()
    profiles = {
        str(item.get("protocol_profile", ""))
        for item in channels
        if isinstance(item, Mapping) and item.get("protocol_profile")
    }
    for signal in signals:
        if not isinstance(signal, Mapping):
            continue
        if signal.get("role"):
            roles.add(str(signal["role"]))
        if signal.get("semantic_class"):
            semantics.add(str(signal["semantic_class"]))
    return roles, semantics, profiles


def _is_related(request: Mapping[str, Any], candidate_id: str, operation_family: str | None = None) -> bool:
    """Resolve catalog and scoped plan IDs without cross-domain suffix matches."""
    domain, feature = candidate_id.split(".", 1)
    target = request.get("target", {})
    for raw in request.get("related_builtin_features", []):
        parts = str(raw).split(".")
        if str(raw) in {candidate_id, feature}:
            return True
        if domain == "operation" and operation_family and "." in feature:
            family, concept = feature.split(".", 1)
            if family == operation_family and (
                str(raw) == concept or
                parts == ["operation", str(target.get("name", "")), concept]
            ):
                return True
        allowed = {domain} | ({"channel", "signal", "protocol_group", "standard_channel", "standard_group"} if domain == "protocol" else set())
        if len(parts) == 3 and parts[0] in allowed and parts[-1] == feature:
            if target.get("scope") in {"channel", "signal", "protocol_group", "operation"} and parts[1] != str(target.get("name", "")):
                continue
            return True
    return False


def _score(
    request: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    interface_roles: set[str],
    interface_semantics: set[str],
    interface_profiles: set[str],
    operation_family: str | None = None,
    term_weights: Mapping[str, float] | None = None,
) -> tuple[float, list[str]]:
    domain = str(request.get('domain', ''))
    request_tokens = _request_tokens(request)
    candidate_tokens = set(candidate["_tokens"])
    # "active mask" is not an active job and "normalization consumed" is not
    # job completion. Coarse temporal buckets cannot rank mathematical shapes.
    request_temporal = (set() if request.get('domain') == 'operation'
                        else _temporal_families(request_tokens))
    temporal_overlap = request_temporal & set(candidate["_temporal"])
    lexical_overlap = request_tokens & candidate_tokens
    lexical_union = request_tokens | candidate_tokens
    score = _scope_score(
        str(request.get("target", {}).get("scope", "")), str(candidate["scope"])
    )
    reasons: list[str] = []
    if score:
        reasons.append("compatible_scope")
    if temporal_overlap:
        score += 13.0 * len(temporal_overlap)
        reasons.append("temporal=" + ",".join(sorted(temporal_overlap)))
    if lexical_union:
        score += 30.0 * len(lexical_overlap) / len(lexical_union)
    if lexical_overlap:
        reasons.append("terms=" + ",".join(sorted(lexical_overlap)[:8]))
    # Primary behavior deserves more weight than preservation boilerplate or
    # auxiliary observation descriptions shared by every request in a design.
    semantics = request.get("semantics", {})
    primary = _tokens([request.get("feature_name", ""),
                       semantics.get("summary", "") if isinstance(semantics, Mapping) else ""])
    primary_overlap = primary & candidate_tokens
    if primary_overlap:
        weights = term_weights or {}
        score += 30.0 * sum(weights.get(t,1.0) for t in primary_overlap) / max(1.0, sum(weights.get(t,1.0) for t in primary))
        reasons.append("primary=" + ",".join(sorted(primary_overlap)[:8]))
    candidate_roles = set(candidate["_roles"])
    if candidate_roles:
        role_overlap = candidate_roles & interface_roles
        if role_overlap:
            score += 8.0 * len(role_overlap) / len(candidate_roles)
            reasons.append("roles=" + ",".join(sorted(role_overlap)))
        elif interface_roles:
            score -= 8.0
    candidate_profiles = set(candidate["_profiles"])
    if candidate_profiles:
        profile_overlap = candidate_profiles & interface_profiles
        if profile_overlap:
            score += 14.0
            reasons.append("profile=" + ",".join(sorted(profile_overlap)))
        elif interface_profiles:
            score -= 24.0
            reasons.append("protocol_profile_mismatch")
    template = candidate["template"]
    implementation_parts = {
        "checker": bool(template.get("assertion", {}).get("checker")),
        "sampler": bool(template.get("coverage", {}).get("sampler")),
        "strategy": bool(template.get("stimulus", {}).get("strategy")),
    }
    implemented = [name for name, present in implementation_parts.items() if present]
    score += 5.0 * len(implemented)
    if implemented:
        reasons.append("reusable=" + ",".join(implemented))
    semantic_overlap = interface_semantics & candidate_tokens
    if semantic_overlap:
        score += min(6.0, 2.0 * len(semantic_overlap))
        reasons.append("semantics=" + ",".join(sorted(semantic_overlap)[:4]))
    candidate_id = str(candidate["id"])
    if _is_related(request, candidate_id, operation_family):
        score += 35.0
        reasons.append("architect_related_feature")
    observation_kinds = {
        str(item.get("kind", ""))
        for item in request.get("required_observations", [])
        if isinstance(item, Mapping)
    }
    if domain != 'operation' and observation_kinds & {"event", "transaction"} and candidate["_temporal"]:
        score += 5.0
        reasons.append("temporal_evidence_shape")
    return score, reasons


def retrieve_extension_analogues(
    architecture: Mapping[str, Any],
    interface: Mapping[str, Any] | None = None,
    *,
    top_k: int = 4,
) -> dict[str, list[dict[str, Any]]]:
    """Return top structural analogues for every unsupported feature request."""

    from multigent.verifier_tool.extensions.authoring import extension_requests

    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 0:
        raise ValueError("top_k must be a nonnegative integer")
    result: dict[str, list[dict[str, Any]]] = {}
    for request in extension_requests(architecture):
        interface_roles, interface_semantics, interface_profiles = _interface_context(interface, request.get("target", {}))
        operation_family = next((str(operation.get("coverage_family", ""))
                                 for operation in architecture.get("operations", [])
                                 if isinstance(operation, Mapping) and operation.get("name") == request.get("target", {}).get("name")), None)
        domain = str(request["domain"])
        documents = [candidate for candidate in _corpus() if candidate['domain'] == domain]
        frequencies = Counter(term for candidate in documents for term in candidate['_tokens'])
        term_weights = {term:1.0+log((1+len(documents))/(1+count)) for term,count in frequencies.items()}
        ranked: list[tuple[float, str, Mapping[str, Any], list[str]]] = []
        for candidate in documents:
            from .usage import behavior
            focus = behavior([request.get('feature_name'), positive_search_semantics(request.get('semantics'))])
            candidate_focus = behavior(candidate['description'])
            if focus in {'phase', 'cdc', 'abort'} and candidate_focus != focus:
                # A reset-shaped wiring analogy does not implement phase/CDC/
                # abort behavior. Exact ownership remains in component resolution.
                continue
            if candidate['template'].get('assertion', {}).get('checker_from_binding'):
                # A generic rule placeholder contains no instantiated rule/API;
                # concrete standard rules are already compiled deterministically.
                continue
            # Operation-scoped lifecycle templates assume an operation/job
            # model. They are not binding references for a pure interface FSM
            # with no operation contract (for example an automatic controller).
            if candidate['scope'] == 'operation' and domain == 'lifecycle' and not architecture.get('operations'):
                continue
            if (candidate['scope'] == 'operation' and domain == 'lifecycle' and interface is not None
                    and not _has_bound_job_transport(architecture, interface)):
                # Automatic/reset-started datapaths need their native policy,
                # not generic command/error templates selected from prohibitions.
                continue
            # Known incompatible shapes aren't useful wiring references. No
            # interface supplied means unknown compatibility, not a mismatch.
            if candidate["_profiles"] and "*" not in candidate["_profiles"] and interface_profiles and not candidate["_profiles"] & interface_profiles:
                continue
            if interface_roles and candidate["_roles"] - interface_roles:
                continue
            if interface_semantics and candidate["_semantics"] - interface_semantics:
                continue
            if interface is not None and candidate['template'].get('assertion', {}).get('checker') == 'valid_low_during_reset' and 'valid' not in interface_roles:
                # A custom protocol's strobes/phase metadata are not invented
                # VALID bindings merely because the prose mentions reset.
                continue
            if domain == 'protocol' and candidate['_semantics'] and not _is_related(request, str(candidate['id']), operation_family):
                topic = _tokens(str(candidate['id']).split('.', 1)[-1]) - set(candidate['_semantics'])
                if topic and not topic & _request_tokens(request):
                    # Having an address does not request address alignment;
                    # a shared field class alone is not behavioral relevance.
                    continue
            if interface is not None:
                signals, _ = _interface_bindings(interface, request.get("target", {}))
                rules = candidate["template"].get("match", {}).get("required_signal_matches", [])
                if any(not any(all(signal.get(key) == value for key, value in rule.items())
                               for signal in signals) for rule in rules):
                    continue
            score, reasons = _score(
                request,
                candidate,
                interface_roles=interface_roles,
                interface_semantics=interface_semantics,
                interface_profiles=interface_profiles,
                operation_family=operation_family,
                term_weights=term_weights,
            )
            if not any(reason.startswith(("temporal=", "terms=", "architect_related_feature")) for reason in reasons):
                continue
            if domain == 'operation' and not _is_related(request, str(candidate['id']), operation_family):
                semantics = request.get('semantics', {})
                primary = _tokens([request.get('feature_name', ''),
                                   semantics.get('summary', '') if isinstance(semantics, Mapping) else ''])
                if not (primary - _MATH_QUALIFIERS) & candidate['_tokens']:
                    continue
            ranked.append((score, str(candidate["id"]), candidate, reasons))
        if domain == 'operation':
            # A named concept is more direct than an incidental bin in a larger
            # composite stage. Never fill spare top-k slots with unrelated math.
            primary = _tokens(request.get('feature_name', '')) - _MATH_QUALIFIERS
            direct = [item for item in ranked if primary & _tokens(item[1].split('.', 2)[-1])
                      or _is_related(request, item[1], operation_family)]
            if direct:
                ranked = direct
        ranked.sort(key=lambda item: (not _is_related(request, item[1], operation_family), -item[0], item[1]))
        result[str(request["id"])] = [
            {
                "id": candidate["id"],
                "domain": candidate["domain"],
                "scope": candidate["scope"],
                "source": candidate["source"],
                "similarity_score": round(score, 3),
                "match_reasons": reasons,
                "description": candidate["description"],
                "reusable_shape": candidate["template"],
                "usage": "analogy_only_preserve_frozen_request_semantics",
                "adaptation_requirements": (
                    "Use only the relevant shape; example bins add no requirements. "
                    "A named checker or strategy still needs its supported frozen "
                    "bindings and numeric model. Missing applicability is residual "
                    "work, not permission to substitute a different operation."
                ),
            }
            for score, _, candidate, reasons in ranked[:top_k]
            if score > 0
        ]
    return result


__all__ = ["retrieve_extension_analogues"]
