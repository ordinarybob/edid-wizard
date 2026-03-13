"""DisplayID extension block parser."""

from __future__ import annotations

from math import gcd

from ._common import BLOCK_SIZE, validate_checksum
from .models import (
    DisplayIdBlock,
    DisplayIdDataBlock,
    DisplayIdDisplayParams,
    DisplayIdEnumeratedTiming,
    DisplayIdEotf,
    DisplayIdInterfaceFeatures,
    DisplayIdProductIdentity,
    DisplayIdTiming,
)

# ---------------------------------------------------------------------------
# Interface type lookup (tag 0x05)
# ---------------------------------------------------------------------------

_INTERFACE_TYPE_MAP: dict[int, str] = {
    0: "undefined",
    1: "DVI",
    2: "HDMI-a",
    3: "HDMI-b",
    4: "MDDI",
    5: "DisplayPort",
    6: "proprietary digital",
}

# ---------------------------------------------------------------------------
# Type II (tag 0x07) DMT-like timing code lookup
# ---------------------------------------------------------------------------

_TYPE_II_TIMING_MAP: dict[int, tuple[int, int, float]] = {
    0x01: (640, 480, 60.0),
    0x04: (800, 600, 60.0),
    0x09: (1024, 768, 60.0),
    0x10: (1280, 1024, 60.0),
    0x17: (1280, 768, 60.0),
    0x23: (1920, 1200, 60.0),
    0x3A: (1920, 1080, 60.0),
}

# ---------------------------------------------------------------------------
# Aspect ratio lookup for Type III / IV (CVT) timings
# ---------------------------------------------------------------------------

_CVT_ASPECT_RATIOS: dict[int, tuple[int, int]] = {
    0: (16, 10),
    1: (4, 3),
    2: (5, 4),
    3: (16, 9),
    4: (15, 9),
}


def _parse_displayid_timing_type1(payload: bytes) -> list[DisplayIdTiming]:
    """Parse Type I detailed timing descriptors (20 bytes each) from payload."""
    timings: list[DisplayIdTiming] = []
    offset = 0
    while offset + 20 <= len(payload):
        t = payload[offset:offset + 20]

        pixel_clock_10khz = t[0] | (t[1] << 8) | (t[2] << 16)
        pixel_clock_khz = (pixel_clock_10khz + 1) * 10

        flags = t[3]
        interlaced = bool(flags & 0x10)
        preferred = bool(flags & 0x80)

        h_active = (t[4] | (t[5] << 8)) + 1
        h_blank = (t[6] | (t[7] << 8)) + 1
        h_fp_raw = t[8] | (t[9] << 8)
        h_sync_positive = bool(h_fp_raw & 0x8000)
        h_front_porch = (h_fp_raw & 0x7FFF) + 1
        h_sync_width = (t[10] | (t[11] << 8)) + 1

        v_active = (t[12] | (t[13] << 8)) + 1
        v_blank = (t[14] | (t[15] << 8)) + 1
        v_fp_raw = t[16] | (t[17] << 8)
        v_sync_positive = bool(v_fp_raw & 0x8000)
        v_front_porch = (v_fp_raw & 0x7FFF) + 1
        v_sync_width = (t[18] | (t[19] << 8)) + 1

        timings.append(DisplayIdTiming(
            pixel_clock_khz=pixel_clock_khz,
            h_active=h_active,
            h_blank=h_blank,
            h_front_porch=h_front_porch,
            h_sync_width=h_sync_width,
            h_sync_positive=h_sync_positive,
            v_active=v_active,
            v_blank=v_blank,
            v_front_porch=v_front_porch,
            v_sync_width=v_sync_width,
            v_sync_positive=v_sync_positive,
            interlaced=interlaced,
            preferred=preferred,
        ))
        offset += 20
    return timings


