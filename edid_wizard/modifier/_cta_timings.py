"""CTA-861-I §7.5.17 DisplayID video timing blocks, Tables 108–118."""

from __future__ import annotations

from ..layout import collections
from ..modes import DMT_MODES
from ..parser.models import EdidData
from ..signals import displayid_aspect_code, displayid_signals, displayid_slots
from ._cta_records import find_record, preceding_groups, selected, write_record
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
    if len(data) < 2 or data[1] & ~mask != _REVISIONS[tag]:
        raise ValueError(f"Unsupported revision or flags in CTA timing block {number}")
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
) -> EdidData:
    """Edit one progressive Type VII detailed timing, or create a new high-precision timing."""
    if boolean("interlaced", interlaced):
        raise ValueError("CTA Type VII detailed timings must be progressive")
    number, flags, items = _read(edid, 0x22, record_index, create)
    if items and items[0][3] & 0x10:
        raise ValueError("CTA Type VII requires progressive timing. Repair this interlaced record with the raw editor.")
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
    if not isinstance(codes, (list, tuple)) or any(type(c) is not int or c not in DMT_MODES for c in codes):
        raise ValueError("Expected a list of VESA DMT timing codes")
    if len(codes) != len(set(codes)):
        raise ValueError("Duplicate DMT code in CTA Type VIII block")
    items = _dmt_pairs(codes, previous) if flags & 8 else [bytes([code]) for code in codes]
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
        raise ValueError("Select a CTA Type VII, VIII or X timing record")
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
        raise ValueError("Each CTA Type VII record holds one timing, copy the full record")
    # Editor policy mirrors set_cta_type8. Separate records may repeat a DMT.
    if copy and tag == 0x23:
        raise ValueError("Duplicate DMT code in CTA Type VIII block. Copy the full record instead.")
    order: list[int | None] = list(range(count))
    items.insert(destination, items[index] if copy else items.pop(index))
    order.insert(destination, None if copy else order.pop(index))
    return _write(edid, record_index, tag, flags, items, count, order)
