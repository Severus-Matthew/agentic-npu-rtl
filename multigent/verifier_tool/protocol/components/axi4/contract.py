"""Declared axi4 field widths and binding checks."""

from collections.abc import Mapping

from ..._shared.memory_contract import (
    memory_data_width_error,
    validate_read_write_widths,
)


FIXED_FIELD_WIDTHS = {
    "len": 8,
    "size": 3,
    "burst": 2,
    "lock": 1,
    "cache": 4,
    "prot": 3,
    "qos": 4,
    "region": 4,
    "resp": 2,
    "last": 1,
}


def data_width_errors(group_name, width):
    error = memory_data_width_error(width)
    return [f"axi4 group {group_name!r} {error}"] if error else []


def configured_field_width(field, metadata):
    if (
        field == "lock"
        and isinstance(metadata, Mapping)
        and metadata.get("physical_encoding") == "legacy_hls_2bit"
    ):
        return 2
    return FIXED_FIELD_WIDTHS.get(field)


def validate_physical_lock(channel_name, field, width, metadata, errors):
    if width != 2:
        errors.append(
            f"standard field {channel_name}.{field} legacy_hls_2bit must be two bits"
        )
    if metadata.get("logical_bit") != 0:
        errors.append(
            f"standard field {channel_name}.{field} legacy_hls_2bit requires logical_bit=0"
        )
    if metadata.get("reserved_zero_bits") != [1]:
        errors.append(
            f"standard field {channel_name}.{field} legacy_hls_2bit requires "
            "reserved_zero_bits=[1]"
        )


def validate_group(group, errors):
    validate_read_write_widths("axi4", group, errors)
    compiled_channels = group["channels"]
    group_name = group["name"]
    aw_channel = compiled_channels.get("write_address", {})
    b_channel = compiled_channels.get("write_response", {})
    ar_channel = compiled_channels.get("read_address", {})
    r_channel = compiled_channels.get("read_data", {})
    aw = aw_channel.get("fields", {})
    b = b_channel.get("fields", {})
    ar = ar_channel.get("fields", {})
    r = r_channel.get("fields", {})
    if bool(aw.get("id")) != bool(b.get("id")):
        errors.append(f"AXI4 group {group_name!r} must map AWID and BID together")
    if bool(ar.get("id")) != bool(r.get("id")):
        errors.append(f"AXI4 group {group_name!r} must map ARID and RID together")
    for label, first, second in (
        ("AWID/BID", aw_channel, b_channel),
        ("ARID/RID", ar_channel, r_channel),
    ):
        first_width = first.get("widths", {}).get("id")
        second_width = second.get("widths", {}).get("id")
        if None not in {first_width, second_width} and first_width != second_width:
            errors.append(f"AXI4 group {group_name!r} {label} widths must match")
    awaddr_width = aw_channel.get("widths", {}).get("addr")
    araddr_width = ar_channel.get("widths", {}).get("addr")
    if None not in {awaddr_width, araddr_width} and awaddr_width != araddr_width:
        errors.append(f"AXI4 group {group_name!r} AWADDR/ARADDR widths must match")
