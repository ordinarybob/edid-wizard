"""Restore, clear or convert one list without disturbing other lists."""

from __future__ import annotations

from collections import Counter
from dataclasses import astuple, replace
from typing import Literal

from .._capabilities import _Claims
from .._invariants import validate_complete_edid
from ..layout import (
    Record,
    checksum_block,
    collections,
    cta_collection,
    cta_descriptors,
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
from ..parser import OUI_HDMI, DisplayIdBlock, EdidData, Extension, parse_edid
from ..parser.displayid import (
    _NATIVE_DEPTHS,
    _PRODUCT_TYPES,
    displayid_record_label,
    displayid_version_issue,
    validate_displayid_record,
)
from ..signals import HDMI_VICS, hdmi_codes, video_code
from . import dtd
from ._common import format_choices, format_vic, rebind, rebind_replacement, rebuild_base_edid, replace_extension
from ._cta_records import enable_basic_audio, selected
from ._cta_video import _vics
from ._descriptors import (
    DUMMY,
    base_slots,
    boolean,
    integer,
    is_padding,
    is_timing,
    matching_slots,
    replace_descriptors,
    validate_vtb_links,
    write_slots,
    write_vtb,
)
from ._displayid_section import _Section
from ._positions import ResetOrigin, relink, restored_positions
from .base import _cru_established
from .blocks import (
    EXTENSION_KINDS,
    _exchange_extensions,
    _has_audio,
    _new_block,
    _prepare_conversion,
    _reindex_conversion,
    edit_record,
    paste_block,
)
from .displayid import _convert_timing_record, _recalculate_displayid_checksums, set_displayid_parameters
from .transfer import _check_links, _paste_checked, _remap_retained_timings, copy_extension

_BASE_LISTS = {"additional": 0xFA, "established-iii": 0xF7, "cvt": 0xF8}


def _base(edid: EdidData, group: str, source: EdidData | None) -> EdidData:
    raw = bytearray(edid.base.raw)
    if group == "identity":
        if source is None:
            raise ValueError("The manufacturer and product ID can be reset but not cleared")
        raw[8:12] = source.base.raw[8:12]
    elif group == "established-cru":
        raw[35:38] = _cru_established(source.base.raw) if source else bytes(3)
    elif group == "established-bytes":
        if source is None:
            raise ValueError("Restoring all three established timing bytes requires the original EDID")
        raw[35:38] = source.base.raw[35:38]
    elif group == "established":
        defined = source.base.raw[35:38] if source else bytes(3)
        raw[35:38] = defined[:2] + bytes([defined[2] & 128 | raw[37] & 127])
    elif group in ("standard", "combined"):
        raw[38:54] = source.base.raw[38:54] if source else b"\x01\x01" * 8
        if group == "combined":
            if edid.base.edid_revision < 2:
                raise ValueError("Additional standard timing descriptors require EDID 1.2 or later")
            current = base_slots(edid.base.raw)
            saved = base_slots(source.base.raw) if source else []
            for i in matching_slots(current, 0xFA, multiple=True):
                current[i] = saved[i] if saved and is_padding(saved[i]) else DUMMY
            for i in matching_slots(saved, 0xFA, multiple=True):
                if not is_padding(current[i]):
                    raise ValueError(f"Free descriptor slot {i + 1} to restore the original standard timings")
                current[i] = saved[i]
            raw[54:126] = b"".join(current)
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
    *, allow_empty_base: bool,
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
    if allow_empty_base:
        # Only a reviewed base-list clear can omit the required first timing.
        # Keep non-timing descriptors in their slots and remap CTA links below.
        slots = [DUMMY if is_timing(r) else r for r in base_slots(edid.base.raw)]
        result = write_slots(edid, slots)
    else:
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
    if whole and source and raw[0] == 2 and raw[1] < 3:
        return _reset_type(edid, block, source, source_block)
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


_DID_1X_PRODUCT_TO_2X: dict[int, int] = {
    0: 2,  # Unspecified -> Generic display
    1: 1,  # Test equipment -> Test equipment
    2: 2,  # Display panel -> Generic display
    3: 2,  # Standalone display -> Generic display
    4: 3,  # Television receiver -> Television
    6: 4,  # Direct drive monitor -> Desktop productivity
}


def _pack_rgbw_12bit(rgbw: list[float]) -> bytes:
    out = bytearray(12)
    coords = [int(round(v * 4096)) for v in rgbw]
    for i in range(4):
        pair = coords[2 * i] | (coords[2 * i + 1] << 12)
        out[3 * i:3 * i + 3] = pair.to_bytes(3, "little")
    return bytes(out)


def _convert_1x_record_to_2x(
    record: Record, *, rgbw: list[float] | None,
) -> Record:
    """Map common DisplayID 1.x metadata records to 2.x equivalents when safe."""
    flags = record.revision or 0
    if flags != 0 and record.tag in (0x00, 0x01, 0x09, 0x0F, 0x12):
        raise ValueError(
            f"Cannot convert {displayid_record_label(record.tag)} (tag 0x{record.tag:02X}) "
            f"with flags 0x{flags:02X}"
        )
    data = record.payload
    if record.tag == 0x00:
        if len(data) < 12 or 12 + data[11] > len(data):
            raise ValueError("Truncated DisplayID 1.x Product identification record (tag 0x00)")
        week, year = data[9], data[10]
        if week != 255 and week > 52:
            raise ValueError(
                f"DisplayID 1.x manufacture week {week} exceeds DisplayID 2.x maximum of 52 (or 255 for model year)"
            )
        if (0 < year < 15) or (week == 255 and not year):
            raise ValueError(
                f"DisplayID 1.x year {2000 + year} cannot convert to DisplayID 2.x (requires 2015–2255, or 0 unused)"
            )
        if not data[12:12 + data[11]].isascii():
            raise ValueError("DisplayID 1.x product name must be ASCII to convert to DisplayID 2.x")
        return replace(record, tag=0x20, revision=0, payload=data)
    if record.tag == 0x01:
        if len(data) != 12:
            raise ValueError(f"Invalid DisplayID 1.x Display parameters length ({len(data)} bytes; expected 12)")
        if data[8] & 16:
            raise ValueError("DisplayID 1.x feature bits use reserved DisplayID 2.x luminance mode bit 4")
        depth_bpc = (data[11] & 15) + 1
        if depth_bpc not in _NATIVE_DEPTHS:
            raise ValueError(
                f"DisplayID 1.x native color depth {depth_bpc} bpc has no DisplayID 2.x code "
                f"(supported: {format_choices(_NATIVE_DEPTHS[1:])} bpc)"
            )
        if rgbw is None:
            raise ValueError("Converting DisplayID 1.x Display parameters (0x01) requires confirmed base RGBW")
        payload = (
            data[0:8] + bytes([data[8]]) + _pack_rgbw_12bit(rgbw)
            + b"\x00\x80" * 3 + bytes([_NATIVE_DEPTHS.index(depth_bpc), data[9]])
        )
        return replace(record, tag=0x21, revision=0, payload=payload)
    if record.tag == 0x09:
        if len(data) != 15:
            raise ValueError(f"Invalid DisplayID 1.x Timing range length ({len(data)} bytes; expected 15)")
        if any(data[6:10]) or any(data[12:15]):
            raise ValueError(
                "DisplayID 1.x Timing range (0x09) carries static horizontal limits or flags "
                "that cannot convert losslessly to DisplayID 2.x Dynamic Range (0x25)"
            )
        min_clk = (int.from_bytes(data[0:3], "little") + 1) * 10
        max_clk = (int.from_bytes(data[3:6], "little") + 1) * 10
        if max_clk > (1 << 24):
            raise ValueError(
                f"DisplayID 1.x timing range max clock {max_clk} kHz exceeds DisplayID 2.x limit of 16777216 kHz"
            )
        payload = (
            (min_clk - 1).to_bytes(3, "little") + (max_clk - 1).to_bytes(3, "little")
            + bytes([data[10], data[11], 0])
        )
        return replace(record, tag=0x25, revision=0, payload=payload)
    if record.tag == 0x0F:
        if len(data) != 10:
            raise ValueError(f"Invalid DisplayID 1.x Display interface length ({len(data)} bytes; expected 10)")
        if any(data[0:2]) or any(data[5:10]):
            raise ValueError(
                "DisplayID 1.x Display interface (0x0F) carries interface, content-protection, or "
                "spread-spectrum fields that have no DisplayID 2.x Interface features (0x26) equivalent"
            )
        payload = bytes([data[2] & 0x3F, data[3] & 0x3F, data[4] & 0x1F]) + bytes(6)
        return replace(record, tag=0x26, revision=0, payload=payload)
    if record.tag == 0x12:
        converted = replace(record, tag=0x28, revision=0, payload=data)
        validate_displayid_record(converted, content=True)
        return converted
    return _convert_timing_record(record, True)


def _check_confirmed_rgbw(edid: EdidData, confirmed_native_rgbw: list[float] | None) -> list[float]:
    colors = edid.base.chromaticity
    if not colors:
        raise ValueError("A complete set of valid base EDID RGBW coordinates is required")
    expected_rgbw = list(astuple(colors))
    if not isinstance(confirmed_native_rgbw, list) or tuple(confirmed_native_rgbw) != astuple(colors):
        raise ValueError(
            f"Confirm the exact base EDID RGBW coordinates as native for the generic display. "
            f"Expected confirmed_native_rgbw={expected_rgbw!r} (got {confirmed_native_rgbw!r})."
        )
    points = list(zip(confirmed_native_rgbw[::2], confirmed_native_rgbw[1::2], strict=True))
    if any(x <= 0 or y <= 0 or x + y > 1 for x, y in points) or len(set(points)) != 4:
        raise ValueError(
            f"A complete set of valid base EDID RGBW coordinates is required (got {confirmed_native_rgbw!r})"
        )
    return confirmed_native_rgbw


def _convert_displayid(
    edid: EdidData, block: int, *, to_v2: bool, panel_features: int | None,
    native_pixels: list[int] | None, confirmed_native_rgbw: list[float] | None,
) -> EdidData:
    """Keep all physical timing and CTA positions. Never promote a continuation to a primary."""
    raw = edid.extension(block).raw
    expected_version = 0x12 if to_v2 else 0x20
    if raw[0] != 0x70 or raw[1] != expected_version or raw[2] != 121 or raw[4]:
        raise ValueError(
            f"Choose a full DisplayID {'1.2' if to_v2 else '2.0'} section (extension {block}) "
            "of the opposite version with count zero"
        )
    if sum(e.tag == 0x70 for e in edid.extensions) != 1:
        did_indices = [e.index for e in edid.extensions if e.tag == 0x70]
        raise ValueError(
            f"Conversion requires one DisplayID section to preserve order and primary declarations "
            f"(found extensions {format_choices(did_indices)})"
        )
    section = _Section(edid.with_extension(block))
    decoded = section.edid.displayid
    if not decoded or any(child.error for child in decoded.nested_cta_records):
        raise ValueError(
            f"Repair unreadable DisplayID or embedded CTA data in extension {block} before converting"
        )
    records = None if to_v2 else [_convert_timing_record(row, False) for row in section.records]
    if not decoded.timings or section.records[0].tag == 0x81 or not decoded.timings[0].preferred:
        raise ValueError("The first DisplayID record must start with an explicitly preferred detailed timing")
    if to_v2:
        if raw[3] not in _DID_1X_PRODUCT_TO_2X:
            types_1x = _PRODUCT_TYPES[1]
            current_name = types_1x[raw[3] - 1] if 1 <= raw[3] <= len(types_1x) else f"code {raw[3]}"
            raise ValueError(
                f"Cannot retain DisplayID 1.x product type {current_name} ({raw[3]}) in DisplayID 2.x"
            )
        use = _DID_1X_PRODUCT_TO_2X[raw[3]]
    elif raw[3] == 1:
        use = 1
    else:
        types_2x = _PRODUCT_TYPES[2]
        current_name = types_2x[raw[3] - 1] if 1 <= raw[3] <= len(types_2x) else f"code {raw[3]}"
        raise ValueError(
            f"Cannot retain DisplayID 2.x primary use case {current_name} ({raw[3]}) in DisplayID 1.x"
        )
    if raw[3] == 1 and any(value is not None for value in (panel_features, native_pixels, confirmed_native_rgbw)):
        raise ValueError("DisplayID test equipment cannot use generic display parameters")

    has_1x_params = to_v2 and any(r.tag == 0x01 for r in section.records)
    if to_v2 and raw[3] == 1 and has_1x_params:
        raise ValueError("DisplayID test equipment cannot convert a 0x01 Display parameters record to DisplayID 2.x")
    validated_rgbw: list[float] | None = None
    if has_1x_params:
        validated_rgbw = _check_confirmed_rgbw(edid, confirmed_native_rgbw)
    if to_v2:
        records = [_convert_1x_record_to_2x(row, rgbw=validated_rgbw) for row in section.records]
    assert records is not None

    strict_reversible = all(row.tag in (3, 0x22, 0x81) for row in section.records)
    header = bytes([0x70, 0x20 if to_v2 else 0x12, 121, use, 0])
    updated = pack_displayid(header + raw[5:], (r.wire for r in records))
    if strict_reversible:
        reverse = (_convert_timing_record(r, not to_v2).wire for r in displayid_records(updated))
        if pack_displayid(raw, reverse) != raw:
            raise ValueError("Cannot reconstruct the original DisplayID section exactly")
    else:
        for r in displayid_records(updated):
            validate_displayid_record(r, content=True)
    result = replace_extension(edid, block, updated)
    if use == 1 or has_1x_params:
        return result

    # A generic 2.x display needs a 21h record. An EDID sRGB flag alone
    # does not establish the panel's native primaries or white point.
    first = decoded.timings[0]
    expected_pixels = [first.h_active, first.v_active]
    if (not isinstance(native_pixels, list) or native_pixels != expected_pixels
            or any(type(pixel) is not int for pixel in native_pixels)):
        raise ValueError(
            f"Confirm the first preferred timing's native pixel counts for the generic display. "
            f"Expected native_pixels={expected_pixels!r} (got {native_pixels!r})."
        )
    validated_rgbw = _check_confirmed_rgbw(edid, confirmed_native_rgbw)
    if type(panel_features) is not int or panel_features & ~0x87:
        raise ValueError(
            "Specify only the scan orientation (0–7) and integrated speaker bit (+128 if not integrated) "
            f"in panel_features (valid: 0–7 or 128–135; got {panel_features!r})."
        )
    # A paste or whole-list reset can retire the implicit selection. Bind only
    # this edit to the requested block, then restore any selected CTA collection.
    configured = set_displayid_parameters(
        result.with_extension(block), create=True, h_pixel_count=native_pixels[0], v_pixel_count=native_pixels[1],
        chromaticity=validated_rgbw, feature_bits=panel_features,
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
    allow_unassigned: bool, allow_repeats: bool,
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
    local = Counter(map(video_code, data))
    codes = set(local)
    if not allow_unassigned and not codes <= CTA_MODES.keys():
        bad_vics = format_choices(sorted(codes - CTA_MODES.keys()))
        raise ValueError(
            f"To convert reserved TV resolution codes ({bad_vics}) in extension {block}, "
            "allow unassigned codes in an offline draft"
        )
    if not allow_repeats and len(codes) != len(data):
        dups = format_choices(sorted(c for c, n in local.items() if n > 1))
        raise ValueError(
            f"To convert duplicate TV resolution codes ({dups}) in extension {block}, "
            "allow repeated codes in an offline draft"
        )
    # All occurrences must move together. A sibling would leave the same VIC in both encodings.
    counts = Counter(_vics(edid) + _vics(edid, restricted=True))
    shared_dups = sorted(c for c in codes if counts[c] != local[c])
    if shared_dups:
        labels = format_choices(format_vic(c) for c in shared_dups)
        raise ValueError(
            f"Cannot convert duplicate TV resolution codes across CTA lists ({labels})"
        )
    for group in collections(edid):
        for item in group:
            if item.tag == 3 and item.payload.startswith(OUI_HDMI):
                conflicts = sorted(
                    alias for v in hdmi_codes(item.payload)
                    if (alias := HDMI_VICS.get(v)) in codes
                )
                if conflicts:
                    labels = format_choices(format_vic(c) for c in conflicts)
                    raise ValueError(
                        f"An HDMI resolution requires its matching regular TV resolution ({labels})"
                    )

    before = _Claims.read(edid)
    if restricted and codes & before.half:
        linked = format_choices(format_vic(c) for c in sorted(codes & before.half))
        raise ValueError(
            f"This list in extension {block} is linked to the 4:2:0 capability map ({linked})"
        )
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
    if not _semantic_video_roundtrip(edid, undo, block, collection) or _Claims.read(undo) != before:
        raise ValueError("Cannot restore the original CTA layout and linked records exactly after conversion")
    return result


def _semantic_video_roundtrip(edid: EdidData, undo: EdidData, block: int, collection: int | None) -> bool:
    """Compare semantic CTA records, DTDs, and flags while ignoring stripped zero padding."""
    if undo.raw[:128] != edid.raw[:128] or len(undo.extensions) != len(edid.extensions):
        return False
    for ext in edid.extensions:
        other = undo.extension(ext.index).raw
        if ext.index != block:
            if other != ext.raw:
                return False
            continue
        if collection is None:
            if other[:2] != ext.raw[:2] or other[3] != ext.raw[3]:
                return False
            if tuple(r.wire for r in cta_records(other)) != tuple(r.wire for r in cta_records(ext.raw)):
                return False
            if cta_descriptors(other) != cta_descriptors(ext.raw):
                return False
        else:
            if other[:2] != ext.raw[:2] or other[3:5] != ext.raw[3:5]:
                return False
            orig_recs = displayid_records(ext.raw)
            undo_recs = displayid_records(other)
            if len(orig_recs) != len(undo_recs):
                return False
            for i, (orig_r, undo_r) in enumerate(zip(orig_recs, undo_recs, strict=True)):
                if i != collection:
                    if orig_r.wire != undo_r.wire:
                        return False
                    continue
                if orig_r.tag != undo_r.tag or orig_r.revision != undo_r.revision:
                    return False
                orig_children = tuple(r.wire for r in cta_collection(orig_r.payload, 0, len(orig_r.payload)))
                undo_children = tuple(r.wire for r in cta_collection(undo_r.payload, 0, len(undo_r.payload)))
                if orig_children != undo_children:
                    return False
    return True


def _restore_hdmi(
    edid: EdidData, block: int, saved: EdidData, source_block: int, collection: int | None,
) -> EdidData:
    """Replay only original HDMI VIC bytes, including unusual imported lists."""
    from ..validation import validated_document
    from . import hdmi

    def select(doc: EdidData, owner: int, *, original: bool = False) -> EdidData:
        ext = doc.extension(owner)
        if ext.error or ext.tag != (2 if collection is None else 0x70):
            raise ValueError("Choose a readable CTA or embedded CTA collection for HDMI reset")
        count = sum(r.tag == 3 and r.payload.startswith(OUI_HDMI)
                    for rows in record_groups(ext.raw) for r in rows)
        if count != 1:
            raise ValueError("HDMI reset requires exactly one HDMI record in each extension")
        if collection is None:
            return doc.with_extension(owner)
        position = collection
        if original:
            # A sibling edit can shift the sole 81h record. Never infer a
            # different saved position when either section has multiple collections.
            slots = [i for i, row in enumerate(displayid_records(ext.raw)) if row.tag == 0x81]
            current = displayid_records(edid.extension(block).raw)
            if len(slots) == 1 and sum(row.tag == 0x81 for row in current) == 1:
                position = slots[0]
        return doc.with_cta_collection(owner, position)

    if edid.extension(block).raw[:2] != saved.extension(source_block).raw[:2]:
        raise ValueError("The HDMI extensions must have the same type and revision")
    target = select(edid, block)
    _, original = hdmi._legacy(select(saved, source_block, original=True), None)
    index, active = hdmi._legacy(target, None)
    result = hdmi._replace(target, index, hdmi._videos(bytes(active), vics=hdmi_codes(bytes(original))))
    # The current document must still provide every assigned code's CTA alias.
    validated_document(result.raw, draft=True)
    return result


def _check_replaceable(ext: Extension) -> None:
    if (ext.error or ext.tag not in (2, 0x10, 0x70) or ext.tag == 2 and ext.raw[1] not in (1, 2, 3)
            or ext.tag == 0x70 and displayid_version_issue(ext.raw[1])):
        raise ValueError("Choose a readable CTA, VTB or DisplayID block to replace")
    if cta_extension_override(ext.raw) is not None:
        raise ValueError("Disable the extension count override before replacing the first CTA")


def _replace_block(edid: EdidData, block: int, kind: str, *, keep_shared: bool) -> EdidData:
    """Keep only the selected shared list, preserving the targets of every surviving link."""
    from ..validation import validated_document

    current = edid.extension(block)
    _check_replaceable(current)
    if kind == "vtb" and edid.base.edid_revision < 3:
        raise ValueError("VTB-EXT requires EDID 1.3 or newer")
    retained = [e.raw for e in edid.extensions if e.index != block]
    replacement = _new_block(kind, retained)
    timings: list[bytes] = []
    if keep_shared:
        if {current.tag, replacement[0]} == {2, 0x10}:
            timings = dtd._timings(edid, block)
            if not timings:
                raise ValueError("No detailed timings to keep in this block")
        elif current.tag == replacement[0] == 0x70 and current.raw[1] >> 4 != replacement[1] >> 4:
            # CRU changes the section version without changing record tags, clocks or units.
            # It writes a full section and does not declare a new panel use case.
            records = displayid_records(current.raw)
            if not records:
                raise ValueError("No DisplayID records to keep in this block")
            replacement = pack_displayid(replacement[:3] + bytes(2) + replacement[5:], (r.wire for r in records))
        else:
            raise ValueError("A shared list requires CTA to VTB, VTB to CTA or a DisplayID generation change")
    result = paste_block(edid, replacement, block)
    if timings:
        result = dtd._write_list(result, block, timings)
    result = _remap_retained_timings(edid, result, frozenset({block}))
    _check_links(edid, result, retained, retained=True)
    validated_document(result.raw, draft=True)
    return result


def edit_list(
    edid: EdidData, group: str,
    action: Literal[
        "clear", "reset", "keep-first", "to-cta", "to-vtb", "to-displayid-1", "to-displayid-2", "to-y420", "to-video",
        "exchange", "replace-cta", "replace-vtb", "replace-displayid-1", "replace-displayid-2",
    ], *,
    block: int = 0, source: bytes | None = None, collection_index: int | None = None,
    index: int | None = None, source_block: int | None = None,
    keep_shared: bool = False, restore_local: bool = False, allow_empty_base: bool = False,
    allow_partial_base: bool = False, allow_unassigned: bool = False, allow_repeats: bool = False,
    panel_features: int | None = None, native_pixels: list[int] | None = None,
    confirmed_native_rgbw: list[float] | None = None,
) -> EdidData:
    """Clear, reset or convert a list, or keep the preferred base timing.

    For a detailed list clear in the base block, allow_empty_base explicitly
    removes even a required preferred timing for an offline draft. Restore it
    before checked export or use on a display.
    For a VTB standard list reset, allow_partial_base restores the original
    timings as an offline draft before the eight base slots have been filled.
    The established group leaves manufacturer bits alone. The established-cru
    group clears all three bytes or restores only the original 11 CRU presets.
    Reset established-bytes to recover the original three bytes in full.
    Reset the property group with the zero-based slot of a missing monitor
    name, text serial or frequency limits descriptor in the opened original.
    The extension group converts a detailed-timing-only CTA or VTB in place.
    Its exchange action swaps block with the physical block number in index.
    Its replace-* actions start empty. Set keep_shared to retain the detailed
    list across CTA and VTB or the raw record list across DisplayID versions.
    Incompatible tags require an offline draft. On a whole-block reset after
    changing type, restore_local restores the opened original's hardware fields.
    For a single DisplayID 1.2 section with unspecified use, to-displayid-2
    declares a generic display. Supply native_pixels [width, height] matching
    its first preferred timing, confirmed_native_rgbw matching the eight base
    EDID xy values, and panel_features (scan code 0–7 plus 128 if speakers
    are not integrated). Reset restores the exact original. Test equipment
    retains its use in either direction without panel inputs.
    The video group converts a CTA record at index to 4:2:0 only (to-y420)
    or back (to-video). For an offline draft, allow_unassigned preserves
    reserved bytes and allow_repeats preserves repeats within this list.
    The hdmi group resets only the original HDMI VIC list,
    preserving the current address. Use collection_index for CTA inside DisplayID.
    Block is the current physical index. For a moved extension supply its original
    physical index in source_block. Otherwise use the same index in both documents.
    """
    validate_complete_edid(edid.raw)
    integer("block", block, 0, len(edid.extensions))
    convert_video = action in ("to-y420", "to-video")
    convert_displayid = action in ("to-displayid-1", "to-displayid-2")
    replacing = isinstance(action, str) and action.startswith("replace-") and action[8:] in EXTENSION_KINDS
    if type(keep_shared) is not bool or keep_shared and not replacing:
        raise ValueError("Keeping shared data requires a block replacement action (replace-cta/vtb/displayid)")
    if type(restore_local) is not bool or restore_local and (group != "extension" or action != "reset" or not block):
        raise ValueError("Restoring local hardware fields requires resetting a single extension")
    if not isinstance(group, str) or (
        not (convert_video or convert_displayid or replacing)
        and action not in ("clear", "reset", "keep-first", "to-cta", "to-vtb", "exchange")
    ):
        raise ValueError(f"Select a list and a valid action (got group={group!r}, action={action!r})")
    if not convert_displayid and any(v is not None for v in (panel_features, native_pixels, confirmed_native_rgbw)):
        raise ValueError("Panel inputs require a DisplayID version conversion (to-displayid-1 or to-displayid-2)")
    if collection_index is not None and not convert_video and not (group == "hdmi" and action == "reset"):
        raise ValueError("Selecting an embedded CTA collection requires a TV resolution list conversion or HDMI reset")
    for name, enabled in (("allow_unassigned", allow_unassigned), ("allow_repeats", allow_repeats)):
        if boolean(name, enabled) and not (convert_video and group == "video"):
            raise ValueError(f"{name} requires a TV resolution list conversion")
    if type(allow_partial_base) is not bool or allow_partial_base and (
        group != "standard" or action != "reset" or not block or edid.extension(block).tag != 0x10
        or len(edid.base.standard_timings) == 8
    ):
        raise ValueError("allow_partial_base requires a VTB standard timing reset and a free base slot")
    if type(allow_empty_base) is not bool or allow_empty_base and (
        group != "detailed" or action != "clear" or block or
        not (edid.base.edid_revision >= 3 or edid.base.raw[24] & 2)
    ):
        raise ValueError("allow_empty_base requires clearing base detailed resolutions with a required first timing")
    if action == "keep-first" and (group != "detailed" or block):
        raise ValueError("Keep-first only applies to base detailed resolutions")
    if (source is not None) != (action == "reset"):
        raise ValueError("Supply a saved EDID only when resetting a list")
    if action == "exchange":
        if group != "extension" or not block or index is None:
            raise ValueError("Choose two physical extensions to exchange")
        integer("index", index, 1, len(edid.extensions))
    elif index is not None and not convert_video:
        if group not in ("detailed", "property") or action != "reset":
            raise ValueError("Only a timing or property reset or TV list conversion accepts an index")
        integer("index", index, 0, 3 if group == "property" else 255)
    if source_block is not None:
        if (action != "reset" or not block
                or group not in ("extension", "records", "detailed", "standard", "cvt", "hdmi")):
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
    if action == "exchange":
        assert index is not None
        result = _exchange_extensions(edid, block, index)
    elif replacing:
        if group != "extension" or not block:
            raise ValueError("Replacement must target one extension")
        result = _replace_block(edid, block, action[8:], keep_shared=keep_shared)
    elif restore_local:
        assert saved is not None
        current = edid.extension(block)
        original = saved.extension(source_block)
        _check_replaceable(current)
        _check_replaceable(original)
        if current.raw[:2] == original.raw[:2] and not (current.tag == 2 and current.raw[1] < 3):
            raise ValueError("Use the regular block reset for an unchanged extension type")
        result = _paste_checked(edid, saved, source_block, original.raw, block, require_exact=True, restore_local=True)
    elif group == "hdmi":
        if saved is None or not block:
            raise ValueError("HDMI list reset requires the original document and one extension")
        result = _restore_hdmi(edid, block, saved, source_block, collection_index)
    elif group == "property":
        if saved is None or block or index is None:
            raise ValueError("Choose one original base descriptor slot to restore")
        result = _restore_property(edid, saved, index)
    elif convert_video:
        if group != "video" or not block or index is None:
            raise ValueError("Conversion must target one TV resolution list by block and record index")
        result = _convert_video(
            edid, block, index, collection_index, restricted=action == "to-y420",
            allow_unassigned=allow_unassigned, allow_repeats=allow_repeats,
        )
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
        result = _detailed(
            edid, block, saved, source_block, action == "keep-first", index, allow_empty_base=allow_empty_base,
        )
    elif group == "extensions" and not block:
        result = _extensions(edid, saved)
    elif not block:
        result = _base(edid, group, saved)
    elif group in ("records", "extension"):
        result = _records(edid, block, saved, source_block, whole=group == "extension")
    elif edid.extension(block).tag == 0x10 and group in ("standard", "cvt"):
        section = 2 if group == "standard" else 1
        vtb_rows = vtb_sections(saved.extension(source_block).raw)[section] if saved else ()
        if allow_partial_base and not vtb_rows:
            raise ValueError("allow_partial_base requires a nonempty VTB standard list")
        result = write_vtb(edid, block, section, vtb_rows)
    else:
        raise ValueError(f"List {group!r} is not available in extension {block}")
    validate_complete_edid(result.raw)
    if group in ("standard", "combined", "extension", "extensions"):
        # Clearing one VTB standard list does not approve or alter another pending draft.
        cleared_vtb = group == "standard" and block > 0 and not result.extension(block).raw[4]
        validate_vtb_links(result, allow_partial_base=allow_partial_base or cleared_vtb)
    return result
