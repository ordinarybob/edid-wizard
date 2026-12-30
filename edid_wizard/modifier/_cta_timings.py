"""CTA-861-I §7.5.17 DisplayID video timing blocks, Tables 108–118."""

from __future__ import annotations

from ..layout import collections, encode_cta
from ..modes import DMT_MODES, DMT_STANDARD_CODES
from ..parser.displayid import displayid_code
from ..parser.models import EdidData
from ..signals import displayid_aspect_code, displayid_signals, displayid_slots
from ._common import CTA_TAG_NAMES, format_choices
from ._cta_records import find_record, preceding_groups, selected, write_record, write_records
from ._cta_video import _type8_code, remap_vtdb_references, vtdb_count
from ._descriptors import boolean, integer
from ._displayid_formula import type10_descriptor
from .base import _apply_bit
from .displayid import _blank, _detailed, _dmt_pairs

_REVISIONS = {0x22: 2, 0x23: 1, 0x2A: 0}


def _read(
    edid: EdidData, tag: int, index: int | None, create: bool,
) -> tuple[int | None, int, list[bytes]]:
    if boolean("create", create) and index is not None:
        raise ValueError("Choose a record_index to edit, or create a new block")
    match = None if create else find_record(edid, 7, bytes([tag]), index)
    if not match:
        return None, _REVISIONS[tag], []
    number, record = match
    data = record.payload
    mask = {0x22: 8, 0x23: 40, 0x2A: 16}[tag]
    if len(data) < 2:
        raise ValueError(
            f"CTA timing block at record_index {number} is too short ({len(data)} bytes, need at least 2)"
        )
    if data[1] & ~mask != _REVISIONS[tag]:
        raise ValueError(
            f"Unsupported revision or flags in CTA timing block at record_index {number} "
            f"(got 0x{data[1]:02X}, expected revision {_REVISIONS[tag]} with allowed flag mask 0x{mask:02X})"
        )
    return number, data[1], list(displayid_slots(tag, data[1], data[2:]))


def _type8_first(edid: EdidData) -> int | None:
    for group in collections(edid):
        for row in group:
            if row.tag == 7 and row.payload[0] == 0x23:
                return _type8_code(row.payload)
    return None


def _write(
    edid: EdidData, number: int | None, tag: int, flags: int, items: list[bytes],
    old_count: int, order: list[int | None],
) -> EdidData:
    """order[new local slot] identifies the old slot, or None for an insertion/copy."""
    if tag == 0x2A and len(items) > 4:
        raise ValueError("At most four descriptors fit in one CTA Type X data block")
    data = b"".join(items)
    # CTA-861.7 amendment to §7.5.17.2, Table 110. Type VIII can use
    # all 29 remaining bytes after the extended tag and flags.
    limit = 29 if tag == 0x23 else 28
    if len(data) > limit:
        raise ValueError(f"A CTA timing block allows at most {limit} timing bytes")
    if items:
        tuple(displayid_signals(tag, flags, data))
    payload = bytes([tag, flags]) + data if items else None
    result = write_record(edid, number, 7, payload)
    # Two identical Type X descriptors can trade places without changing
    # the record bytes. Explicit moves still carry their own references.
    same_order = order == list(range(old_count))
    if result is edid and (tag == 0x23 or same_order):
        return result
    total = sum(vtdb_count(group) for group in collections(edid))
    positions: list[int | None] = list(range(total))
    if tag == 0x23:
        old = _type8_first(edid)
        if old is not None and old != _type8_first(result):
            return remap_vtdb_references(result, positions, drop_type8=True)
        return result
    if same_order:
        return result
    index, _, rows = selected(edid)
    start = sum(
        vtdb_count(group) for group in preceding_groups(edid, index)
    ) + vtdb_count(rows[:number])
    sequence: list[int | None] = list(range(total))
    sequence[start:start + old_count] = [start + old if old is not None else None for old in order]
    positions = [None] * total
    for new, old in enumerate(sequence):
        if old is not None:
            positions[old] = new
    return remap_vtdb_references(result, positions)


