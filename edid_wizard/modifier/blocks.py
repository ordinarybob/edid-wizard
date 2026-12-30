"""Extension and data-block list operations with physical selection.

Extension indices are EDID block numbers. Record indices are zero-based,
relative to the selected extension. Derived block maps are managed here.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Literal

from .._invariants import check_extension, validate_complete_edid
from ..layout import (
    Record,
    checksum_block,
    cta_collection,
    cta_extension_override,
    cta_records,
    displayid_chains,
    displayid_order_issue,
    displayid_records,
    extension_override,
    pack_cta,
    pack_displayid,
    record_groups,
    requires_basic_audio,
)
from ..parser import CtaBlock, EdidData, parse_edid
from ..parser.displayid import displayid_version_issue
from ..parser.localized import validate_localized
from ._common import (
    CTA_TAG_NAMES,
    OUI_HDMI,
    OUI_HF_VSDB,
    TAG_EXTENDED,
    TAG_VSDB,
    format_block_label,
    format_choices,
    rebind,
    replace_extension,
)
from ._cta_records import enable_basic_audio
from ._descriptors import is_timing
from ._positions import relink
from .dtd import _descriptors, _write_list, remap_dtd_references

EXTENSION_KINDS = {
    "cta": "CTA-861",
    "vtb": "Video Timing Block (VTB-EXT)",
    "displayid-1": "DisplayID 1.3",
    "displayid-2": "DisplayID 2.0",
}


def _has_audio(blocks: Iterable[bytes]) -> bool:
    return any(
        requires_basic_audio(r.tag, r.payload) for block in blocks for group in record_groups(block) for r in group
    )


def _new_block(kind: str, other: Sequence[bytes]) -> bytes:
    if kind == "cta":
        flags = next((b[3] for b in other if b[0] == 2 and b[1] >= 2), None)
        if flags is None:
            flags = 64 if _has_audio(other) else 0
        return checksum_block(bytes([2, 3, 4, flags]).ljust(128, b"\0"))
    if kind == "vtb":
        return checksum_block(b"\x10\x01".ljust(128, b"\0"))
    if kind in ("displayid-1", "displayid-2"):
        major = int(kind[-1])
        # Document editions 1.3 and 2.1a use wire structures 1.2 and 2.0.
        # Match older imported siblings when extending the same structure.
        version = next((b[1] for b in other if b[0] == 0x70 and b[1] >> 4 == major), 0x12 if major == 1 else 0x20)
        head = bytes([0x70, version, 121, 0 if major == 1 else 2, 0])
        return pack_displayid(head.ljust(128, b"\0"), ())
    raise ValueError(f"Unknown extension type {kind!r}")


def _is_hdmi_vsdb(record: Record) -> bool:
    return record.tag == TAG_VSDB and record.payload.startswith(OUI_HDMI)


def _is_hf_record(record: Record) -> bool:
    return (
        (record.tag == TAG_VSDB and record.payload.startswith(OUI_HF_VSDB))
        or (record.tag == TAG_EXTENDED and record.payload.startswith(b"\x79"))
    )


def _position(value: int, length: int, *, append: bool = False) -> None:
    high = length + int(append) - 1
    if type(value) is not int or not 0 <= value <= high:
        bounds = f"valid: 0–{high}" if high >= 0 else "list is empty"
        raise ValueError(f"List index {value} is out of range ({bounds})")


def _content(edid: EdidData) -> list[bytes]:
    return [e.raw for e in edid.extensions if e.tag != 0xF0]


def _slot(edid: EdidData, index: int) -> int:
    if edid.extension(index).tag == 0xF0:
        raise ValueError("Block maps are derived from physical extension order")
    return sum(e.tag != 0xF0 for e in edid.extensions[:index - 1])


def _block_map(blocks: list[bytes]) -> bytes:
    return checksum_block((b"\xf0" + bytes(b[0] for b in blocks[:126])).ljust(128, b"\0"))


def _sync_displayid(edid: EdidData, blocks: list[bytes]) -> None:
    if issue := displayid_order_issue(blocks):
        raise ValueError(issue)
    original = displayid_chains(e.raw for e in edid.extensions)
    for major, sections in displayid_chains(blocks).items():
        if sections == original.get(major):
            continue
        first = sections[0]
        before = next((e.raw for e in edid.extensions
                       if not e.error and e.tag == 0x70 and e.raw[1] >> 4 == major), first)
        indices = [i for i, b in enumerate(blocks) if b[0] == 0x70 and b[1] >> 4 == major]
        for slot, index in enumerate(indices):
            # Never repair a damaged sibling by simply recomputing its checksum.
            check_extension(blocks[index], index + 1)
            section = bytearray(blocks[index])
            if section[1] != first[1]:
                raise ValueError("DisplayID section versions must agree within a structure")
            # Older files can count the following sections. Like the use case,
            # that count belongs to the first position, even after a swap.
            section[3] = before[3] if not slot else 0
            section[4] = before[4] if not slot and before[4] == len(sections) - 1 else 0
            checked = 5 + section[2]
            section[checked] = -sum(section[1:checked]) & 255
            blocks[index] = checksum_block(section)


def _origins(edid: EdidData) -> list[int | None]:
    return [e.index for e in edid.extensions if e.tag != 0xF0]


def _reindex_dtds(
    before: EdidData, after: EdidData, origins: list[int | None], *, preserve: bool = False,
) -> EdidData:
    """Track positional references by origin, even for byte-identical sections."""
    count = len(before.base.detailed_timings)
    order: list[int | None] = list(range(count))
    previous = {}
    for section in before.extensions:
        if isinstance(section.decoded, CtaBlock):
            size = len(section.decoded.detailed_timings)
            previous[section.index] = range(count, count + size)
            count += size
    sections = (e for e in after.extensions if e.tag != 0xF0)
    for section, source in zip(sections, origins, strict=True):
        if isinstance(section.decoded, CtaBlock):
            if source is None:
                order.extend([None] * len(section.decoded.detailed_timings))
            else:
                order.extend(previous[source])
    if order == list(range(count)):
        return after
    return remap_dtd_references(after, order, preserve=preserve)


def _map_slots(edid: EdidData, size: int, maps: bool | None) -> list[int]:
    """Zero-based insertions within the extensions, with map 1 inserted first."""
    use_maps = edid.base.edid_revision == 3 or any(e.tag == 0xF0 for e in edid.extensions)
    if maps is not None:
        use_maps = maps
    if not use_maps or size <= 1:
        return []
    if size <= 126:
        return [0]
    # A 1.4 display can use its optional first map while storing ordinary
    # data in block 128. Keep that layout on list edits.
    first_only = (
        maps is None and edid.base.edid_revision == 4 and len(edid.extensions) >= 128
        and edid.extension(128).tag != 0xF0
    )
    capacity = 253 if first_only else 252
    if size > capacity:
        raise ValueError(f"At most {capacity} data extensions fit with block maps")
    return [0] if first_only else [0, 127]


def _ordered(
    edid: EdidData, blocks: list[bytes], origins: list[int | None] | None = None, *,
    maps: bool | None = None, keep_map_slots: bool = False,
) -> EdidData:
    """Commit one order change, updating dependent indices and both checksums."""
    if len(blocks) > 255:
        raise ValueError("EDID cannot contain more than 255 extensions")
    has_override = bool(blocks) and cta_extension_override(blocks[0]) is not None
    if extension_override(edid.raw) is not None and not has_override and any(
        cta_extension_override(b) is not None for b in blocks
    ):
        raise ValueError("The CTA containing HF-EEODB must remain first")
    base = bytearray(edid.base.raw)
    _sync_displayid(edid, blocks)
    if has_override:
        check_extension(blocks[0], 1)
        if len(blocks) == 1 and len(edid.extensions) > 1:
            # The base count now describes every extension. Drop only the
            # redundant HF-EEODB as the last additional section goes away.
            blocks[0] = pack_cta(blocks[0], [r.wire for r in cta_records(blocks[0])[1:]])
        else:
            cta = bytearray(blocks[0])
            cta[6] = len(blocks)
            blocks[0] = checksum_block(cta)
        base[126] = 1
    else:
        if keep_map_slots:
            slots = [e.index - 1 for e in edid.extensions if e.tag == 0xF0]
        else:
            slots = _map_slots(edid, len(blocks), maps)
        for slot in slots:
            blocks.insert(slot, _block_map(blocks[slot:]))
        base[126] = len(blocks)
    raw = checksum_block(base) + b"".join(blocks)
    validate_complete_edid(raw)
    result = parse_edid(raw)
    if any(block[0] == 0x50 for block in blocks):
        # A generic duplicate or move can violate locale uniqueness or priority.
        validate_localized(result)
    if origins is not None:
        result = rebind(edid, result, origins=origins)
        result = relink(edid, result, origins=origins)
        result = _reindex_dtds(edid, result, origins)
        validate_complete_edid(result.raw)
    return result


def _insert_slot(blocks: list[bytes], block: bytes) -> int:
    """Append CTA before DisplayID, and DisplayID 1.x before DisplayID 2.x."""
    for i, other in enumerate(blocks):
        if other[0] == 0x70 and (block[0] == 2 or block[0] == 0x70 and (block[1] >> 4) < (other[1] >> 4)):
            return i
    return len(blocks)


def paste_block(edid: EdidData, block: bytes, index: int | None) -> EdidData:
    """Insert one localized extension. Its references belong to the donor."""
    return paste_block_with_index(edid, block, index)[0]


def paste_block_with_index(edid: EdidData, block: bytes, index: int | None) -> tuple[EdidData, int]:
    """Return the physical destination even if insertion also introduces a block map."""
    data = _content(edid)
    slot = _slot(edid, index) if index is not None else _insert_slot(data, block)
    if index is None:
        data.insert(slot, block)
    else:
        data[slot] = block
    # The transfer checks references from both documents. Relinking all
    # records against the recipient alone could redirect the incoming links.
    result = _ordered(edid, data, keep_map_slots=index is not None)
    origins = _origins(edid)
    if index is None:
        origins.insert(slot, None)
    elif result.extension(index).raw != edid.extension(index).raw:
        origins[slot] = None
    # Pasting over a block retires its selection but retains its reset destination.
    bound = rebind(edid, result, origins=origins, keep_positions=index is not None)
    destination = [e.index for e in result.extensions if e.tag != 0xF0][slot]
    return bound, destination


def _prepare_conversion(edid: EdidData, index: int, kind: str) -> EdidData:
    """Change the carrier of the same ordered, byte-exact detailed timings."""
    ext = edid.extension(index)
    raw = ext.raw
    expected = b"\x10\x01" if kind == "cta" else b"\x02\x03"
    if ext.error or raw[:2] != expected:
        raise ValueError("Choose a readable revision 3 CTA or version 1 VTB block of the opposite type")
    if edid.base.edid_revision < 3:
        raise ValueError("VTB-EXT requires EDID 1.3 or newer")
    if ext.tag == 2 and cta_records(raw):
        raise ValueError("VTB cannot carry CTA data blocks")
    if ext.tag == 0x10 and (raw[3] or raw[4]):
        raise ValueError("CTA cannot carry VTB CVT or standard timings")
    rows = _descriptors(edid, index)
    if not all(is_timing(row) for row in rows):
        raise ValueError("VTB cannot carry non-timing descriptors")

    others = [e.raw for e in edid.extensions if e.index != index]
    headers = {b[3] for b in others if b[0] == 2 and b[1] >= 2}
    if len(headers) > 1 or (ext.tag == 2 and raw[3] not in (headers or {0})):
        raise ValueError("Conversion cannot preserve the shared CTA header and native count")
    result = paste_block(edid, _new_block(kind, others), index)
    return _write_list(result, index, rows)


def _reindex_conversion(edid: EdidData, index: int, result: EdidData) -> EdidData:
    # VTB rows do not have CTA ordinals. Keep the block's reset origin but
    # treat its CTA positions as removed or newly inserted, even for duplicates.
    origins = _origins(edid)
    origins[_slot(edid, index)] = None
    return _reindex_dtds(edid, result, origins, preserve=True)


def add_extension(
    edid: EdidData, kind: str | None = None, *, before: int | None = None, copy_from: int | None = None
) -> EdidData:
    """Insert a new section, or duplicate an existing one identified by block number."""
    validate_complete_edid(edid.raw)
    data = _content(edid)
    if copy_from is not None:
        block = data[_slot(edid, copy_from)]
        if kind is not None:
            expected = {2: "cta", 0x10: "vtb", 0x70: f"displayid-{block[1] >> 4}"}.get(block[0])
            if kind != expected:
                raise ValueError("The selected source and extension type differ")
        if cta_extension_override(block) is not None:
            raise ValueError("Only one HF-EEODB is allowed")
    else:
        if kind is None:
            raise ValueError("Specify a new extension type or a copy source")
        if kind == "vtb" and edid.base.edid_revision < 3:
            raise ValueError("VTB-EXT requires EDID 1.3 or newer")
        block = _new_block(kind, data)
    if block[0] == 0x70 and (issue := displayid_version_issue(block[1])):
        raise ValueError(issue)
    at = _slot(edid, before) if before is not None else _insert_slot(data, block)
    data.insert(at, block)
    origins = _origins(edid)
    origins.insert(at, None)
    result = _ordered(edid, data, origins)
    inserted = [b for b in result.extensions if b.tag != 0xF0][at]
    if inserted.tag in (2, 0x70):
        return result.with_extension(inserted.index)
    return result


def remove_extension(edid: EdidData, index: int) -> EdidData:
    """Remove one physical extension. Rebuild the linked counts and tags."""
    blocks = _content(edid)
    origins = _origins(edid)
    slot = _slot(edid, index)
    del blocks[slot], origins[slot]
    return _ordered(edid, blocks, origins)


def move_extension(edid: EdidData, index: int, destination: int) -> EdidData:
    """Move to another existing non-map block number."""
    validate_complete_edid(edid.raw)
    src = _slot(edid, index)
    dst = _slot(edid, destination)
    if src == dst:
        return edid
    blocks = _content(edid)
    origins = _origins(edid)
    origins.insert(dst, origins.pop(src))
    blocks.insert(dst, blocks.pop(src))
    return _ordered(edid, blocks, origins)


def _exchange_extensions(edid: EdidData, index: int, other: int) -> EdidData:
    """Swap two physical data slots without rotating intervening blocks or maps."""
    src, dst = _slot(edid, index), _slot(edid, other)
    if src == dst:
        return edid
    blocks = _content(edid)
    origins = _origins(edid)
    blocks[src], blocks[dst] = blocks[dst], blocks[src]
    origins[src], origins[dst] = origins[dst], origins[src]
    return _ordered(edid, blocks, origins, keep_map_slots=True)


def set_extension_override(edid: EdidData, enabled: bool) -> EdidData:
    """Choose HF-EEODB or conventional extension enumeration, including maps."""
    if not isinstance(enabled, bool):
        raise ValueError("An explicit boolean is required")
    validate_complete_edid(edid.raw)
    blocks = _content(edid)
    if not blocks or blocks[0][0] != 2 or blocks[0][1] != 3:
        raise ValueError("HF-EEODB requires a revision 3 CTA as the first data extension")
    if enabled == (extension_override(edid.raw) is not None):
        return edid
    if enabled and len(blocks) < 2:
        raise ValueError("HF-EEODB requires at least two data extensions")
    records = [r.wire for r in cta_records(blocks[0])]
    if enabled:
        records.insert(0, bytes([0xE2, 0x78, len(blocks)]))
    else:
        del records[0]
    blocks[0] = pack_cta(blocks[0], records)
    return rebind(edid, _ordered(edid, blocks), origins=_origins(edid))


def set_block_map(edid: EdidData, enabled: bool) -> EdidData:
    """Rebuild or remove the map of extension types in a conventional EDID."""
    if type(enabled) is not bool:
        raise ValueError("An explicit block map setting is required")
    if extension_override(edid.raw) is not None:
        raise ValueError("Disable HF-EEODB (\"Extension count override\") before requesting a block map")
    blocks = _content(edid)
    if len(blocks) < 2 and enabled:
        raise ValueError("At least two data extensions are needed for a block map")
    if not enabled and len(blocks) > 1 and edid.base.edid_revision == 3:
        raise ValueError("EDID 1.3 requires a block map with multiple data extensions")
    if enabled and edid.base.edid_revision < 3:
        raise ValueError("Block maps require EDID 1.3 or later")
    return rebind(edid, _ordered(edid, blocks, maps=enabled), origins=_origins(edid))


def edit_record(
    edid: EdidData, index: int, action: Literal["add", "replace", "remove", "move", "copy"], *,
    position: int | None = None,
    destination: int | None = None, wire: bytes | None = None, collection_index: int | None = None,
) -> EdidData:
    """Edit a physical record, optionally within one embedded CTA collection."""
    validate_complete_edid(edid.raw)
    ext = edid.extension(index)
    if collection_index is not None:
        from ._cta_records import selected, write_records

        container = edid.with_cta_collection(index, collection_index)
        _, _, before = selected(container)
    elif ext.tag == 2:
        before = cta_records(ext.raw)
    elif ext.tag == 0x70:
        before = displayid_records(ext.raw)
    else:
        raise ValueError(
            f"A CTA or DisplayID section is required (got {format_block_label(index, ext.tag)})"
        )
    records = [r.wire for r in before]
    origins: list[int | None] = list(range(len(records)))
    if (action in ("add", "replace")) != (wire is not None):
        raise ValueError("Supply one encoded record for add or replace only")
    if destination is not None and action not in ("move", "copy"):
        raise ValueError("Unexpected destination")
    if position is None:
        if action != "add":
            raise ValueError("Choose the record to edit")
        position = len(records)
    _position(position, len(records), append=action == "add")
    is_cta = ext.tag == 2 or collection_index is not None
    if action in ("add", "replace"):
        if not wire or not isinstance(wire, bytes):
            raise ValueError("Expected an encoded data block")
        if is_cta and action == "add" and 0 < position < len(before) and _is_hdmi_vsdb(
            before[position - 1],
        ) and _is_hf_record(before[position]):
            raise ValueError(
                f"Cannot insert a record between HDMI VSDB (record {position - 1}) and "
                f"HDMI Forum VSDB/SCDB (record {position}); they must stay immediately adjacent. "
                f"Insert before record {position - 1} or after record {position}."
            )
        if action == "replace" and wire == records[position]:
            return edid
        records[position:position + int(action == "replace")] = [wire]
        if action == "add":
            origins.insert(position, None)
    elif action == "remove":
        del records[position], origins[position]
    elif action in ("copy", "move"):
        if destination is None:
            if action == "move":
                raise ValueError("Choose a destination")
            destination = position + 1
        _position(destination, len(records), append=action == "copy")
        paired = (
            is_cta
            and action == "move"
            and position + 1 < len(before)
            and _is_hdmi_vsdb(before[position])
            and _is_hf_record(before[position + 1])
        )
        if paired:
            pair_wires = records[position:position + 2]
            pair_origins = origins[position:position + 2]
            del records[position:position + 2], origins[position:position + 2]
            insert_at = min(destination, len(records))
            records[insert_at:insert_at] = pair_wires
            origins[insert_at:insert_at] = pair_origins
        else:
            value = records[position] if action == "copy" else records.pop(position)
            records.insert(destination, value)
            origins.insert(destination, None if action == "copy" else origins.pop(position))
            if is_cta:
                for i in range(len(before) - 1):
                    if (
                        _is_hdmi_vsdb(before[i])
                        and _is_hf_record(before[i + 1])
                        and i in origins
                        and (i + 1) in origins
                        and origins.index(i + 1) != origins.index(i) + 1
                    ):
                        raise ValueError(
                            f"Cannot separate HDMI VSDB (record {i}) and HDMI Forum VSDB/SCDB (record {i + 1}); "
                            "move HDMI VSDB to move both together instead of inserting between them."
                        )
    else:
        raise ValueError(f"Unknown data-block action {action!r}")
    if records == [r.wire for r in before] and origins == list(range(len(before))):
        return edid
    if collection_index is not None:
        if not records:
            return edit_record(edid, index, "remove", position=collection_index)
        payload = b"".join(records)
        after = tuple(cta_collection(payload, 0, len(payload)))
        if [r.wire for r in after] != records:
            raise ValueError("Expected one complete CTA record per entry")
        result = write_records(container, records, audio=any(requires_basic_audio(r.tag, r.payload) for r in after))
        validate_complete_edid(result.raw)
        # The temporary container selected a child for this edit only.
        order = range(len(displayid_records(ext.raw))) if index == edid.displayid_index else None
        result = rebind(edid, result, record_order=order)
        result = relink(edid, result, edited=index, record_order=origins, collection_index=collection_index)
        validate_complete_edid(result.raw)
        return result
    if ext.tag == 2:
        block = pack_cta(ext.raw, records)
        after = cta_records(block)
        if cta_extension_override(ext.raw) != cta_extension_override(block):
            raise ValueError("Use the Extension count override control (HF-EEODB) to change extension count")
    else:
        block = pack_displayid(ext.raw, records)
        after = displayid_records(block)
    if [r.wire for r in after] != records:
        raise ValueError("A data block must not decode as padding")
    result = replace_extension(edid, index, block, record_order=origins)
    if _has_audio([block]):
        result = enable_basic_audio(result)
    validate_complete_edid(result.raw)
    # Incoming collections already describe the final order. Copies and
    # moves instead retain the links from their source document.
    supplied = (index, position) if wire is not None and ext.tag == 0x70 and after[position].tag == 0x81 else None
    result = relink(edid, result, edited=index, record_order=origins, supplied=supplied)
    validate_complete_edid(result.raw)
    return result


def set_cta_header(
    edid: EdidData, *, underscan: bool | None = None, basic_audio: bool | None = None,
    ycbcr444: bool | None = None, ycbcr422: bool | None = None, native_dtds: int | None = None,
) -> EdidData:
    """Set the common CTA header flags. Native DTD count spans base and CTA."""
    index = edid.cta_index
    if index is None or edid.cta is None or edid.cta.revision < 2:
        raise ValueError("A CTA extension of revision 2 or later is required")
    flags = edid.cta.raw[3]
    sections = [e for e in edid.extensions if e.tag == 2]
    if basic_audio is False and _has_audio(e.raw for e in edid.extensions):
        audio_locs = [
            f"extension {e.index} record {i} ({CTA_TAG_NAMES.get(r.tag, f'tag {r.tag}')})"
            for e in edid.extensions for g in record_groups(e.raw) for i, r in enumerate(g)
            if requires_basic_audio(r.tag, r.payload)
        ]
        detail = f" ({format_choices(audio_locs)})" if audio_locs else ""
        raise ValueError(f"Remove audio and speaker records before disabling basic audio{detail}")
    for value, mask in ((underscan, 128), (basic_audio, 64), (ycbcr444, 32), (ycbcr422, 16)):
        if value is not None:
            if not isinstance(value, bool):
                raise ValueError("CTA color and feature flags must be booleans")
            flags = (flags | mask) if value else (flags & ~mask)
    if native_dtds is not None:
        total = len(edid.base.detailed_timings) + sum(
            len(e.decoded.detailed_timings) for e in sections if isinstance(e.decoded, CtaBlock)
        )
        if type(native_dtds) is not int or not 0 <= native_dtds <= min(total, 15):
            raise ValueError(f"Native DTD count must be between 0 and {min(total, 15)}")
        flags = (flags & 0xF0) | native_dtds
    raw = bytearray(edid.cta.raw)
    raw[3] = flags
    return replace_extension(edid, index, checksum_block(raw))
