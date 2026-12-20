"""Restore, clear or convert one list without disturbing other lists."""

from __future__ import annotations

from collections import Counter
from dataclasses import astuple
from typing import Literal

from .._capabilities import _Claims
from .._invariants import validate_complete_edid
from ..layout import (
    checksum_block,
    collections,
    cta_extension_override,
    cta_records,
    displayid_header_issue,
    displayid_records,
    encode_cta,
    pack_cta,
    pack_displayid,
    record_groups,
    vtb_sections,
)
from ..modes import CTA_MODES
from ..parser import OUI_HDMI, DisplayIdBlock, EdidData, parse_edid
from ..signals import HDMI_VICS, hdmi_codes, video_code
from . import dtd
from ._common import rebind, rebind_replacement, rebuild_base_edid, replace_extension
from ._cta_records import enable_basic_audio, selected
from ._cta_video import _vics
from ._descriptors import (
    base_slots,
    integer,
    is_padding,
    matching_slots,
    replace_descriptors,
    validate_vtb_links,
    write_slots,
    write_vtb,
)
from ._displayid_section import _Section
from ._positions import ResetOrigin, relink, restored_positions
from .blocks import _has_audio, _prepare_conversion, _reindex_conversion, edit_record
from .displayid import _convert_timing_record, _recalculate_displayid_checksums, set_displayid_parameters
from .transfer import copy_extension

_BASE_LISTS = {"additional": 0xFA, "established-iii": 0xF7, "cvt": 0xF8}


def _base(edid: EdidData, group: str, source: EdidData | None) -> EdidData:
    raw = bytearray(edid.base.raw)
    if group == "identity":
        if source is None:
            raise ValueError("The manufacturer and product ID can be reset but not cleared")
        raw[8:12] = source.base.raw[8:12]
    elif group == "established":
        defined = source.base.raw[35:38] if source else bytes(3)
        raw[35:38] = defined[:2] + bytes([defined[2] & 128 | raw[37] & 127])
    elif group == "standard":
        raw[38:54] = source.base.raw[38:54] if source else b"\x01\x01" * 8
    elif group in _BASE_LISTS:
        tag = _BASE_LISTS[group]
        slots = base_slots(source.base.raw) if source else []
        records = [slots[i] for i in matching_slots(slots, tag, multiple=True)]
        return replace_descriptors(edid, tag, records, multiple=True)
    else:
        raise ValueError(f"Unknown base list {group!r}")
    return rebuild_base_edid(edid, checksum_block(raw))


def _restore_property(edid: EdidData, source: EdidData, index: int) -> EdidData:
    """Reinstate one missing local descriptor without re-encoding its payload."""
    original = base_slots(source.base.raw)
    row = original[index]
    tag = row[3]
    if tag not in (0xFC, 0xFF, 0xFD) or index not in matching_slots(original, tag):
        raise ValueError("Select an original monitor name, text serial or frequency limits descriptor")
    if tag == 0xFD and source.base.display_range_limits is None:
        raise ValueError("The original frequency limits descriptor is unreadable")
    current = base_slots(edid.base.raw)
    if matching_slots(current, tag):
        raise ValueError("This property already exists. Edit it directly.")
    preferred = edid.base.edid_revision >= 3 or edid.base.raw[24] & 2
    free = [i for i, item in enumerate(current) if is_padding(item) and (i or not preferred)]
    if not free:
        raise ValueError("No room for another base descriptor")
    current[index if index in free else free[0]] = row
    return write_slots(edid, current)


def _extensions(edid: EdidData, source: EdidData | None) -> EdidData:
    # Copy physical blocks together, retaining the document's map and HF-EEODB layout.
    base = bytearray(edid.base.raw)
    base[126] = source.raw[126] if source else 0
    result = parse_edid(checksum_block(base) + (source.raw[128:] if source else b""))
    if not source:
        return result
    return rebind_replacement(edid, _restore_references(source, result))