def _parse_displayid_timing_type7(payload: bytes) -> list[DisplayIdTiming]:
    """Parse Type VII detailed timing descriptors (20 bytes each) from payload."""
    # Type VII uses the same 20-byte structure as Type I but with 1 kHz
    # pixel clock resolution instead of 10 kHz.
    timings: list[DisplayIdTiming] = []
    offset = 0
    while offset + 20 <= len(payload):
        t = payload[offset:offset + 20]

        pixel_clock_khz = (t[0] | (t[1] << 8) | (t[2] << 16)) + 1

        flags = t[3]
        interlaced = bool(flags & 0x10)
        preferred = bool(flags & 0x80)

        h_active = (t[4] | (t[5] << 8)) + 1
        h_blank = (t[6] | (t[7] << 8)) + 1
        h_fp_raw = t[8] | (t[9] << 8)
        h_sync_positive = bool(h_fp_raw & 0x8000)
        h_front_porch = (h_fp_raw & 0x7FFF) + 1
        h_sync_width = (t[10] | (t[11] << 8)) + 1

        v_active = (t[12] | (t[13] << 8)) + 1
        v_blank = (t[14] | (t[15] << 8)) + 1
        v_fp_raw = t[16] | (t[17] << 8)
        v_sync_positive = bool(v_fp_raw & 0x8000)
        v_front_porch = (v_fp_raw & 0x7FFF) + 1
        v_sync_width = (t[18] | (t[19] << 8)) + 1

        timings.append(DisplayIdTiming(
            pixel_clock_khz=pixel_clock_khz,
            h_active=h_active,
            h_blank=h_blank,
            h_front_porch=h_front_porch,
            h_sync_width=h_sync_width,
            h_sync_positive=h_sync_positive,
            v_active=v_active,
            v_blank=v_blank,
            v_front_porch=v_front_porch,
            v_sync_width=v_sync_width,
            v_sync_positive=v_sync_positive,
            interlaced=interlaced,
            preferred=preferred,
        ))
        offset += 20
    return timings


def _decode_pnp_id(b0: int, b1: int) -> str:
    """Decode 2-byte compressed PNP manufacturer ID to a 3-letter string.

    Encoding: 5 bits per letter, A=1..Z=26, packed into 15 bits.
    Bit layout: [0 C1[4:0] C2[4:0] C3[4:0]] across two bytes big-endian.
    """
    combined = (b0 << 8) | b1
    c1 = (combined >> 10) & 0x1F
    c2 = (combined >> 5) & 0x1F
    c3 = combined & 0x1F
    return chr(0x40 + c1) + chr(0x40 + c2) + chr(0x40 + c3)


def _parse_product_identity(
    payload: bytes, warnings: list[str],
) -> DisplayIdProductIdentity | None:
    """Parse a DisplayID Product Identification data block payload (tag 0x00).

    Returns None and appends a warning if the payload is too short.
    """
    if len(payload) < 10:
        warnings.append(
            f"DisplayID Product Identity payload too short: "
            f"{len(payload)} bytes (need >= 10)"
        )
        return None

    manufacturer = _decode_pnp_id(payload[0], payload[1])
    product_code = payload[2] | (payload[3] << 8)
    serial_number = (
        payload[4] | (payload[5] << 8) | (payload[6] << 16) | (payload[7] << 24)
    )
    model_year = payload[8] + 2000
    # Bytes 9+: model string (ASCII, null-terminated or space-padded)
    raw_model = payload[9:]
    model_string = raw_model.split(b"\x00", 1)[0].rstrip(b" ").decode("ascii", errors="replace")

    return DisplayIdProductIdentity(
        manufacturer=manufacturer,
        product_code=product_code,
        serial_number=serial_number,
        model_year=model_year,
        model_string=model_string,
    )


def _parse_display_params(
    payload: bytes, warnings: list[str],
) -> DisplayIdDisplayParams | None:
    """Parse a DisplayID Display Parameters data block payload (tag 0x01).

    Returns None and appends a warning if the payload is too short.
    """
    if len(payload) < 15:
        warnings.append(
            f"DisplayID Display Parameters payload too short: "
            f"{len(payload)} bytes (need >= 15)"
        )
        return None

    # Horizontal image size in 1/10 mm (LE 32-bit), convert to micrometers
    h_size_tenth_mm = (
        payload[0] | (payload[1] << 8) | (payload[2] << 16) | (payload[3] << 24)
    )
    h_image_size_um = h_size_tenth_mm * 100

    # Vertical image size in 1/10 mm (LE 32-bit), convert to micrometers
    v_size_tenth_mm = (
        payload[4] | (payload[5] << 8) | (payload[6] << 16) | (payload[7] << 24)
    )
    v_image_size_um = v_size_tenth_mm * 100

    h_pixel_count = payload[8] | (payload[9] << 8)
    v_pixel_count = payload[10] | (payload[11] << 8)
    feature_bits = payload[12]

    # Gamma: value/100 + 1.0, or None if 0xFF
    gamma_raw = payload[13]
    gamma: float | None = None if gamma_raw == 0xFF else (gamma_raw / 100.0 + 1.0)

    color_depth = payload[14]

    # Derive aspect ratio
    if h_pixel_count > 0 and v_pixel_count > 0:
        d = gcd(h_pixel_count, v_pixel_count)
        aspect_ratio = f"{h_pixel_count // d}:{v_pixel_count // d}"
    else:
        aspect_ratio = "0:0"

    return DisplayIdDisplayParams(
        h_image_size_um=h_image_size_um,
        v_image_size_um=v_image_size_um,
        h_pixel_count=h_pixel_count,
        v_pixel_count=v_pixel_count,
        feature_bits=feature_bits,
        gamma=gamma,
        aspect_ratio=aspect_ratio,
        color_depth=color_depth,
    )


