"""Compile ready/valid bindings and directed transfer scenarios."""

from __future__ import annotations

from typing import Any, Mapping

from ..._shared.scenario_support import ProtocolStimulusGenerationError, common_channel_scenarios


def build_ready_valid_group(
    interface: Mapping[str, Any], plan: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Compile exact custom ready/valid channels for shared cocotb primitives."""

    signals = [
        item for item in interface.get("signals", []) if isinstance(item, Mapping)
    ]
    channels: dict[str, Any] = {}
    for channel in interface.get("channels", []):
        if (
            not isinstance(channel, Mapping)
            or channel.get("protocol_profile") != "ready_valid"
        ):
            continue
        name = str(channel.get("name", ""))
        attached = [item for item in signals if item.get("channel") == name]
        by_role: dict[str, list[Mapping[str, Any]]] = {}
        for signal in attached:
            by_role.setdefault(str(signal.get("role", "")), []).append(signal)
        if any(len(by_role.get(role, [])) != 1 for role in ("valid", "ready")):
            raise ProtocolStimulusGenerationError(
                f"ready_valid channel {name!r} needs exactly one valid and ready binding"
            )
        fields: dict[str, str] = {}
        widths: dict[str, int | None] = {}
        def bind_field(key: str, signal: Mapping[str, Any]) -> None:
            name = str(signal.get('name', ''))
            if not key or not name or key in fields:
                raise ProtocolStimulusGenerationError(
                    f"ready_valid channel {channel.get('name')!r} has an ambiguous field binding {key!r}"
                )
            fields[key] = name
            width = signal.get('width')
            widths[key] = int(width) if str(width).isdigit() else None
        for role in ("payload", "last", "keep", "strb", "transaction_id"):
            values = by_role.get(role, [])
            if role == 'payload' and len(values) > 1:
                # A register/request channel can carry address and data at the
                # same time. Use unique declared semantic classes, otherwise
                # exact public names; never drop a field or infer its behavior.
                classes = [str(value.get('semantic_class', '')) for value in values]
                use_classes = all(classes) and len(set(classes)) == len(classes)
                for value, semantic in zip(values, classes):
                    bind_field(semantic if use_classes else str(value.get('name', '')), value)
            elif len(values) > 1:
                raise ProtocolStimulusGenerationError(
                    f"ready_valid channel {name!r} maps role {role!r} more than once"
                )
            elif values:
                bind_field(role, values[0])
        for value in by_role.get('metadata', []):
            semantic = str(value.get('semantic_class', ''))
            bind_field(semantic if semantic and semantic not in fields else str(value.get('name', '')), value)
        channels[name] = {
            "name": name,
            "direction": str(channel.get("direction", "")),
            "kind": name,
            "valid": str(by_role["valid"][0].get("name", "")),
            "ready": str(by_role["ready"][0].get("name", "")),
            "effective_defaults": {},
            "fields": fields,
            "widths": widths,
        }
    if not channels:
        return None
    group = {
        "name": "contract_ready_valid",
        "profile": "ready_valid",
        "endpoint_role": "mixed",
        "channels": channels,
    }
    return {
        **group,
        "scenarios": common_channel_scenarios(group, plan),
    }