def _restore_references(
    source: EdidData, result: EdidData, *, blocks: frozenset[int] | None = None,
    same_blocks: bool = False, restore_native: bool = False, origin: ResetOrigin | None = None,
) -> EdidData:
    """Map restored CTA references to surviving timings in the current document."""
    def targets(doc: EdidData) -> list[tuple[int, bytes]]:
        # Saved targets can have moved between the base and any CTA block.
        # Siblings of a single replacement retain their own duplicate slots.
        return [(block, row) for block in dtd._order(doc) for row in dtd._timings(doc, block)]

    old = targets(source)
    current = targets(result)
    matched = restored_positions(
        old, current, same_blocks=same_blocks, origin=origin, references=origin.detailed if origin else None,
    )
    # CTA maps saved positions to current slots. The DTD writer takes the inverse.
    order: list[int | None] = [None] * len(current)
    for previous, position in enumerate(matched):
        if position is not None:
            order[position] = previous
    if order == list(range(len(old))):
        return result
    return dtd.remap_dtd_references(result, order, blocks=blocks, restore_native=restore_native)


def _displayid(
    edid: EdidData, block: int, source: EdidData | None, source_block: int, index: int | None,
) -> EdidData:
    current = _Section(edid.with_extension(block))
    saved = _Section(source.with_extension(source_block)) if source else None
    positions = current.timings()
    prior = saved.timings() if saved else []
    if index is not None:
        if saved is None or index >= min(len(prior), len(positions)):
            raise ValueError("No matching DisplayID timing at this position. Reset the detailed list instead.")
        row, start, length = positions[index]
        other, offset, size = prior[index]
        active = current.records[row]
        item = saved.records[other]
        if (active.tag, active.revision, length) != (item.tag, item.revision, size):
            raise ValueError("Timing formats differ. Reset the detailed list instead.")
        data = bytearray(active.payload)
        data[start:start + length] = item.payload[offset:offset + length]
        return current.update(row, data)
    # Keep unrelated DisplayID data blocks in order. In particular the raw
    # descriptor stride can include optional bytes unfamiliar to the editor.
    timing_tags = (3, 0x22)
    current_rows = [i for i, r in enumerate(current.records) if r.tag in timing_tags]
    prior_rows = [i for i, r in enumerate(saved.records) if r.tag in timing_tags] if saved else []
    if saved:
        for dest, src in zip(current_rows, prior_rows, strict=False):
            current.records[dest] = saved.records[src]
    for pos in reversed(current_rows[len(prior_rows):]):
        current.records.pop(pos)
    if saved:
        # Extra saved rows must follow the rows just restored, even if unrelated
        # records have moved ahead of the first surviving detailed timing.
        next_slot = current_rows[-1] + 1 if current_rows else 0
        for src in prior_rows[len(current_rows):]:
            position = max(src, next_slot)
            current.records.insert(position, saved.records[src])
            next_slot = position + 1
    return current.commit()


def _dtd_layout(doc: EdidData, block: int) -> tuple[object, ...]:
    """Physical DTD targets and their links. A map alone does not change CTA ordinals."""
    sections = []
    for ext in doc.extensions:
        if ext.tag == 0xF0:
            continue
        timings = dtd._timings(doc, ext.index) if ext.tag == 2 and not ext.error else []
        native = ext.raw[3] & 15 if ext.tag == 2 and ext.raw[1] >= 2 else 0
        links = [
            [row.wire for row in group if row.tag == 7 and row.payload[0] in (8, 13)]
            for group in record_groups(ext.raw)
        ]
        sections.append((ext.tag, ext.index == block, timings, native, links))
    return dtd._timings(doc, 0), sections


def _detailed(
    edid: EdidData, block: int, source: EdidData | None, source_block: int, keep_first: bool, index: int | None,
) -> EdidData:
    ext = edid.extension(block) if block else None
    if ext and ext.tag == 0x70:
        return rebind(edid, _displayid(edid, block, source, source_block, index))
    if ext and ext.tag not in (2, 0x10):
        raise ValueError("Choose a CTA, VTB or DisplayID resolution list")
    current = dtd._timings(edid, block)
    if keep_first and (block or not current):
        raise ValueError("Keeping the preferred timing requires a base detailed resolution")
    rows = dtd._timings(source, source_block) if source else current[:int(keep_first)]
    if index is not None:
        if index >= min(len(rows), len(current)):
            raise ValueError("No original timing at this position. Reset the detailed list instead.")
        current[index] = rows[index]
        return dtd._write_list(edid, block, current, fixed=True)
    if rows == current:
        return edid
    result = dtd._write_list(edid, block, rows, fixed=len(rows) == len(current))
    if ext and ext.tag == 0x10:
        return result
    order = dtd._order(edid)
    matched = restored_positions([(block, r) for r in rows], [(block, r) for r in current], same_blocks=True)
    # A single in-place edit can be undone like an explicit row reset when
    # every other slot stayed put and the saved references still name those slots.
    if (source and len(rows) == len(current) and matched.count(None) == 1
            and all(old is None or old == i for i, old in enumerate(matched))
            and _dtd_layout(source, source_block) == _dtd_layout(result, block)):
        return result
    order[block] = [order[block][i] if i is not None else None for i in matched]
    return dtd._remap(result, order)