def _parse_interface_features(
    payload: bytes, warnings: list[str],
) -> DisplayIdInterfaceFeatures | None:
    """Parse a DisplayID Interface Features data block payload (tag 0x05)."""
    if len(payload) < 4:
        warnings.append(
            f"DisplayID Interface Features payload too short: "
            f"{len(payload)} bytes (need >= 4)"
        )
        return None

    iface_code = payload[0] & 0x0F
    interface_type = _INTERFACE_TYPE_MAP.get(iface_code, "reserved")
    audio_support = bool(payload[0] & 0x10)
    color_depth_rgb = ((payload[1] >> 4) & 0x07) + 1
    color_depth_ycbcr444 = ((payload[2] >> 4) & 0x07) + 1
    color_depth_ycbcr422 = ((payload[3] >> 4) & 0x07) + 1

    return DisplayIdInterfaceFeatures(
        interface_type=interface_type,
        audio_support=audio_support,
        color_depth_rgb=color_depth_rgb,
        color_depth_ycbcr444=color_depth_ycbcr444,
        color_depth_ycbcr422=color_depth_ycbcr422,
        raw_payload=payload,
    )


def _parse_eotf(
    payload: bytes, warnings: list[str],
) -> DisplayIdEotf | None:
    """Parse a DisplayID Transfer Characteristics (EOTF) data block (tag 0x0F)."""
    if len(payload) < 1:
        warnings.append(
            "DisplayID EOTF payload too short: 0 bytes (need >= 1)"
        )
        return None

    eotf_count = payload[0]
    return DisplayIdEotf(
        eotf_count=eotf_count,
        raw_payload=payload,
    )


def _parse_type_ii_timings(payload: bytes) -> list[DisplayIdEnumeratedTiming]:
    """Parse Type II enumerated DMT-like timings (tag 0x07), 2 bytes each."""
    timings: list[DisplayIdEnumeratedTiming] = []
    offset = 0
    while offset + 2 <= len(payload):
        code = payload[offset]
        # byte 1 is flags (unused for now)
        if code in _TYPE_II_TIMING_MAP:
            h, v, rr = _TYPE_II_TIMING_MAP[code]
            desc = f"DMT {h}x{v}@{rr:g}"
        else:
            h, v, rr = 0, 0, 0.0
            desc = f"DMT unknown code 0x{code:02X}"
        timings.append(DisplayIdEnumeratedTiming(
            timing_type="Type II",
            h_active=h,
            v_active=v,
            refresh_rate=rr,
            description=desc,
        ))
        offset += 2
    return timings


def _parse_cvt_timings(
    payload: bytes, timing_type: str,
) -> list[DisplayIdEnumeratedTiming]:
    """Parse Type III / Type IV CVT-R2 timings, 3 bytes each."""
    timings: list[DisplayIdEnumeratedTiming] = []
    offset = 0
    while offset + 3 <= len(payload):
        b0 = payload[offset]
        b1 = payload[offset + 1]
        b2 = payload[offset + 2]

        h_active = (b0 + 1) * 8
        aspect_code = (b1 >> 4) & 0x0F
        refresh_rate = float(((b1 & 0x0F) << 8) | b2)

        if aspect_code in _CVT_ASPECT_RATIOS:
            ar_w, ar_h = _CVT_ASPECT_RATIOS[aspect_code]
            v_active = (h_active * ar_h) // ar_w
            ar_str = f"{ar_w}:{ar_h}"
        else:
            v_active = 0
            ar_str = "unknown"

        desc = f"CVT {h_active}x{v_active} {ar_str}@{refresh_rate:g}"
        timings.append(DisplayIdEnumeratedTiming(
            timing_type=timing_type,
            h_active=h_active,
            v_active=v_active,
            refresh_rate=refresh_rate,
            description=desc,
        ))
        offset += 3
    return timings


