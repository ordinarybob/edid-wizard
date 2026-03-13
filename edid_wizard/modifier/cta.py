"""CTA data block modifier functions (HDR, colorimetry, speaker, video modes)."""

from __future__ import annotations

from ._common import (
    BLOCK_SIZE,
    TAG_AUDIO,
    TAG_EXTENDED,
    TAG_SPEAKER,
    TAG_VIDEO,
    EdidData,
    find_cta_block_index,
    find_cta_data_block,
    rebuild_cta_edid,
    recalculate_checksum,
)


def set_hdr_static(
    edid: EdidData,
    *,
    eotf_sdr: bool | None = None,
    eotf_hdr: bool | None = None,
    eotf_pq: bool | None = None,
    eotf_hlg: bool | None = None,
) -> EdidData:
    """
    Return a new EdidData with the HDR Static Metadata EOTF bits updated.

    Only the kwargs that are not None are modified; the rest are preserved.
    """
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")
    if edid.cta.hdr_static is None:
        raise ValueError("No HDR Static Metadata data block in CTA")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    loc = find_cta_data_block(cta_raw, TAG_EXTENDED, ext_tag=0x06)
    if loc is None:
        raise ValueError("HDR Static Metadata data block not found in CTA")

    _header_offset, payload_offset = loc
    eotf_abs = payload_offset + 1

    ba = bytearray(cta_raw)
    old = ba[eotf_abs]
    if eotf_sdr is not None:
        old = (old & ~0x01) | (0x01 if eotf_sdr else 0x00)
    if eotf_hdr is not None:
        old = (old & ~0x02) | (0x02 if eotf_hdr else 0x00)
    if eotf_pq is not None:
        old = (old & ~0x04) | (0x04 if eotf_pq else 0x00)
    if eotf_hlg is not None:
        old = (old & ~0x08) | (0x08 if eotf_hlg else 0x00)
    ba[eotf_abs] = old

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_colorimetry(
    edid: EdidData,
    *,
    bt2020_rgb: bool | None = None,
    bt2020_ycc: bool | None = None,
    dci_p3: bool | None = None,
) -> EdidData:
    """
    Return a new EdidData with the Colorimetry Data Block bits updated.

    Only the kwargs that are not None are modified; the rest are preserved.
    """
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")
    if edid.cta.colorimetry is None:
        raise ValueError("No Colorimetry data block in CTA")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    loc = find_cta_data_block(cta_raw, TAG_EXTENDED, ext_tag=0x05)
    if loc is None:
        raise ValueError("Colorimetry data block not found in CTA")

    _header_offset, payload_offset = loc
    byte0_abs = payload_offset + 1
    byte1_abs = payload_offset + 2

    ba = bytearray(cta_raw)
    old0 = ba[byte0_abs]
    old1 = ba[byte1_abs]
    if bt2020_rgb is not None:
        old0 = (old0 & ~0x80) | (0x80 if bt2020_rgb else 0x00)
    if bt2020_ycc is not None:
        old0 = (old0 & ~0x40) | (0x40 if bt2020_ycc else 0x00)
    ba[byte0_abs] = old0
    if dci_p3 is not None:
        old1 = (old1 & ~0x80) | (0x80 if dci_p3 else 0x00)
    ba[byte1_abs] = old1

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_speaker_allocation(
    edid: EdidData,
    *,
    fl_fr: bool | None = None,
    lfe: bool | None = None,
    fc: bool | None = None,
    bl_br: bool | None = None,
    bc: bool | None = None,
    flc_frc: bool | None = None,
    rlc_rrc: bool | None = None,
) -> EdidData:
    """
    Return a new EdidData with the Speaker Allocation Data Block bits updated.

    Only the kwargs that are not None are modified; the rest are preserved.
    """
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")
    if edid.cta.speaker_allocation is None:
        raise ValueError("No Speaker Allocation data block in CTA")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    loc = find_cta_data_block(cta_raw, TAG_SPEAKER)
    if loc is None:
        raise ValueError("Speaker Allocation data block not found in CTA")

    _header_offset, payload_offset = loc
    byte0_abs = payload_offset

    ba = bytearray(cta_raw)
    old = ba[byte0_abs]
    if fl_fr is not None:
        old = (old & ~0x01) | (0x01 if fl_fr else 0x00)
    if lfe is not None:
        old = (old & ~0x02) | (0x02 if lfe else 0x00)
    if fc is not None:
        old = (old & ~0x04) | (0x04 if fc else 0x00)
    if bl_br is not None:
        old = (old & ~0x08) | (0x08 if bl_br else 0x00)
    if bc is not None:
        old = (old & ~0x10) | (0x10 if bc else 0x00)
    if flc_frc is not None:
        old = (old & ~0x20) | (0x20 if flc_frc else 0x00)
    if rlc_rrc is not None:
        old = (old & ~0x40) | (0x40 if rlc_rrc else 0x00)
    ba[byte0_abs] = old

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def add_video_mode(edid: EdidData, vic: int, *, native: bool = False) -> EdidData:
    """
    Return a new EdidData with a VIC added to the Video Data Block.

    Inserts the VIC byte at the end of the existing Video Data Block payload,
    shifts all subsequent data blocks forward by 1, and updates dtd_offset.
    """
    if not (1 <= vic <= 255):
        raise ValueError(f"VIC must be 1-255, got {vic}")

    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    loc = find_cta_data_block(cta_raw, TAG_VIDEO)
    if loc is None:
        raise ValueError("No Video Data Block found in CTA")

    header_offset, payload_offset = loc
    header_byte = cta_raw[header_offset]
    length = header_byte & 0x1F

    for i in range(length):
        existing = cta_raw[payload_offset + i]
        if (existing & 0x7F) == (vic & 0x7F):
            raise ValueError(f"VIC {vic} already present in Video Data Block")

    dtd_offset = cta_raw[2]
    if dtd_offset + 1 >= 127:
        raise ValueError("No room in CTA block")

    ba = bytearray(cta_raw)
    ba[header_offset] = (header_byte & 0xE0) | ((length + 1) & 0x1F)

    insert_pos = payload_offset + length
    vic_byte = vic | (0x80 if native else 0x00)
    ba.insert(insert_pos, vic_byte)

    ba[2] = dtd_offset + 1

    ba = ba[:127]
    ba.append(0)

    new_cta_raw = recalculate_checksum(bytes(ba))

    raw_ba = bytearray(edid.raw)
    start = cta_block_index * BLOCK_SIZE
    raw_ba[start:start + BLOCK_SIZE] = new_cta_raw

    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def remove_video_mode(edid: EdidData, vic: int) -> EdidData:
    """
    Return a new EdidData with a VIC removed from the Video Data Block.

    Deletes the VIC byte, shifts subsequent data blocks back, updates dtd_offset.
    """
    if not (1 <= vic <= 255):
        raise ValueError(f"VIC must be 1-255, got {vic}")

    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    loc = find_cta_data_block(cta_raw, TAG_VIDEO)
    if loc is None:
        raise ValueError("No Video Data Block found in CTA")

    header_offset, payload_offset = loc
    header_byte = cta_raw[header_offset]
    length = header_byte & 0x1F

    found_index: int | None = None
    for i in range(length):
        existing = cta_raw[payload_offset + i]
        if (existing & 0x7F) == (vic & 0x7F):
            found_index = i
            break

    if found_index is None:
        raise ValueError(f"VIC {vic} not found in Video Data Block")

    dtd_offset = cta_raw[2]

    ba = bytearray(cta_raw)
    ba[header_offset] = (header_byte & 0xE0) | ((length - 1) & 0x1F)
    del ba[payload_offset + found_index]
    ba[2] = dtd_offset - 1
    ba.insert(126, 0x00)

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


