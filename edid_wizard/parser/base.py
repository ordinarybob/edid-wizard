"""Base block parser for EDID base (block 0)."""

from __future__ import annotations

import struct

from ._common import BLOCK_SIZE, EDID_HEADER, compute_checksum, validate_checksum
from .models import (
    BaseBlock,
    BaseBlockFeatures,
    Chromaticity,
    DetailedTiming,
    DisplayDescriptor,
    DisplayRangeLimits,
    StandardTiming,
    VideoInputDefinition,
)


def _decode_manufacturer_id(b0: int, b1: int) -> str:
    """
    Decode the 2-byte compressed manufacturer ID into a 3-letter string.

    Encoding: 5 bits per letter, A=1..Z=26, packed into 15 bits.
    Bit layout: [0 C1[4:0] C2[4:0] C3[4:0]] across two bytes.
    """
    combined = (b0 << 8) | b1
    c1 = (combined >> 10) & 0x1F
    c2 = (combined >> 5) & 0x1F
    c3 = combined & 0x1F
    return chr(0x40 + c1) + chr(0x40 + c2) + chr(0x40 + c3)


def _parse_detailed_timing(desc: bytes) -> DetailedTiming:
    """Parse an 18-byte Detailed Timing Descriptor."""
    pixel_clock_khz = ((desc[1] << 8) | desc[0]) * 10
    h_active = desc[2] + ((desc[4] >> 4) << 8)
    h_blanking = desc[3] + ((desc[4] & 0x0F) << 8)
    v_active = desc[5] + ((desc[7] >> 4) << 8)
    v_blanking = desc[6] + ((desc[7] & 0x0F) << 8)
    h_front_porch = desc[8] + ((desc[11] >> 6) << 8)
    h_sync_width = desc[9] + (((desc[11] >> 4) & 0x03) << 8)
    v_front_porch = (desc[10] >> 4) + (((desc[11] >> 2) & 0x03) << 4)
    v_sync_width = (desc[10] & 0x0F) + ((desc[11] & 0x03) << 4)
    h_image_size_mm = desc[12] + ((desc[14] >> 4) << 8)
    v_image_size_mm = desc[13] + ((desc[14] & 0x0F) << 8)
    h_sync_positive = bool(desc[17] & 0x02)
    v_sync_positive = bool(desc[17] & 0x04)
    interlaced = bool(desc[17] & 0x80)

    return DetailedTiming(
        pixel_clock_khz=pixel_clock_khz,
        h_active=h_active,
        h_blanking=h_blanking,
        v_active=v_active,
        v_blanking=v_blanking,
        h_front_porch=h_front_porch,
        h_sync_width=h_sync_width,
        v_front_porch=v_front_porch,
        v_sync_width=v_sync_width,
        h_image_size_mm=h_image_size_mm,
        v_image_size_mm=v_image_size_mm,
        h_sync_positive=h_sync_positive,
        v_sync_positive=v_sync_positive,
        interlaced=interlaced,
    )


_DIGITAL_BIT_DEPTH = {
    0: 0,   # undefined
    1: 6,
    2: 8,
    3: 10,
    4: 12,
    5: 14,
    6: 16,
}

_DIGITAL_INTERFACE = {
    1: "DVI",
    2: "HDMI-a",
    3: "HDMI-b",
    4: "MDDI",
    5: "DisplayPort",
}

_DIGITAL_COLOR_TYPE = {
    0: "RGB 4:4:4",
    1: "RGB 4:4:4 + YCrCb 4:4:4",
    2: "RGB 4:4:4 + YCrCb 4:2:2",
    3: "RGB 4:4:4 + YCrCb 4:4:4 + YCrCb 4:2:2",
}

_ANALOG_COLOR_TYPE = {
    0: "Monochrome",
    1: "RGB",
    2: "Non-RGB",
    3: "Undefined",
}


