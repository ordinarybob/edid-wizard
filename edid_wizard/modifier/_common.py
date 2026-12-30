"""Physical block selection and lossless replacement for the modifier API."""

from __future__ import annotations

import math
import struct
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from ..layout import Record, checksum_block, cta_descriptors, cta_records, cta_start, displayid_records
from ..modes import CTA_MODES
from ..parser import (
    BLOCK_SIZE,
    OUI_HDMI,
    OUI_HF_VSDB,
    TAG_AUDIO,
    TAG_EXTENDED,
    TAG_SPEAKER,
    TAG_VIDEO,
    TAG_VSDB,
    EdidData,
    compute_checksum,
    parse_edid,
    validate_checksum,
)

__all__ = [
    "BLOCK_SIZE", "OUI_HF_VSDB", "OUI_HDMI", "TAG_VSDB", "TAG_AUDIO", "TAG_VIDEO",
    "TAG_SPEAKER", "TAG_EXTENDED", "CTA_TAG_NAMES", "DESCRIPTOR_TAG_NAMES", "EXTENSION_TAG_NAMES",
    "EdidData", "compute_checksum", "parse_edid",
    "validate_checksum", "recalculate_checksum", "can_fit_in_cta", "find_cta_block_index",
    "find_hf_vsdb_header_offset", "find_hdmi_vsdb_header_offset", "find_cta_data_block",
    "rebuild_cta_edid", "rebuild_base_edid", "replace_extension",
    "format_vic", "format_choices", "format_block_label", "quantize_displayid_luminance",
]

CTA_TAG_NAMES: dict[int, str] = {
    1: "Audio",
    2: "Video",
    3: "Vendor-Specific",
    4: "Speaker Allocation",
    5: "VESA Display Transfer",
    6: "Video Format",
    7: "Extended",
}

DESCRIPTOR_TAG_NAMES: dict[int, str] = {
    0xFF: "Monitor Serial",
    0xFE: "ASCII Text",
    0xFD: "Display Range Limits",
    0xFC: "Monitor Name",
    0xFB: "Color Point",
    0xFA: "Additional Standard Timings",
    0xF9: "Display Color Management",
    0xF8: "CVT 3-Byte Timings",
    0xF7: "Established Timings III",
    0x10: "Dummy",
}

EXTENSION_TAG_NAMES: dict[int, str] = {
    0x02: "CTA-861",
    0x10: "VTB-EXT",
    0x40: "DI-EXT",
    0x50: "LS-EXT",
    0x60: "DPVL-EXT",
    0x70: "DisplayID",
    0xF0: "Block Map",
}


def format_vic(vic: int) -> str:
    """Format a CTA-861 VIC with its human-readable resolution and refresh rate."""
    mode = CTA_MODES.get(vic)
    if mode is None:
        return f"VIC {vic}"
    scan = "i" if mode.interlaced else "p"
    return f"{mode.width}x{mode.height}{scan}@{mode.refresh_hz:g} Hz (VIC {vic})"


def format_choices(items: Iterable[object]) -> str:
    """Format a sequence of options as plain comma-separated prose."""
    return ", ".join(str(x) for x in items)


def format_block_label(index: int, tag: int | None = None) -> str:
    """Format a physical EDID block index as a plain-English label."""
    if index == 0:
        return "Base EDID"
    name = EXTENSION_TAG_NAMES.get(tag, "Extension") if tag is not None else "Extension"
    return f"{name} (extension {index})"


def quantize_displayid_luminance(value: float, name: str = "Luminance") -> tuple[bytes, float]:
    """Encode a finite positive cd/m² value into DisplayID 2.x 16-bit floating format."""
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 65504:
        raise ValueError(f"{name} must be a finite value between >0 and 65504 cd/m²")
    encoded = struct.pack("<e", value)
    unpacked = float(struct.unpack("<e", encoded)[0])
    if not math.isfinite(unpacked) or unpacked <= 0:
        raise ValueError(
            f"{name} ({value:g} cd/m²) is below the smallest positive DisplayID 16-bit value (about 0.00000006 cd/m²)"
        )
    return encoded, unpacked


def recalculate_checksum(block: bytes) -> bytes:
    return checksum_block(block)


def can_fit_in_cta(cta_raw: bytes, needed: int) -> bool:
    if needed < 0:
        return False
    try:
        cta_records(cta_raw)
        return cta_start(cta_raw) + needed + len(cta_descriptors(cta_raw)) * 18 <= 127
    except ValueError:
        return False


def find_cta_block_index(edid: EdidData) -> int | None:
    """The selected physical block. A rejected block must never be guessed."""
    if edid.cta is None:
        return None
    idx = edid.cta_index
    if idx is None or edid.extension(idx).raw != edid.cta.raw:
        raise ValueError("CTA selection does not match the source document")
    return idx


def _find(raw: bytes, tag: int, prefix: bytes = b"") -> Record | None:
    if len(raw) != 128 or raw[0] != 2:
        return None
    matches = [r for r in cta_records(raw) if r.tag == tag and r.payload.startswith(prefix)]
    if len(matches) > 1:
        name = CTA_TAG_NAMES.get(tag, f"tag {tag}")
        offsets = format_choices(r.offset for r in matches)
        raise ValueError(
            f"Ambiguous CTA tag: multiple CTA {name} data blocks found "
            f"(at byte offsets {offsets}): select the required record explicitly"
        )
    return matches[0] if matches else None


def find_hf_vsdb_header_offset(block: bytes) -> int | None:
    r = _find(block, TAG_VSDB, OUI_HF_VSDB)
    return None if r is None else r.offset