# Sample rate lookup: index -> kHz value (matches parser._SAMPLE_RATES_KHZ)
_SAMPLE_RATES_KHZ = [32, 44, 48, 88, 96, 176, 192]


def add_audio_format(
    edid: EdidData,
    format_code: int,
    channels: int,
    sample_rates_khz: list[int],
    *,
    max_bitrate_kbps: int | None = None,
    bit_depths: list[int] | None = None,
) -> EdidData:
    """
    Return a new EdidData with a Short Audio Descriptor added to the Audio Data Block.

    If no Audio Data Block exists, one is created.
    """
    if not (1 <= format_code <= 15):
        raise ValueError(f"format_code must be 1-15, got {format_code}")
    if not (1 <= channels <= 8):
        raise ValueError(f"channels must be 1-8, got {channels}")

    # Build SAD byte 0: format_code in bits 6:3, (channels-1) in bits 2:0
    sad0 = ((format_code & 0x0F) << 3) | ((channels - 1) & 0x07)

    # Build SAD byte 1: sample rate bitmask
    sad1 = 0
    for rate in sample_rates_khz:
        if rate not in _SAMPLE_RATES_KHZ:
            raise ValueError(
                f"Unsupported sample rate {rate} kHz; "
                f"valid rates: {_SAMPLE_RATES_KHZ}"
            )
        sad1 |= 1 << _SAMPLE_RATES_KHZ.index(rate)

    # Build SAD byte 2
    if format_code == 1:
        # LPCM: bit depth flags
        sad2 = 0
        if bit_depths:
            for bd in bit_depths:
                if bd == 16:
                    sad2 |= 0x01
                elif bd == 20:
                    sad2 |= 0x02
                elif bd == 24:
                    sad2 |= 0x04
                else:
                    raise ValueError(f"Invalid LPCM bit depth {bd}; valid: 16, 20, 24")
    else:
        # Compressed formats: max_bitrate_kbps // 8
        if max_bitrate_kbps is None:
            sad2 = 0
        else:
            sad2 = max_bitrate_kbps // 8
            if not (0 <= sad2 <= 255):
                raise ValueError(
                    f"max_bitrate_kbps must yield 0-255 when divided by 8, "
                    f"got {max_bitrate_kbps}"
                )

    sad_bytes = bytes([sad0, sad1, sad2])

    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    dtd_offset = cta_raw[2]

    loc = find_cta_data_block(cta_raw, TAG_AUDIO)
    # For a new ADB we need 4 bytes (header + 3 SAD); for existing we need 3
    needed = 3 if loc is not None else 4
    if dtd_offset + needed > 126:
        raise ValueError("No room in CTA block to add audio format")

    ba = bytearray(cta_raw)

    if loc is not None:
        # Existing Audio Data Block — append 3 bytes to it
        header_offset, payload_offset = loc
        header_byte = cta_raw[header_offset]
        length = header_byte & 0x1F

        insert_pos = payload_offset + length
        ba[header_offset] = (header_byte & 0xE0) | ((length + 3) & 0x1F)

        for i, b in enumerate(sad_bytes):
            ba.insert(insert_pos + i, b)

        ba[2] = dtd_offset + 3
    else:
        # No Audio Data Block — create one at the start of the data block area
        # Header byte: tag=1 in bits 7:5, length=3 in bits 4:0
        adb_header = (TAG_AUDIO << 5) | 3
        insert_pos = 4  # right after CTA header bytes
        ba.insert(insert_pos, adb_header)
        for i, b in enumerate(sad_bytes):
            ba.insert(insert_pos + 1 + i, b)
        ba[2] = dtd_offset + 4  # header + 3 SAD bytes

    # Trim back to 128 bytes
    ba = ba[:127]
    ba.append(0)

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def remove_audio_format(edid: EdidData, index: int) -> EdidData:
    """
    Return a new EdidData with the SAD at *index* removed from the Audio Data Block.

    If the last SAD is removed, the entire Audio Data Block is removed.
    """
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    loc = find_cta_data_block(cta_raw, TAG_AUDIO)
    if loc is None:
        raise ValueError("No Audio Data Block found in CTA")

    header_offset, payload_offset = loc
    header_byte = cta_raw[header_offset]
    length = header_byte & 0x1F
    num_sads = length // 3

    if index < 0 or index >= num_sads:
        raise ValueError(
            f"SAD index {index} out of range (0-{num_sads - 1})"
        )

    dtd_offset = cta_raw[2]
    ba = bytearray(cta_raw)

    sad_start = payload_offset + index * 3

    if num_sads == 1:
        # Remove entire Audio Data Block (header + 3 payload bytes = 4 bytes)
        del ba[header_offset:header_offset + 4]
        ba[2] = dtd_offset - 4
        # Pad back to 128 bytes
        while len(ba) < 127:
            ba.append(0x00)
        ba.append(0)
    else:
        # Remove just the 3 SAD bytes
        del ba[sad_start:sad_start + 3]
        ba[header_offset] = (header_byte & 0xE0) | ((length - 3) & 0x1F)
        ba[2] = dtd_offset - 3
        # Pad back to 128 bytes
        while len(ba) < 127:
            ba.append(0x00)
        ba.append(0)

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)


