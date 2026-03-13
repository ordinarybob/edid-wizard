"""Detailed Timing Descriptor modifier functions.

Encode, add, remove, and replace DTDs in the EDID base block and CTA block.
"""

from __future__ import annotations

from ..timing import calculate_timing
from ._common import (
    EdidData,
    find_cta_block_index,
    rebuild_base_edid,
    rebuild_cta_edid,
    recalculate_checksum,
)

# ---------------------------------------------------------------------------
# DTD encoding
# ---------------------------------------------------------------------------

def _encode_dtd(
    *,
    pixel_clock_khz: int,
    h_active: int,
    h_blanking: int,
    h_front_porch: int,
    h_sync_width: int,
    v_active: int,
    v_blanking: int,
    v_front_porch: int,
    v_sync_width: int,
    h_sync_positive: bool,
    v_sync_positive: bool,
    interlaced: bool,
    h_image_size_mm: int = 0,
    v_image_size_mm: int = 0,
) -> bytes:
    """Encode timing parameters into an 18-byte DTD per EDID spec."""
    # Validate ranges
    if pixel_clock_khz <= 0 or pixel_clock_khz % 10 != 0:
        raise ValueError(
            f"pixel_clock_khz must be a positive multiple of 10, got {pixel_clock_khz}"
        )
    pc_val = pixel_clock_khz // 10
    if pc_val > 0xFFFF:
        raise ValueError(
            f"Pixel clock {pixel_clock_khz} kHz exceeds maximum (655350 kHz)"
        )

    _check_12bit("h_active", h_active)
    _check_12bit("h_blanking", h_blanking)
    _check_12bit("v_active", v_active)
    _check_12bit("v_blanking", v_blanking)
    _check_10bit("h_front_porch", h_front_porch)
    _check_10bit("h_sync_width", h_sync_width)
    _check_6bit("v_front_porch", v_front_porch)
    _check_6bit("v_sync_width", v_sync_width)
    _check_12bit("h_image_size_mm", h_image_size_mm)
    _check_12bit("v_image_size_mm", v_image_size_mm)

    buf = bytearray(18)

    # Bytes 0-1: pixel clock / 10 kHz (LE)
    buf[0] = pc_val & 0xFF
    buf[1] = (pc_val >> 8) & 0xFF

    # Bytes 2-4: h_active, h_blanking
    buf[2] = h_active & 0xFF
    buf[3] = h_blanking & 0xFF
    buf[4] = ((h_active >> 8) & 0x0F) << 4 | ((h_blanking >> 8) & 0x0F)

    # Bytes 5-7: v_active, v_blanking
    buf[5] = v_active & 0xFF
    buf[6] = v_blanking & 0xFF
    buf[7] = ((v_active >> 8) & 0x0F) << 4 | ((v_blanking >> 8) & 0x0F)

    # Bytes 8-9: h front porch, h sync width (lower 8 bits)
    buf[8] = h_front_porch & 0xFF
    buf[9] = h_sync_width & 0xFF

    # Byte 10: v front porch lower 4 bits (7:4) | v sync width lower 4 bits (3:0)
    buf[10] = ((v_front_porch & 0x0F) << 4) | (v_sync_width & 0x0F)

    # Byte 11: upper bits of h_front_porch(2), h_sync(2), v_front_porch(2), v_sync(2)
    buf[11] = (
        (((h_front_porch >> 8) & 0x03) << 6)
        | (((h_sync_width >> 8) & 0x03) << 4)
        | (((v_front_porch >> 4) & 0x03) << 2)
        | ((v_sync_width >> 4) & 0x03)
    )

    # Bytes 12-14: image size
    buf[12] = h_image_size_mm & 0xFF
    buf[13] = v_image_size_mm & 0xFF
    buf[14] = ((h_image_size_mm >> 8) & 0x0F) << 4 | ((v_image_size_mm >> 8) & 0x0F)

    # Bytes 15-16: borders (0 for modern displays)
    buf[15] = 0
    buf[16] = 0

    # Byte 17: flags
    flags = 0
    if interlaced:
        flags |= 0x80
    # Digital separate sync (0b11 << 3)
    flags |= 0x18
    if v_sync_positive:
        flags |= 0x04
    if h_sync_positive:
        flags |= 0x02
    buf[17] = flags

    return bytes(buf)