def _primary_displayid_section(doc: EdidData, block: int) -> bool:
    """The product byte may be zero even in a primary section written by CRU."""
    major = doc.extension(block).raw[1] >> 4
    chain = [e for e in doc.extensions if e.tag == 0x70 and e.raw[1] >> 4 == major]
    if issue := displayid_header_issue([e.raw for e in chain]):
        raise ValueError(issue)
    return chain[0].index == block


def _records(
    edid: EdidData, block: int, source: EdidData | None, source_block: int, *, whole: bool = False,
) -> EdidData:
    raw = edid.extension(block).raw
    original = source.extension(source_block).raw if source else None
    if whole and original is None:
        raise ValueError("Use remove_extension to delete an extension")
    if whole and original and raw[0] == 0x10:
        return replace_extension(edid, block, original)
    if raw[0] == 2:
        # The extension count belongs to the entire document. Never import
        # or drop it as a side effect of restoring this list.
        rows = [row.wire for row in cta_records(original)] if original else []
        if original and cta_extension_override(original) is not None:
            rows.pop(0)
        if cta_extension_override(raw) is not None:
            rows.insert(0, cta_records(raw)[0].wire)
        if whole and original:
            revised = pack_cta(original, rows)
        else:
            color = original[3] & 0x30 if original else 0
            revised = pack_cta(raw, rows, flags=(raw[3] & ~0x30) | color)
    elif raw[0] == 0x70:
        if whole and original and source:
            # Both documents passed framing checks. Preserve the saved data
            # area exactly, but keep the current chain count and section role.
            section = bytearray(original)
            section[4] = raw[4]
            if _primary_displayid_section(source, source_block) != _primary_displayid_section(edid, block):
                if source_block == block and original[3] != raw[3]:
                    raise ValueError("Reset all extensions to restore the DisplayID chain")
                section[3] = raw[3]
            revised = _recalculate_displayid_checksums(section)
        else:
            rows = [row.wire for row in displayid_records(original)] if original else []
            revised = pack_displayid(raw, rows)
    else:
        raise ValueError("A data block list requires CTA or DisplayID")
    result = edid
    if revised != raw:
        result = replace_extension(edid, block, revised)
        if _has_audio(ext.raw for ext in result.extensions):
            result = enable_basic_audio(result)
        # Other collections still refer to the edited document's previous order.
        siblings = frozenset(ext.index for ext in edid.extensions if ext.index != block)
        if siblings:
            result = relink(edid, result, edited=block, restored=True, blocks=siblings)
            if whole and raw[0] == 2:
                result = _restore_references(edid, result, blocks=siblings, same_blocks=True)
    # Even byte-identical saved references can target different timings if
    # the base or another extension has changed since the document was saved.
    if source and (source.raw != result.raw or source_block != block):
        only = frozenset([block])
        origin = ResetOrigin.capture(source, source_block, block, whole=whole) if source_block != block else None
        result = relink(source, result, blocks=only, restored=True, origin=origin)
        result = _restore_references(source, result, blocks=only, restore_native=whole and raw[0] == 2, origin=origin)
    return result


