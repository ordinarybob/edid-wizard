"""CTA video lists and the maps, preference lists and aliases that refer to them."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from decimal import Decimal

from .._capabilities import _Claims
from ..layout import ExtensionSpaceError, Record, collections, encode_cta
from ..modes import CTA_MODES, DMT_MODES
from ..parser._common import OUI_HDMI
from ..parser.displayid import displayid_code, displayid_timing_issue
from ..parser.models import CtaBlock, EdidData
from ..signals import displayid_slots, video_code
from ._common import format_choices, format_vic
from ._cta_records import (
    find_record,
    insert_item,
    item_at,
    list_items,
    move_item,
    preceding_groups,
    replace_item,
    rewrite_collections,
    selected,
    write_record,
)
from ._descriptors import boolean, integer


def _svd(vic: int, native: bool = False, *, allow_unassigned: bool = False) -> int:
    manual = boolean("allow_unassigned", allow_unassigned)
    # Even in a draft, 129–192 encode native VICs 1–64. Never treat those
    # bytes as distinct mode identities when checking duplicates or links.
    if type(vic) is not int or (
        vic not in CTA_MODES and not (manual and 0 <= vic <= 255 and video_code(vic) == vic)
    ):
        raise ValueError(f"VIC must be a defined CTA-861-I code (1-127 or 193-219), got {vic}")
    if boolean("native", native):
        if not 1 <= vic <= 64:
            raise ValueError(
                f"CTA-861-I §7.5.1 permits a native flag only for VICs 1-64 (got {format_vic(vic)})"
            )
        return 128 | vic
    return vic


def _vics(edid: EdidData, *, restricted: bool = False) -> list[int]:
    result: list[int] = []
    for group in collections(edid):
        for row in group:
            if restricted and row.tag == 7 and row.payload[0] == 14:
                result.extend(video_code(b) for b in row.payload[1:])
            elif not restricted and row.tag == 2:
                result.extend(video_code(b) for b in row.payload)
    return result


def _start(edid: EdidData, record: int | None = None) -> int:
    """Number of regular SVDs before the selected block or a specific record in it."""
    index, _, rows = selected(edid)
    start = sum(
        len(r.payload) for group in preceding_groups(edid, index) for r in group if r.tag == 2
    )
    if record is not None:
        start += sum(len(r.payload) for r in rows[:record] if r.tag == 2)
    return start


def _reference(record: Record, translate: Callable[[int], int | None]) -> bytes | None:
    p = record.payload
    if record.tag != 7 or p[0] not in (8, 13):
        return record.wire
    if len(p) < 2:
        raise ValueError("Missing short video reference")
    end = len(p) if p[0] == 13 else 2
    refs = bytes(new for old in p[1:end] if (new := translate(old)) is not None)
    return encode_cta(7, p[:1] + refs + p[end:]) if refs else None


def _vtdb_targets(record: Record) -> Iterator[bytes]:
    """CTA-861-I §7.5.12. Only Type VII and X descriptors count toward SVRs 145–160."""
    p = record.payload
    if record.tag != 7 or p[0] not in (0x22, 0x2A):
        return
    if len(p) < 2:
        raise ValueError("Missing CTA DisplayID flags")
    for slot in displayid_slots(p[0], p[1], p[2:]):
        # Type X shares a stride across the record. A wider sibling can
        # add a zero byte without changing this descriptor's timing.
        if p[:2] == b"\x2a\x10" and slot[6] == 0:
            yield b"\x2a\0" + slot[:6]
        else:
            yield p[:2] + slot


def vtdb_count(records: Sequence[Record]) -> int:
    return sum(1 for record in records for _ in _vtdb_targets(record))


def _type8_code(payload: bytes | None) -> int | None:
    """SVR 254 denotes only the first DMT of the first CTA Type VIII block."""
    if not payload or len(payload) < 3 or displayid_timing_issue(0x23, payload[1], cta=True):
        return None
    size = 2 if payload[1] & 8 else 1
    if (len(payload) - 2) % size:
        return None
    code = displayid_code(0x23, payload[1], payload[2:2 + size])
    return code if code in DMT_MODES else None


def _check_positions(positions: list[int | None], size: int) -> None:
    used = [integer("New position", v, 0, size - 1) for v in positions if v is not None]
    if len(used) != len(set(used)):
        raise ValueError("Repeated position in CTA reference mapping")


def remap_vtdb_references(
    edid: EdidData, positions: list[int | None], *, drop_type8: bool = False, drop_vfd: bool = False,
    blocks: frozenset[int] | None = None,
) -> EdidData:
    """Relink references to CTA Type VII/X slots using old-to-new ordinals."""
    return _remap_references(edid, timings=positions, drop_type8=drop_type8, drop_vfd=drop_vfd, blocks=blocks)


def remap_vfd_references(
    edid: EdidData, *, drop_all: bool = False, blocks: frozenset[int] | None = None,
) -> EdidData:
    """Preserve rates still offered by the first VFD. A changed RID invalidates every old rate."""
    first = next((r.payload for group in collections(edid) for r in group if r.tag == 6), None)
    return _remap_references(edid, first_format=first, drop_vfd=drop_all or first is None, blocks=blocks)


def _map_payload(indices: list[int], count: int, *, all_modes: bool) -> bytes | None:
    if not indices:
        return None
    if all_modes or (len(indices) == count and max(indices) >= 240):
        return b"\x0f"
    if max(indices) >= 240:
        high = max(indices)
        raise ValueError(
            f"A partial 4:2:0 capability map cannot reference 0-based SVD index {high} "
            f"(the {high + 1}th video mode; valid partial range is 0-based indices 0–239 / 1-based slots 1–240)"
        )
    bits = sum(1 << bit for bit in indices)
    return b"\x0f" + bits.to_bytes((bits.bit_length() + 7) // 8, "little")


def remap_video_references(
    edid: EdidData, positions: list[int | None], *, removed_vics: list[int] | None = None,
    blocks: frozenset[int] | None = None,
) -> EdidData:
    """Relink the post-edit EDID. positions[old regular SVD] gives its new index or None."""
    return _remap_references(edid, video=positions, removed_vics=removed_vics, blocks=blocks)


def _remap_references(
    edid: EdidData, *, video: list[int | None] | None = None, removed_vics: list[int] | None = None,
    timings: list[int | None] | None = None, drop_type8: bool = False, first_format: bytes | None = None,
    prior_format: bytes | None = None, drop_vfd: bool = False,
    blocks: frozenset[int] | None = None, supplied: tuple[int, int] | None = None,
) -> EdidData:
    """Apply pending changes to existing links in one pass over the final mode inventory."""
    from ..video_formats import resolve_video_reference, supports_video_reference
    from .hdmi import remap_3d

    removed: set[int] = set()
    count = 0
    identity = True
    if video is not None:
        regular = _vics(edid)
        count = len(regular)
        _check_positions(video, count)
        # Reserved SVDs such as 254 must never remove a link in another SVR namespace.
        removed = CTA_MODES.keys() & set(removed_vics or ())
        removed.difference_update(regular, _vics(edid, restricted=True))
        identity = video == list(range(count))
    if timings is not None:
        _check_positions(timings, sum(vtdb_count(group) for group in collections(edid)))
    update_refs = bool(removed) or timings is not None or drop_type8 or first_format is not None or drop_vfd
    if identity and not update_refs:
        return edid

    def translate(value: int) -> int | None:
        if value in removed or (value == 254 and drop_type8):
            return None
        if timings is not None and 145 <= value <= 160:
            slot = value - 145
            if slot >= len(timings):
                raise ValueError(
                    f"Short video reference {value} points to timing slot {slot}, "
                    f"past the old CTA timing list (CTA Type VII/X length {len(timings)})"
                )
            target = timings[slot]
            if target is not None and target >= 16:
                raise ValueError(
                    f"Cannot reference CTA Type VII/X timing slot {target} "
                    f"(beyond the first 16 timings supported by SVR 145–160)"
                )
            return None if target is None else 145 + target
        if 161 <= value <= 175:
            if drop_vfd or (first_format is not None and not supports_video_reference(first_format, value)):
                return None
            # Raw edits and moves can substitute a different preferred
            # integer/fractional rate. Typed preference edits deliberately
            # keep the link on the selected rate index.
            if (prior_format is not None and first_format is not None
                    and supports_video_reference(prior_format, value)
                    and resolve_video_reference(prior_format, value) != resolve_video_reference(first_format, value)):
                return None
        return value

    def transform(r: Record) -> bytes | None:
        p = r.payload
        if video is not None and r.tag == 7 and p[0] == 15 and not identity:
            all_modes = len(p) == 1
            bits = int.from_bytes(p[1:], "little")
            if bits >> len(video):
                bad = [i for i in range(len(video), bits.bit_length()) if bits & (1 << i)]
                raise ValueError(
                    f"4:2:0 capability map points outside the previous SVD list "
                    f"(list length {len(video)}; out-of-range 0-based indices: {format_choices(bad)})"
                )
            new = sorted(v for i, v in enumerate(video) if v is not None and (all_modes or bits & (1 << i)))
            if all_modes and len(new) == count and count:
                return r.wire
            if count and not all_modes and sum(1 << i for i in new) == bits:
                return r.wire
            mapped = _map_payload(new, count, all_modes=False)
            return encode_cta(7, mapped) if mapped else None
        if video is not None and (not identity or removed) and r.tag == 3 and p[:3] == OUI_HDMI:
            revised = remap_3d(p, video, removed_vics=sorted(removed), new_count=count)
            return encode_cta(3, revised)
        return _reference(r, translate) if update_refs else r.wire

    return rewrite_collections(edid, transform, blocks=blocks, supplied=supplied)


def _relink_video_edit(
    source: EdidData, edited: EdidData, positions: list[int | None], *,
    removed: int | None = None, y420_only: bool = False,
) -> EdidData:
    """A regular SVD edit may drop only links belonging to the removed slot."""
    try:
        result = remap_video_references(edited, positions, removed_vics=None if removed is None else [removed])
    except ExtensionSpaceError as exc:
        from .hdmi import _will_expand_3d_mask

        if removed is not None and not y420_only and _will_expand_3d_mask(source, positions):
            raise ExtensionSpaceError(
                "Not enough space in CTA extension: preserving HDMI 3D while removing a VIC in slots 1–16 "
                "expands 3D_Multi_present from 1 (no mask) to 2 (adds a 2-byte 3D_MASK, +1 byte net after "
                "freeing 1 VDB byte). Free 1 more byte in the CTA extension or adjust HDMI 3D first."
            ) from exc
        raise
    if not y420_only:
        check_video_links(source, result, removed=set() if removed is None else {removed})
    return result


def check_video_links(
    source: EdidData, result: EdidData, *, removed: set[int], maps: bool = True, stereo: bool = True,
) -> None:
    """Only the deleted SVDs may lose support from retained positional declarations."""
    before = _Claims.read(source, video_only=True)
    after = _Claims.read(result, video_only=True)
    # Remapping in EDID order can redirect Linux's physical-first indices,
    # cross its 64-bit map boundary or expose a previously ignored duplicate.
    if maps:
        # Only regular SVDs have positions. A 4:2:0-only list owns its own support.
        for old, new in (
            (before.half & before.full, after.half & after.full),
            (before.drm_half, after.drm_half),
        ):
            if new - old or old - new - removed:
                parts = []
                if gained := sorted(new - old):
                    parts.append(f"would gain 4:2:0: {format_choices(format_vic(v) for v in gained)}")
                if lost := sorted(old - new - removed):
                    parts.append(f"would lose 4:2:0: {format_choices(format_vic(v) for v in lost)}")
                raise ValueError(
                    f"Edit would redirect the 4:2:0 capability map ({'; '.join(parts)}). "
                    "Positional 4:2:0 maps differ across physical CTA vs embedded DisplayID 0x81 ordering "
                    "(Linux reads physical CTA blocks first, capped at 64 SVDs), or a duplicate map would shift."
                )
    if stereo:
        # The EDID model counts repeated declarations. Each Linux link occurs once.
        for prior, updated in (
            (before.stereo, after.stereo),
            (Counter(before.drm_stereo), Counter(after.drm_stereo)),
        ):
            if updated - prior or any(vic not in removed for vic, _, _ in prior - updated):
                parts = []
                if gained_3d := sorted({vic for vic, _, _ in updated - prior}):
                    parts.append(f"would gain 3D: {format_choices(format_vic(v) for v in gained_3d)}")
                if lost_3d := sorted({vic for vic, _, _ in prior - updated if vic not in removed}):
                    parts.append(f"would lose 3D: {format_choices(format_vic(v) for v in lost_3d)}")
                raise ValueError(
                    f"Edit would redirect HDMI 3D support ({'; '.join(parts)}). "
                    "Positional HDMI 3D indices (slots 0–15) differ across physical CTA vs embedded DisplayID "
                    "0x81 ordering (Linux reads physical CTA blocks first), or a duplicate entry would shift."
                )


def _video_list(y420_only: bool) -> tuple[int, bytes]:
    # The extended tag is part of the 31-byte payload, never an SVD.
    return (7, b"\x0e") if boolean("y420_only", y420_only) else (2, b"")


def _before_video_edit(edid: EdidData, vic: int, y420_only: bool, allow_repeats: bool) -> list[int]:
    """A repeated VIC may have separate slots but cannot be both ordinary and 4:2:0-only."""
    regular = _vics(edid)
    restricted = _vics(edid, restricted=True)
    same, other = (restricted, regular) if y420_only else (regular, restricted)
    if vic in other:
        other_name = "regular" if y420_only else "4:2:0-only"
        raise ValueError(
            f"VIC {vic} ({format_vic(vic)}) is already present in the {other_name} Video Data Block. "
            f"Use move_video_encoding(..., to_y420_only={not y420_only}) to move it between lists."
        )
    if not allow_repeats and vic in same:
        same_name = "4:2:0-only" if y420_only else "regular"
        raise ValueError(f"VIC {vic} ({format_vic(vic)}) is already present in the {same_name} Video Data Block")
    return regular


def add_video_mode(
    edid: EdidData, vic: int, *, native: bool = False, position: int | None = None,
    record_index: int | None = None, create: bool = False,
    y420_only: bool = False, allow_unassigned: bool = False, allow_repeats: bool = False,
) -> EdidData:
    """Insert an SVD without granting map or 3D capabilities. Unassigned VICs are for offline drafts."""
    tag, prefix = _video_list(y420_only)
    value = _svd(vic, native, allow_unassigned=allow_unassigned)
    boolean("allow_repeats", allow_repeats)
    before = _before_video_edit(edid, vic, y420_only, allow_repeats)
    result, local = insert_item(edid, tag, bytes([value]), record_index, position, prefix=prefix, create=create)
    if y420_only:
        return result
    at = _start(edid) + local
    return _relink_video_edit(edid, result, [i + int(i >= at) for i in range(len(before))])


def remove_video_mode(
    edid: EdidData, vic: int, *, record_index: int | None = None, index: int | None = None,
    y420_only: bool = False,
) -> EdidData:
    """Remove a VIC. An unassigned SVD byte requires its exact record and local slot."""
    tag, prefix = _video_list(y420_only)
    if record_index is None or index is None:
        _svd(vic)
    else:
        integer("vic", vic, 0, 255)
    items = list_items(edid, tag, record_index, prefix=prefix)
    if index is None:
        matches = [item for item in items if video_code(item[2][0]) == vic]
    else:
        item = item_at(items, index)
        # Only native codes 129-192 decode to a different value. They still
        # require their defined VIC, never the raw high-bit representation.
        matches = [item] if video_code(item[2][0]) == vic else []
    if not matches:
        list_name = "4:2:0-only Video Data Block" if y420_only else "Video Data Block"
        raise ValueError(f"VIC {vic} ({format_vic(vic)}) not found in {list_name}")
    if len(matches) > 1:
        slots = format_choices(f"record_index {r}, index {slot}" for r, slot, _ in matches)
        raise ValueError(
            f"VIC {vic} ({format_vic(vic)}) occurs more than once ({slots}); select record_index and index"
        )
    row, slot, _ = matches[0]
    result = replace_item(edid, tag, row, slot, b"", prefix=prefix)
    # Only regular SVDs occupy slots in positional maps. Either kind can be
    # referenced by VIC in a preference or native resolution record.
    positions: list[int | None] = list(range(len(_vics(result))))
    if not y420_only:
        positions.insert(_start(edid, row) + slot, None)
    return _relink_video_edit(edid, result, positions, removed=vic, y420_only=y420_only)


def set_video_mode(
    edid: EdidData, index: int, *, vic: int | None = None, native: bool | None = None,
    record_index: int | None = None, y420_only: bool = False, allow_unassigned: bool = False,
    allow_repeats: bool = False,
) -> EdidData:
    """Edit an SVD and drop lost references. Unassigned VICs are for offline drafts."""
    tag, prefix = _video_list(y420_only)
    boolean("allow_repeats", allow_repeats)
    row, slot, data = item_at(list_items(edid, tag, record_index, prefix=prefix), index)
    old = video_code(data[0])
    effective_native = (129 <= data[0] <= 192 and (vic is None or 1 <= vic <= 64)) if native is None else native
    value = _svd(
        old if vic is None else vic, effective_native,
        allow_unassigned=allow_unassigned,
    )
    if data == bytes([value]):
        return edid
    if vic is None or vic == old:
        return replace_item(edid, tag, row, slot, bytes([value]), prefix=prefix)
    before = _before_video_edit(edid, vic, y420_only, allow_repeats)
    result = replace_item(edid, tag, row, slot, bytes([value]), prefix=prefix)
    positions: list[int | None] = list(range(len(before)))
    if not y420_only:
        positions[_start(edid, row) + slot] = None
    return _relink_video_edit(edid, result, positions, removed=old, y420_only=y420_only)


def move_video_mode(
    edid: EdidData, index: int, new_index: int, *, record_index: int | None = None,
    y420_only: bool = False,
) -> EdidData:
    """Reorder TV resolutions and all dependent position maps in lockstep."""
    tag, prefix = _video_list(y420_only)
    result = move_item(edid, tag, index, new_index, record_index, prefix=prefix)
    if result is edid or y420_only:
        return result
    start = _start(edid, record_index)
    order = list(range(len(_vics(edid))))
    order.insert(start + new_index, order.pop(start + index))
    positions: list[int | None] = [None] * len(order)
    for new, old in enumerate(order):
        positions[old] = new
    return _relink_video_edit(edid, result, positions)


def move_video_encoding(
    edid: EdidData, index: int, *, to_y420_only: bool, record_index: int | None = None,
) -> EdidData:
    """Atomically move one VIC between regular VDB and 4:2:0-only VDB, preserving VFPDB/NVRDB links."""
    target_y420 = boolean("to_y420_only", to_y420_only)
    src_tag, src_prefix = _video_list(not target_y420)
    dst_tag, dst_prefix = _video_list(target_y420)
    row, slot, data = item_at(list_items(edid, src_tag, record_index, prefix=src_prefix), index)
    raw_byte = data[0]
    vic = video_code(raw_byte)
    src_name = "regular" if target_y420 else "4:2:0-only"
    dst_name = "4:2:0-only" if target_y420 else "regular"
    if vic in _vics(edid, restricted=target_y420):
        raise ValueError(f"{format_vic(vic)} is already present in the {dst_name} Video Data Block")
    duplicates = _vics(edid, restricted=not target_y420).count(vic)
    if duplicates > 1:
        raise ValueError(
            f"{format_vic(vic)} appears {duplicates} times in the {src_name} Video Data Block; "
            "remove duplicate entries before moving it"
        )
    if target_y420:
        from ..signals import HDMI_VICS, hdmi_codes

        for group in collections(edid):
            for item in group:
                if item.tag == 3 and item.payload.startswith(OUI_HDMI) and any(
                    HDMI_VICS.get(v) == vic for v in hdmi_codes(item.payload)
                ):
                    raise ValueError(
                        f"An HDMI resolution requires its matching regular TV resolution ({format_vic(vic)})"
                    )
        removed_at = _start(edid, row) + slot
        step1 = replace_item(edid, src_tag, row, slot, b"", prefix=src_prefix)
        positions: list[int | None] = list(range(len(_vics(step1))))
        positions.insert(removed_at, None)
        # Do not pass removed_vics so VFPDB/NVRDB keep pointing at this VIC once added to 4:2:0-only.
        try:
            step2 = remap_video_references(step1, positions)
        except ExtensionSpaceError as exc:
            from .hdmi import _will_expand_3d_mask

            if _will_expand_3d_mask(edid, positions):
                raise ExtensionSpaceError(
                    "Not enough space in CTA extension: moving a VIC from slots 1–16 to 4:2:0-only expands "
                    "HDMI 3D_Multi_present from 1 to 2 (adds a 2-byte 3D_MASK). Free more space in the CTA "
                    "extension or adjust HDMI 3D first."
                ) from exc
            raise
        result, _ = insert_item(step2, dst_tag, bytes([raw_byte]), None, None, prefix=dst_prefix)
        check_video_links(edid, result, removed={vic})
        return result
    before_count = len(_vics(edid))
    step1 = replace_item(edid, src_tag, row, slot, b"", prefix=src_prefix)
    step2, local = insert_item(step1, dst_tag, bytes([raw_byte]), None, None, prefix=dst_prefix)
    at = _start(step1) + local
    return _relink_video_edit(edid, step2, [i + int(i >= at) for i in range(before_count)])


def set_y420_capability_map(
    edid: EdidData, svd_indices: list[int] | None = None, *, all_modes: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Set global zero-based SVD positions. Empty clears the map unless all_modes is set."""
    match = find_record(edid, 7, b"\x0f", record_index)
    count = len(_vics(edid))
    if boolean("all_modes", all_modes):
        if not count:
            raise ValueError("All-modes 4:2:0 requires at least one regular video mode in the EDID")
        indices = list(range(count))
    else:
        if svd_indices is None:
            svd_indices = []
        if not isinstance(svd_indices, (list, tuple)):
            raise ValueError("Expected a list of 4:2:0 SVD positions")
        indices = [integer("SVD position", i, 0, count - 1) for i in svd_indices]
        if len(indices) != len(set(indices)):
            raise ValueError("Duplicate SVD position in 4:2:0 capability map")
    payload = _map_payload(indices, count, all_modes=all_modes)
    if match and payload and len(payload) > 1 and match[1].payload[1:].rstrip(b"\0") == payload[1:]:
        return edid
    return write_record(edid, match[0] if match else None, 7, payload)


