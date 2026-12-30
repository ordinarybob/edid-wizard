"""Filter existing timing lists without re-encoding surviving detailed timings."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from itertools import groupby

from .._validation_contract import NOMINAL_RATE_TOLERANCE_HZ, rate_within_integer_bounds
from ..layout import (
    ExtensionSpaceError,
    Record,
    checksum_block,
    collections,
    cta_descriptors,
    cta_start,
    displayid_records,
    encode_cta,
    encode_displayid,
    pack_displayid,
)
from ..parser import ESTABLISHED_TIMINGS, EdidData
from ..parser.base import _descriptor_issues, parse_cvt_timing
from ..parser.models import CvtTiming, StandardTiming, VtbBlock
from ..signals import Inventory, Mode, Signal, detailed_signal, displayid_signals, displayid_slots, video_code
from ..video_formats import _first_descriptor, cap_video_formats, decode_video_formats
from ._common import format_block_label, replace_extension
from ._cta_records import rewrite_collections
from ._cta_timings import _type8_first
from ._cta_video import check_video_links, remap_vfd_references, remap_video_references, remap_vtdb_references
from ._displayid_section import pad_changed_bitmap
from .base import (
    _cvt_code,
    set_cvt_timings,
    set_established_timings,
    set_established_timings_iii,
    set_standard_timings,
)
from .dtd import _encode_dtd, _order, _remap, _timings, _write_list


def _exceeds_cap(hz: float, cap: int, *, nominal: bool) -> bool:
    if nominal and cap > 0:
        return not rate_within_integer_bounds(0.0, hz, 0.0, cap, tolerance_hz=NOMINAL_RATE_TOLERANCE_HZ)
    return hz > cap


def _is_borderless(row: bytes) -> bool:
    return row[15] == 0 and row[16] == 0


def _try_encode_signal_as_dtd(sig: Signal) -> bytes | None:
    """Encode a surviving Signal as a borderless separate-sync DTD if it fits E-EDID limits."""
    if not sig.pixel_clock_khz or not sig.h_total or not sig.v_total or len(sig.sync) < 6:
        return None
    clock_raw = sig.pixel_clock_khz
    clock_f = float(clock_raw)
    clock = int(round(clock_f / 10.0) * 10)
    if clock <= 0 or clock > 655350 or abs(clock - clock_f) > 5:
        return None
    h_active = sig.width
    h_blank = sig.h_total - sig.width
    h_fp, h_sw, v_fp, v_sw = sig.sync[:4]
    h_pol, v_pol = bool(sig.sync[4]), bool(sig.sync[5])
    if sig.interlaced:
        if sig.height % 2 or (sig.v_total - sig.height) % 2 or v_fp % 2 or v_sw % 2:
            return None
        v_active = sig.height // 2
        v_blank = (sig.v_total - sig.height) // 2
        v_fp //= 2
        v_sw //= 2
    else:
        v_active = sig.height
        v_blank = sig.v_total - sig.height
    if (
        min(h_active, h_blank, v_active, v_blank, h_sw, v_sw) <= 0
        or max(h_active, h_blank, v_active, v_blank) > 4095
        or h_fp < 0
        or v_fp < 0
        or max(h_fp, h_sw) > 1023
        or max(v_fp, v_sw) > 63
        or h_fp + h_sw > h_blank
        or v_fp + v_sw > v_blank
    ):
        return None
    return _encode_dtd(
        pixel_clock_khz=clock,
        h_active=h_active,
        h_blanking=h_blank,
        h_front_porch=h_fp,
        h_sync_width=h_sw,
        v_active=v_active,
        v_blanking=v_blank,
        v_front_porch=v_fp,
        v_sync_width=v_sw,
        h_sync_positive=h_pol,
        v_sync_positive=v_pol,
        interlaced=sig.interlaced,
    )


def _synthesize_slot0_dtd(
    before: Inventory, removed: set[Mode], max_hz: int, *, nominal: bool,
) -> tuple[bytes, Signal] | None:
    """Pick the highest-priority surviving non-4:2:0-only timing that fits a borderless base slot-0 DTD."""
    surviving = [
        m for m in before.modes
        if m not in removed and m.source != "DTD" and not m.source.endswith("4:2:0 only")
    ]
    buckets = (
        [m for m in surviving if m.source in ("DisplayID 03", "DisplayID 22", "CTA DisplayID")],
        [m for m in surviving if m.source.endswith("VIC") and not m.source.endswith("HDMI VIC")],
        surviving,
    )
    for bucket in buckets:
        # Prefer progressive, exact 10 kHz clocks before falling back to rounded or interlaced.
        ranked = sorted(
            bucket,
            key=lambda m: (
                m.signal.interlaced,
                bool(float(m.signal.pixel_clock_khz) % 10) if m.signal.pixel_clock_khz else True,
            ),
        )
        for mode in ranked:
            raw = _try_encode_signal_as_dtd(mode.signal)
            if raw is not None:
                sig = detailed_signal(raw)
                if not _exceeds_cap(sig.ceiling_hz, max_hz, nominal=nominal):
                    return raw, sig
    return None


def rewrite_displayid(edid: EdidData, transform: Callable[[Record], bytes | None]) -> EdidData:
    """Transform each DisplayID payload once, preserving order and section flags."""
    for ext in edid.extensions:
        if ext.tag != 0x70:
            continue
        records = displayid_records(ext.raw)
        wires = [
            encode_displayid(row.tag, row.revision or 0, pad_changed_bitmap(ext.raw[1], row, payload))
            for row in records
            if (payload := transform(row)) is not None
        ]
        if wires != [r.wire for r in records]:
            edid = replace_extension(edid, ext.index, pack_displayid(ext.raw, wires))
    return edid


def _detailed(
    edid: EdidData, before: Inventory, removed: set[Mode], cap: int,
    *, nominal: bool = True, synthesized: list[Signal] | None = None,
) -> EdidData:
    # Earlier descriptor edits can move slots. Match the selected signals,
    # including DTDs whose faster Linux clock alone exceeds the cap.
    drop = {m.signal for m in removed if m.source == "DTD"}
    if not drop:
        return edid
    order = _order(edid)
    vtb_blocks = [e.index for e in edid.extensions if e.tag == 0x10]
    filtered: dict[int, list[bytes]] = {}
    for block in [*order, *vtb_blocks]:
        old = _timings(edid, block)
        base = edid.base.raw if block == 0 else b""
        keep = [i for i, row in enumerate(old) if detailed_signal(row, base=base) not in drop]
        filtered[block] = [old[i] for i in keep]
        if block in order:
            order[block] = [order[block][i] for i in keep]
    # An EDID with a mandatory preferred timing needs a surviving slot-0 DTD.
    # Prefer borderless CTA, then borderless VTB, then synthesis (or bordered CTA on <1.4).
    if not filtered[0] and edid.base.detailed_timings:
        promoted = False
        for b in order:
            if not b:
                continue
            slot = next((i for i, row in enumerate(filtered[b]) if _is_borderless(row)), None)
            if slot is not None:
                filtered[0].append(filtered[b].pop(slot))
                order[0].append(order[b].pop(slot))
                promoted = True
                break
        if not promoted:
            for b in vtb_blocks:
                slot = next((i for i, row in enumerate(filtered[b]) if _is_borderless(row)), None)
                if slot is not None:
                    filtered[0].append(filtered[b].pop(slot))
                    order[0].append(None)
                    promoted = True
                    break
        if not promoted and edid.base.edid_revision < 4:
            donor = next((b for b in order if b and filtered[b]), None)
            if donor is not None:
                filtered[0].append(filtered[donor].pop(0))
                order[0].append(order[donor].pop(0))
                promoted = True
        if not promoted:
            synth = _synthesize_slot0_dtd(before, removed, cap, nominal=nominal)
            if synth is not None:
                row, sig = synth
                filtered[0].append(row)
                order[0].append(None)
                if synthesized is not None:
                    synthesized.append(sig)
    changed = False
    for block, rows in filtered.items():
        if rows != _timings(edid, block):
            edid = _write_list(edid, block, rows)
            changed = True
    return _remap(edid, order) if changed else edid


def _cvt_entries(
    rows: Iterable[CvtTiming], modes: Iterable[Mode], removed: set[Mode],
) -> list[tuple[int, str, int, list[int], bool]]:
    retained = []
    # Each three-byte code can advertise both 60 Hz and reduced-blanking
    # 60 Hz. Filter their calculated clocks independently.
    groups = groupby(modes, key=lambda m: (m.record, m.slot // 8))
    for t, (_, items) in zip(rows, groups, strict=True):
        keep = {m.slot % 8 for m in items if m not in removed}
        rates = [r for bit, r in enumerate((85, 75, 60, 50), 1) if bit in keep][::-1]
        reduced = 0 in keep
        available = rates + ([60] if reduced else [])
        if available:
            if t.unsupported_preference is not None and rates == t.rates and reduced == t.reduced_blanking:
                preferred = t.unsupported_preference
            else:
                preferred = t.preferred_rate if t.preferred_rate in available else max(available)
            retained.append((t.v_active, t.aspect_ratio, preferred, rates, reduced))
    return retained


def _cvt(
    edid: EdidData, before: Inventory, rows: list[CvtTiming], removed: set[Mode], block: int | None = None,
) -> EdidData:
    family = "VTB CVT" if block else "CVT"
    modes = [m for m in before.modes if m.source == family and m.block == (block or 0)]
    if removed.isdisjoint(modes):
        return edid
    retained = _cvt_entries(rows, modes, removed)
    return set_cvt_timings(edid, retained, target="vtb" if block else "base", extension_index=block)


def _filter_descriptor(row: bytes, modes: list[Mode], removed: set[Mode]) -> bytes:
    kept = [m.slot for m in modes if m not in removed]
    if not kept:
        return b""
    if row[3] == 0xFA:
        pairs = b"".join(row[5 + 2*i:7 + 2*i] for i in kept)
        return row[:5] + pairs.ljust(12, b"\1") + b"\n"
    if row[3] == 0xF7:
        flags = bytearray(12)
        for bit in kept:
            flags[bit // 8] |= 128 >> (bit % 8)
        return row[:6] + flags
    timings = [t for i in range(6, 18, 3) if (t := parse_cvt_timing(row[i:i + 3])) is not None]
    codes = b"".join(_cvt_code(entry, False) for entry in _cvt_entries(timings, modes, removed))
    return row[:6] + codes.ljust(12, b"\0")


def _cta_timing_lists(edid: EdidData, before: Inventory, removed: set[Mode]) -> EdidData:
    # CTA-861-I A.2.11.1 permits VESA display descriptors after the DTDs.
    # Group by physical slot before any DTD removals can change those positions.
    slots: dict[int, dict[int, list[Mode]]] = {}
    for m in before.modes:
        if m.block and m.source in ("Additional standard", "Established III", "CVT"):
            slots.setdefault(m.block, {}).setdefault(m.record, []).append(m)
    for index, records in slots.items():
        raw = edid.extension(index).raw
        rows = list(cta_descriptors(raw))
        for pos, modes in records.items():
            if removed.isdisjoint(modes):
                continue
            block_label = format_block_label(index, 2)
            if raw[1] not in (1, 2, 3):
                raise ValueError(
                    f"{block_label}: Unsupported CTA revision {raw[1]}. "
                    "Convert or repair this extension to CTA revision 3 before capping the refresh rate."
                )
            if issue := next(_descriptor_issues(rows[pos], edid.base.edid_revision, edid.base.raw[24]), None):
                clean_issue = issue.rstrip(".")
                raise ValueError(
                    f"CTA extension {index}, descriptor {pos} ({block_label}, descriptor {pos + 1}): "
                    f"{clean_issue}. Repair or remove this descriptor in the CTA editor before capping "
                    "the refresh rate."
                )
            rows[pos] = _filter_descriptor(rows[pos], modes, removed)
        # Preserve the header, all data blocks and reserved bytes, including
        # legacy CTA revisions. Only the unused descriptor tail is zero-filled.
        block = checksum_block((raw[:cta_start(raw)] + b"".join(rows)).ljust(128, b"\0"))
        if block != raw:
            edid = replace_extension(edid, index, block)
    return edid


def _standard(edid: EdidData, before: Inventory, removed: set[Mode]) -> EdidData:
    def pairs(rows: list[StandardTiming], source: str, block: int = 0) -> list[tuple[int, str, int]]:
        modes = (m for m in before.modes if m.source == source and m.block == block)
        return [
            (t.h_active, t.aspect_ratio, t.refresh_rate)
            for t, mode in zip(rows, modes, strict=True)
            if mode not in removed
        ]

    extra = edid.base.additional_standard_timings
    kept = pairs(extra, "Additional standard")
    if len(kept) != len(extra):
        edid = set_standard_timings(edid, kept, target="additional")
    base = edid.base.standard_timings
    first = pairs(base, "Standard")
    changed = len(first) != len(base)
    for ext in edid.extensions:
        if not isinstance(ext.decoded, VtbBlock):
            continue
        rows = ext.decoded.standard_timings
        rest = pairs(rows, "VTB standard", ext.index)
        # VTB standard timings require all eight base slots to be filled.
        if len(first) < 8 and rest:
            count = 8 - len(first)
            first += rest[:count]
            rest = rest[count:]
        if len(rest) != len(rows):
            edid = set_standard_timings(edid, rest, target="vtb", extension_index=ext.index)
        edid = _cvt(edid, before, ext.decoded.cvt_timings, removed, ext.index)
    if changed:
        edid = set_standard_timings(edid, first)
    return _cvt(edid, before, edid.base.cvt_timings, removed)


def _did_payload(
    tag: int, flags: int, payload: bytes, cap: int, positions: list[int | None] | None = None,
    *, projected: set[int] | None = None, nominal: bool = True,
) -> bytes | None:
    modes = list(displayid_signals(tag, flags, payload))
    remove = {i for i, signal, _ in modes if _exceeds_cap(signal.ceiling_hz, cap, nominal=nominal)}
    if projected:
        remove.update(projected)
    if positions is not None:
        next_position = sum(i is not None for i in positions)
        for i, _, _ in modes:
            positions.append(None if i in remove else next_position)
            if i not in remove:
                next_position += 1
    if not remove:
        return payload
    if len(remove) == len(modes):
        return None
    if tag in (7, 8):
        bitmap = bytearray(payload)
        for bit in remove:
            bitmap[bit // 8] &= ~(1 << (bit % 8))
        return bytes(bitmap)
    return b"".join(row for i, row in enumerate(displayid_slots(tag, flags, payload)) if i not in remove)


def _cta(edid: EdidData, cap: int, removed: set[int], *, nominal: bool = True) -> EdidData:
    svds: list[int | None] = []
    vtdbs: list[int | None] = []
    count = 0
    vfdb_splits: list[str] = []
    # Native resolution has one reference and optional image size. Preferences
    # use all remaining bytes. Either can precede or follow the first VFDB.
    references = frozenset(
        ref for group in collections(edid) for row in group
        if row.tag == 7 and row.payload[0] in (8, 13)
        for ref in (row.payload[1:2] if row.payload[0] == 8 else row.payload[1:])
        if 161 <= ref <= 175
    )

    def transform(r: Record) -> bytes | None:
        nonlocal count, references
        p = r.payload
        if r.tag == 2 or r.tag == 7 and p[0] == 14:
            regular = r.tag == 2
            kept = bytearray()
            for value in p if regular else p[1:]:
                vic = video_code(value)
                retain = vic not in removed
                if regular:
                    svds.append(count if retain else None)
                    count += int(retain)
                if retain:
                    kept.append(value)
            return encode_cta(r.tag, (b"" if regular else p[:1]) + bytes(kept)) if kept else None
        if r.tag == 7 and p[0] in (0x22, 0x23, 0x2A):
            result = _did_payload(
                p[0], p[1], p[2:], cap, None if p[0] == 0x23 else vtdbs, nominal=nominal,
            )
            return encode_cta(7, p[:2] + result) if result else None
        if r.tag == 6:
            formats = cap_video_formats(p, cap, references=references)
            if formats and len(formats) > len(p):
                old_vfdb = decode_video_formats(p)
                new_vfdb = decode_video_formats(formats)
                old_counts: dict[int, int] = {}
                new_counts: dict[int, int] = {}
                for desc in old_vfdb.descriptors:
                    old_counts[desc.rid] = old_counts.get(desc.rid, 0) + 1
                for desc in new_vfdb.descriptors:
                    new_counts[desc.rid] = new_counts.get(desc.rid, 0) + 1
                split_rids = [
                    f"RID {rid} ({old_counts.get(rid, 0)}->{new_counts[rid]} descriptors)"
                    for rid in new_counts
                    if new_counts[rid] > old_counts.get(rid, 0)
                ]
                growth = len(formats) - len(p)
                detail = ", ".join(split_rids) if split_rids else "descriptor layout"
                vfdb_splits.append(f"{detail}, +{growth} byte(s)")
            references = frozenset()  # Only the first VFDB can be referenced.
            return encode_cta(6, formats) if formats else None
        return r.wire

    try:
        result = rewrite_collections(edid, transform)
    except ExtensionSpaceError as exc:
        if vfdb_splits:
            raise ExtensionSpaceError(
                f"{exc} Capping to {cap} Hz splits shared-multiplier Video Format Data Block (VFDB) "
                f"descriptor(s): {'; '.join(vfdb_splits)}. "
                "Free those bytes in the CTA extension (for example, remove an unused DTD or data block) "
                "or edit the Video Format Data Block first."
            ) from exc
        raise
    if result is edid:
        return edid
    result = remap_video_references(result, svds, removed_vics=sorted(removed))
    if None in vtdbs or _type8_first(edid) != _type8_first(result):
        result = remap_vtdb_references(result, vtdbs, drop_type8=_type8_first(edid) != _type8_first(result))
    first, updated = _first_descriptor(edid), _first_descriptor(result)
    if first and updated != first:
        result = remap_vfd_references(result, drop_all=updated is None or first.rid != updated.rid)
    if None in svds:
        check_video_links(edid, result, removed=removed)
    return result


def filter_timings(
    edid: EdidData, before: Inventory, cap: int, removed: set[Mode],
    *, nominal: bool = True, synthesized: list[Signal] | None = None,
) -> EdidData:
    if not removed:
        return edid
    # Match identical DisplayID records even if the preceding CTA wrapper
    # shrinks or disappears. Extended and CTA-embedded formulas stay distinct.
    projected: dict[bytes, set[int]] = {}
    vics = set()
    for mode in removed:
        if mode.source in ("DisplayID 24", "DisplayID 2A") and not _exceeds_cap(
            mode.signal.ceiling_hz, cap, nominal=nominal,
        ):
            record = displayid_records(edid.extension(mode.block).raw)[mode.record]
            projected.setdefault(record.wire, set()).add(mode.slot)
        if (mode.source.endswith(("VIC", "4:2:0 only")) and not mode.source.endswith("HDMI VIC")
                and mode.code is not None):
            vics.add(mode.code)
    retained = [
        ESTABLISHED_TIMINGS[m.record][2]
        for m in before.modes
        if m.source == "Established" and m not in removed
    ]
    if len(retained) != len(edid.base.established_timings):
        edid = set_established_timings(edid, retained)
    codes = edid.base.established_timings_iii
    selected = [
        m.code
        for m in before.modes
        if m.block == 0 and m.source == "Established III" and m not in removed and m.code is not None
    ]
    if selected != codes:
        edid = set_established_timings_iii(edid, selected)
    edid = _standard(edid, before, removed)
    edid = _cta_timing_lists(edid, before, removed)
    edid = _detailed(edid, before, removed, cap, nominal=nominal, synthesized=synthesized)
    edid = _cta(edid, cap, vics, nominal=nominal)
    return rewrite_displayid(edid, lambda r: _did_payload(
        r.tag, r.revision or 0, r.payload, cap, projected=projected.get(r.wire), nominal=nominal,
    ))