def _check_12bit(name: str, val: int) -> None:
    if not (0 <= val <= 0xFFF):
        raise ValueError(f"{name} must be 0-4095, got {val}")


def _check_10bit(name: str, val: int) -> None:
    if not (0 <= val <= 0x3FF):
        raise ValueError(f"{name} must be 0-1023, got {val}")


def _check_6bit(name: str, val: int) -> None:
    if not (0 <= val <= 0x3F):
        raise ValueError(f"{name} must be 0-63, got {val}")


# ---------------------------------------------------------------------------
# Base block descriptor helpers
# ---------------------------------------------------------------------------

_DESC_START = 54
_DESC_SIZE = 18
_DESC_SLOTS = 4


def _base_descriptor_offset(index: int) -> int:
    """Return the byte offset of descriptor slot *index* in the base block."""
    return _DESC_START + index * _DESC_SIZE


def _count_base_dtds(base_raw: bytes) -> int:
    """Count how many descriptor slots in the base block are DTDs (non-zero pixel clock)."""
    count = 0
    for i in range(_DESC_SLOTS):
        off = _base_descriptor_offset(i)
        if base_raw[off] != 0 or base_raw[off + 1] != 0:
            count += 1
    return count


def _find_empty_base_slot(base_raw: bytes) -> int | None:
    """Return index of first empty descriptor slot, or None."""
    for i in range(_DESC_SLOTS):
        off = _base_descriptor_offset(i)
        if base_raw[off] == 0 and base_raw[off + 1] == 0:
            return i
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def set_detailed_timing(
    edid: EdidData,
    index: int,
    *,
    pixel_clock_khz: int,
    h_active: int,
    h_blanking: int,
    h_front_porch: int,
    h_sync_width: int,
    v_active: int,
    v_blanking: int,
    v_front_porch: int,
    v_sync_width: int,
    h_sync_positive: bool,
    v_sync_positive: bool,
    interlaced: bool,
    h_image_size_mm: int | None = None,
    v_image_size_mm: int | None = None,
) -> EdidData:
    """
    Replace the DTD at *index* in the base block descriptor area.

    Only descriptor slots with non-zero pixel clock bytes are considered DTDs.
    Index 0 is the first DTD, index 1 the second, etc.

    Parameters that are None preserve the existing value from the current DTD.
    """
    base_raw = edid.base.raw
    num_dtds = _count_base_dtds(base_raw)

    if not (0 <= index < num_dtds):
        raise ValueError(
            f"DTD index {index} out of range (base block has {num_dtds} DTDs)"
        )

    # Find the actual descriptor slot for the n-th DTD
    dtd_count = 0
    slot_index = -1
    for i in range(_DESC_SLOTS):
        off = _base_descriptor_offset(i)
        if base_raw[off] != 0 or base_raw[off + 1] != 0:
            if dtd_count == index:
                slot_index = i
                break
            dtd_count += 1

    assert slot_index >= 0  # guaranteed by range check above

    offset = _base_descriptor_offset(slot_index)
    existing = base_raw[offset : offset + _DESC_SIZE]

    # Resolve None image sizes from existing DTD
    if h_image_size_mm is None:
        h_image_size_mm = existing[12] + ((existing[14] >> 4) << 8)
    if v_image_size_mm is None:
        v_image_size_mm = existing[13] + ((existing[14] & 0x0F) << 8)

    dtd_bytes = _encode_dtd(
        pixel_clock_khz=pixel_clock_khz,
        h_active=h_active,
        h_blanking=h_blanking,
        h_front_porch=h_front_porch,
        h_sync_width=h_sync_width,
        v_active=v_active,
        v_blanking=v_blanking,
        v_front_porch=v_front_porch,
        v_sync_width=v_sync_width,
        h_sync_positive=h_sync_positive,
        v_sync_positive=v_sync_positive,
        interlaced=interlaced,
        h_image_size_mm=h_image_size_mm,
        v_image_size_mm=v_image_size_mm,
    )

    ba = bytearray(base_raw)
    ba[offset : offset + _DESC_SIZE] = dtd_bytes
    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