def set_y420_video_modes(
    edid: EdidData, vics: list[int], *, native_vics: list[int] | None = None, record_index: int | None = None,
    create: bool = False, allow_unassigned: bool = False, allow_repeats: bool = False,
) -> EdidData:
    """Set a 4:2:0-only list. Empty removes the block. Edit mixed native flags by slot."""
    boolean("allow_unassigned", allow_unassigned)
    boolean("allow_repeats", allow_repeats)
    if boolean("create", create) and (record_index is not None or not vics):
        raise ValueError("A new 4:2:0-only list needs at least one VIC and no record_index")
    match = None if create else find_record(edid, 7, b"\x0e", record_index)
    previous = match[1].payload[1:] if match else b""
    old = [video_code(value) for value in previous]
    if not isinstance(vics, (list, tuple)) or any(type(v) is not int for v in vics):
        raise ValueError("Expected a list of CTA VICs")
    # A whole-list native selection refers to a VIC, not an occurrence.
    # Do not promote a surviving ordinary slot to native by guessing.
    inherited = [video_code(v) for v in previous if 129 <= v <= 192 and video_code(v) in vics]
    if any(v in previous for v in inherited):
        raise ValueError("Edit repeated 4:2:0-only VICs with mixed native flags by individual slot")
    if native_vics is None:
        native_vics = inherited
    if not isinstance(native_vics, (list, tuple)) or any(type(v) is not int or v not in vics for v in native_vics):
        raise ValueError("A native VIC must be present in the 4:2:0-only list")
    data = bytes(_svd(v, v in native_vics, allow_unassigned=allow_unassigned) for v in vics)
    if data == previous:
        return edid
    others = _vics(edid, restricted=True)
    for v in old:
        others.remove(v)
    normal = _vics(edid)
    repeats = len(vics) != len(set(vics)) or bool(set(vics).intersection(others))
    if set(vics).intersection(normal) or (not allow_repeats and repeats):
        raise ValueError("4:2:0-only video modes must be unique and absent from regular Video Data Blocks")
    result = write_record(edid, match[0] if match else None, 7, b"\x0e" + data if data else None)
    return remap_video_references(result, list(range(len(normal))), removed_vics=old)


