"""Base block modifier functions."""

from __future__ import annotations

import re
import struct

from ._common import BLOCK_SIZE, EdidData, rebuild_base_edid, recalculate_checksum

_MANUFACTURER_ID_RE = re.compile(r"^[A-Z]{3}$")


def _encode_manufacturer_id(manufacturer_id: str) -> tuple[int, int]:
    """Encode a 3-letter manufacturer ID into 2 bytes."""
    c1 = ord(manufacturer_id[0]) - 0x40
    c2 = ord(manufacturer_id[1]) - 0x40
    c3 = ord(manufacturer_id[2]) - 0x40
    combined = (c1 << 10) | (c2 << 5) | c3
    return (combined >> 8) & 0xFF, combined & 0xFF


def set_manufacturer_id(edid: EdidData, manufacturer_id: str) -> EdidData:
    """
    Return a new EdidData with the manufacturer ID updated in the base block.

    Must be exactly 3 uppercase ASCII letters (A-Z).
    """
    if not _MANUFACTURER_ID_RE.match(manufacturer_id):
        raise ValueError(
            f"Manufacturer ID must be exactly 3 uppercase ASCII letters (A-Z), "
            f"got {manufacturer_id!r}"
        )

    b0, b1 = _encode_manufacturer_id(manufacturer_id)
    ba = bytearray(edid.raw[:BLOCK_SIZE])
    ba[8] = b0
    ba[9] = b1
    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


def set_model_code(edid: EdidData, model_code: int) -> EdidData:
    """
    Return a new EdidData with the model code updated in the base block.

    Must be 0 <= model_code <= 0xFFFF.
    """
    if not (0 <= model_code <= 0xFFFF):
        raise ValueError(f"Model code must be 0-65535 (0xFFFF), got {model_code}")

    ba = bytearray(edid.raw[:BLOCK_SIZE])
    struct.pack_into("<H", ba, 10, model_code)
    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


def set_serial_number(edid: EdidData, serial: int) -> EdidData:
    """
    Return a new EdidData with the serial number updated in the base block.

    Must be 0 <= serial <= 0xFFFFFFFF.
    """
    if not (0 <= serial <= 0xFFFFFFFF):
        raise ValueError(
            f"Serial number must be 0-4294967295 (0xFFFFFFFF), got {serial}"
        )

    ba = bytearray(edid.raw[:BLOCK_SIZE])
    struct.pack_into("<I", ba, 12, serial)
    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


def set_monitor_name(edid: EdidData, name: str) -> EdidData:
    """
    Return a new EdidData with the monitor name updated in the base block.

    Must be 1-13 ASCII printable characters.
    """
    if not (1 <= len(name) <= 13):
        raise ValueError(f"Monitor name must be 1-13 characters, got {len(name)}")
    if not all(0x20 <= ord(c) <= 0x7E for c in name):
        raise ValueError(
            "Monitor name must contain only ASCII printable characters"
        )

    ba = bytearray(edid.raw[:BLOCK_SIZE])
    fc_offset: int | None = None
    for i in range(4):
        offset = 54 + i * 18
        if ba[offset] == 0 and ba[offset + 1] == 0 and ba[offset + 3] == 0xFC:
            fc_offset = offset
            break

    if fc_offset is None:
        raise ValueError("No monitor name descriptor found")

    name_bytes = (
        name.encode("ascii") + b"\n" + b" " * (12 - len(name))
        if len(name) < 13
        else name.encode("ascii")
    )

    ba[fc_offset + 5:fc_offset + 18] = name_bytes
    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