def add_detailed_timing(
    edid: EdidData,
    *,
    pixel_clock_khz: int,
    h_active: int,
    h_blanking: int,
    h_front_porch: int,
    h_sync_width: int,
    v_active: int,
    v_blanking: int,
    v_front_porch: int,
    v_sync_width: int,
    h_sync_positive: bool,
    v_sync_positive: bool,
    interlaced: bool,
    h_image_size_mm: int = 0,
    v_image_size_mm: int = 0,
    target: str = "base",
) -> EdidData:
    """
    Add a new DTD to the base block or CTA block.

    target="base": find the first empty descriptor slot in the base block.
    target="cta": insert an 18-byte DTD at the dtd_offset position in the CTA block.

    Raises ValueError if there is no room.
    """
    dtd_bytes = _encode_dtd(
        pixel_clock_khz=pixel_clock_khz,
        h_active=h_active,
        h_blanking=h_blanking,
        h_front_porch=h_front_porch,
        h_sync_width=h_sync_width,
        v_active=v_active,
        v_blanking=v_blanking,
        v_front_porch=v_front_porch,
        v_sync_width=v_sync_width,
        h_sync_positive=h_sync_positive,
        v_sync_positive=v_sync_positive,
        interlaced=interlaced,
        h_image_size_mm=h_image_size_mm,
        v_image_size_mm=v_image_size_mm,
    )

    if target == "base":
        return _add_dtd_base(edid, dtd_bytes)
    elif target == "cta":
        return _add_dtd_cta(edid, dtd_bytes)
    else:
        raise ValueError(f"Invalid target {target!r}, expected 'base' or 'cta'")


def _add_dtd_base(edid: EdidData, dtd_bytes: bytes) -> EdidData:
    """Insert DTD into the first empty base-block descriptor slot."""
    base_raw = edid.base.raw
    slot = _find_empty_base_slot(base_raw)
    if slot is None:
        raise ValueError("No empty descriptor slot in base block")

    offset = _base_descriptor_offset(slot)
    ba = bytearray(base_raw)
    ba[offset : offset + _DESC_SIZE] = dtd_bytes
    new_base = recalculate_checksum(bytes(ba))
    return rebuild_base_edid(edid, new_base)


def _add_dtd_cta(edid: EdidData, dtd_bytes: bytes) -> EdidData:
    """Insert DTD at the dtd_offset position in the CTA block."""
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    dtd_offset = cta_raw[2]

    # Find the end of existing DTDs in the CTA block
    dtd_end = dtd_offset
    while dtd_end + 18 <= 127:
        if cta_raw[dtd_end] == 0 and cta_raw[dtd_end + 1] == 0:
            break
        dtd_end += 18

    # Check if there's room: need 18 bytes before the checksum byte (127)
    if dtd_end + 18 > 127:
        raise ValueError("No room for another DTD in CTA block")

    ba = bytearray(cta_raw)
    ba[dtd_end : dtd_end + _DESC_SIZE] = dtd_bytes
    new_cta = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta)