def _convert_displayid(
    edid: EdidData, block: int, *, to_v2: bool, panel_features: int | None,
    native_pixels: list[int] | None, confirmed_native_rgbw: list[float] | None,
) -> EdidData:
    """Keep all physical timing and CTA positions. Never promote a continuation to a primary."""
    raw = edid.extension(block).raw
    if raw[:3] != bytes([0x70, 0x12 if to_v2 else 0x20, 121]) or raw[4]:
        raise ValueError("Choose a full DisplayID 1.2 or 2.0 section of the opposite version with count zero")
    if sum(e.tag == 0x70 for e in edid.extensions) != 1:
        raise ValueError("Conversion requires one DisplayID section to preserve order and primary declarations")
    section = _Section(edid.with_extension(block))
    decoded = section.edid.displayid
    if not decoded or any(child.error for child in decoded.nested_cta_records):
        raise ValueError("Repair unreadable DisplayID or embedded CTA data before converting")
    records = [_convert_timing_record(row, to_v2) for row in section.records]
    if not decoded.timings or records[0].tag == 0x81 or not decoded.timings[0].preferred:
        raise ValueError("The first DisplayID record must start with an explicitly preferred detailed timing")
    if raw[3] == 1:
        if any(value is not None for value in (panel_features, native_pixels, confirmed_native_rgbw)):
            raise ValueError("DisplayID test equipment cannot use generic display parameters")
        use = 1
    elif to_v2 and not raw[3]:
        use = 2
    else:
        raise ValueError("Cannot retain this DisplayID product type or primary use case in the other version")
    # The payload occupies exactly the same slots. Only the clock units and tags change.
    header = bytes([0x70, 0x20 if to_v2 else 0x12, 121, use, 0])
    updated = pack_displayid(header + raw[5:], (r.wire for r in records))
    reverse = (_convert_timing_record(r, not to_v2).wire for r in displayid_records(updated))
    if pack_displayid(raw, reverse) != raw:
        raise ValueError("Cannot reconstruct the original DisplayID section exactly")
    result = replace_extension(edid, block, updated)
    if use == 1:
        return result

    # A generic 2.x display needs a 21h record. An EDID sRGB flag alone
    # does not establish the panel's native primaries or white point.
    first = decoded.timings[0]
    if (not isinstance(native_pixels, list) or native_pixels != [first.h_active, first.v_active]
            or any(type(pixel) is not int for pixel in native_pixels)):
        raise ValueError("Confirm the first preferred timing's native pixel counts for the generic display")
    colors = edid.base.chromaticity
    if (not colors or not isinstance(confirmed_native_rgbw, list)
            or tuple(confirmed_native_rgbw) != astuple(colors)):
        raise ValueError("Confirm the exact base EDID RGBW coordinates as native for the generic display")
    points = list(zip(confirmed_native_rgbw[::2], confirmed_native_rgbw[1::2], strict=True))
    if any(x <= 0 or y <= 0 or x + y > 1 for x, y in points) or len(set(points)) != 4:
        raise ValueError("A complete set of valid base EDID RGBW coordinates is required")
    if type(panel_features) is not int or panel_features & ~0x87:
        raise ValueError("Specify only the scan orientation and integrated speaker status in panel_features")
    # A paste or whole-list reset can retire the implicit selection. Bind only
    # this edit to the requested block, then restore any selected CTA collection.
    configured = set_displayid_parameters(
        result.with_extension(block), create=True, h_pixel_count=native_pixels[0], v_pixel_count=native_pixels[1],
        chromaticity=confirmed_native_rgbw, feature_bits=panel_features,
    )
    return rebind(result, configured)


def _reset_type(edid: EdidData, block: int, saved: EdidData, source_block: int) -> EdidData:
    """Undo an exact carrier change with the current siblings' DTD positions."""
    original = saved.extension(source_block)
    current = edid.extension(block)
    if (isinstance(current.decoded, DisplayIdBlock) and current.raw[1] == 0x20 and current.raw[3] == 2
            and original.raw[:4] == bytes.fromhex("70 12 79 00") and current.decoded.display_params):
        # A 1.x reset must never discard unrelated panel metadata. Replaying
        # the upgrade from the saved section must reconstruct every current byte.
        params = current.decoded.display_params
        restored = replace_extension(edid, block, original.raw)
        replay = _convert_displayid(
            restored, block, to_v2=True, panel_features=params.feature_bits,
            native_pixels=[params.h_pixel_count, params.v_pixel_count], confirmed_native_rgbw=list(params.chromaticity),
        )
        if replay.raw != edid.raw:
            raise ValueError("Cannot reset this version change without losing other DisplayID edits")
        return restored
    if {current.tag, original.tag} == {2, 0x10}:
        try:
            candidate = _prepare_conversion(edid, block, "cta" if original.tag == 2 else "vtb")
        except ValueError:
            # A pasted extension can have other data. Use the full transfer checks below.
            pass
        else:
            if candidate.extension(block).raw == original.raw:
                # Never fall back to a paste if a referenced position cannot survive.
                return _reindex_conversion(edid, block, candidate)
    result = copy_extension(edid, saved.raw, source_block, index=block)
    if result.extension(block).raw != original.raw:
        raise ValueError("Cannot restore this block exactly while preserving display and shared data")
    return result


