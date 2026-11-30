"""Select reviewed repair patterns from structured validation and execution evidence."""

import ast
from collections import Counter
from functools import lru_cache
from pathlib import Path, PurePosixPath
import re

import yaml

from .mutation_lessons import frozen_design_names


CATALOG = Path(__file__).with_name("repair_patterns")
_CARD_FIELDS = ("symptom", "applies_when", "confirm", "repair", "limit")
_OPERATORS = {
    ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.FloorDiv: "//",
    ast.Mod: "%", ast.Pow: "**", ast.LShift: "<<", ast.RShift: ">>",
    ast.BitOr: "|", ast.BitXor: "^", ast.BitAnd: "&",
}
_SOURCE_MATCHES = {"call", "numeric_result", "attribute", "runtime_diagnostic", "validation"}


@lru_cache(maxsize=1)
def _patterns():
    patterns = []
    common = {*_CARD_FIELDS, "api", "source_designs", "detail_pattern", "source_match"}
    for path in sorted(CATALOG.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        mode = data.get("source_match") if isinstance(data, dict) else None
        required = common if mode == "validation" else common | {"exception_type"}
        if mode == "attribute":
            required = required | {"attribute_path"}
        if mode == "runtime_diagnostic" and "validation_pattern" in data:
            required = required | {"validation_pattern"}
        if mode == "runtime_diagnostic" and "evidence_kind" in data:
            required = required | {"evidence_kind"}
        if (not isinstance(data, dict) or set(data) != required
                or any(not isinstance(data[key], str) or not data[key].strip()
                       for key in required - {"source_designs"})
                or not isinstance(data["source_designs"], list)
                or data["source_match"] not in _SOURCE_MATCHES
                or any(not isinstance(name, str) or not name.strip() for name in data["source_designs"])):
            raise ValueError(f"Invalid retrieval repair pattern: {path.name}")
        detail = re.compile(data["detail_pattern"])
        if data["source_match"] == "numeric_result" and "operator" not in detail.groupindex:
            raise ValueError(f"Repair pattern must capture the failing operator: {path.name}")
        validation_pattern = data.get("validation_pattern")
        patterns.append({
            "id": f"repair.{path.stem}", **data, "detail": detail,
            "validation": detail if mode == "validation" else (
                re.compile(validation_pattern) if validation_pattern else None
            ),
        })
    return tuple(patterns)


def numeric_call_sites(tree):
    """Find direct integer consumption with a unique operator on its line."""
    operations = [node for node in ast.walk(tree)
                  if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS]
    lines = Counter((line, type(node.op)) for node in operations
                    for line in range(node.lineno, node.end_lineno + 1))
    sites = {}
    for node in operations:
        for call, operand in ((node.left, node.right), (node.right, node.left)):
            if isinstance(call, ast.Call) and isinstance(operand, ast.Constant) and type(operand.value) is int:
                sites[call] = {
                    line: _OPERATORS[type(node.op)]
                    for line in range(node.lineno, node.end_lineno + 1)
                    if lines[line, type(node.op)] == 1
                }
    return sites


def _failure_records(evidence):
    if not isinstance(evidence, dict):
        return
    if evidence.get("exception_type") and evidence.get("detail"):
        yield evidence
    for key in ("failure_evidence", "failure_records"):
        for record in evidence.get(key) or ():
            if isinstance(record, dict):
                yield record
    yield from _failure_records(evidence.get("simulation"))


def _match_site(site, pattern, message, line):
    mode = pattern["source_match"]
    if mode == "numeric_result":
        return bool(message["operator"]) and site["numeric_sites"].get(line) == message["operator"]
    if not site["line"] <= line <= site["end_line"]:
        return False
    if mode == "attribute":
        return site.get("attribute_path") == pattern["attribute_path"]
    return site["api"] == pattern["api"]


def _failing_source(record, sites, pattern, message):
    frames = record.get("traceback_frames") or ()
    location = record.get("exception_origin") or (frames[-1] if frames else record)
    file, line, function = (location.get(key) for key in ("file", "line", "function"))
    if not isinstance(file, str) or type(line) is not int or not function:
        return None
    path = PurePosixPath(file)
    matched = [
        site for site in sites
        if site["function"] == function and _match_site(site, pattern, message, line)
        and ("/".join(path.parts[-2:]) == site["source"]
             or (len(path.parts) == 1 and site["unique_basename"]
                 and path.name == PurePosixPath(site["source"]).name))
    ]
    return len(matched) == 1 and (
        pattern["source_match"] == "attribute" or matched[0]["api"] == pattern["api"]
    )


def _active_timing_notes(draft, interface, records):
    """Use timing advisories only at an owned location in the active failure."""
    if not interface or not records:
        return
    from ...orchestration.instrumentation import (
        _unsettled_post_rising_output_reads,
        strip_contract_generated_block,
    )

    lines_by_path = {}
    for record in records:
        for frame in record.get("owned_frames") or ():
            if not isinstance(frame, dict):
                continue
            file, line = frame.get("file"), frame.get("line")
            if isinstance(file, str) and type(line) is int:
                path = PurePosixPath(file)
                if len(path.parts) >= 2:
                    lines_by_path.setdefault(tuple(path.parts[-2:]), set()).add(line)

    for index, item in enumerate((draft or {}).get("test_files", [])):
        path = PurePosixPath(item.get("path", ""))
        active_lines = lines_by_path.get(("tests", path.name))
        if not active_lines:
            continue
        try:
            tree = ast.parse(strip_contract_generated_block(item["content"]))
        except (SyntaxError, KeyError, TypeError, ValueError):
            continue
        for note in _unsettled_post_rising_output_reads(tree, index, interface):
            read = re.search(r"\bread_line=(\d+),", note)
            if read and int(read[1]) in active_lines:
                yield note


def _diagnostics(review, draft, interface):
    records = list(_failure_records(review.get("runtime_evidence")))
    for record in records:
        exception = record.get("exception_type")
        detail = record.get("detail")
        if isinstance(exception, str) and isinstance(detail, str):
            yield record, detail.strip().removeprefix(exception + ": ")
    patch_error = review.get("patch_validation_error")
    if isinstance(patch_error, str) and patch_error.strip():
        yield None, patch_error
    findings = review.get("findings") or ()
    if findings:
        addressed = set(review.get("already_addressed_findings") or ())
        for index, finding in enumerate(findings):
            if index not in addressed and isinstance(finding, dict) and isinstance(finding.get("evidence"), str):
                yield None, finding["evidence"]
    else:
        error = review.get("validator_error")
        if isinstance(error, str) and error.strip():
            yield None, error
    for note in _active_timing_notes(draft, interface, records):
        yield None, note


def select_repair_patterns(frozen, review, sites, *, draft=None):
    names = frozen_design_names(frozen)
    matches = {}
    for record, detail in _diagnostics(review, draft, frozen.get("interface_contract")):
        for pattern in _patterns():
            mode = pattern["source_match"]
            if record is None:
                validation = pattern["validation"]
                message = validation and validation.search(detail)
            elif mode != "validation" and pattern["exception_type"] == record["exception_type"]:
                message = pattern["detail"].fullmatch(detail)
            else:
                continue
            if not message:
                continue
            if evidence_kind := pattern.get("evidence_kind"):
                timing = (record or {}).get("timing_diagnostic")
                if not isinstance(timing, dict) or timing.get("kind") != evidence_kind:
                    continue
            sources = {name.strip().lower() for name in pattern["source_designs"]}
            if sources and (not names or sources & names):
                continue
            if record is None or mode == "runtime_diagnostic" or _failing_source(record, sites, pattern, message):
                identity = pattern["id"]
                matches[identity] = {
                    "id": identity, "kind": "validated_repair_pattern", "api": pattern["api"],
                    **{key: pattern[key] for key in _CARD_FIELDS},
                }
    return list(matches.values())[:2]