def remove_detailed_timing(
    edid: EdidData,
    index: int,
    *,
    target: str = "base",
) -> EdidData:
    """
    Remove the DTD at *index* from the base or CTA block.

    For base: zero out the 18-byte descriptor slot.
    For CTA: delete 18 bytes at the DTD position and shift remaining data,
             padding the end with zeros.
    """
    if target == "base":
        return _remove_dtd_base(edid, index)
    elif target == "cta":
        return _remove_dtd_cta(edid, index)
    else:
        raise ValueError(f"Invalid target {target!r}, expected 'base' or 'cta'")


def _remove_dtd_base(edid: EdidData, index: int) -> EdidData:
    """Zero out the DTD at *index* in the base block."""
    base_raw = edid.base.raw
    num_dtds = _count_base_dtds(base_raw)

    if not (0 <= index < num_dtds):
        raise ValueError(
            f"DTD index {index} out of range (base block has {num_dtds} DTDs)"
        )

    # Find the slot for the n-th DTD
    dtd_count = 0
    for i in range(_DESC_SLOTS):
        off = _base_descriptor_offset(i)
        if base_raw[off] != 0 or base_raw[off + 1] != 0:
            if dtd_count == index:
                ba = bytearray(base_raw)
                ba[off : off + _DESC_SIZE] = b'\x00' * _DESC_SIZE
                new_base = recalculate_checksum(bytes(ba))
                return rebuild_base_edid(edid, new_base)
            dtd_count += 1

    # Should never reach here due to range check
    raise ValueError(f"DTD index {index} not found")  # pragma: no cover


def _remove_dtd_cta(edid: EdidData, index: int) -> EdidData:
    """Remove DTD at *index* from the CTA block, shifting remaining data."""
    if edid.cta is None:
        raise ValueError("No CTA-861 block found in EDID")

    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        raise ValueError("Cannot locate CTA block index in raw EDID data")

    cta_raw = edid.cta.raw
    dtd_offset = cta_raw[2]

    # Collect DTD positions
    dtd_positions: list[int] = []
    pos = dtd_offset
    while pos + 18 <= 127:
        if cta_raw[pos] == 0 and cta_raw[pos + 1] == 0:
            break
        dtd_positions.append(pos)
        pos += 18

    if not (0 <= index < len(dtd_positions)):
        raise ValueError(
            f"CTA DTD index {index} out of range ({len(dtd_positions)} DTDs in CTA)"
        )

    target_pos = dtd_positions[index]
    ba = bytearray(cta_raw)

    # Shift everything after the removed DTD left by 18 bytes
    end = target_pos + _DESC_SIZE
    ba[target_pos:127 - _DESC_SIZE] = ba[end:127]
    # Zero-pad the freed space at the end
    ba[127 - _DESC_SIZE:127] = b'\x00' * _DESC_SIZE

    new_cta = recalculate_checksum(bytes(ba))
    return rebuild_cta_edid(edid, cta_block_index, new_cta)


def add_resolution_preset(
    edid: EdidData,
    width: int,
    height: int,
    refresh_hz: float,
    *,
    method: str = "cvt-rb2",
    target: str = "base",
    interlaced: bool = False,
) -> EdidData:
    """
    Convenience wrapper: calculate timing parameters then add a DTD.

    Uses calculate_timing() from the timing module, then calls add_detailed_timing().
    """
    params = calculate_timing(
        width, height, refresh_hz,
        method=method, interlaced=interlaced,
    )
    # EDID stores pixel clock in 10 kHz units; round to nearest 10
    pixel_clock_khz = round(params.pixel_clock_khz / 10) * 10
    return add_detailed_timing(
        edid,
        pixel_clock_khz=pixel_clock_khz,
        h_active=params.h_active,
        h_blanking=params.h_blanking,
        h_front_porch=params.h_front_porch,
        h_sync_width=params.h_sync_width,
        v_active=params.v_active,
        v_blanking=params.v_blanking,
        v_front_porch=params.v_front_porch,
        v_sync_width=params.v_sync_width,
        h_sync_positive=params.h_sync_positive,
        v_sync_positive=params.v_sync_positive,
        interlaced=params.interlaced,
        target=target,
    )
