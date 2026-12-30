"""Legacy VESA CTA metadata.

VESA Display Device Data Block Standard v1, Tables 1-2 and 2-1 through 2-16.
https://glenwing.github.io/docs/VESA-EEDID-DDDB-1.pdf
VESA DTCDB v1, cross-checked with libdisplay-info 0.4.0 and edid-decode 1.32.0.
"""

from __future__ import annotations

from collections.abc import Iterator

from .models import DisplayDevice, DisplayTransfer


def parse_display_transfer(data: bytes) -> DisplayTransfer:
    """The first sample is six bits. The rest are unsigned increments except the implied endpoint."""
    if len(data) not in (7, 15, 31):
        raise ValueError(
            f"Display transfer characteristics require 7, 15 or 31 payload bytes (got {len(data)})"
        )
    points = [data[0] & 63]
    for step in data[1:]:
        points.append(points[-1] + step)
    if points[-1] > 1023:
        raise ValueError(f"Display transfer exceeds the 10-bit endpoint 1023 (reached {points[-1]})")
    points.append(1023)
    return DisplayTransfer(data[0] >> 6, points)


# DDDB tables 2-1 and 2-2. Interface zero uses an analog subtype in the lane field.
_CHANNELS = (
    (0, 1, 2), range(16), range(16), (1, 2), (0,), (1, 2), (1,), (2,),
    (1, 2), (1, 2, 4), (0,), (0,), (1, 2),
)


def _primary(data: bytes, index: int) -> tuple[int, int]:
    """Table 2-14. Primaries 4 and 5 share byte 16h, primary 6 occupies the top of 17h."""
    low = data[20 + index // 2] >> (4 if index % 2 == 0 else 0)
    x = (data[22 + index * 2] << 2) | (low >> 2 & 3)
    y = (data[23 + index * 2] << 2) | (low & 3)
    return x, y


def display_device_issues(data: bytes, device: DisplayDevice | None = None) -> Iterator[str]:
    """DDDB v1. Name violations by field so a different edit can keep a firmware quirk."""
    if device is None:
        device = parse_display_device(data)
    if device.interface_type >= len(_CHANNELS) or device.interface_value not in _CHANNELS[device.interface_type]:
        allowed = (
            ", ".join(str(v) for v in _CHANNELS[device.interface_type])
            if device.interface_type < len(_CHANNELS)
            else "none (valid interface types: 0–12)"
        )
        yield (
            f"VESA DDDB has an unsupported interface type {device.interface_type} and lane count or analog subtype "
            f"{device.interface_value} (allowed values for type {device.interface_type}: {allowed})."
        )
    if device.content_protection > 3:
        yield f"VESA DDDB uses reserved content protection code {device.content_protection} (valid: 0–3)."
    if device.min_clock_mhz > device.max_clock_mhz:
        yield f"VESA DDDB has an inverted interface clock range {device.min_clock_mhz}–{device.max_clock_mhz} MHz."
    if device.scan_direction == 3:
        yield "VESA DDDB uses reserved scan direction code 3 (valid: 0–2)."
    layout = device.subpixel_layout
    count = len(device.additional_primaries)
    if layout > 12:
        yield f"VESA DDDB uses reserved subpixel layout code {layout} (valid: 0–12)."
    elif layout in (9, 10, 11) and count != layout - 8:
        yield f"VESA DDDB subpixel layout {layout} requires {layout - 8} additional primaries, found {count}."
    # Tables 2-9, 2-10 and 2-14. The decoder sees data after both CTA header bytes.
    reserved_fields = (
        (0x10, 7, "display features (bits 0–2)"),
        (0x11, 31, "audio flags (bits 0–4)"),
        (0x17, 12, "additional primary count (bits 2–3)"),
    )
    for offset, mask, field_name in reserved_fields:
        if bits := data[offset - 2] & mask:
            yield f"VESA DDDB {field_name} sets reserved bits 0x{bits:02X} (mask 0x{mask:02X})."
    for i in range(count, 3):
        x, y = _primary(data, i)
        if x or y:
            yield f"VESA DDDB unused primary {4 + i} has nonzero coordinates ({x}, {y})."


def parse_display_device(data: bytes) -> DisplayDevice:
    """Decode DDDB bytes 02h–1Fh, excluding the two CTA header bytes.

    DDDB §2.7 describes pixel counts minus one, while libdisplay-info and
    edid-decode report the stored integers. Use wire codes explicitly to
    preserve both interpretations across a read/edit cycle.
    """
    if len(data) != 30:
        raise ValueError("VESA Display Device requires exactly 30 bytes after the extended tag")
    delay = data[16]
    primaries = []
    # Table 2-14 puts the count in 17h. The preceding prose says 18h, which holds primary 4 X.
    for i in range(data[21] & 3):
        x, y = _primary(data, i)
        primaries.append((x / 1024, y / 1024))
    return DisplayDevice(
        interface_type=data[0] >> 4, interface_value=data[0] & 15,
        interface_version=data[1] >> 4, interface_release=data[1] & 15, content_protection=data[2],
        min_clock_mhz=data[3] >> 2, max_clock_mhz=(data[3] & 3) << 8 | data[4],
        native_width_code=int.from_bytes(data[5:7], "little"),
        native_height_code=int.from_bytes(data[7:9], "little"),
        aspect_ratio=(100 + data[9]) / 100,
        orientation=data[10] >> 6, rotation=data[10] >> 4 & 3,
        zero_pixel=data[10] >> 2 & 3, scan_direction=data[10] & 3, subpixel_layout=data[11],
        horizontal_pitch_mm=data[12] / 100, vertical_pitch_mm=data[13] / 100,
        dithering=data[14] >> 6, direct_drive=bool(data[14] & 32),
        overdrive_not_recommended=bool(data[14] & 16), deinterlacing=bool(data[14] & 8),
        audio_supported=bool(data[15] & 128), separate_audio_inputs=bool(data[15] & 64),
        audio_input_override=bool(data[15] & 32),
        audio_delay_ms=(delay & 127) * (2 if delay & 128 else -2) if delay else None,
        frame_rate_conversion=data[17] >> 6, frame_rate_range_hz=data[17] & 63, nominal_rate_hz=data[18],
        interface_bit_depth=(data[19] >> 4) + 1, display_bit_depth=(data[19] & 15) + 1,
        additional_primaries=primaries, white_to_black=bool(data[28] & 128), response_time_ms=data[28] & 127,
        overscan_horizontal_percent=data[29] >> 4, overscan_vertical_percent=data[29] & 15,
    )
