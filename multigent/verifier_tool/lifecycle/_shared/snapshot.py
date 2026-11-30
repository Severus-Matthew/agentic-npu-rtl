"""Read bound lifecycle signals and format assertion failures."""

from typing import Any, Mapping


def _read(snapshot: Mapping[str, Any], name: str) -> int:
    if name not in snapshot:
        raise AssertionError(f"lifecycle snapshot is missing bound signal {name!r}")
    return int(snapshot[name])


def _transfer(snapshot: Mapping[str, Any], signals: Mapping[str, Any]) -> bool:
    return bool(_read(snapshot, str(signals["valid"]))) and bool(
        _read(snapshot, str(signals["ready"]))
    )


def _status_signal(status: Mapping[str, Any], role: str) -> str:
    names = tuple(map(str, status.get(role, ())))
    return names[0] if len(names) == 1 else ""


def _fail(feature: str, detail: str) -> None:
    raise AssertionError(f"feature={feature}; {detail}")
