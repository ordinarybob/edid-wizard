"""HDMI VSDB and HF-VSDB modifier functions."""

from __future__ import annotations

from ._common import (
    EdidData,
    find_cta_block_index,
    find_hdmi_vsdb_header_offset,
    find_hf_vsdb_header_offset,
    rebuild_cta_edid,
    recalculate_checksum,
)


def validate_frl_rate(edid: EdidData, proposed_rate: int) -> list[str]:
    """
    Validate a proposed FRL rate against the display's declared capabilities.

    Returns a list of warning strings (empty if no concerns).
    """
    warnings: list[str] = []

    if edid.cta is not None and edid.cta.hf_vsdb is not None:
        current = edid.cta.hf_vsdb.max_frl_rate
        if proposed_rate > current:
            warnings.append(
                f"Proposed FRL rate {proposed_rate} exceeds display's current max "
                f"({current}). Display Protection: verify display supports this rate."
            )

    if (
        proposed_rate > 0
        and edid.cta is not None
        and edid.cta.hdmi_vsdb is not None
        and edid.cta.hdmi_vsdb.max_tmds_clock_mhz < 340
    ):
        val = edid.cta.hdmi_vsdb.max_tmds_clock_mhz
        warnings.append(
            f"Display's HDMI VSDB max TMDS clock ({val} MHz) suggests "
            f"HDMI 1.4 — FRL may not be supported."
        )

    return warnings


def _require_hf_vsdb(edid: EdidData) -> tuple[int, int, bytes]:
    """Return (cta_block_index, hf_header_offset, cta_raw) or raise."""
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    hf_header_offset = find_hf_vsdb_header_offset(cta_raw)
    if hf_header_offset is None:
        raise ValueError("HF-VSDB not found in CTA block")

    return cta_block_index, hf_header_offset, cta_raw


def set_max_frl_rate(edid: EdidData, new_frl_rate: int) -> EdidData:
    """
    Return a new EdidData with the Max FRL Rate field updated in the HF-VSDB.

    Encoded values (4-bit): 0=none, 1=3G×3L, 2=6G×3L, 3=6G×4L,
    4=8G×4L, 5=10G×4L, 6=12G×4L.
    """
    if not (0 <= new_frl_rate <= 6):
        raise ValueError(
            f"Max FRL Rate must be 0-6 (Bandwidth Validation), got {new_frl_rate}"
        )

    validation_warnings = validate_frl_rate(edid, new_frl_rate)
    cta_block_index, hf_header_offset, cta_raw = _require_hf_vsdb(edid)

    flags2_abs_offset = hf_header_offset + 1 + 6
    ba = bytearray(cta_raw)
    old_flags2 = ba[flags2_abs_offset]
    ba[flags2_abs_offset] = (old_flags2 & 0x0F) | ((new_frl_rate & 0x0F) << 4)

    new_cta_raw = recalculate_checksum(bytes(ba))
    result = rebuild_cta_edid(edid, cta_block_index, new_cta_raw)
    result.parse_warnings.extend(validation_warnings)
    return result