def check_reference(edid: EdidData, value: int) -> int:
    integer("Short video reference", value, 1, 254)
    groups = tuple(collections(edid))
    if value in CTA_MODES:
        if value in _vics(edid) or value in _vics(edid, restricted=True):
            return value
    elif 129 <= value <= 144:
        count = len(edid.base.detailed_timings) + sum(
            len(e.decoded.detailed_timings) for e in edid.extensions if isinstance(e.decoded, CtaBlock)
        )
        if value - 129 < count:
            return value
    elif 145 <= value <= 160:
        if value - 145 < sum(vtdb_count(g) for g in groups):
            return value
    elif 161 <= value <= 175:
        from ..video_formats import supports_video_reference

        first = next((r for group in groups for r in group if r.tag == 6), None)
        if first and supports_video_reference(first.payload, value):
            return value
    elif value == 254:
        payload = next((r.payload for group in groups for r in group if r.tag == 7 and r.payload[0] == 0x23), None)
        if _type8_code(payload) is not None:
            return value
    dtd_count = len(edid.base.detailed_timings) + sum(
        len(e.decoded.detailed_timings) for e in edid.extensions if isinstance(e.decoded, CtaBlock)
    )
    vtdb_total = sum(vtdb_count(g) for g in groups)
    raise ValueError(
        f"Short video reference {value} is reserved or points to a missing mode "
        f"(valid SVR ranges: 1–127 and 193–219 = CTA VICs, "
        f"129–144 = base/CTA DTDs [{dtd_count} present], "
        f"145–160 = CTA Type VII/X timings [{vtdb_total} present], "
        "161–175 = first Video Format Data Block rates, "
        "254 = first CTA Type VIII DMT)"
    )