def set_video_capability(
    edid: EdidData,
    *,
    ce_overunderscan: int | None = None,
    it_overunderscan: int | None = None,
    pt_overunderscan: int | None = None,
    qs: bool | None = None,
    qy: bool | None = None,
) -> EdidData:
    """
    Return a new EdidData with the Video Capability Data Block updated.

    ce/it/pt: 2-bit scan behavior (0-3). qs: selectable RGB quantization.
    qy: selectable YCC quantization. None preserves existing values.
    """
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")
    if edid.cta.video_capability is None:
        raise ValueError("No Video Capability data block in CTA")

    for name, val in [("ce_overunderscan", ce_overunderscan),
                      ("it_overunderscan", it_overunderscan),
                      ("pt_overunderscan", pt_overunderscan)]:
        if val is not None and not (0 <= val <= 3):
            raise ValueError(f"{name} must be 0-3, got {val}")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    loc = find_cta_data_block(cta_raw, TAG_EXTENDED, ext_tag=0x00)
    if loc is None:
        raise ValueError("Video Capability data block not found in CTA")

    _header_offset, payload_offset = loc
    # The capability byte is at payload_offset + 1 (after the extended tag byte)
    vcdb_byte_abs = payload_offset + 1

    ba = bytearray(cta_raw)
    old = ba[vcdb_byte_abs]

    if ce_overunderscan is not None:
        old = (old & ~0x03) | (ce_overunderscan & 0x03)
    if it_overunderscan is not None:
        old = (old & ~0x0C) | ((it_overunderscan & 0x03) << 2)
    if pt_overunderscan is not None:
        old = (old & ~0x30) | ((pt_overunderscan & 0x03) << 4)
    if qs is not None:
        old = (old & ~0x40) | (0x40 if qs else 0x00)
    if qy is not None:
        old = (old & ~0x80) | (0x80 if qy else 0x00)

    ba[vcdb_byte_abs] = old

    new_cta_raw = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta_raw)