def set_vrr_range(edid: EdidData, min_hz: int, max_hz: int) -> EdidData:
    """
    Return a new EdidData with the VRR min/max range updated in the HF-VSDB.

    Validates: 0 <= min_hz <= 63, 0 <= max_hz <= 1023, min <= max.
    """
    if not (0 <= min_hz <= 63):
        raise ValueError(f"VRR min must be 0-63 (6-bit), got {min_hz}")
    if not (0 <= max_hz <= 1023):
        raise ValueError(f"VRR max must be 0-1023 (10-bit), got {max_hz}")
    if min_hz != 0 and max_hz != 0 and min_hz > max_hz:
        raise ValueError(f"VRR min ({min_hz}) must not exceed max ({max_hz})")

    cta_block_index, hf_header_offset, cta_raw = _require_hf_vsdb(edid)

    byte8_abs = hf_header_offset + 1 + 8
    byte9_abs = hf_header_offset + 1 + 9

    ba = bytearray(cta_raw)
    vrr_max_high = (max_hz >> 8) & 0x03
    ba[byte8_abs] = (vrr_max_high << 6) | (min_hz & 0x3F)
    ba[byte9_abs] = max_hz & 0xFF

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_dsc_1p2(edid: EdidData, enabled: bool) -> EdidData:
    """
    Return a new EdidData with the DSC 1.2 flag updated in the HF-VSDB.

    Modifies HF-VSDB payload byte 10, bit 7.
    """
    cta_block_index, hf_header_offset, cta_raw = _require_hf_vsdb(edid)

    hf_length = cta_raw[hf_header_offset] & 0x1F
    if hf_length < 11:
        raise ValueError(
            f"HF-VSDB payload too short for DSC: {hf_length} bytes (need 11)"
        )

    byte10_abs = hf_header_offset + 1 + 10
    ba = bytearray(cta_raw)
    if enabled:
        ba[byte10_abs] |= 0x80
    else:
        ba[byte10_abs] &= ~0x80

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_max_tmds_character_rate(edid: EdidData, rate_mhz: int) -> EdidData:
    """
    Return a new EdidData with the Max TMDS Character Rate updated in the HF-VSDB.

    Rate stored as rate_mhz // 5 in byte 4. Must be multiple of 5, 0-1275.
    """
    if rate_mhz % 5 != 0:
        raise ValueError(f"TMDS rate must be a multiple of 5, got {rate_mhz}")
    if not (0 <= rate_mhz <= 1275):
        raise ValueError(f"TMDS rate must be 0-1275, got {rate_mhz}")

    cta_block_index, hf_header_offset, cta_raw = _require_hf_vsdb(edid)

    byte4_abs = hf_header_offset + 1 + 4
    ba = bytearray(cta_raw)
    ba[byte4_abs] = rate_mhz // 5

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_allm(edid: EdidData, enabled: bool) -> EdidData:
    """
    Return a new EdidData with the ALLM flag updated in the HF-VSDB.

    Modifies HF-VSDB payload byte 7, bit 1.
    """
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")
    if edid.cta.hf_vsdb is None:
        raise ValueError("No HF-VSDB in CTA block")

    cta_block_index, hf_header_offset, cta_raw = _require_hf_vsdb(edid)

    hf_length = cta_raw[hf_header_offset] & 0x1F
    if hf_length < 8:
        raise ValueError(
            f"HF-VSDB payload too short for ALLM: {hf_length} bytes (need 8)"
        )

    byte7_abs = hf_header_offset + 1 + 7
    ba = bytearray(cta_raw)
    if enabled:
        ba[byte7_abs] |= 0x02
    else:
        ba[byte7_abs] &= ~0x02

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


# ---------------------------------------------------------------------------
# HF-VSDB extensions
# ---------------------------------------------------------------------------


def set_fapa(edid: EdidData, enabled: bool) -> EdidData:
    """
    Return a new EdidData with the FAPA_start_location flag updated in the HF-VSDB.

    Modifies HF-VSDB payload byte 7, bit 0.
    """
    cta_block_index, hf_header_offset, cta_raw = _require_hf_vsdb(edid)

    hf_length = cta_raw[hf_header_offset] & 0x1F
    if hf_length < 8:
        raise ValueError(
            f"HF-VSDB payload too short for FAPA: {hf_length} bytes (need 8)"
        )

    byte7_abs = hf_header_offset + 1 + 7
    ba = bytearray(cta_raw)
    if enabled:
        ba[byte7_abs] |= 0x01
    else:
        ba[byte7_abs] &= ~0x01

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_dsc_max_slices(edid: EdidData, slices: int) -> EdidData:
    """
    Return a new EdidData with the DSC Max Slices field updated in the HF-VSDB.

    HF-VSDB payload byte 11, bits 3:0. Range: 0-7.
    """
    if not (0 <= slices <= 7):
        raise ValueError(f"DSC max slices must be 0-7, got {slices}")

    cta_block_index, hf_header_offset, cta_raw = _require_hf_vsdb(edid)

    hf_length = cta_raw[hf_header_offset] & 0x1F
    if hf_length < 12:
        raise ValueError(
            f"HF-VSDB payload too short for DSC max slices: "
            f"{hf_length} bytes (need 12)"
        )

    byte11_abs = hf_header_offset + 1 + 11
    ba = bytearray(cta_raw)
    ba[byte11_abs] = (ba[byte11_abs] & 0xF0) | (slices & 0x0F)

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_dsc_max_chunk_bytes(edid: EdidData, chunk_kb: int) -> EdidData:
    """
    Return a new EdidData with the DSC Max Chunk Bytes field updated in the HF-VSDB.

    HF-VSDB payload byte 12 (full byte). Range: 0-63.
    """
    if not (0 <= chunk_kb <= 63):
        raise ValueError(f"DSC max chunk bytes must be 0-63, got {chunk_kb}")

    cta_block_index, hf_header_offset, cta_raw = _require_hf_vsdb(edid)

    hf_length = cta_raw[hf_header_offset] & 0x1F
    if hf_length < 13:
        raise ValueError(
            f"HF-VSDB payload too short for DSC max chunk bytes: "
            f"{hf_length} bytes (need 13)"
        )

    byte12_abs = hf_header_offset + 1 + 12
    ba = bytearray(cta_raw)
    ba[byte12_abs] = chunk_kb & 0xFF

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_dsc_frl_rate(edid: EdidData, rate: int) -> EdidData:
    """
    Return a new EdidData with the DSC-specific FRL rate updated in the HF-VSDB.

    HF-VSDB payload byte 11, bits 7:4. Range: 0-6.
    """
    if not (0 <= rate <= 6):
        raise ValueError(f"DSC FRL rate must be 0-6, got {rate}")

    cta_block_index, hf_header_offset, cta_raw = _require_hf_vsdb(edid)

    hf_length = cta_raw[hf_header_offset] & 0x1F
    if hf_length < 12:
        raise ValueError(
            f"HF-VSDB payload too short for DSC FRL rate: "
            f"{hf_length} bytes (need 12)"
        )

    byte11_abs = hf_header_offset + 1 + 11
    ba = bytearray(cta_raw)
    ba[byte11_abs] = (ba[byte11_abs] & 0x0F) | ((rate & 0x0F) << 4)

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


