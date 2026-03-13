"""DisplayID modifier functions.

Functions:
- set_displayid_product_identity
- set_displayid_timing
"""

from __future__ import annotations

from ._common import BLOCK_SIZE, EdidData, compute_checksum, parse_edid


def _find_displayid_block_index(edid: EdidData) -> int:
    """Return the 0-based block index of the DisplayID block in the raw EDID."""
    num_blocks = len(edid.raw) // BLOCK_SIZE
    for i in range(1, num_blocks):
        if edid.raw[i * BLOCK_SIZE] == 0x70:
            return i
    raise ValueError("No DisplayID extension block found")


def _encode_pnp_id(manufacturer: str) -> tuple[int, int]:
    """Encode a 3-letter PNP manufacturer ID into 2 bytes (big-endian)."""
    if len(manufacturer) != 3 or not manufacturer.isalpha() or not manufacturer.isupper():
        raise ValueError(
            f"Manufacturer must be 3 uppercase ASCII letters, got {manufacturer!r}"
        )
    c1 = ord(manufacturer[0]) - 0x40
    c2 = ord(manufacturer[1]) - 0x40
    c3 = ord(manufacturer[2]) - 0x40
    combined = (c1 << 10) | (c2 << 5) | c3
    return (combined >> 8) & 0xFF, combined & 0xFF


def _find_displayid_data_block(block: bytes, target_tag: int) -> tuple[int, int, int] | None:
    """Find a DisplayID data block by tag within the 128-byte extension block.

    Returns (header_offset, payload_offset, payload_length) or None.
    The header is 3 bytes: [tag, revision, length].
    """
    length = block[2]  # DisplayID payload length
    payload_end = 5 + length if length <= 121 else BLOCK_SIZE - 1
    pos = 5

    while pos + 3 <= payload_end:
        db_tag = block[pos]
        db_length = block[pos + 2]

        # End sentinel
        if db_tag == 0 and db_length == 0:
            break

        db_payload_start = pos + 3
        db_payload_end = db_payload_start + db_length

        if db_payload_end > payload_end:
            break

        if db_tag == target_tag:
            return (pos, db_payload_start, db_length)

        pos = db_payload_end

    return None


def _recalculate_displayid_checksums(block: bytearray) -> bytes:
    """Recalculate both DisplayID section checksum and EDID extension checksum.

    The DisplayID section checksum covers bytes [1..5+length] and is stored
    at byte [5+length]. The EDID extension checksum covers all 128 bytes and
    is stored at byte 127.
    """
    length = block[2]
    checksum_pos = 5 + length

    # DisplayID section checksum: sum of bytes[1..checksum_pos-1] + checksum byte == 0
    partial_sum = sum(block[1:checksum_pos]) & 0xFF
    block[checksum_pos] = (256 - partial_sum) & 0xFF

    # EDID extension block checksum at byte 127
    block[127] = compute_checksum(bytes(block))

    return bytes(block)


def _rebuild_displayid_edid(edid: EdidData, block_index: int, new_block: bytes) -> EdidData:
    """Replace the DisplayID block in raw EDID and re-parse (Defense in Depth)."""
    raw_ba = bytearray(edid.raw)
    start = block_index * BLOCK_SIZE
    raw_ba[start:start + BLOCK_SIZE] = new_block
    return parse_edid(bytes(raw_ba))


