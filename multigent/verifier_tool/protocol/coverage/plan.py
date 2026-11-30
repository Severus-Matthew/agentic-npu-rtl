"""Instantiate deterministic coverage obligations from an interface contract."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Mapping

from multigent.verifier_tool.pool.role_pool.interface_semantics import (
    derive_interface_coverage_seed,
    load_interface_protocol_taxonomy,
)
from multigent.verifier_tool.pool.role_pool.standard_protocols import (
    STANDARD_PROFILES,
    compile_standard_protocol_plan,
)
from multigent.verifier_tool.pool.role_pool.protocol_semantics import (
    compile_protocol_semantics,
    expression_signals,
)
from multigent.verifier_tool.lifecycle.coverage.plan import (
    load_lifecycle_coverage_templates,
)
from multigent.verifier_tool.feature_plan import build_protocol_feature_plan
from multigent.verifier_tool.pool.feature_plans.common import reset_active_value

from ..components.axi4 import coverage as axi4
from ..components.axi4_lite import coverage as axi4_lite
from ..components.axi4_stream import coverage as axi4_stream
from ..components.axi4_stream import packet_length
from .._shared.applicability import restrict_to_capability_bins as _restrict_to_capability_bins
from multigent.verifier_tool.pool.feature_plans.compiler import (
    compile_coverage_feature_plan,
)
from multigent.verifier_tool.pool.feature_plans.catalog import (
    PROTOCOL_FEATURES_PATH,
    load_protocol_feature_catalog,
)


INTERFACE_COVERAGE_TEMPLATES_PATH = PROTOCOL_FEATURES_PATH
_packet_length_applicability = packet_length.apply_packet_length_applicability


@lru_cache(maxsize=1)
def load_interface_coverage_templates() -> dict[str, Any]:
    catalog = load_protocol_feature_catalog()
    raw = {
        **catalog,
        "templates": {
            **catalog["features"],
            **load_lifecycle_coverage_templates()["templates"],
        },
    }
    for name, template in raw["templates"].items():
        if not isinstance(template, dict) or template.get("scope") not in {
            "signal",
            "channel",
            "standard_channel",
            "standard_group",
            "standard_field",
        }:
            raise ValueError(f"Coverage template {name!r} has invalid scope")
        if not isinstance(template.get("match"), dict):
            raise ValueError(f"Coverage template {name!r} needs match rules")
        bins = template.get("coverage", {}).get("bins")
        if not isinstance(bins, list) or not bins:
            raise ValueError(f"Coverage template {name!r} needs bins")
    return raw


def _safe_id(value: object) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_]+", "_", str(value)).strip("_").lower()
    return normalized or "unnamed"


def _signal_matches(signal: Mapping[str, Any], match: Mapping[str, Any]) -> bool:
    return all(signal.get(key) == value for key, value in match.items())


def _channel_role_index(
    signals: list[Mapping[str, Any]], channel_name: str
) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for signal in signals:
        if signal.get("channel") != channel_name:
            continue
        result.setdefault(str(signal.get("role")), []).append(str(signal.get("name")))
    return result


def _channel_class_index(
    signals: list[Mapping[str, Any]], channel_name: str
) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for signal in signals:
        if signal.get("channel") != channel_name or not signal.get("semantic_class"):
            continue
        result.setdefault(str(signal["semantic_class"]), []).append(str(signal.get("name")))
    return result


def _obligation(
    *, template_name: str, template: Mapping[str, Any], scope: str,
    scope_name: str, bindings: Mapping[str, Any]
) -> dict[str, Any]:
    bins = []
    for bin_spec in template["coverage"]["bins"]:
        item = dict(bin_spec)
        item.setdefault("required", True)
        item.setdefault(
            "applicability",
            {
                "status": (
                    "diagnostic_only"
                    if not item["required"]
                    else "required_reachable"
                ),
                "basis": "template_and_resolved_binding",
            },
        )
        item.setdefault("minimum_hits", 1)
        bins.append(item)
    return {
        "id": f"{scope}.{_safe_id(scope_name)}.{template_name}",
        "template": template_name,
        "scope": scope,
        "scope_name": scope_name,
        "description": template["description"],
        "bindings": dict(bindings),
        "sample_unit": str(template.get("sample_unit", scope)),
        "controllability": str(template.get("controllability", "profile_resolved")),
        "bins": bins,
    }


def _standard_bindings(
    group: Mapping[str, Any], channel: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    bindings: dict[str, Any] = {
        "protocol_group": str(group["name"]),
        "protocol_profile": str(group["profile"]),
        "endpoint_role": str(group["endpoint_role"]),
        "interface_category": str(group.get("interface_category", "")),
        "native_or_adapted": str(group.get("native_or_adapted", "native")),
        "capabilities": dict(group.get("capabilities", {})),
        "channels": {
            kind: {
                "name": str(item["name"]),
                "direction": str(item["direction"]),
                "valid": str(item["valid"]),
                "ready": (
                    None if item.get("ready") in {None, ""} else str(item["ready"])
                ),
                "effective_defaults": dict(item.get("effective_defaults", {})),
                "fields": dict(item["fields"]),
                "widths": dict(item["widths"]),
            }
            for kind, item in group["channels"].items()
        },
    }
    if channel is not None:
        bindings.update(
            {
                "protocol_channel": str(channel["kind"]),
                "channel_name": str(channel["name"]),
                "valid": str(channel["valid"]),
                "ready": (
                    None
                    if channel.get("ready") in {None, ""}
                    else str(channel["ready"])
                ),
                "effective_defaults": dict(
                    channel.get("effective_defaults", {})
                ),
                "fields": dict(channel["fields"]),
                "widths": dict(channel["widths"]),
            }
        )
    return bindings


_STANDARD_COVERAGE = {"axi4": axi4, "axi4_lite": axi4_lite, "axi4_stream": axi4_stream}


def _append_standard_obligations(
    obligations: list[dict[str, Any]],
    templates: Mapping[str, Any],
    standard_plan: Mapping[str, Any],
) -> None:
    for template_name, template in templates.items():
        scope = str(template.get("scope", ""))
        if not scope.startswith("standard_"):
            continue
        match = template["match"]
        for group in standard_plan.get("groups", []):
            if match.get("protocol_profile") != group["profile"]:
                continue
            required_channels = set(match.get("required_channels", []))
            if not required_channels <= set(group["channels"]):
                continue
            component = _STANDARD_COVERAGE.get(group["profile"])
            apply = component.apply_applicability if component else None
            if scope == "standard_group":
                item = _obligation(
                    template_name=template_name,
                    template=template,
                    scope="protocol_group",
                    scope_name=str(group["name"]),
                    bindings=_standard_bindings(group),
                )
                if apply is not None:
                    apply(template_name, item, group)
                obligations.append(item)
                continue

            kinds = set(match.get("protocol_channels", []))
            for channel in group["channels"].values():
                if kinds and channel["kind"] not in kinds:
                    continue
                channel_filter = getattr(component, "channel_is_applicable", None)
                if channel_filter and not channel_filter(template_name, channel):
                    continue
                required_fields = set(match.get("required_fields", []))
                if not required_fields <= set(channel["fields"]):
                    continue
                if scope == "standard_field":
                    for field in match.get("protocol_fields", []):
                        if field not in channel["fields"]:
                            continue
                        bindings = _standard_bindings(group, channel)
                        bindings.update(
                            {
                                "protocol_field": field,
                                "signal": channel["fields"][field],
                            }
                        )
                        item = _obligation(
                                template_name=template_name,
                                template=template,
                                scope="protocol_field",
                                scope_name=f"{group['name']}_{channel['kind']}_{field}",
                                bindings=bindings,
                        )
                        if apply is not None:
                            apply(template_name, item, group, channel, field)
                        obligations.append(item)
                    continue
                bindings = _standard_bindings(group, channel)
                prepare = getattr(component, "prepare_channel_bindings", None)
                if prepare:
                    prepare(template_name, group, channel, bindings)
                item = _obligation(
                    template_name=template_name,
                    template=template,
                    scope="channel",
                    scope_name=str(channel["name"]),
                    bindings=bindings,
                )
                if apply is not None:
                    apply(template_name, item, group, channel)
                obligations.append(item)


def build_interface_coverage_plan(
    interface: Mapping[str, Any],
    *,
    role_extensions: Mapping[str, Mapping[str, Any]] | None = None,
    semantic_class_extensions: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build stable obligations by applying templates to explicit contract fields."""

    templates = load_interface_coverage_templates()["templates"]
    profiles = load_interface_protocol_taxonomy()["protocol_profiles"]
    signals = [item for item in interface.get("signals", []) if isinstance(item, Mapping)]
    channels = [item for item in interface.get("channels", []) if isinstance(item, Mapping)]
    channels_by_name = {str(item.get("name", "")): item for item in channels}
    obligations: list[dict[str, Any]] = []
    standard_plan = compile_standard_protocol_plan(interface)
    tag_seed = derive_interface_coverage_seed(
        interface,
        role_extensions=role_extensions,
        semantic_class_extensions=semantic_class_extensions,
    )

    for template_name, template in templates.items():
        if str(template.get("scope", "")).startswith("standard_"):
            continue
        match = template["match"]
        if template["scope"] == "signal":
            for signal in signals:
                if _signal_matches(signal, match):
                    # An arbitrary configuration index may legitimately use the
                    # semantic class ``address`` without byte-address alignment
                    # rules.  Instantiate address coverage only when the selected
                    # channel protocol explicitly carries the alignment tag.
                    if template_name == "address_alignment":
                        channel = channels_by_name.get(str(signal.get("channel", "")), {})
                        profile_name = str(channel.get("protocol_profile", ""))
                        # axi4/axi4_lite/axi4_stream get richer, protocol-specific
                        # address coverage elsewhere (4k-boundary, wrap alignment,
                        # burst type) so the generic partition would be redundant.
                        # custom_mmio has no such dedicated coverage of its own,
                        # so it still needs this generic partition -- excluded from
                        # the skip despite being a STANDARD_PROFILES member.
                        if profile_name in STANDARD_PROFILES and profile_name != "custom_mmio":
                            continue
                        # This gate is intentionally profile-owned.  Signal-role
                        # and semantic tags are inherited for generic channel
                        # features, but an ``address`` semantic alone must not
                        # turn an arbitrary configuration index into a byte-
                        # address alignment obligation.
                        profile_tags = set(
                            profiles.get(profile_name, {}).get("coverage_tags", [])
                        )
                        if "alignment" not in profile_tags:
                            continue
                        roles = _channel_role_index(
                            signals, str(signal.get("channel", ""))
                        )
                        if len(roles.get("valid", [])) != 1 or len(roles.get("ready", [])) != 1:
                            # An address value without an unambiguous accepted
                            # transfer cannot receive trustworthy coverage credit.
                            continue
                        address_transfer = {
                            "valid": roles["valid"][0],
                            "ready": roles["ready"][0],
                        }
                    obligations.append(
                        _obligation(
                            template_name=template_name,
                            template=template,
                            scope="signal",
                            scope_name=str(signal.get("name", "")),
                            bindings={
                                "signal": str(signal.get("name", "")),
                                **(
                                    {"active_value": reset_active_value(signal)}
                                    if template_name == "reset_behavior"
                                    else {}
                                ),
                                **(
                                    {
                                        "width": str(signal.get("width", "")),
                                        **address_transfer,
                                    }
                                    if template_name == "address_alignment"
                                    else {}
                                ),
                            },
                        )
                    )
            continue

        for channel in channels:
            channel_name = str(channel.get("name", ""))
            profile_name = str(channel.get("protocol_profile", ""))
            profile_tags = set(tag_seed["channels"].get(channel_name, []))
            if match.get("coverage_tag") not in {None, *profile_tags}:
                continue
            if match.get("protocol_profile") not in {None, profile_name}:
                continue

            roles = _channel_role_index(signals, channel_name)
            classes = _channel_class_index(signals, channel_name)
            required_roles = list(match.get("required_roles", []))
            required_classes = list(match.get("required_semantic_classes", []))
            if any(not roles.get(role) for role in required_roles):
                continue
            if any(not classes.get(value) for value in required_classes):
                continue
            signal_matches = match.get("required_signal_matches", [])
            if (not isinstance(signal_matches, list)
                    or any(not isinstance(rule, Mapping) or not rule for rule in signal_matches)):
                raise ValueError(f"Coverage template {template_name!r} needs a list of nonempty signal match rules")
            # Role and semantic class must describe the same physical field.
            # A command-like metadata bit beside unrelated data/address payloads
            # is not a bound scalar lifecycle command.
            if any(not any(signal.get("channel") == channel_name
                           and _signal_matches(signal, rule) for signal in signals)
                   for rule in signal_matches):
                continue

            bindings: dict[str, Any] = {
                role: roles[role][0] for role in required_roles
            }
            for role in match.get("observed_roles", []):
                if roles.get(role):
                    bindings[role] = list(roles[role])
            for semantic_class in required_classes:
                bindings[semantic_class] = list(classes[semantic_class])
            item = _obligation(
                template_name=template_name,
                template=template,
                scope="channel",
                scope_name=channel_name,
                bindings=bindings,
            )
            if channel.get("direction") == "input":
                # The DUT owns READY on an input channel. A compliant sink may
                # keep READY high, wait for VALID before raising it, or apply
                # backpressure; the testbench cannot force any one of those
                # policies from role/profile metadata alone. Observe every
                # bin, but require only a completed transfer. In particular,
                # receiver_ready and ready_before_valid are not universal
                # protocol obligations (including generic ready_valid).
                if template_name == "handshake_states":
                    _restrict_to_capability_bins(
                        item,
                        {"transfer"},
                        "testbench is source; DUT-owned READY timing is not contract-bound",
                    )
                elif template_name == "handshake_arrival_order":
                    _restrict_to_capability_bins(
                        item,
                        set(),
                        "DUT-owned READY may legally precede, follow, or coincide with VALID",
                    )
                elif template_name == "stall_stability":
                    _restrict_to_capability_bins(
                        item,
                        set(),
                        "testbench is source; DUT-owned stall length is not controllable",
                    )
            obligations.append(item)

    # Contract-local protocols reuse the same handshake/stall templates through
    # Contract-Reviewer-compiled event expressions.  No signal-name inference or
    # generated Python is involved.
    semantic_plan = compile_protocol_semantics(interface)
    for profile in semantic_plan.get("profiles", []):
        for transaction in profile.get("transactions", []):
            common_bindings = {
                "valid_expression": transaction["presented"],
                "ready_expression": transaction["ready"],
                "accepted_expression": transaction["accepted"],
                "expression_signals": sorted(
                    set(expression_signals(transaction["presented"]))
                    | set(expression_signals(transaction["ready"]))
                    | set(expression_signals(transaction["accepted"]))
                ),
                "protocol_profile": str(profile["name"]),
                "transaction": str(transaction["name"]),
                "abort_expression": profile.get("cancellation", {}).get("trigger"),
            }
            for template_name in ("handshake_states", "handshake_arrival_order"):
                item = _obligation(
                    template_name=template_name,
                    template=templates[template_name],
                    scope="channel",
                    scope_name=str(transaction["channel"]),
                    bindings=common_bindings,
                )
                item["id"] = (
                    f"protocol_transaction.{_safe_id(profile['name'])}."
                    f"{_safe_id(transaction['name'])}.{template_name}"
                )
                if channels_by_name.get(str(transaction["channel"]), {}).get(
                    "direction"
                ) == "input":
                    _restrict_to_capability_bins(
                        item,
                        {"transfer"} if template_name == "handshake_states" else set(),
                        "testbench is source; DUT-owned backpressure timing is not contract-bound",
                    )
                obligations.append(item)
            stability_rules = list(transaction.get("stability_rules", []))
            if (
                not stability_rules
                and transaction.get("stable_while_stalled")
                and transaction.get("stalled")
            ):
                stability_rules = [{
                    "id": "stall",
                    "while": transaction["stalled"],
                    "signals": transaction.get("content", ()),
                }]
            for stability_rule in stability_rules:
                stall_item = _obligation(
                    template_name="stall_stability",
                    template=templates["stall_stability"],
                    scope="channel",
                    scope_name=str(transaction["channel"]),
                    bindings={
                        **common_bindings,
                        "stalled_expression": stability_rule["while"],
                        "content": list(stability_rule.get("signals", ())),
                    },
                )
                stall_item["id"] = (
                    f"protocol_transaction.{_safe_id(profile['name'])}."
                    f"{_safe_id(transaction['name'])}."
                    f"{_safe_id(stability_rule['id'])}.stall_stability"
                )
                if channels_by_name.get(str(transaction["channel"]), {}).get(
                    "direction"
                ) == "input":
                    _restrict_to_capability_bins(
                        stall_item,
                        set(),
                        "testbench is source; DUT-owned stall length is not controllable",
                    )
                obligations.append(stall_item)

    _append_standard_obligations(obligations, templates, standard_plan)

    obligations.sort(key=lambda item: item["id"])
    clocks = [str(item.get("name")) for item in signals if item.get("role") == "clock"]
    resets = [str(item.get("name")) for item in signals if item.get("role") == "reset"]
    plan = {
        "schema_version": 2,
        "source": "frozen interface contract + protocol_features.yaml",
        # Retained as plain data so verifier_tool can compile canonical operation
        # adapters without making generated TBs or callers pass a second contract.
        "interface_contract": dict(interface),
        "standard_protocol_plan": standard_plan,
        "protocol_semantics_plan": semantic_plan,
        "monitor": {
            "clock": str(interface.get("clock") or (clocks[0] if clocks else "")),
            "reset": str(interface.get("reset") or (resets[0] if resets else "")),
            # The TB captures this complete declared interface once per sampling
            # event. Assertions and coverage then share the same immutable values.
            "signals": [str(item.get("name")) for item in signals],
        },
        "obligations": obligations,
    }
    plan["feature_plan"] = build_protocol_feature_plan(plan)
    plan["compiled_coverage"] = compile_coverage_feature_plan(plan["feature_plan"])
    return plan