# ---------------------------------------------------------------------------
# HDMI VSDB (1.4) helpers and modifiers
# ---------------------------------------------------------------------------


def _require_hdmi_vsdb(edid: EdidData) -> tuple[int, int, bytes]:
    """Return (cta_block_index, hdmi_header_offset, cta_raw) or raise."""
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    hdmi_header_offset = find_hdmi_vsdb_header_offset(cta_raw)
    if hdmi_header_offset is None:
        raise ValueError("HDMI VSDB not found in CTA block")

    return cta_block_index, hdmi_header_offset, cta_raw


def set_hdmi_physical_address(edid: EdidData, address: str) -> EdidData:
    """
    Return a new EdidData with the HDMI source physical address updated.

    Address format: "X.Y.Z.W" where each component is 0-15.
    HDMI VSDB payload bytes 3-4.
    """
    parts = address.split(".")
    if len(parts) != 4:
        raise ValueError(
            f"Physical address must be 'X.Y.Z.W' format, got '{address}'"
        )
    try:
        values = [int(p) for p in parts]
    except ValueError as err:
        raise ValueError(
            f"Physical address components must be integers, got '{address}'"
        ) from err
    for i, v in enumerate(values):
        if not (0 <= v <= 15):
            raise ValueError(
                f"Physical address component {i} must be 0-15, got {v}"
            )

    cta_block_index, hdmi_header_offset, cta_raw = _require_hdmi_vsdb(edid)

    byte3_abs = hdmi_header_offset + 1 + 3
    byte4_abs = hdmi_header_offset + 1 + 4
    ba = bytearray(cta_raw)
    ba[byte3_abs] = (values[0] << 4) | values[1]
    ba[byte4_abs] = (values[2] << 4) | values[3]

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_hdmi_deep_color(
    edid: EdidData,
    *,
    dc_30bit: bool | None = None,
    dc_36bit: bool | None = None,
    dc_48bit: bool | None = None,
    dc_y444: bool | None = None,
) -> EdidData:
    """
    Return a new EdidData with HDMI VSDB deep color flags updated.

    HDMI VSDB payload byte 5: bit 6=DC_48, bit 5=DC_36, bit 4=DC_30, bit 3=DC_Y444.
    None parameters preserve existing values.
    """
    cta_block_index, hdmi_header_offset, cta_raw = _require_hdmi_vsdb(edid)

    hdmi_length = cta_raw[hdmi_header_offset] & 0x1F
    if hdmi_length < 6:
        raise ValueError(
            f"HDMI VSDB payload too short for deep color: "
            f"{hdmi_length} bytes (need 6)"
        )

    byte5_abs = hdmi_header_offset + 1 + 5
    ba = bytearray(cta_raw)
    old = ba[byte5_abs]

    if dc_30bit is not None:
        old = (old | 0x10) if dc_30bit else (old & ~0x10)
    if dc_36bit is not None:
        old = (old | 0x20) if dc_36bit else (old & ~0x20)
    if dc_48bit is not None:
        old = (old | 0x40) if dc_48bit else (old & ~0x40)
    if dc_y444 is not None:
        old = (old | 0x08) if dc_y444 else (old & ~0x08)

    ba[byte5_abs] = old

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_hdmi_tmds_clock(edid: EdidData, clock_mhz: int) -> EdidData:
    """
    Return a new EdidData with the HDMI VSDB max TMDS clock updated.

    HDMI VSDB payload byte 6. Encoding: clock_mhz // 5.
    Range: 0-1275, must be a multiple of 5.
    """
    if clock_mhz % 5 != 0:
        raise ValueError(
            f"TMDS clock must be a multiple of 5, got {clock_mhz}"
        )
    if not (0 <= clock_mhz <= 1275):
        raise ValueError(f"TMDS clock must be 0-1275, got {clock_mhz}")

    cta_block_index, hdmi_header_offset, cta_raw = _require_hdmi_vsdb(edid)

    hdmi_length = cta_raw[hdmi_header_offset] & 0x1F
    if hdmi_length < 7:
        raise ValueError(
            f"HDMI VSDB payload too short for TMDS clock: "
            f"{hdmi_length} bytes (need 7)"
        )

    byte6_abs = hdmi_header_offset + 1 + 6
    ba = bytearray(cta_raw)
    ba[byte6_abs] = clock_mhz // 5

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_hdmi_content_types(
    edid: EdidData,
    *,
    graphics: bool | None = None,
    photo: bool | None = None,
    cinema: bool | None = None,
    game: bool | None = None,
) -> EdidData:
    """
    Return a new EdidData with HDMI VSDB content type flags updated.

    HDMI VSDB payload byte 8: bit 0=graphics, bit 1=photo, bit 2=cinema, bit 3=game.
    None parameters preserve existing values.
    """
    cta_block_index, hdmi_header_offset, cta_raw = _require_hdmi_vsdb(edid)

    hdmi_length = cta_raw[hdmi_header_offset] & 0x1F
    if hdmi_length < 9:
        raise ValueError(
            f"HDMI VSDB payload too short for content types: "
            f"{hdmi_length} bytes (need 9)"
        )

    byte8_abs = hdmi_header_offset + 1 + 8
    ba = bytearray(cta_raw)
    old = ba[byte8_abs]

    if graphics is not None:
        old = (old | 0x01) if graphics else (old & ~0x01)
    if photo is not None:
        old = (old | 0x02) if photo else (old & ~0x02)
    if cinema is not None:
        old = (old | 0x04) if cinema else (old & ~0x04)
    if game is not None:
        old = (old | 0x08) if game else (old & ~0x08)

    ba[byte8_abs] = old

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_hdmi_latency(
    edid: EdidData,
    *,
    video_ms: int | None = None,
    audio_ms: int | None = None,
    interlaced_video_ms: int | None = None,
    interlaced_audio_ms: int | None = None,
) -> EdidData:
    """
    Return a new EdidData with HDMI VSDB latency fields updated.

    Latency encoding: (ms // 2) + 1 for values 0-500 (2ms steps).
    Sets latency present flags in byte 7 as needed.
    """
    for name, val in [
        ("video_ms", video_ms),
        ("audio_ms", audio_ms),
        ("interlaced_video_ms", interlaced_video_ms),
        ("interlaced_audio_ms", interlaced_audio_ms),
    ]:
        if val is not None:
            if not (0 <= val <= 500):
                raise ValueError(f"{name} must be 0-500, got {val}")
            if val % 2 != 0:
                raise ValueError(f"{name} must be a multiple of 2, got {val}")

    cta_block_index, hdmi_header_offset, cta_raw = _require_hdmi_vsdb(edid)
    hdmi_length = cta_raw[hdmi_header_offset] & 0x1F

    setting_progressive = video_ms is not None or audio_ms is not None
    setting_interlaced = (
        interlaced_video_ms is not None or interlaced_audio_ms is not None
    )

    # Determine minimum payload length needed
    if setting_interlaced:
        min_needed = 13  # bytes 0-12 (through interlaced audio latency)
    elif setting_progressive:
        min_needed = 11  # bytes 0-10 (through audio latency)
    else:
        # Nothing to do
        return edid

    if hdmi_length < min_needed:
        raise ValueError(
            f"HDMI VSDB payload too short for latency: "
            f"{hdmi_length} bytes (need {min_needed})"
        )

    ba = bytearray(cta_raw)
    byte7_abs = hdmi_header_offset + 1 + 7

    def _encode_latency(ms: int) -> int:
        return (ms // 2) + 1

    if setting_progressive:
        ba[byte7_abs] |= 0x80  # Latency_Fields_Present
        byte9_abs = hdmi_header_offset + 1 + 9
        byte10_abs = hdmi_header_offset + 1 + 10
        if video_ms is not None:
            ba[byte9_abs] = _encode_latency(video_ms)
        if audio_ms is not None:
            ba[byte10_abs] = _encode_latency(audio_ms)

    if setting_interlaced:
        # Per HDMI spec, I_Latency_Fields_Present is only valid when
        # Latency_Fields_Present is also set.
        ba[byte7_abs] |= 0x80  # Latency_Fields_Present (required)
        ba[byte7_abs] |= 0x40  # I_Latency_Fields_Present
        byte11_abs = hdmi_header_offset + 1 + 11
        byte12_abs = hdmi_header_offset + 1 + 12
        if interlaced_video_ms is not None:
            ba[byte11_abs] = _encode_latency(interlaced_video_ms)
        if interlaced_audio_ms is not None:
            ba[byte12_abs] = _encode_latency(interlaced_audio_ms)

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)