def _parse_features(block: bytes) -> BaseBlockFeatures:
    """Parse manufacture date (bytes 16-17) and feature flags (bytes 20-24)."""
    manufacture_week = block[16]
    manufacture_year = block[17] + 1990

    byte20 = block[20]
    is_digital = bool(byte20 & 0x80)

    if is_digital:
        bit_depth_code = (byte20 >> 4) & 0x07
        bit_depth = _DIGITAL_BIT_DEPTH.get(bit_depth_code, 0)
        interface_code = byte20 & 0x0F
        interface = _DIGITAL_INTERFACE.get(interface_code)
    else:
        bit_depth = None
        interface = None

    screen_width_cm = block[21]
    screen_height_cm = block[22]

    gamma_raw = block[23]
    gamma: float | None = gamma_raw / 100 + 1.0 if gamma_raw != 0xFF else None

    byte24 = block[24]
    dpms_standby = bool(byte24 & 0x80)
    dpms_suspend = bool(byte24 & 0x40)
    dpms_active_off = bool(byte24 & 0x20)

    color_bits = (byte24 >> 3) & 0x03
    if is_digital:
        color_type = _DIGITAL_COLOR_TYPE.get(color_bits, "RGB 4:4:4")
    else:
        color_type = _ANALOG_COLOR_TYPE.get(color_bits, "Undefined")

    srgb_default = bool(byte24 & 0x04)
    preferred_timing_native = bool(byte24 & 0x02)
    continuous_frequency = bool(byte24 & 0x01)

    video_input = VideoInputDefinition(
        is_digital=is_digital,
        bit_depth=bit_depth,
        interface=interface,
    )

    return BaseBlockFeatures(
        video_input=video_input,
        screen_width_cm=screen_width_cm,
        screen_height_cm=screen_height_cm,
        gamma=gamma,
        dpms_standby=dpms_standby,
        dpms_suspend=dpms_suspend,
        dpms_active_off=dpms_active_off,
        color_type=color_type,
        srgb_default=srgb_default,
        preferred_timing_native=preferred_timing_native,
        continuous_frequency=continuous_frequency,
        manufacture_week=manufacture_week,
        manufacture_year=manufacture_year,
    )


def _parse_descriptors(block: bytes) -> tuple[
    list[DetailedTiming], str | None, str | None, DisplayRangeLimits | None, list[DisplayDescriptor]
]:
    """Parse the four 18-byte descriptor slots (bytes 54-125) of a base block.

    Returns (detailed_timings, monitor_name, monitor_serial,
             display_range_limits, other_descriptors).
    """
    detailed_timings = []
    monitor_name = None
    monitor_serial = None
    display_range_limits = None
    other_descriptors = []

    for i in range(4):
        offset = 54 + i * 18
        desc = block[offset:offset + 18]

        # DTD: bytes 0-1 (pixel clock) are non-zero
        if desc[0] != 0 or desc[1] != 0:
            detailed_timings.append(_parse_detailed_timing(desc))
            continue

        # Display descriptor: bytes 0-1 are zero, tag is byte 3
        tag = desc[3]

        if tag == 0xFC:
            # Monitor Name
            monitor_name = desc[5:18].decode("ascii", errors="replace").rstrip(" \n")
        elif tag == 0xFF:
            # Monitor Serial Number
            monitor_serial = desc[5:18].decode("ascii", errors="replace").rstrip(" \n")
        elif tag == 0xFD:
            # Display Range Limits
            display_range_limits = DisplayRangeLimits(
                min_v_rate_hz=desc[5],
                max_v_rate_hz=desc[6],
                min_h_rate_khz=desc[7],
                max_h_rate_khz=desc[8],
                max_pixel_clock_mhz=desc[9] * 10,
            )
        elif tag == 0xFE:
            # Unspecified Text — store as monitor_name-style string in
            # other_descriptors for now; callers can inspect the tag.
            # Actually, per spec we store as generic descriptor.
            other_descriptors.append(DisplayDescriptor(tag=tag, raw=bytes(desc)))
        else:
            other_descriptors.append(DisplayDescriptor(tag=tag, raw=bytes(desc)))

    return (detailed_timings, monitor_name, monitor_serial,
            display_range_limits, other_descriptors)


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

_ASPECT_RATIO = {0: "16:10", 1: "4:3", 2: "5:4", 3: "16:9"}