def set_video_preferences(
    edid: EdidData, references: list[int], *, record_index: int | None = None,
) -> EdidData:
    """Replace a video preference list with CTA short video reference codes in priority order."""
    match = find_record(edid, 7, b"\x0d", record_index)
    if not isinstance(references, (tuple, list)):
        raise ValueError("Expected a list of short video references")
    data = bytes(check_reference(edid, ref) for ref in references)
    if len(set(data)) != len(data):
        raise ValueError("Repeated short video reference")
    return write_record(edid, match[0] if match else None, 7, b"\x0d" + data if data else None)


def set_native_video_resolution(
    edid: EdidData, reference: int, *, width_mm: float | None = None, height_mm: float | None = None,
    clear_size: bool = False, record_index: int | None = None,
) -> EdidData:
    """Set a native video reference and optionally its physical dimensions."""
    match = find_record(edid, 7, b"\x08", record_index)
    ref = check_reference(edid, reference)
    extra = match[1].payload[2:] if match else b""
    if boolean("clear_size", clear_size):
        if width_mm is not None or height_mm is not None:
            raise ValueError("Supply or clear native dimensions separately")
        extra = b""
    elif width_mm is not None or height_mm is not None:
        values = []
        for value in (width_mm, height_mm):
            if type(value) not in (int, float) or value is None or not 0 < value <= 65535:
                raise ValueError(
                    "Supply both native dimensions in millimeters (0 < value <= 65535 mm whole, "
                    "or <= 6553.5 mm in 0.1 mm steps)"
                )
            values.append(Decimal(str(value)))
        unit = 1 if all(v == int(v) for v in values) else 10
        if any(v * unit != int(v * unit) or v * unit > 65535 for v in values):
            raise ValueError(
                f"Image size must fit in 16-bit fields: 1–65535 mm (whole mm) or 0.1–6553.5 mm (0.1 mm steps); "
                f"got {width_mm} × {height_mm} mm"
            )
        extra = bytes([129 if unit == 1 else 1]) + b"".join(int(v * unit).to_bytes(2, "little") for v in values)
    return write_record(edid, match[0] if match else None, 7, bytes([8, ref]) + extra)
