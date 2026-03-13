"""Shared helpers for EDID modifier submodules."""

from __future__ import annotations

from ..parser import (
    BLOCK_SIZE,
    OUI_HDMI,
    OUI_HF_VSDB,
    TAG_VSDB,
    EdidData,
    compute_checksum,
    parse_edid,
    validate_checksum,
)

# CTA data block tags (mirrored from parser.cta for modifier use)
TAG_AUDIO = 1
TAG_VIDEO = 2
TAG_SPEAKER = 4
TAG_EXTENDED = 7

# Re-export for submodules
__all__ = [
    "BLOCK_SIZE",
    "OUI_HF_VSDB",
    "OUI_HDMI",
    "TAG_VSDB",
    "TAG_AUDIO",
    "TAG_VIDEO",
    "TAG_SPEAKER",
    "TAG_EXTENDED",
    "EdidData",
    "compute_checksum",
    "parse_edid",
    "validate_checksum",
    "recalculate_checksum",
    "find_cta_block_index",
    "find_hf_vsdb_header_offset",
    "find_hdmi_vsdb_header_offset",
    "find_cta_data_block",
    "rebuild_cta_edid",
    "rebuild_base_edid",
]


def recalculate_checksum(block: bytes) -> bytes:
    """
    Return a new 128-byte block with a corrected checksum at byte 127.

    The returned block always passes validate_checksum().
    """
    if len(block) != BLOCK_SIZE:
        raise ValueError(f"Block must be {BLOCK_SIZE} bytes, got {len(block)}")
    ba = bytearray(block)
    ba[127] = compute_checksum(bytes(ba))
    result = bytes(ba)
    if not validate_checksum(result):
        raise ValueError("BUG: checksum recalculation produced invalid result")
    return result


def find_cta_block_index(edid: EdidData) -> int | None:
    """Return the 0-based block index of the CTA-861 block in the raw EDID."""
    num_blocks = len(edid.raw) // BLOCK_SIZE
    for i in range(1, num_blocks):
        if edid.raw[i * BLOCK_SIZE] == 0x02:
            return i
    return None


def find_hf_vsdb_header_offset(block: bytes) -> int | None:
    """
    Locate the byte offset (within the 128-byte CTA block) of the HF-VSDB
    header byte (the tag/length byte immediately before the OUI).

    Returns None if not found.
    """
    if len(block) != BLOCK_SIZE or block[0] != 0x02:
        return None

    dtd_offset = block[2]
    pos = 4
    while pos < dtd_offset and pos < BLOCK_SIZE:
        header_byte = block[pos]
        tag = (header_byte >> 5) & 0x07
        length = header_byte & 0x1F

        payload_start = pos + 1
        payload_end = payload_start + length

        if payload_end > BLOCK_SIZE:
            break

        if tag == TAG_VSDB and length >= 3:
            oui = block[payload_start:payload_start + 3]
            if oui == OUI_HF_VSDB:
                return pos

        pos = payload_end

    return None


def find_hdmi_vsdb_header_offset(block: bytes) -> int | None:
    """
    Locate the byte offset (within the 128-byte CTA block) of the HDMI VSDB
    header byte (the tag/length byte immediately before the OUI).

    Returns None if not found.
    """
    if len(block) != BLOCK_SIZE or block[0] != 0x02:
        return None

    dtd_offset = block[2]
    pos = 4
    while pos < dtd_offset and pos < BLOCK_SIZE:
        header_byte = block[pos]
        tag = (header_byte >> 5) & 0x07
        length = header_byte & 0x1F

        payload_start = pos + 1
        payload_end = payload_start + length

        if payload_end > BLOCK_SIZE:
            break

        if tag == TAG_VSDB and length >= 3:
            oui = block[payload_start:payload_start + 3]
            if oui == OUI_HDMI:
                return pos

        pos = payload_end

    return None


def find_cta_data_block(
    cta_raw: bytes, tag: int, ext_tag: int | None = None,
) -> tuple[int, int] | None:
    """
    Scan the CTA data block area and return (header_offset, payload_offset)
    for a block matching *tag* (and optionally *ext_tag* for tag-7 extended
    blocks).  Returns None if not found.
    """
    if len(cta_raw) != BLOCK_SIZE or cta_raw[0] != 0x02:
        return None

    dtd_offset = cta_raw[2]
    pos = 4
    while pos < dtd_offset and pos < BLOCK_SIZE:
        header_byte = cta_raw[pos]
        blk_tag = (header_byte >> 5) & 0x07
        length = header_byte & 0x1F

        payload_start = pos + 1
        payload_end = payload_start + length

        if payload_end > BLOCK_SIZE:
            break

        if blk_tag == tag:
            if ext_tag is None:
                return (pos, payload_start)
            if length >= 1 and cta_raw[payload_start] == ext_tag:
                return (pos, payload_start)

        pos = payload_end

    return None


def rebuild_cta_edid(edid: EdidData, cta_block_index: int, new_cta_raw: bytes) -> EdidData:
    """Replace the CTA block in raw EDID and re-parse (Defense in Depth)."""
    raw_ba = bytearray(edid.raw)
    start = cta_block_index * BLOCK_SIZE
    raw_ba[start:start + BLOCK_SIZE] = new_cta_raw
    return parse_edid(bytes(raw_ba))


def rebuild_base_edid(edid: EdidData, new_base: bytes) -> EdidData:
    """Replace the base block in raw EDID and re-parse (Defense in Depth)."""
    raw = new_base + edid.raw[BLOCK_SIZE:]
    return parse_edid(raw)
