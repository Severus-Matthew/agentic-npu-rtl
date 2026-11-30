"""Select portable checks derived from confirmed historical detection evidence."""

from functools import lru_cache
import json
from pathlib import Path
import re

import yaml


CATALOG = Path(__file__).with_name("checker_lessons")


@lru_cache(maxsize=1)
def _lessons():
    lessons = []
    for path in sorted(CATALOG.glob("*.yaml")):
        lesson = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(lesson, dict) or lesson.get("id") != f"check.{path.stem}":
            raise ValueError(f"Invalid checker lesson ID: {path.name}")
        lessons.append(lesson)
    return tuple(lessons)


def frozen_design_names(frozen):
    """Collect identities used to exclude advice sourced from the same DUT."""
    architecture = frozen.get("architecture_contract", {})
    design = architecture.get("design", {})
    manifest = frozen.get("module_manifest", {})
    return {str(value).strip().lower() for value in (
        design.get("name"), manifest.get("top"),
        *(module.get("name") for module in manifest.get("modules", [])),
    ) if value}


def select_mutation_lessons(frozen, domain, query):
    """Select bounded advice without sending held-out or source identities."""
    names = frozen_design_names(frozen)
    if not names:
        return []
    text = json.dumps(query, default=str).lower().replace("_", " ")
    scored = []
    for lesson in _lessons():
        if (domain and domain not in lesson["domains"]) or names.intersection(lesson["source_designs"]):
            continue
        matches = re.findall(lesson["query"], text)
        if matches:
            scored.append((len(set(matches)), lesson))
    scored.sort(key=lambda match: (-match[0], match[1]["id"]))
    return [
        {**{key: lesson[key] for key in ("id", "applies_when", "check", "stimulus", "limit")},
         "kind": ("historical_checker_counterexample_pattern" if lesson.get("evidence")
                  else "historically_observed_detection_pattern")}
        for _, lesson in scored[:2]
    ]