def _convert_video(
    edid: EdidData, block: int, index: int, collection: int | None, *, restricted: bool,
) -> EdidData:
    """Change a whole TV list in place. Preserve the exact SVDs and their order."""
    if collection is None and edid.extension(block).tag != 2:
        raise ValueError("Select a CTA extension or an embedded CTA collection")
    target = edid.with_extension(block) if collection is None else edid.with_cta_collection(block, collection)
    _, _, rows = selected(target)
    row = rows[integer("TV record index", index, 0, len(rows) - 1)]
    if restricted:
        if row.tag != 2:
            raise ValueError("Choose a regular TV resolution list to convert to 4:2:0 only")
        data = row.payload
    else:
        if row.tag != 7 or not row.payload.startswith(b"\x0e"):
            raise ValueError("Choose a 4:2:0-only TV resolution list to convert to regular video")
        data = row.payload[1:]
    if not 1 <= len(data) <= 30:
        raise ValueError("A 4:2:0-only list requires 1 to 30 TV resolutions")

    # Only 129-192 encode a native flag. Higher bytes are independent VICs.
    codes = {video_code(value) for value in data}
    if not codes <= CTA_MODES.keys():
        raise ValueError("Cannot convert reserved TV resolution codes")
    counts = Counter(_vics(edid) + _vics(edid, restricted=True))
    if any(counts[code] != 1 for code in codes):
        raise ValueError("Cannot convert duplicate TV resolution codes across CTA lists")
    for group in collections(edid):
        for item in group:
            if (item.tag == 3 and item.payload.startswith(OUI_HDMI)
                    and any(HDMI_VICS.get(v) in codes for v in hdmi_codes(item.payload))):
                raise ValueError("An HDMI resolution requires its matching regular TV resolution")

    before = _Claims.read(edid)
    if restricted and codes & before.half:
        raise ValueError("This list is linked to the 4:2:0 capability map")
    wire = encode_cta(7, b"\x0e" + data) if restricted else encode_cta(2, data)
    result = edit_record(edid, block, "replace", position=index, wire=wire, collection_index=collection)
    # edit_record remaps positional links in document order. Linux indexes
    # physical CTA before embedded CTA, so check both interpretations.
    after = _Claims.read(result)
    if before.stereo != after.stereo or before.drm_stereo != after.drm_stereo:
        raise ValueError("Conversion would change which TV resolutions support HDMI 3D")
    if before.drm_half != after.drm_half or (before.half ^ after.half) - codes:
        raise ValueError("Conversion would redirect the 4:2:0 capability map")
    undo = edit_record(result, block, "replace", position=index, wire=row.wire, collection_index=collection)
    if undo.raw != edid.raw:
        raise ValueError("Cannot restore the original CTA layout and linked records exactly after conversion")
    return result


