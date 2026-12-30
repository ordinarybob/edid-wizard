"""VESA transfer curve and display device data in CTA collections."""

from __future__ import annotations

from decimal import Decimal

from ..layout import collections
from ..parser._cta_vesa import display_device_issues
from ..parser.models import EdidData
from ._common import format_choices
from ._cta_records import find_record, selected, write_record
from ._descriptors import boolean, integer
from .base import _apply_bit, _number, _xy_code

_CHANNEL_NAMES = ("white", "red", "green", "blue")


def set_display_transfer(
    edid: EdidData, channel: int, points: list[int], *, record_index: int | None = None,
) -> EdidData:
    """Edit a white (0), red (1), green (2) or blue (3) DTCDB using absolute 10-bit levels."""
    integer("channel", channel, 0, 3)
    if not isinstance(points, (list, tuple)) or len(points) not in (8, 16, 32):
        got = len(points) if isinstance(points, (list, tuple)) else type(points).__name__
        raise ValueError(
            f"A transfer curve requires 8, 16, or 32 levels (got {got}), ending at the implied level 1023"
        )
    values = [integer("transfer level", value, 0, 1023) for value in points]
    if values[0] > 63 or values[-1] != 1023:
        raise ValueError(
            f"Transfer curve must start at 0–63 (got {values[0]}) and end at the implied level 1023 "
            f"(got {values[-1]})"
        )
    payload = bytearray([channel << 6 | values[0]])
    for pos in range(1, len(values) - 1):
        step = values[pos] - values[pos - 1]
        if not 0 <= step <= 255:
            raise ValueError(
                f"Transfer step from point {pos - 1} ({values[pos - 1]}) to point {pos} ({values[pos]}) "
                f"is {step}; each stored step must increase by 0–255 levels"
            )
        payload.append(step)
    _, _, rows = selected(edid)
    all_curves = [i for i, row in enumerate(rows) if row.tag == 5]
    matches = [i for i in all_curves if rows[i].payload and rows[i].payload[0] >> 6 == channel]
    channel_name = _CHANNEL_NAMES[channel]
    if record_index is not None:
        find_record(edid, 5, b"", record_index)
        # Allow repair of an existing duplicate, but never retarget onto another curve.
        if record_index not in matches and any(
            row.tag == 5 and row.payload and row.payload[0] >> 6 == channel
            for group in collections(edid) for row in group
        ):
            raise ValueError(f"A transfer curve for the {channel_name} channel already exists")
    elif len(matches) > 1:
        raise ValueError(
            f"Ambiguous transfer curves for the {channel_name} channel "
            f"(matching record_index values: {format_choices(matches)}); specify record_index"
        )
    elif matches:
        record_index = matches[0]
    elif len(all_curves) == 1:
        existing_idx = all_curves[0]
        existing_ch = rows[existing_idx].payload[0] >> 6 if rows[existing_idx].payload else None
        existing_label = _CHANNEL_NAMES[existing_ch] if existing_ch is not None else "unknown"
        raise ValueError(
            f"An EDID can have only one transfer curve (existing {existing_label} curve at "
            f"record_index {existing_idx}). Pass record_index={existing_idx} to replace it."
        )
    elif len(all_curves) > 1:
        raise ValueError(
            f"Ambiguous transfer curves in this CTA collection "
            f"(matching record_index values: {format_choices(all_curves)}); specify record_index"
        )
    elif any(row.tag == 5 for group in collections(edid) for row in group):
        # Apply the CTA-861.7 Table 123 limit across native and embedded collections.
        raise ValueError(
            "An EDID can have only one transfer curve. Edit the existing curve in its extension "
            "or embedded collection using record_index."
        )
    return write_record(edid, record_index, 5, bytes(payload))


def _hundredths(name: str, value: float, minimum: int) -> int:
    hundredths = Decimal(str(_number(name, value, minimum / 100, (minimum + 255) / 100))) * 100
    if hundredths != int(hundredths):
        raise ValueError(f"{name} must be in steps of 0.01")
    return int(hundredths) - minimum