def set_cta_type7(
    edid: EdidData, *, record_index: int | None = None, create: bool = False,
    pixel_clock_khz: int | None = None,
    h_active: int | None = None, h_blank: int | None = None,
    h_front_porch: int | None = None, h_sync_width: int | None = None, h_sync_positive: bool | None = None,
    v_active: int | None = None, v_blank: int | None = None,
    v_front_porch: int | None = None, v_sync_width: int | None = None, v_sync_positive: bool | None = None,
    interlaced: bool = False, ycbcr420: bool | None = None, dsc_passthrough: bool | None = None,
    stereo: int | None = None, aspect_code: int | None = None,
    h_blanking: int | None = None, v_blanking: int | None = None,
    allow_unassigned: bool = False,
) -> EdidData:
    """Edit one progressive Type VII detailed timing, or create a new high-precision timing."""
    manual = boolean("allow_unassigned", allow_unassigned)
    if boolean("interlaced", interlaced):
        raise ValueError("CTA Type VII detailed timings must be progressive")
    number, flags, items = _read(edid, 0x22, record_index, create)
    if items and items[0][3] & 0x10:
        raise ValueError("CTA Type VII requires progressive timing. Repair this interlaced record with the raw editor.")
    if dsc_passthrough is True and not manual:
        raise ValueError(
            "CTA Type VII reserves the DisplayID DSC pass-through flag (CTA-861.7 requires flags byte 0x02). "
            "Pass allow_unassigned=True for an offline draft, or dsc_passthrough=False to clear an inherited bit."
        )
    flags = _apply_bit(flags, 8, dsc_passthrough)
    hb, vb = _blank("h_blank", h_blank, h_blanking), _blank("v_blank", v_blank, v_blanking)
    if not items:
        required = (
            pixel_clock_khz, h_active, hb, h_front_porch, h_sync_width, v_active, vb, v_front_porch, v_sync_width,
        )
        if any(value is None for value in required):
            raise ValueError("New CTA Type VII timings need a clock, active size, blanking, porches and sync widths")
        if h_sync_positive is None:
            h_sync_positive = True
        if v_sync_positive is None:
            v_sync_positive = True
    raw = items[0] if items else bytes(20)
    if aspect_code is None and (not items or h_active is not None or v_active is not None):
        w = int.from_bytes(raw[4:6], "little") + 1 if h_active is None else integer("h_active", h_active, 1, 65536)
        h = int.from_bytes(raw[12:14], "little") + 1 if v_active is None else integer("v_active", v_active, 1, 65536)
        if not items or w - 1 != int.from_bytes(raw[4:6], "little") or h - 1 != int.from_bytes(raw[12:14], "little"):
            aspect_code = displayid_aspect_code(w, h)
    updated = _detailed(
        raw, type7=True, flags=flags, pixel_clock_khz=pixel_clock_khz,
        h_active=h_active, h_blank=hb, h_front_porch=h_front_porch, h_sync_width=h_sync_width,
        h_sync_positive=h_sync_positive, v_active=v_active, v_blank=vb, v_front_porch=v_front_porch,
        v_sync_width=v_sync_width, v_sync_positive=v_sync_positive, interlaced=False,
        preferred=None, ycbcr420=ycbcr420, stereo=stereo, aspect_code=aspect_code,
    )
    return _write(edid, number, 0x22, flags, [updated], len(items), [0 if items else None])


def set_cta_type8(
    edid: EdidData, codes: list[int], *, wide: bool | None = None, ycbcr420: bool | None = None,
    record_index: int | None = None, create: bool = False,
) -> EdidData:
    """Set DMT IDs, using assigned VESA Standard Timing pairs when wide is selected."""
    number, flags, previous = _read(edid, 0x23, record_index, create)
    flags = _apply_bit(_apply_bit(flags, 8, wide), 32, ycbcr420)
    if not isinstance(codes, (list, tuple)):
        raise ValueError("Expected a list of VESA DMT timing codes")
    invalid = [c for c in codes if type(c) is not int or c not in DMT_MODES]
    if invalid:
        raise ValueError(f"Unknown VESA DMT timing code(s): {format_choices(invalid)}")
    if len(codes) != len(set(codes)):
        dupes = sorted({c for c in codes if codes.count(c) > 1})
        raise ValueError(f"Duplicate DMT code in CTA Type VIII block: {format_choices(dupes)}")
    if flags & 8:
        saved = {displayid_code(0x23, 8, item): item for item in previous if len(item) == 2}
        missing = [c for c in codes if c not in saved and c not in DMT_STANDARD_CODES]
        if missing:
            labels = format_choices(
                f"DMT {c} ({DMT_MODES[c].width}x{DMT_MODES[c].height}@{DMT_MODES[c].refresh_hz:g} Hz)"
                for c in missing
            )
            raise ValueError(
                f"The following DMT mode(s) have no two-byte Standard Timing code: {labels}. "
                "Use wide=False (1-byte timing codes) or keep those modes in a separate 1-byte sibling list."
            )
        items = _dmt_pairs(codes, previous)
    else:
        items = [bytes([code]) for code in codes]
    return _write(edid, number, 0x23, flags, items, len(previous), [])