def set_displayid_product_identity(
    edid: EdidData,
    *,
    manufacturer: str | None = None,
    product_code: int | None = None,
    serial_number: int | None = None,
    model_year: int | None = None,
    model_string: str | None = None,
) -> EdidData:
    """Modify the Product Identification data block (tag 0x00) in the DisplayID extension.

    Parameters set to None preserve existing values.
    Raises ValueError if no DisplayID block or no product identity block found.
    """
    block_index = _find_displayid_block_index(edid)
    block = bytearray(edid.raw[block_index * BLOCK_SIZE:(block_index + 1) * BLOCK_SIZE])

    loc = _find_displayid_data_block(bytes(block), 0x00)
    if loc is None:
        raise ValueError("No Product Identification data block (tag 0x00) in DisplayID")

    _header_offset, payload_offset, payload_length = loc

    # Modify fields in the payload area
    if manufacturer is not None:
        b0, b1 = _encode_pnp_id(manufacturer)
        block[payload_offset] = b0
        block[payload_offset + 1] = b1

    if product_code is not None:
        if not (0 <= product_code <= 0xFFFF):
            raise ValueError(f"product_code must be 0-65535, got {product_code}")
        block[payload_offset + 2] = product_code & 0xFF
        block[payload_offset + 3] = (product_code >> 8) & 0xFF

    if serial_number is not None:
        if not (0 <= serial_number <= 0xFFFFFFFF):
            raise ValueError(f"serial_number must be 0-4294967295, got {serial_number}")
        block[payload_offset + 4] = serial_number & 0xFF
        block[payload_offset + 5] = (serial_number >> 8) & 0xFF
        block[payload_offset + 6] = (serial_number >> 16) & 0xFF
        block[payload_offset + 7] = (serial_number >> 24) & 0xFF

    if model_year is not None:
        year_offset = model_year - 2000
        if not (0 <= year_offset <= 255):
            raise ValueError(f"model_year must be 2000-2255, got {model_year}")
        block[payload_offset + 8] = year_offset

    if model_string is not None:
        # Model string area: bytes 9..end of payload, null-padded
        model_area_len = payload_length - 9
        if model_area_len < 1:
            raise ValueError("Product identity payload too short for model string")
        encoded = model_string.encode("ascii")
        if len(encoded) > model_area_len:
            raise ValueError(
                f"model_string too long: {len(encoded)} bytes, "
                f"max {model_area_len}"
            )
        # Write string + null padding
        model_start = payload_offset + 9
        for i in range(model_area_len):
            if i < len(encoded):
                block[model_start + i] = encoded[i]
            else:
                block[model_start + i] = 0x00

    new_block = _recalculate_displayid_checksums(block)
    return _rebuild_displayid_edid(edid, block_index, new_block)