def set_display_range_limits(
    edid: EdidData,
    *,
    min_v_rate_hz: int | None = None,
    max_v_rate_hz: int | None = None,
    min_h_rate_khz: int | None = None,
    max_h_rate_khz: int | None = None,
    max_pixel_clock_mhz: int | None = None,
) -> EdidData:
    """
    Return a new EdidData with the Display Range Limits descriptor updated.

    None parameters preserve existing values. Raises ValueError if no range
    limits descriptor (tag 0xFD) is found in the base block.
    """
    ba = bytearray(edid.raw[:BLOCK_SIZE])

    fd_offset: int | None = None
    for i in range(4):
        offset = 54 + i * 18
        if ba[offset] == 0 and ba[offset + 1] == 0 and ba[offset + 3] == 0xFD:
            fd_offset = offset
            break

    if fd_offset is None:
        raise ValueError("No display range limits descriptor found")

    if min_v_rate_hz is not None:
        if not (1 <= min_v_rate_hz <= 255):
            raise ValueError(f"min_v_rate_hz must be 1-255, got {min_v_rate_hz}")
        ba[fd_offset + 5] = min_v_rate_hz

    if max_v_rate_hz is not None:
        if not (1 <= max_v_rate_hz <= 255):
            raise ValueError(f"max_v_rate_hz must be 1-255, got {max_v_rate_hz}")
        ba[fd_offset + 6] = max_v_rate_hz

    if min_h_rate_khz is not None:
        if not (1 <= min_h_rate_khz <= 255):
            raise ValueError(f"min_h_rate_khz must be 1-255, got {min_h_rate_khz}")
        ba[fd_offset + 7] = min_h_rate_khz

    if max_h_rate_khz is not None:
        if not (1 <= max_h_rate_khz <= 255):
            raise ValueError(f"max_h_rate_khz must be 1-255, got {max_h_rate_khz}")
        ba[fd_offset + 8] = max_h_rate_khz

    if max_pixel_clock_mhz is not None:
        if not (10 <= max_pixel_clock_mhz <= 2550):
            raise ValueError(
                f"max_pixel_clock_mhz must be 10-2550, got {max_pixel_clock_mhz}"
            )
        if max_pixel_clock_mhz % 10 != 0:
            raise ValueError(
                f"max_pixel_clock_mhz must be a multiple of 10, got {max_pixel_clock_mhz}"
            )
        ba[fd_offset + 9] = max_pixel_clock_mhz // 10

    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


# Established timing bit map: (byte_offset, bit, label)
_ESTABLISHED_TIMINGS: list[tuple[int, int, str]] = [
    (35, 7, "720x400@70"),
    (35, 6, "720x400@88"),
    (35, 5, "640x480@60"),
    (35, 4, "640x480@67"),
    (35, 3, "640x480@72"),
    (35, 2, "640x480@75"),
    (35, 1, "800x600@56"),
    (35, 0, "800x600@60"),
    (36, 7, "800x600@72"),
    (36, 6, "800x600@75"),
    (36, 5, "832x624@75"),
    (36, 4, "1024x768@87i"),
    (36, 3, "1024x768@60"),
    (36, 2, "1024x768@70"),
    (36, 1, "1024x768@75"),
    (36, 0, "1280x1024@75"),
    (37, 7, "1152x870@75"),
]

_ESTABLISHED_TIMING_LABELS = {label for _, _, label in _ESTABLISHED_TIMINGS}


def set_established_timings(edid: EdidData, timings: list[str]) -> EdidData:
    """
    Return a new EdidData with the established timings bitmap set.

    Clears all established timing bits, then sets only those in *timings*.
    """
    for t in timings:
        if t not in _ESTABLISHED_TIMING_LABELS:
            raise ValueError(f"Unknown established timing {t!r}")

    ba = bytearray(edid.raw[:BLOCK_SIZE])
    ba[35] = 0
    ba[36] = 0
    ba[37] = 0

    timing_set = set(timings)
    for byte_offset, bit, label in _ESTABLISHED_TIMINGS:
        if label in timing_set:
            ba[byte_offset] |= 1 << bit

    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


_ASPECT_RATIO_TO_CODE = {"16:10": 0, "4:3": 1, "5:4": 2, "16:9": 3}


def set_standard_timings(
    edid: EdidData, timings: list[tuple[int, str, int]]
) -> EdidData:
    """
    Return a new EdidData with the standard timings entries set.

    Each entry is (h_active, aspect_ratio, refresh_rate). Up to 8 entries;
    unused slots are filled with 0x01 0x01.
    """
    if len(timings) > 8:
        raise ValueError(f"At most 8 standard timings allowed, got {len(timings)}")

    ba = bytearray(edid.raw[:BLOCK_SIZE])

    for i in range(8):
        offset = 38 + i * 2
        if i < len(timings):
            h_active, aspect_ratio, refresh_rate = timings[i]

            if aspect_ratio not in _ASPECT_RATIO_TO_CODE:
                raise ValueError(
                    f"aspect_ratio must be one of {list(_ASPECT_RATIO_TO_CODE)}, "
                    f"got {aspect_ratio!r}"
                )
            if h_active < 256 or h_active > 2288 or (h_active - 248) % 8 != 0:
                raise ValueError(
                    f"h_active must be 256-2288 in steps of 8 (value-248 divisible by 8), "
                    f"got {h_active}"
                )
            if not (60 <= refresh_rate <= 123):
                raise ValueError(
                    f"refresh_rate must be 60-123, got {refresh_rate}"
                )

            b0 = (h_active - 248) // 8
            aspect_code = _ASPECT_RATIO_TO_CODE[aspect_ratio]
            b1 = (aspect_code << 6) | (refresh_rate - 60)
            ba[offset] = b0
            ba[offset + 1] = b1
        else:
            ba[offset] = 0x01
            ba[offset + 1] = 0x01

    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


