"""Resolve operation family fragments referenced by a checked-in catalog."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import yaml


_OPERATION_DIR = Path(__file__).resolve().parent


def load_family_fragment(relative_path: str) -> dict[str, Any]:
    path = (_OPERATION_DIR / relative_path).resolve()
    if not path.is_relative_to(_OPERATION_DIR) or path.suffix != ".yaml":
        raise ValueError(f"Invalid operation family fragment {relative_path!r}")
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise ValueError(f"Operation family fragment {relative_path!r} needs a mapping")
    return spec


def resolve_families(families: Mapping[str, Any]) -> dict[str, Any]:
    resolved = {}
    for family, spec in families.items():
        if isinstance(spec, dict) and "include" in spec:
            if set(spec) != {"include"} or not isinstance(spec["include"], str):
                raise ValueError(f"Invalid operation family include for {family!r}")
            spec = load_family_fragment(spec["include"])
        resolved[family] = spec
    return resolved