def _parse_established_timings(block: bytes) -> list[str]:
    """Parse established timings bitmap (bytes 35-37)."""
    result: list[str] = []
    for byte_offset, bit, label in _ESTABLISHED_TIMINGS:
        if block[byte_offset] & (1 << bit):
            result.append(label)
    return result


def _parse_standard_timings(block: bytes) -> list[StandardTiming]:
    """Parse 8 standard timing entries (bytes 38-53, 2 bytes each)."""
    result: list[StandardTiming] = []
    for i in range(8):
        offset = 38 + i * 2
        b0 = block[offset]
        b1 = block[offset + 1]
        # Skip unused entries
        if b0 == 0x01 and b1 == 0x01:
            continue
        h_active = (b0 + 31) * 8
        aspect_ratio = _ASPECT_RATIO[(b1 >> 6) & 0x03]
        refresh_rate = (b1 & 0x3F) + 60
        result.append(StandardTiming(
            h_active=h_active,
            aspect_ratio=aspect_ratio,
            refresh_rate=refresh_rate,
        ))
    return result


def _parse_chromaticity(block: bytes) -> Chromaticity:
    """Parse chromaticity coordinates (bytes 25-34)."""
    low1 = block[25]
    low2 = block[26]
    # Extract low 2 bits for each coordinate
    rx_lo = (low1 >> 6) & 0x03
    ry_lo = (low1 >> 4) & 0x03
    gx_lo = (low1 >> 2) & 0x03
    gy_lo = low1 & 0x03
    bx_lo = (low2 >> 6) & 0x03
    by_lo = (low2 >> 4) & 0x03
    wx_lo = (low2 >> 2) & 0x03
    wy_lo = low2 & 0x03
    # High 8 bits are in bytes 27-34 in order: Rx, Ry, Gx, Gy, Bx, By, Wx, Wy
    lows = [rx_lo, ry_lo, gx_lo, gy_lo, bx_lo, by_lo, wx_lo, wy_lo]
    values = [(block[27 + i] << 2 | lows[i]) / 1024.0 for i in range(8)]
    return Chromaticity(
        red_x=values[0], red_y=values[1],
        green_x=values[2], green_y=values[3],
        blue_x=values[4], blue_y=values[5],
        white_x=values[6], white_y=values[7],
    )


def parse_base_block(block: bytes) -> BaseBlock:
    """
    Parse a 128-byte EDID base block.

    Raises ValueError on header mismatch or checksum failure.
    """
    if len(block) != BLOCK_SIZE:
        raise ValueError(f"Base block must be {BLOCK_SIZE} bytes, got {len(block)}")

    if block[:8] != EDID_HEADER:
        raise ValueError(
            f"Invalid EDID header: {block[:8].hex()} "
            f"(expected {EDID_HEADER.hex()})"
        )

    if not validate_checksum(block):
        raise ValueError(
            f"Base block checksum invalid: stored=0x{block[127]:02X}, "
            f"computed=0x{compute_checksum(block):02X}"
        )

    manufacturer_id = _decode_manufacturer_id(block[8], block[9])
    model_code = struct.unpack_from("<H", block, 10)[0]
    serial_number = struct.unpack_from("<I", block, 12)[0]
    edid_version = block[18]
    edid_revision = block[19]
    extension_count = block[126]
    checksum = block[127]

    (detailed_timings, monitor_name, monitor_serial,
     display_range_limits, other_descriptors) = _parse_descriptors(block)

    features = _parse_features(block)
    established_timings = _parse_established_timings(block)
    standard_timings = _parse_standard_timings(block)
    chromaticity = _parse_chromaticity(block)

    return BaseBlock(
        raw=block,
        manufacturer_id=manufacturer_id,
        model_code=model_code,
        serial_number=serial_number,
        edid_version=edid_version,
        edid_revision=edid_revision,
        extension_count=extension_count,
        checksum=checksum,
        detailed_timings=detailed_timings,
        monitor_name=monitor_name,
        monitor_serial=monitor_serial,
        display_range_limits=display_range_limits,
        other_descriptors=other_descriptors,
        features=features,
        established_timings=established_timings,
        standard_timings=standard_timings,
        chromaticity=chromaticity,
    )
