"""Declared axi4_lite field widths and binding checks."""

from ..._shared.memory_contract import (
    memory_data_width_error,
    validate_read_write_widths,
)


FIXED_FIELD_WIDTHS = {"prot": 3, "resp": 2}


DATA_WIDTHS = (32, 64)


def data_width_errors(group_name, width):
    detail = memory_data_width_error(width)
    errors = [f"axi4_lite group {group_name!r} {detail}"] if detail else []
    if width not in DATA_WIDTHS:
        errors.append(
            f"AXI4-Lite group {group_name!r} data width must be 32 or 64, got {width}"
        )
    return errors


def validate_group(group, errors):
    validate_read_write_widths("axi4_lite", group, errors)
    compiled_channels = group["channels"]
    group_name = group["name"]
    aw_channel = compiled_channels.get("write_address", {})
    b_channel = compiled_channels.get("write_response", {})
    ar_channel = compiled_channels.get("read_address", {})
    r_channel = compiled_channels.get("read_data", {})
    awaddr_width = aw_channel.get("widths", {}).get("addr")
    araddr_width = ar_channel.get("widths", {}).get("addr")
    if None not in {awaddr_width, araddr_width} and awaddr_width != araddr_width:
        errors.append(f"AXI4-Lite group {group_name!r} AWADDR/ARADDR widths must match")
    for label, request, response in (
        ("AWID/BID", aw_channel, b_channel),
        ("ARID/RID", ar_channel, r_channel),
    ):
        request_id = request.get("fields", {}).get("id")
        response_id = response.get("fields", {}).get("id")
        if bool(request_id) != bool(response_id):
            errors.append(
                f"AXI4-Lite group {group_name!r} must map optional {label} together"
            )
        request_width = request.get("widths", {}).get("id")
        response_width = response.get("widths", {}).get("id")
        if (
            None not in {request_width, response_width}
            and request_width != response_width
        ):
            errors.append(
                f"AXI4-Lite group {group_name!r} optional {label} widths must match"
            )