def set_displayid_timing(
    edid: EdidData,
    index: int,
    *,
    pixel_clock_khz: int | None = None,
    h_active: int | None = None,
    h_blank: int | None = None,
    h_front_porch: int | None = None,
    h_sync_width: int | None = None,
    h_sync_positive: bool | None = None,
    v_active: int | None = None,
    v_blank: int | None = None,
    v_front_porch: int | None = None,
    v_sync_width: int | None = None,
    v_sync_positive: bool | None = None,
    interlaced: bool | None = None,
) -> EdidData:
    """Modify an existing DisplayID Type I detailed timing at the given index.

    Parameters set to None preserve existing values.
    Raises ValueError if index is out of range or no DisplayID/timing block found.
    """
    block_index = _find_displayid_block_index(edid)
    block = bytearray(edid.raw[block_index * BLOCK_SIZE:(block_index + 1) * BLOCK_SIZE])

    # Find timing data block - try Type I (0x03) first, then Type VII (0x22)
    loc = _find_displayid_data_block(bytes(block), 0x03)
    is_type7 = False
    if loc is None:
        loc = _find_displayid_data_block(bytes(block), 0x22)
        is_type7 = True
    if loc is None:
        raise ValueError("No timing data block (Type I tag 0x03 or Type VII tag 0x22) in DisplayID")

    _header_offset, payload_offset, payload_length = loc
    num_timings = payload_length // 20

    if index < 0 or index >= num_timings:
        raise ValueError(
            f"Timing index {index} out of range (0-{num_timings - 1})"
        )

    # Offset of the 20-byte timing descriptor within the block
    t_offset = payload_offset + index * 20

    # Read current values from the raw bytes
    t = block[t_offset:t_offset + 20]

    # Decode current pixel clock
    if is_type7:
        cur_pixel_clock_khz = (t[0] | (t[1] << 8) | (t[2] << 16)) + 1
    else:
        cur_pixel_clock_khz = ((t[0] | (t[1] << 8) | (t[2] << 16)) + 1) * 10

    cur_flags = t[3]
    cur_interlaced = bool(cur_flags & 0x10)

    cur_h_active = (t[4] | (t[5] << 8)) + 1
    cur_h_blank = (t[6] | (t[7] << 8)) + 1
    h_fp_raw = t[8] | (t[9] << 8)
    cur_h_sync_positive = bool(h_fp_raw & 0x8000)
    cur_h_front_porch = (h_fp_raw & 0x7FFF) + 1
    cur_h_sync_width = (t[10] | (t[11] << 8)) + 1

    cur_v_active = (t[12] | (t[13] << 8)) + 1
    cur_v_blank = (t[14] | (t[15] << 8)) + 1
    v_fp_raw = t[16] | (t[17] << 8)
    cur_v_sync_positive = bool(v_fp_raw & 0x8000)
    cur_v_front_porch = (v_fp_raw & 0x7FFF) + 1
    cur_v_sync_width = (t[18] | (t[19] << 8)) + 1

    # Apply overrides (None means keep current)
    new_pclk = pixel_clock_khz if pixel_clock_khz is not None else cur_pixel_clock_khz
    new_h_active = h_active if h_active is not None else cur_h_active
    new_h_blank = h_blank if h_blank is not None else cur_h_blank
    new_h_front_porch = h_front_porch if h_front_porch is not None else cur_h_front_porch
    new_h_sync_width = h_sync_width if h_sync_width is not None else cur_h_sync_width
    new_h_sync_positive = h_sync_positive if h_sync_positive is not None else cur_h_sync_positive
    new_v_active = v_active if v_active is not None else cur_v_active
    new_v_blank = v_blank if v_blank is not None else cur_v_blank
    new_v_front_porch = v_front_porch if v_front_porch is not None else cur_v_front_porch
    new_v_sync_width = v_sync_width if v_sync_width is not None else cur_v_sync_width
    new_v_sync_positive = v_sync_positive if v_sync_positive is not None else cur_v_sync_positive
    new_interlaced = interlaced if interlaced is not None else cur_interlaced

    # Encode pixel clock
    pclk_val = new_pclk - 1 if is_type7 else new_pclk // 10 - 1

    block[t_offset + 0] = pclk_val & 0xFF
    block[t_offset + 1] = (pclk_val >> 8) & 0xFF
    block[t_offset + 2] = (pclk_val >> 16) & 0xFF

    # Flags: preserve bits other than interlaced (0x10) and preferred (0x80)
    flags = cur_flags & ~0x10  # clear interlaced bit
    if new_interlaced:
        flags |= 0x10
    block[t_offset + 3] = flags

    # Horizontal
    ha = new_h_active - 1
    block[t_offset + 4] = ha & 0xFF
    block[t_offset + 5] = (ha >> 8) & 0xFF
    hb = new_h_blank - 1
    block[t_offset + 6] = hb & 0xFF
    block[t_offset + 7] = (hb >> 8) & 0xFF
    hfp = new_h_front_porch - 1
    if new_h_sync_positive:
        hfp |= 0x8000
    block[t_offset + 8] = hfp & 0xFF
    block[t_offset + 9] = (hfp >> 8) & 0xFF
    hsw = new_h_sync_width - 1
    block[t_offset + 10] = hsw & 0xFF
    block[t_offset + 11] = (hsw >> 8) & 0xFF

    # Vertical
    va = new_v_active - 1
    block[t_offset + 12] = va & 0xFF
    block[t_offset + 13] = (va >> 8) & 0xFF
    vb = new_v_blank - 1
    block[t_offset + 14] = vb & 0xFF
    block[t_offset + 15] = (vb >> 8) & 0xFF
    vfp = new_v_front_porch - 1
    if new_v_sync_positive:
        vfp |= 0x8000
    block[t_offset + 16] = vfp & 0xFF
    block[t_offset + 17] = (vfp >> 8) & 0xFF
    vsw = new_v_sync_width - 1
    block[t_offset + 18] = vsw & 0xFF
    block[t_offset + 19] = (vsw >> 8) & 0xFF

    new_block = _recalculate_displayid_checksums(block)
    return _rebuild_displayid_edid(edid, block_index, new_block)