def _primaries(data: bytearray, rows: list[tuple[float, float]]) -> None:
    if not isinstance(rows, (list, tuple)) or len(rows) > 3:
        raise ValueError("A display device can declare at most three additional primaries")
    # Table 2-14 packs pairs of 10-bit coordinates. Preserve reserved bits 3..2 of 17h.
    data[20:28] = bytes([0, data[21] & 12 | len(rows)]) + bytes(6)
    for i, pair in enumerate(rows):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("Expected x and y for each additional primary")
        x, y = map(_xy_code, pair)
        data[20 + i // 2] |= ((x & 3) << 2 | (y & 3)) << (4 if i % 2 == 0 else 0)
        data[22 + i * 2:24 + i * 2] = bytes([x >> 2, y >> 2])


def set_display_device(
    edid: EdidData, *, interface_type: int | None = None, interface_value: int | None = None,
    interface_version: int | None = None, interface_release: int | None = None,
    content_protection: int | None = None, min_clock_mhz: int | None = None, max_clock_mhz: int | None = None,
    native_width_code: int | None = None, native_height_code: int | None = None, aspect_ratio: float | None = None,
    orientation: int | None = None, rotation: int | None = None, zero_pixel: int | None = None,
    scan_direction: int | None = None, subpixel_layout: int | None = None,
    horizontal_pitch_mm: float | None = None, vertical_pitch_mm: float | None = None,
    dithering: int | None = None, direct_drive: bool | None = None, overdrive_not_recommended: bool | None = None,
    deinterlacing: bool | None = None, audio_supported: bool | None = None, separate_audio_inputs: bool | None = None,
    audio_input_override: bool | None = None, audio_delay_ms: int | None = None, audio_delay_unspecified: bool = False,
    frame_rate_conversion: int | None = None, frame_rate_range_hz: int | None = None,
    nominal_rate_hz: int | None = None,
    interface_bit_depth: int | None = None, display_bit_depth: int | None = None,
    additional_primaries: list[tuple[float, float]] | None = None, white_to_black: bool | None = None,
    response_time_ms: int | None = None, overscan_horizontal_percent: int | None = None,
    overscan_vertical_percent: int | None = None, record_index: int | None = None,
) -> EdidData:
    """Write VESA DDDB v1 fields. Native format codes are the stored 16-bit words, without conversion."""
    found = find_record(edid, 7, b"\x02", record_index)
    existing: set[str] = set()
    if found:
        record_index, row = found
        raw = row.payload[1:]
        existing.update(display_device_issues(raw))
        data = bytearray(raw)
    else:
        required = {
            "interface type": interface_type,
            "interface value": interface_value,
            "native width code": native_width_code,
            "native height code": native_height_code,
            "aspect ratio": aspect_ratio,
            "interface bit depth": interface_bit_depth,
            "display bit depth": display_bit_depth,
        }
        missing = [label for label, value in required.items() if value is None]
        if missing:
            raise ValueError(
                f"New VESA Display Device block requires missing field(s): {format_choices(missing)}"
            )
        data = bytearray(30)
    # Byte positions here follow the 30-byte structure after both CTA headers.
    for name, value, pos, shift, mask, maximum in (
        ("interface_type", interface_type, 0, 4, 15, 12),
        ("interface_value", interface_value, 0, 0, 15, 15),
        ("interface_version", interface_version, 1, 4, 15, 15),
        ("interface_release", interface_release, 1, 0, 15, 15),
        ("content_protection", content_protection, 2, 0, 255, 3),
        ("min_clock_mhz", min_clock_mhz, 3, 2, 63, 63),
        ("orientation", orientation, 10, 6, 3, 3),
        ("rotation", rotation, 10, 4, 3, 3),
        ("zero_pixel", zero_pixel, 10, 2, 3, 3),
        ("scan_direction", scan_direction, 10, 0, 3, 2),
        ("subpixel_layout", subpixel_layout, 11, 0, 255, 12),
        ("dithering", dithering, 14, 6, 3, 3),
        ("frame_rate_conversion", frame_rate_conversion, 17, 6, 3, 3),
        ("frame_rate_range_hz", frame_rate_range_hz, 17, 0, 63, 63),
        ("nominal_rate_hz", nominal_rate_hz, 18, 0, 255, 255),
        ("response_time_ms", response_time_ms, 28, 0, 127, 127),
        ("overscan_horizontal_percent", overscan_horizontal_percent, 29, 4, 15, 15),
        ("overscan_vertical_percent", overscan_vertical_percent, 29, 0, 15, 15),
    ):
        if value is not None:
            data[pos] = (data[pos] & ~(mask << shift)) | integer(name, value, 0, maximum) << shift
    for enabled, pos, mask in (
        (direct_drive, 14, 32), (overdrive_not_recommended, 14, 16), (deinterlacing, 14, 8),
        (audio_supported, 15, 128), (separate_audio_inputs, 15, 64), (audio_input_override, 15, 32),
        (white_to_black, 28, 128),
    ):
        data[pos] = _apply_bit(data[pos], mask, enabled)
    if max_clock_mhz is not None:
        maximum = integer("max_clock_mhz", max_clock_mhz, 0, 1023)
        data[3] = data[3] & 252 | (maximum >> 8)
        data[4] = maximum & 255
    for name, value, pos in (
        ("native_width_code", native_width_code, 5), ("native_height_code", native_height_code, 7),
    ):
        if value is not None:
            data[pos:pos + 2] = integer(name, value, 0, 65535).to_bytes(2, "little")
    if aspect_ratio is not None:
        data[9] = _hundredths("aspect_ratio", aspect_ratio, 100)
    if horizontal_pitch_mm is not None:
        data[12] = _hundredths("horizontal_pitch_mm", horizontal_pitch_mm, 0)
    if vertical_pitch_mm is not None:
        data[13] = _hundredths("vertical_pitch_mm", vertical_pitch_mm, 0)
    if boolean("audio_delay_unspecified", audio_delay_unspecified):
        if audio_delay_ms is not None:
            raise ValueError("Choose either an audio delay or an unspecified delay")
        data[16] = 0
    elif audio_delay_ms is not None:
        delay = integer("audio_delay_ms", audio_delay_ms, -254, 254)
        if delay % 2:
            raise ValueError("Audio delay must be an even number of milliseconds")
        data[16] = (128 if delay >= 0 else 0) | abs(delay) // 2
    if interface_bit_depth is not None:
        data[19] = (data[19] & 15) | (integer("interface_bit_depth", interface_bit_depth, 1, 16) - 1) << 4
    if display_bit_depth is not None:
        data[19] = (data[19] & 240) | (integer("display_bit_depth", display_bit_depth, 1, 16) - 1)
    if additional_primaries is not None:
        _primaries(data, additional_primaries)

    raw = bytes(data)
    for issue in display_device_issues(raw):
        if issue not in existing:
            raise ValueError(issue)
    return write_record(edid, record_index, 7, b"\x02" + raw)