def parse_displayid_block(block: bytes) -> DisplayIdBlock:
    """
    Parse a 128-byte DisplayID extension block.

    Raises ValueError if the block tag is not 0x70.
    Adds warnings for checksum failures but still parses the block.
    """
    if len(block) != BLOCK_SIZE:
        raise ValueError(
            f"DisplayID block must be {BLOCK_SIZE} bytes, got {len(block)}"
        )

    if block[0] != 0x70:
        raise ValueError(f"Not a DisplayID block: tag=0x{block[0]:02X}")

    warnings: list[str] = []

    version_byte = block[1]
    version_major = (version_byte >> 4) & 0x0F
    version_minor = version_byte & 0x0F
    length = block[2]
    product_type = block[3]
    ext_count = block[4]

    # Validate DisplayID section checksum
    if length > 121:
        warnings.append(
            f"DisplayID payload length {length} exceeds maximum 121"
        )
    else:
        checksum_end = 5 + length + 1  # exclusive end for slice
        if checksum_end <= BLOCK_SIZE:
            section_sum = sum(block[1:checksum_end]) & 0xFF
            if section_sum != 0:
                warnings.append(
                    f"DisplayID section checksum invalid: "
                    f"sum=0x{section_sum:02X} (expected 0x00)"
                )

    # Validate EDID extension checksum
    if not validate_checksum(block):
        warnings.append(
            f"DisplayID EDID checksum invalid: stored=0x{block[127]:02X}"
        )

    # Parse data blocks starting at offset 5
    data_blocks: list[DisplayIdDataBlock] = []
    timings: list[DisplayIdTiming] = []
    product_identity: DisplayIdProductIdentity | None = None
    display_params: DisplayIdDisplayParams | None = None
    interface_features: DisplayIdInterfaceFeatures | None = None
    eotf: DisplayIdEotf | None = None
    enumerated_timings: list[DisplayIdEnumeratedTiming] = []
    pos = 5
    payload_end = 5 + length if length <= 121 else BLOCK_SIZE - 1

    while pos + 3 <= payload_end:
        db_tag = block[pos]
        db_revision = block[pos + 1]
        db_length = block[pos + 2]

        # End sentinel
        if db_tag == 0 and db_length == 0:
            break

        db_payload_start = pos + 3
        db_payload_end = db_payload_start + db_length

        if db_payload_end > payload_end:
            warnings.append(
                f"DisplayID data block at offset {pos} truncated: "
                f"declared {db_length} bytes but only "
                f"{payload_end - db_payload_start} available"
            )
            break

        db_payload = bytes(block[db_payload_start:db_payload_end])
        data_blocks.append(DisplayIdDataBlock(
            tag=db_tag,
            revision=db_revision & 0x07,
            payload=db_payload,
        ))

        # Parse known data block types
        if db_tag == 0x00:  # Product Identification
            product_identity = _parse_product_identity(db_payload, warnings)
        elif db_tag == 0x01:  # Display Parameters
            display_params = _parse_display_params(db_payload, warnings)
        elif db_tag == 0x03:  # Type I Detailed Timings
            timings.extend(_parse_displayid_timing_type1(db_payload))
        elif db_tag == 0x05:  # Interface Features
            interface_features = _parse_interface_features(db_payload, warnings)
        elif db_tag == 0x07:  # Type II Enumerated Timings
            enumerated_timings.extend(_parse_type_ii_timings(db_payload))
        elif db_tag == 0x08:  # Type III CVT Timings
            enumerated_timings.extend(_parse_cvt_timings(db_payload, "Type III"))
        elif db_tag == 0x09:  # Type IV CVT Timings
            enumerated_timings.extend(_parse_cvt_timings(db_payload, "Type IV"))
        elif db_tag == 0x0F:  # EOTF / Transfer Characteristics
            eotf = _parse_eotf(db_payload, warnings)
        elif db_tag == 0x22:  # Type VII Detailed Timings
            timings.extend(_parse_displayid_timing_type7(db_payload))

        pos = db_payload_end

    return DisplayIdBlock(
        version_major=version_major,
        version_minor=version_minor,
        length=length,
        product_type=product_type,
        extension_count=ext_count,
        data_blocks=data_blocks,
        timings=timings,
        raw=block,
        product_identity=product_identity,
        display_params=display_params,
        interface_features=interface_features,
        eotf=eotf,
        enumerated_timings=enumerated_timings,
        parse_warnings=warnings,
    )