def set_cta_type10(
    edid: EdidData, *, width: int | None = None, height: int | None = None, refresh_hz: int | None = None,
    method: str | None = None, h_blank: int | None = None, min_vblank_us: int | None = None,
    early_vsync: bool | None = None, video_optimized: bool | None = None, ycbcr420: bool | None = None,
    stereo: int | None = None, record_index: int | None = None, index: int | None = None, create: bool = False,
) -> EdidData:
    """Edit a CVT descriptor by local index, or append one. create forces a separate Type X record."""
    number, flags, items = _read(edid, 0x2A, record_index, create)
    count = len(items)
    order: list[int | None] = list(range(count))
    if index is None:
        if width is None or height is None or refresh_hz is None:
            raise ValueError("New Type X timings require width, height and refresh_hz")
        index = count
        items.append(b"\x03" + bytes(5))
        order.append(None)
    else:
        integer("index", index, 0, count - 1)
    items[index] = type10_descriptor(
        items[index], width=width, height=height, refresh_hz=refresh_hz, method=method,
        h_blank=h_blank, min_vblank_us=min_vblank_us, early_vsync=early_vsync,
        video_optimized=video_optimized, ycbcr420=ycbcr420, stereo=stereo, cta=True,
    )
    size = max(map(len, items))
    flags = (size - 6) << 4
    return _write(edid, number, 0x2A, flags, [x.ljust(size, b"\0") for x in items], count, order)


def _timing_record(edid: EdidData, record_index: int) -> tuple[int, int, list[bytes]]:
    _, _, records = selected(edid)
    row = records[integer("record_index", record_index, 0, len(records) - 1)]
    if row.tag != 7 or row.payload[0] not in _REVISIONS:
        found = (
            f"extended tag 0x{row.payload[0]:02X}"
            if row.tag == 7 and row.payload
            else CTA_TAG_NAMES.get(row.tag, f"tag {row.tag}")
        )
        raise ValueError(
            f"record_index {record_index} is {found}; select a CTA Type VII (0x22), VIII (0x23), or X (0x2A) "
            "timing record"
        )
    tag = row.payload[0]
    _, flags, items = _read(edid, tag, record_index, False)
    return tag, flags, items


def remove_cta_timing(edid: EdidData, record_index: int, index: int = 0) -> EdidData:
    """Remove a local Type VII, VIII or X descriptor and repair preference references."""
    tag, flags, items = _timing_record(edid, record_index)
    count = len(items)
    order: list[int | None] = list(range(count))
    del items[integer("index", index, 0, count - 1)], order[index]
    return _write(edid, record_index, tag, flags, items, count, order)


def move_cta_timing(edid: EdidData, record_index: int, index: int, destination: int, *, copy: bool = False) -> EdidData:
    """Move a CTA timing within its list or copy a Type X descriptor within its record."""
    tag, flags, items = _timing_record(edid, record_index)
    count = len(items)
    integer("index", index, 0, count - 1)
    integer("destination", destination, 0, count - 1 + int(boolean("copy", copy)))
    if copy and tag == 0x22:
        index_ext, _, rows = selected(edid)
        start = sum(vtdb_count(group) for group in preceding_groups(edid, index_ext)) + vtdb_count(rows[:record_index])
        total = sum(vtdb_count(group) for group in collections(edid))
        insert_at = start + destination
        positions: list[int | None] = [i + int(i >= insert_at) for i in range(total)]
        records = [r.wire for r in rows]
        records.insert(record_index + destination, encode_cta(7, bytes([0x22, flags]) + items[index]))
        result = write_records(edid, records)
        return remap_vtdb_references(result, positions)
    # Editor policy mirrors set_cta_type8. Separate records may repeat a DMT.
    if copy and tag == 0x23:
        raise ValueError("Duplicate DMT code in CTA Type VIII block. Copy the full record instead.")
    order: list[int | None] = list(range(count))
    items.insert(destination, items[index] if copy else items.pop(index))
    order.insert(destination, None if copy else order.pop(index))
    return _write(edid, record_index, tag, flags, items, count, order)
