"""Declared axi4_stream field widths and binding checks."""

FIXED_FIELD_WIDTHS = {"last": 1}


def data_width_error(width: int) -> str | None:
    if width <= 0 or width % 8:
        return f"AXI4-Stream TDATA width must contain an integer number of bytes, got {width}"
    return None


def data_width_errors(group_name, width):
    if data_width_error(width):
        return [
            f"AXI4-Stream group {group_name!r} TDATA width must contain an integer number of bytes, got {width}"
        ]
    return []


def validate_group(group, errors):
    stream_fields = group["channels"].get("stream", {}).get("fields", {})
    if ({"keep", "strb"} & set(stream_fields)) and "data" not in stream_fields:
        errors.append(
            f"AXI4-Stream group {group['name']!r} requires data when keep or strb is mapped"
        )