def set_chromaticity(
    edid: EdidData,
    *,
    red_x: float | None = None,
    red_y: float | None = None,
    green_x: float | None = None,
    green_y: float | None = None,
    blue_x: float | None = None,
    blue_y: float | None = None,
    white_x: float | None = None,
    white_y: float | None = None,
) -> EdidData:
    """
    Return a new EdidData with chromaticity coordinates updated.

    None parameters preserve existing values. Values are floats 0.0-1.0,
    stored as 10-bit fixed point (value * 1024).
    """
    ba = bytearray(edid.raw[:BLOCK_SIZE])

    # Read current 10-bit values from bytes 25-34
    low1 = ba[25]
    low2 = ba[26]
    current = [
        (ba[27 + i] << 2) | ((low1 >> (6 - 2 * i)) & 0x03) if i < 4
        else (ba[27 + i] << 2) | ((low2 >> (6 - 2 * (i - 4))) & 0x03)
        for i in range(8)
    ]

    # Order: red_x, red_y, green_x, green_y, blue_x, blue_y, white_x, white_y
    params = [red_x, red_y, green_x, green_y, blue_x, blue_y, white_x, white_y]
    for idx, val in enumerate(params):
        if val is not None:
            if not (0.0 <= val <= 1.0):
                raise ValueError(f"Chromaticity value must be 0.0-1.0, got {val}")
            current[idx] = round(val * 1024)
            if current[idx] > 1023:
                current[idx] = 1023

    # Write back: low bits into bytes 25-26, high bits into bytes 27-34
    low1_new = 0
    low2_new = 0
    for i in range(4):
        low1_new |= (current[i] & 0x03) << (6 - 2 * i)
        ba[27 + i] = (current[i] >> 2) & 0xFF
    for i in range(4):
        low2_new |= (current[4 + i] & 0x03) << (6 - 2 * i)
        ba[27 + 4 + i] = (current[4 + i] >> 2) & 0xFF
    ba[25] = low1_new
    ba[26] = low2_new

    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


def set_base_features(
    edid: EdidData,
    *,
    screen_width_cm: int | None = None,
    screen_height_cm: int | None = None,
    gamma: float | None = None,
    dpms_standby: bool | None = None,
    dpms_suspend: bool | None = None,
    dpms_active_off: bool | None = None,
) -> EdidData:
    """
    Return a new EdidData with base block feature bytes updated.

    None parameters preserve existing values.
    """
    ba = bytearray(edid.raw[:BLOCK_SIZE])

    if screen_width_cm is not None:
        if not (0 <= screen_width_cm <= 255):
            raise ValueError(
                f"screen_width_cm must be 0-255, got {screen_width_cm}"
            )
        ba[21] = screen_width_cm

    if screen_height_cm is not None:
        if not (0 <= screen_height_cm <= 255):
            raise ValueError(
                f"screen_height_cm must be 0-255, got {screen_height_cm}"
            )
        ba[22] = screen_height_cm

    if gamma is not None:
        if not (1.0 <= gamma <= 3.54):
            raise ValueError(f"gamma must be 1.00-3.54, got {gamma}")
        ba[23] = round(gamma * 100 - 100)

    if dpms_standby is not None:
        if dpms_standby:
            ba[24] |= 0x80
        else:
            ba[24] &= ~0x80

    if dpms_suspend is not None:
        if dpms_suspend:
            ba[24] |= 0x40
        else:
            ba[24] &= ~0x40

    if dpms_active_off is not None:
        if dpms_active_off:
            ba[24] |= 0x20
        else:
            ba[24] &= ~0x20

    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)
