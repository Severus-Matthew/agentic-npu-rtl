"""Read profile fragments from the runtime protocol catalog."""

from pathlib import Path
from typing import Any

import yaml


_PROTOCOL_DIR = Path(__file__).resolve().parent


def load_protocol_fragment(filename: str) -> dict[str, Any]:
    path = (_PROTOCOL_DIR / filename).resolve()
    if not path.is_relative_to(_PROTOCOL_DIR) or path.suffix != ".yaml":
        raise ValueError(f"Invalid protocol catalog source {filename!r}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Protocol catalog source {filename!r} needs a mapping")
    return raw
