"""Contract rules shared by AXI memory interfaces."""


def memory_data_width_error(width: int) -> str | None:
    if width < 8 or width > 1024 or width % 8 or width & (width - 1):
        return (
            f"data width must be a power-of-two byte width from 8 to 1024, got {width}"
        )
    return None


def validate_read_write_widths(profile, group, errors):
    channels = group["channels"]
    write_width = channels.get("write_data", {}).get("widths", {}).get("data")
    read_width = channels.get("read_data", {}).get("widths", {}).get("data")
    if None not in {write_width, read_width} and write_width != read_width:
        errors.append(
            f"{profile} group {group['name']!r} write/read data widths must match"
        )