def find_hdmi_vsdb_header_offset(block: bytes) -> int | None:
    r = _find(block, TAG_VSDB, OUI_HDMI)
    return None if r is None else r.offset


def find_cta_data_block(
    cta_raw: bytes, tag: int, ext_tag: int | None = None,
) -> tuple[int, int] | None:
    r = _find(cta_raw, tag, b"" if ext_tag is None else bytes([ext_tag]))
    return None if r is None else (r.offset, r.offset + 1)


@dataclass
class EditingDocument(EdidData):
    """Request-local block positions, discarded before returning the parsed EDID."""

    block_origins: tuple[int | None, ...] = ()

    @classmethod
    def track(cls, document: EdidData, positions: tuple[int | None, ...] | None = None) -> EditingDocument:
        if positions is None:
            positions = tuple(e.index if e.tag != 0xF0 else None for e in document.extensions)
        return cls(**{**vars(document), "block_origins": positions})


def rebind(
    before: EdidData, result: EdidData, *, origins: Sequence[int | None] | None = None,
    record_order: Sequence[int | None] | None = None, keep_positions: bool = False,
) -> EdidData:
    """Restore surviving selections after parsing, never the parser's default sibling."""
    indices = None
    if origins is not None:
        sections = (ext.index for ext in result.extensions if ext.tag != 0xF0)
        indices = dict(zip(origins, sections, strict=True))
    if isinstance(before, EditingDocument):
        positions = before.block_origins
        if indices is not None and not keep_positions:
            moved: list[int | None] = [None] * len(result.extensions)
            for old_block, new_block in indices.items():
                if old_block is not None:
                    moved[new_block - 1] = positions[old_block - 1]
            positions = tuple(moved)
        result = EditingDocument.track(result, positions)
    result = replace(result, cta=None, cta_index=None, displayid=None, displayid_index=None, cta_collection_index=None)
    for old in (before.cta_index, before.displayid_index):
        if old is not None:
            index = indices.get(old) if indices is not None else old
            if index is not None:
                result = result.with_extension(index)

    pos = before.cta_collection_index
    if pos is None or result.displayid_index is None or result.displayid is None or before.displayid is None:
        return result
    if record_order is not None:
        if pos not in record_order:
            return result
        pos = record_order.index(pos)
        if result.displayid.data_blocks[pos].tag != 0x81:
            return result
    elif before.displayid.raw != result.displayid.raw:
        # A DisplayID field edit may insert or remove non-CTA records.
        previous = displayid_records(before.displayid.raw)
        updated = displayid_records(result.displayid.raw)
        if [r.wire for r in previous if r.tag == 0x81] != [r.wire for r in updated if r.tag == 0x81]:
            return result
        ordinal = sum(r.tag == 0x81 for r in previous[:pos])
        pos = [i for i, r in enumerate(updated) if r.tag == 0x81][ordinal]
    return result.with_cta_collection(result.displayid_index, pos)


def rebind_replacement(before: EdidData, result: EdidData) -> EdidData:
    """A whole-list import has no lineage unless only the base or block maps changed."""
    previous = [ext for ext in before.extensions if ext.tag != 0xF0]
    updated = [ext.raw for ext in result.extensions if ext.tag != 0xF0]
    if [ext.raw for ext in previous] == updated:
        return rebind(before, result, origins=[ext.index for ext in previous])
    return rebind(before, result, origins=[None] * len(updated))


def replace_extension(
    edid: EdidData, index: int, block: bytes, *, record_order: Sequence[int | None] | None = None,
) -> EdidData:
    """Replace one extension in situ. Refuse any change to its type or size."""
    ext = edid.extension(index)
    if len(block) != BLOCK_SIZE or block[0] != ext.tag:
        raise ValueError("Extension replacement must retain its size and type")
    if not validate_checksum(block):
        raise ValueError("Replacement extension has an invalid checksum")
    offset = index * BLOCK_SIZE
    if edid.raw[offset:offset + BLOCK_SIZE] != ext.raw:
        raise ValueError("Extension selection no longer matches its document")
    raw = bytearray(edid.raw)
    raw[offset:offset + BLOCK_SIZE] = block
    # CTA byte 3 is common to the display, including the global native count.
    if ext.tag == 2 and block[1] >= 2 and block[3] != ext.raw[3]:
        for other in edid.extensions:
            if other.index == index or other.tag != 2 or other.raw[1] < 2:
                continue
            if other.error or sum(other.raw) & 255:
                raise ValueError(f"Cannot update a damaged sibling CTA header in extension {other.index}")
            sibling = bytearray(other.raw)
            sibling[3] = block[3]
            start = other.index * BLOCK_SIZE
            raw[start:start + BLOCK_SIZE] = checksum_block(sibling)
    result = rebind(
        edid, parse_edid(bytes(raw)), record_order=record_order if index == edid.displayid_index else None,
    )
    if result.extension(index).error:
        raise ValueError(f"Extension {index}: {result.extension(index).error}")
    return result


def rebuild_cta_edid(edid: EdidData, cta_block_index: int, new_cta_raw: bytes) -> EdidData:
    if cta_block_index != find_cta_block_index(edid):
        raise ValueError("CTA selection changed")
    return replace_extension(edid, cta_block_index, new_cta_raw)


def rebuild_base_edid(edid: EdidData, new_base: bytes) -> EdidData:
    if len(new_base) != BLOCK_SIZE:
        raise ValueError("Base block must be exactly 128 bytes")
    return rebind(edid, parse_edid(bytes(new_base) + edid.raw[BLOCK_SIZE:]))