def edit_list(
    edid: EdidData, group: str,
    action: Literal[
        "clear", "reset", "keep-first", "to-cta", "to-vtb", "to-displayid-1", "to-displayid-2", "to-y420", "to-video"
    ], *,
    block: int = 0, source: bytes | None = None, collection_index: int | None = None,
    index: int | None = None, source_block: int | None = None,
    panel_features: int | None = None, native_pixels: list[int] | None = None,
    confirmed_native_rgbw: list[float] | None = None,
) -> EdidData:
    """Clear, reset or convert a list, or keep the preferred base timing.

    Reset the property group with the zero-based slot of a missing monitor
    name, text serial or frequency limits descriptor in the opened original.
    The extension group converts a detailed-timing-only CTA or VTB in place.
    For a single DisplayID 1.2 section with unspecified use, to-displayid-2
    declares a generic display. Supply native_pixels [width, height] matching
    its first preferred timing, confirmed_native_rgbw matching the eight base
    EDID xy values, and panel_features (scan code 0–7 plus 128 if speakers
    are not integrated). Reset restores the exact original. Test equipment
    retains its use in either direction without panel inputs.
    The video group converts a CTA record at index to 4:2:0 only (to-y420)
    or back (to-video). Use collection_index for a CTA record inside DisplayID.
    Block is the current physical index. For a moved extension supply its original
    physical index in source_block. Otherwise use the same index in both documents.
    """
    validate_complete_edid(edid.raw)
    integer("block", block, 0, len(edid.extensions))
    convert_video = action in ("to-y420", "to-video")
    convert_displayid = action in ("to-displayid-1", "to-displayid-2")
    if not isinstance(group, str) or (
        not (convert_video or convert_displayid) and action not in ("clear", "reset", "keep-first", "to-cta", "to-vtb")
    ):
        raise ValueError("Select a list and a valid action")
    if not convert_displayid and any(v is not None for v in (panel_features, native_pixels, confirmed_native_rgbw)):
        raise ValueError("Panel inputs require a DisplayID version conversion")
    if collection_index is not None and not convert_video:
        raise ValueError("collection_index requires a TV resolution list conversion")
    if action == "keep-first" and (group != "detailed" or block):
        raise ValueError("Keep-first only applies to base detailed resolutions")
    if (source is not None) != (action == "reset"):
        raise ValueError("Supply a saved EDID only when resetting a list")
    if index is not None and not convert_video:
        if group not in ("detailed", "property") or action != "reset":
            raise ValueError("Only a timing or property reset or TV list conversion accepts an index")
        integer("index", index, 0, 3 if group == "property" else 255)
    if source_block is not None:
        if (action != "reset" or not block
                or group not in ("extension", "records", "detailed", "standard", "cvt")):
            raise ValueError("source_block requires a reset targeting one extension")
        integer("source_block", source_block, 1, 255)
    else:
        source_block = block
    saved = None
    if source is not None:
        if not isinstance(source, bytes):
            raise ValueError("The saved source must be a complete binary EDID")
        validate_complete_edid(source)
        saved = parse_edid(source)
        if saved.raw[18:20] != edid.raw[18:20]:
            raise ValueError("The saved EDID revision differs from the current one")
    if group == "property":
        if saved is None or block or index is None:
            raise ValueError("Choose one original base descriptor slot to restore")
        result = _restore_property(edid, saved, index)
    elif convert_video:
        if group != "video" or not block or index is None:
            raise ValueError("Conversion must target one TV resolution list by block and record index")
        result = _convert_video(edid, block, index, collection_index, restricted=action == "to-y420")
    elif convert_displayid:
        if group != "extension" or not block:
            raise ValueError("Conversion must target one extension")
        result = _convert_displayid(
            edid, block, to_v2=action == "to-displayid-2", panel_features=panel_features,
            native_pixels=native_pixels, confirmed_native_rgbw=confirmed_native_rgbw,
        )
    elif action in ("to-cta", "to-vtb"):
        if group != "extension" or not block:
            raise ValueError("Conversion must target one extension")
        candidate = _prepare_conversion(edid, block, action[3:])
        result = _reindex_conversion(edid, block, candidate)
    elif saved is not None and block and saved.extension(source_block).raw[:2] != edid.extension(block).raw[:2]:
        if group != "extension":
            raise ValueError("Extension type or revision differs. Reset the whole block instead.")
        result = _reset_type(edid, block, saved, source_block)
    elif group == "detailed":
        result = _detailed(edid, block, saved, source_block, action == "keep-first", index)
    elif group == "extensions" and not block:
        result = _extensions(edid, saved)
    elif not block:
        result = _base(edid, group, saved)
    elif group in ("records", "extension"):
        result = _records(edid, block, saved, source_block, whole=group == "extension")
    elif edid.extension(block).tag == 0x10 and group in ("standard", "cvt"):
        section = 2 if group == "standard" else 1
        vtb_rows = vtb_sections(saved.extension(source_block).raw)[section] if saved else ()
        result = write_vtb(edid, block, section, vtb_rows)
    else:
        raise ValueError(f"List {group!r} is not available in extension {block}")
    validate_complete_edid(result.raw)
    if group in ("standard", "extension", "extensions"):
        validate_vtb_links(result)
    return result
