"""Copy timings and extension lists while keeping the local display identity."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

from .._capabilities import check_cid_match, drm_reads_vdb
from ..layout import (
    ExtensionSpaceError,
    Record,
    checksum_block,
    cta_collection,
    cta_descriptors,
    cta_extension_override,
    cta_records,
    cta_start,
    displayid_chains,
    displayid_records,
    encode_cta,
    extension_override,
    pack_cta,
    pack_displayid,
    record_groups,
    vtb_sections,
)
from ..modes import CTA_MODES
from ..parser import EdidData, Extension, parse_edid
from ..parser._common import OUI_HDMI
from ..parser.base import _descriptor_issues, _parse_detailed_timing, parse_range_limits, parse_standard_timing
from ..parser.cta import _is_microsoft_display_vsdb, _parse_3d_from_hdmi_vsdb
from ..parser.displayid import _VESA_OUI, displayid_version_issue
from ..signals import HDMI_VICS, hdmi_codes, video_code
from ..video_formats import resolve_video_reference
from ._common import format_choices, format_vic, rebind, rebind_replacement, replace_extension
from ._cta_records import rewrite_collections
from ._cta_video import _type8_code, _vtdb_targets, check_reference, remap_vtdb_references
from ._descriptors import DUMMY, base_slots, is_padding, is_timing, matching_slots, pack_cru_properties
from .base import _cru_established, _property_payload, _range_descriptor, _text_descriptor
from .blocks import paste_block_with_index, set_block_map
from .displayid import _recalculate_displayid_checksums
from .dtd import _image_size, remap_dtd_references

# A resolution copy replaces all timing-dependent data together. This preserves
# positional references across base DTDs, CTA listings and DisplayID timings.
_TIMING_DESCRIPTORS = (0xF7, 0xF8, 0xFA, 0xFD)
# Product, panel, serial/text, interface, tile, and container records.
_DISPLAY_RECORDS = (0x00, 0x01, 0x0A, 0x0B, 0x0C, 0x0D, 0x0F, 0x12, 0x20, 0x21, 0x26, 0x28, 0x29)


def _standards(data: bytes, before: int, after: int) -> None:
    for i in range(0, len(data), 2):
        pair = data[i:i + 2]
        if parse_standard_timing(pair, before) != parse_standard_timing(pair, after):
            raise ValueError(
                f"Standard timing aspect ratio changes between EDID 1.{before} and 1.{after}. "
                "Use a detailed timing to represent this resolution."
            )


def _local_dtd(row: bytes, target: EdidData, local: Sequence[bytes]) -> bytes:
    timing = _parse_detailed_timing(row)
    if not timing.h_active or not timing.v_active:
        raise ValueError("Cannot copy a timing with a zero active dimension")
    # A matching local row already has an exact size, including an
    # unspecified one. Other timings on this grid can have different sizes.
    if row in local or row in base_slots(target.base.raw):
        return row
    w, h = _image_size(target, timing.h_active, timing.frame_v_active)
    return row[:12] + bytes([w & 255, h & 255, (w >> 8) << 4 | (h >> 8)]) + row[15:]


def _copy_slots(
    rows: Sequence[bytes], local: Sequence[bytes], target: EdidData, revision: int,
    *, capacity: int, match_descriptors: bool = False, keep_source_size: bool = False,
) -> bytes:
    """Keep target metadata slots and all source timings, or fail without dropping either."""
    new = target.base.edid_revision

    def metadata(row: bytes) -> bool:
        return not is_timing(row) and not is_padding(row) and row[3] not in _TIMING_DESCRIPTORS

    omit: set[int] = set()
    if match_descriptors:
        # Match the donor's inclusion choices, never its text. An EDID file
        # has no external store of names or serials to fill in missing values.
        for tag in (0xFC, 0xFF):
            if not matching_slots(rows, tag):
                omit.update(matching_slots(local, tag))
    saved = {i: row for i, row in enumerate(local) if i not in omit and metadata(row)}
    slots = list(rows)
    available = []
    for i, row in enumerate(rows):
        if is_timing(row):
            if not keep_source_size:
                slots[i] = _local_dtd(row, target, local)
        elif metadata(row) or is_padding(row):
            available.append(i)
            if metadata(row):
                slots[i] = DUMMY
        elif row[3] == 0xFA:
            if new < 2:
                raise ValueError("Additional standard timing descriptors require EDID 1.2 or later")
            _standards(row[5:17], revision, new)
        elif row[3] == 0xFD:
            limits = parse_range_limits(row, new)
            if new < 4 and limits.timing_support not in (0, 2):
                raise ValueError("These range limits require EDID 1.4")
        elif new < 4:
            raise ValueError("Established Timings III and CVT code descriptors require EDID 1.4")
    # CTA descriptors can grow into trailing padding. Base slots are fixed.
    missing = max(0, len(saved) - len(available))
    if len(slots) + missing > capacity:
        raise ValueError("Not enough descriptor slots to preserve the destination display information")
    available.extend(range(len(slots), len(slots) + missing))
    slots.extend([DUMMY] * missing)
    # Keep local positions if possible, otherwise retain their relative order.
    positions = list(saved) if saved.keys() <= set(available) else available
    for i, row in zip(positions, saved.values(), strict=False):
        slots[i] = row
    return b"".join(slots)


def _cru_range_slots(source: bytes, revision: int, *, preserve_cvt_range: bool = False) -> list[bytes]:
    """CRU transfers five limits, then writes the recipient's range format."""
    rows = base_slots(source)
    for index in matching_slots(rows, 0xFD):
        row = rows[index]
        if issue := next(_descriptor_issues(row, source[19], source[24]), None):
            raise ValueError(issue)
        limits = parse_range_limits(row, source[19])
        if preserve_cvt_range and source[19] == revision == 4 and limits.timing_support == 4:
            rows[index] = row
            continue
        # Reuse the editor's exactness and overflow checks. Never round a CVT
        # clock up or wrap an extended rate to fit an older EDID.
        try:
            rows[index], _ = _range_descriptor(
                revision, None, limits.min_v_rate_hz, limits.max_v_rate_hz, limits.min_h_rate_khz,
                limits.max_h_rate_khz, limits.max_pixel_clock_mhz,
            )
        except ValueError as exc:
            if source[19] == revision == 4 and limits.timing_support == 4 and "multiple of 10" in str(exc):
                raise ValueError(
                    "CRU mode strips EDID 1.4 CVT display range mode to five frequency limits "
                    "(each max pixel clock must be a multiple of 10 MHz), so donor max pixel clock "
                    f"{limits.max_pixel_clock_mhz:g} MHz cannot fit. Pass preserve_cvt_range=True to keep "
                    "the validated EDID 1.4 CVT 0xFD bytes."
                ) from exc
            raise
    return rows


def _copy_base(
    target: EdidData, donor: EdidData, match_descriptors: bool, *, cru_properties: bool, file_layout: bool = False,
    retained: Sequence[bytes] = (), preserve_cvt_range: bool = False,
) -> bytes:
    base = bytearray(target.base.raw)
    source = donor.base.raw
    old, new = source[19], base[19]
    _standards(source[38:54], old, new)
    base[35:54] = source[35:54]
    rows = (
        _cru_range_slots(source, new, preserve_cvt_range=preserve_cvt_range)
        if cru_properties else base_slots(source)
    )
    # Only base EDID 1.4 adds the two borders to each total. The raw CRU draft copies bytes intentionally.
    if not file_layout and (old == 4) != (new == 4) and any(is_timing(row) and any(row[15:17]) for row in rows):
        bordered = [i + 1 for i, row in enumerate(rows) if is_timing(row) and any(row[15:17])]
        raise ValueError(
            f"Base timing borders in slot(s) {format_choices(bordered)} change the totals "
            f"between EDID 1.{old} and 1.{new}"
        )
    base[54:126] = _copy_slots(
        rows, base_slots(target.base.raw), target, old, capacity=4, match_descriptors=match_descriptors,
        keep_source_size=file_layout,
    )
    if retained:
        slots = base_slots(bytes(base))
        free = [i for i, row in enumerate(slots) if is_padding(row)]
        if len(free) < len(retained):
            raise ValueError("Not enough descriptor slots to restore the destination text")
        for index, row in zip(free, retained, strict=False):
            slots[index] = row
        base[54:126] = b"".join(slots)
    preferred = is_timing(bytes(base[54:72]))
    if new >= 3 and not preferred:
        raise ValueError("The destination requires a preferred detailed timing in the first base slot")
    if old == new == 4 and source[20] & base[20] & 0x80:
        # CRU copies color depth and color encodings between digital 1.4 displays.
        # The interface nibble and physical characteristics belong to the target.
        base[20] = (base[20] & 0x8F) | (source[20] & 0x70)
        base[24] = (base[24] & 0xE7) | (source[24] & 0x18)
    base[126] = source[126]
    if file_layout:
        # Before CRU DisplayClass::FixData, byte 37 belongs to the source
        # and the recipient still supplies the native/preferred bit.
        if new == 4 and base[20] & 0xF0 == 0xF0:
            base[20] &= 0x8F  # CRU reads reserved digital depth as undefined.
        raw = bytes(base)
        slots = base_slots(raw)
        for tag, title in ((0xFC, "Monitor name"), (0xFF, "Monitor serial")):
            for index in matching_slots(slots, tag):
                # CRU stops at NUL or LF, then writes LF and space padding.
                value = _property_payload(slots[index])
                slots[index] = _text_descriptor(tag, title, value.decode("ascii"), None) if value else DUMMY
        return checksum_block(pack_cru_properties(raw, slots, range_flag=True))
    base[37] = (source[37] & 128) | (target.base.raw[37] & 127)  # manufacturer-specific modes
    if (old == 4) == (new == 4):
        base[24] = (base[24] & 0xFC) | (source[24] & 3)
    elif new == 4:
        # 1.3 "preferred present" doesn't guarantee the 1.4 native flag.
        base[24] = (base[24] & 0xFC) | int(donor.base.display_range_limits is not None)
    else:
        base[24] = (base[24] & 0xFC) | (2 if preferred else 0)
    return checksum_block(base)


def _local_display_record(record: Record) -> bool:
    """Keep local product and interface records, including opaque revisions of the VESA block."""
    return record.tag in _DISPLAY_RECORDS or (record.tag == 0x7E and record.payload.startswith(_VESA_OUI))


def _display_identity(raw: bytes) -> list[bytes]:
    return [r.wire for r in displayid_records(raw) if _local_display_record(r)]


def _display_use(raw: bytes, use: int) -> bytes:
    """Set the first section's product type or primary use case."""
    section = bytearray(raw)
    section[3] = use
    return _recalculate_displayid_checksums(section)


def _copy_displayid(raw: bytes, local: bytes | None) -> bytes:
    if issue := displayid_version_issue(raw[1]):
        raise ValueError(issue)
    saved = _display_identity(local) if local is not None else []
    if local and saved and local[1] >> 4 != raw[1] >> 4:
        raise ValueError("Incompatible DisplayID versions for the destination product and interface records")
    if local and local[1] >> 4 == raw[1] >> 4 and local[3] != raw[3]:
        raw = _display_use(raw, local[3])
    if _display_identity(raw) == saved:
        return raw
    # Place product information before mode lists, keeping all other records in order.
    rows = saved + [r.wire for r in displayid_records(raw) if not _local_display_record(r)]
    if not rows:
        raise ValueError("No DisplayID records remain after removing the source display identity")
    return pack_displayid(raw, rows)


def _local_section(target: EdidData, donor: EdidData, raw: bytes, local: bytes | None) -> bytes:
    """Transfer a data section using the selected local display's physical details."""
    if raw[0] == 2:
        pos = cta_start(raw)
        # A revision 3 collection can give up trailing zero fill if a
        # retained descriptor would otherwise overlap the checksum.
        records = [r.wire for r in cta_records(raw)] if raw[1] == 3 else None
        start = 4 + sum(map(len, records)) if records is not None else pos
        desc = _copy_slots(
            cta_descriptors(raw), cta_descriptors(local) if local else (), target, donor.base.edid_revision,
            capacity=(127 - start) // 18,
        )
        if records is not None and pos + len(desc) > 127:
            return pack_cta(raw, records, (desc[i:i + 18] for i in range(0, len(desc), 18)))
        block = bytearray(raw)
        if desc:
            block[2] = pos
            block[pos:pos + len(desc)] = desc
        return checksum_block(block)
    if raw[0] == 0x10:
        timings, _, standard = vtb_sections(raw)
        _standards(b"".join(standard), donor.base.edid_revision, target.base.edid_revision)
        previous = vtb_sections(local)[0] if local else ()
        detail = b"".join(_local_dtd(row, target, previous) for row in timings)
        return checksum_block(raw[:5] + detail + raw[5 + len(detail):])
    if raw[0] == 0x70:
        return _copy_displayid(raw, local)
    return raw


def _copy_extensions(target: EdidData, donor: EdidData, *, defaults: frozenset[int] = frozenset()) -> bytes:
    # Reserve defaults before matching by type. An earlier type change must
    # not consume the metadata of a block that stays in its original slot.
    available = [e for e in target.extensions if e.index not in defaults]
    cta = [e.raw for e in available if e.tag == 2]
    vtb = (e.raw for e in available if e.tag == 0x10)
    did = displayid_chains(e.raw for e in available)
    # Keep display information, localized identity and DPVL packet capabilities with the recipient.
    # Match whole blocks by tag, including any DPVL version we cannot decode.
    local_info = {tag: [e.raw for e in available if e.tag == tag] for tag in (0x40, 0x50, 0x60)}
    result: list[bytes] = []
    for ext in donor.extensions:
        if ext.index in defaults:
            result.append(target.extension(ext.index).raw)
            continue
        if ext.tag in local_info:
            if not local_info[ext.tag]:
                if ext.tag == 0x60:
                    raise ValueError(
                        f"Cannot copy foreign DPVL-EXT (Display Packet Video Link) packet capabilities "
                        f"from donor extension {ext.index}"
                    )
                label = (
                    "Display Information (DI-EXT)"
                    if ext.tag == 0x40
                    else "Localized Strings (LS-EXT, localized text)"
                )
                raise ValueError(
                    f"Cannot copy foreign {label} from donor extension {ext.index}"
                )
            result.append(local_info[ext.tag].pop(0))
            continue
        local = None
        if ext.tag == 2 and cta:
            local = cta.pop(0)
        elif ext.tag == 0x10:
            local = next(vtb, None)
        elif ext.tag == 0x70 and did.get(ext.raw[1] >> 4):
            local = did[ext.raw[1] >> 4].pop(0)
        result.append(_local_section(target, donor, ext.raw, local))
    # Preserve unconflicting target-local DI-EXT, LS-EXT, and DPVL-EXT blocks when the donor omits them.
    for tag in (0x40, 0x50, 0x60):
        for leftover in local_info[tag]:
            if len(result) >= 255:
                raise ValueError(
                    "Cannot preserve target-local metadata extensions: EDID cannot exceed 255 extensions"
                )
            result.append(leftover)
    # Preserve unconflicting target-local DisplayID identity/interface records when the donor omits them.
    for major, chain in sorted(did.items()):
        saved_records = [rec for raw in chain for rec in _display_identity(raw)]
        if not saved_records:
            continue
        candidates = [i for i, raw in enumerate(result) if raw[0] == 0x70 and raw[1] >> 4 == major]
        if candidates:
            placed = False
            for target_pos in candidates:
                dest_raw = result[target_pos]
                dest_recs = list(displayid_records(dest_raw))
                existing_local = [r.wire for r in dest_recs if _local_display_record(r)]
                existing_tags = {r.tag for r in dest_recs if _local_display_record(r)}
                extra = [
                    w for w in saved_records
                    if w not in existing_local
                    and not (w[0] in (0x00, 0x01, 0x20, 0x21) and w[0] in existing_tags)
                ]
                non_local = [r.wire for r in dest_recs if not _local_display_record(r)]
                try:
                    result[target_pos] = pack_displayid(dest_raw, existing_local + extra + non_local)
                    placed = True
                    break
                except ExtensionSpaceError:
                    continue
            if not placed:
                raise ValueError(
                    "Cannot preserve DisplayID product or connector information: insufficient space in DisplayID"
                )
        else:
            if len(result) >= 255:
                raise ValueError(
                    "Cannot preserve DisplayID product or connector information: EDID cannot exceed 255 extensions"
                )
            template = chain[0]
            head = bytes([0x70, template[1], 121, template[3], 0]).ljust(128, b"\0")
            block = pack_displayid(head, saved_records)
            insert_at = next(
                (i for i, raw in enumerate(result) if raw[0] == 0x70 and raw[1] >> 4 > major),
                len(result),
            )
            result.insert(insert_at, block)
    for raw in cta:
        _copy_slots((), cta_descriptors(raw), target, donor.base.edid_revision, capacity=0)
    if result and cta_extension_override(result[0]) is not None:
        patched = bytearray(result[0])
        patched[6] = len(result)
        result[0] = checksum_block(patched)
    elif result and any(blk[0] == 0xF0 for blk in result):
        for idx, blk in enumerate(result):
            if blk[0] == 0xF0:
                entries = bytes(b[0] for b in result[idx + 1:idx + 127])
                result[idx] = checksum_block((b"\xf0" + entries).ljust(128, b"\0"))
    return b"".join(result)


@dataclass
class _Carrier:
    # Physical positions can change while the local declarations stay the same.
    blocks: set[int] = field(default_factory=set, compare=False)
    addresses: list[bytes] = field(default_factory=list)
    usage: list[bytes] = field(default_factory=list)
    fields: dict[int, list[bytes]] = field(default_factory=lambda: {2: [], 0x21: [], 8: []})


def _hardware(edid: EdidData, index: int | None, defaults: frozenset[int]) -> dict[int, _Carrier]:
    """Match direct CTA and each DisplayID generation independently, as in _copy_extensions."""
    carriers: dict[int, _Carrier] = {}
    extensions = edid.extensions if index is None else (edid.extension(index),)
    for ext in extensions:
        if ext.index in defaults or ext.tag not in (2, 0x70):
            continue
        key = ext.raw[1] >> 4 if ext.tag == 0x70 else 0
        carrier = carriers.setdefault(key, _Carrier())
        carrier.blocks.add(ext.index)
        for group in record_groups(ext.raw):
            for r in group:
                p = r.payload
                if r.tag == 3 and p.startswith(OUI_HDMI):
                    carrier.addresses.append(p[3:5])
                elif r.tag == 3 and _is_microsoft_display_vsdb(p):
                    carrier.usage.append(r.wire)
                elif r.tag == 7 and p[0] in carrier.fields:
                    carrier.fields[p[0]].append(p[2:] if p[0] == 8 else r.wire)
    return carriers


def _retain_hardware(
    target: EdidData, result: EdidData, *, index: int | None = None, defaults: frozenset[int] = frozenset(),
) -> EdidData:
    # A restored slot already owns its records. Neither borrow its identifiers
    # for a supplied block nor rewrite it as the surrounding block types move.
    current = _hardware(target, index, defaults)
    incoming = _hardware(result, index, defaults)
    preserve_usage = any(carrier.usage for carrier in current.values())
    for key in sorted(current.keys() | incoming.keys()):
        local = current.get(key, _Carrier())
        copied = incoming.get(key, _Carrier())
        if preserve_usage and len(local.usage) != len(copied.usage):
            raise ValueError("Cannot preserve the destination Microsoft display usage and identifier")
        if local != copied:
            result = _retain_carrier(result, local, copied)
    return result


def _retain_carrier(result: EdidData, local: _Carrier, copied: _Carrier) -> EdidData:
    current, incoming = local.addresses, copied.addresses
    if bool(current) != bool(incoming):
        raise ValueError(
            "HDMI support must use the same carrier to preserve the local CEC physical address "
            f"(target has {len(current)} HDMI VSDB record(s), donor has {len(incoming)})"
        )
    if len(set(current)) == 1:
        current = current[:1] * len(incoming)
    if len(current) != len(incoming):
        raise ValueError(
            f"Ambiguous HDMI physical addresses across the selected extensions "
            f"(target has {len(current)}, donor has {len(incoming)})"
        )
    addresses = iter(current)
    saved_usage = iter(local.usage)
    to_append: list[bytes] = []
    field_labels = {2: "DDDB", 0x21: "PIDB", 8: "image size"}
    for tag, entries in local.fields.items():
        if any(any(entry) for entry in entries) and len(entries) != len(copied.fields[tag]):
            if tag in (2, 0x21) and not copied.fields[tag] and copied.blocks:
                to_append.extend(entries)
                continue
            label = field_labels.get(tag, f"tag 0x{tag:02X}")
            raise ValueError(
                f"Cannot preserve the destination CTA product, device or image size information "
                f"({label}: target has {len(entries)}, donor has {len(copied.fields[tag])})"
            )
    saved = {tag: iter(entries) for tag, entries in local.fields.items()}

    def keep_local(record: Record) -> bytes | None:
        p = record.payload
        if record.tag == 3 and p.startswith(OUI_HDMI):
            return record.wire[:4] + next(addresses) + p[5:]
        if record.tag == 3 and _is_microsoft_display_vsdb(p):
            return next(saved_usage, None)
        if record.tag == 7 and p[0] == 8:
            # Only the first byte after the tag references a timing.
            return encode_cta(7, p[:2] + next(saved[8], b""))
        if record.tag == 7 and p[0] in saved:
            return next(saved[p[0]], None)
        return record.wire

    updated = rewrite_collections(result, keep_local, blocks=frozenset(copied.blocks))
    if to_append:
        # Append preserved PIDB/DDDB records into the first available carrier block in copied.blocks.
        placed = False
        for blk_idx in sorted(copied.blocks):
            ext = updated.extension(blk_idx)
            try:
                if ext.tag == 2 and ext.raw[1] == 3:
                    rows = [r.wire for r in cta_records(ext.raw)] + to_append
                    updated = replace_extension(updated, blk_idx, pack_cta(ext.raw, rows))
                    placed = True
                    break
                if ext.tag == 0x70:
                    recs = list(displayid_records(ext.raw))
                    cta_pos = next((i for i, r in enumerate(recs) if r.tag == 0x81), None)
                    if cta_pos is not None:
                        child = recs[cta_pos]
                        existing_wire = b"".join(
                            r.wire for r in cta_collection(child.payload, 0, len(child.payload))
                        )
                        new_payload = existing_wire + b"".join(to_append)
                        if len(new_payload) > 255:
                            continue
                        new_wire = bytes([0x81, child.revision or 0, len(new_payload)]) + new_payload
                        new_recs = [r.wire for r in recs]
                        new_recs[cta_pos] = new_wire
                        updated = replace_extension(updated, blk_idx, pack_displayid(ext.raw, new_recs))
                        placed = True
                        break
            except ValueError:
                continue
        if not placed:
            raise ValueError(
                "Not enough space to preserve destination CTA PIDB/DDDB metadata in the copied extensions"
            )
    return updated


def _local_cta_header(target: EdidData, block: bytes, local: bytes | None, index: int | None) -> bytes:
    """The receiver owns the count override and the shared CTA header."""
    rows = [r.wire for r in cta_records(block)]
    if cta_extension_override(block) is not None:
        del rows[0]
    if local and cta_extension_override(local) is not None:
        rows.insert(0, local[4:7])
    flags = next((e.raw[3] for e in target.extensions if e.tag == 2 and e.index != index and e.raw[1] >= 2), block[3])
    return pack_cta(block, rows, flags=flags)


def _dtd_slots(doc: EdidData) -> list[tuple[int, int, bytes]]:
    """CTA numbers base and physical CTA DTDs. Image sizes belong to the recipient."""
    def timing_key(owner: int, row: bytes) -> bytes:
        # The same DTD bytes can select a different signal across base revisions.
        # Include the revision only when EDID 1.4 counts the borders separately.
        key = row[:12] + row[15:]
        if owner == 0 and doc.base.edid_revision == 4 and any(row[15:17]):
            key += doc.base.raw[18:20]
        return key

    groups = [(0, base_slots(doc.base.raw))]
    groups.extend((e.index, list(cta_descriptors(e.raw))) for e in doc.extensions if e.tag == 2)
    return [
        (owner, slot, timing_key(owner, row))
        for owner, rows in groups
        for slot, row in enumerate(r for r in rows if is_timing(r))
    ]


@dataclass(frozen=True)
class _Slot:
    owner: int
    collection: int  # -1 for a physical CTA, otherwise the embedded collection ordinal
    position: int


_Video = tuple[_Slot, int]
_Timing = tuple[_Slot, bytes]


def _reference_targets(
    doc: EdidData, owners: dict[int, int] | None = None,
) -> tuple[list[_Video], dict[int, _Timing]]:
    """Resolve each ordinal to a physical slot and the timing advertised there."""
    def owner(index: int) -> int:
        return index if owners is None else owners[index]

    links = {
        129 + i: (_Slot(owner(block), -1, slot), row)
        for i, (block, slot, row) in enumerate(_dtd_slots(doc)[:16])
    }
    video: list[_Video] = []
    timing = 145
    for ext in doc.extensions:
        for group_index, group in enumerate(record_groups(ext.raw)):
            block = owner(ext.index)
            collection = -1 if ext.tag == 2 else group_index
            svd = vtdb = 0
            for r in group:
                p = r.payload
                if r.tag == 2:
                    for value in p:
                        video.append((_Slot(block, collection, svd), video_code(value)))
                        svd += 1
                elif r.tag == 6:
                    links.setdefault(161, (_Slot(block, collection, 0), p))
                elif r.tag == 7 and p[0] == 0x23:
                    links.setdefault(254, (_Slot(block, collection, 0), p))
                elif r.tag == 7 and p[0] in (0x22, 0x2A):
                    for target in _vtdb_targets(r):
                        if timing <= 160:
                            links[timing] = (_Slot(block, collection, vtdb), target)
                            timing += 1
                            vtdb += 1
    return video, links


@dataclass
class _LinkedPositions:
    positions: set[int] = field(default_factory=set)
    references: set[int] = field(default_factory=set)
    hdmi_vics: set[int] = field(default_factory=set)
    only_420: set[int] = field(default_factory=set)

    def check_hdmi(self, regular: set[int], *, allow_unknown: bool) -> None:
        # HDMI aliases require regular CTA modes, unlike named preference and native references.
        for code in self.hdmi_vics:
            alias = HDMI_VICS.get(code)
            if alias is None and allow_unknown:
                continue
            if alias not in regular:
                raise ValueError("An HDMI resolution needs its matching CTA code in the supplied blocks")


def _linked_positions(blocks: Sequence[bytes], video_count: int) -> _LinkedPositions:
    linked = _LinkedPositions()
    for block in blocks:
        if block[0] == 2 and block[1] >= 2:
            # The native count is an implicit reference to the first N DTDs.
            linked.references.update(range(129, 129 + (block[3] & 15)))
        for group in record_groups(block):
            for r in group:
                p = r.payload
                if r.tag == 7 and p[0] in (8, 13):
                    linked.references.update(p[1:2] if p[0] == 8 else p[1:])
                elif r.tag == 7 and p[0] == 14:
                    linked.only_420.update(video_code(v) for v in p[1:])
                elif r.tag == 7 and p[0] == 15:
                    if len(p) == 1:
                        linked.positions.update(range(video_count))
                    else:
                        mask = int.from_bytes(p[1:], "little")
                        linked.positions.update(i for i in range(mask.bit_length()) if mask & 1 << i)
                elif r.tag == 3 and p.startswith(OUI_HDMI):
                    linked.hdmi_vics.update(hdmi_codes(p))
                    issues: list[str] = []
                    for mode in _parse_3d_from_hdmi_vsdb(p, issues):
                        if mode.vic_index == -1:
                            linked.positions.update(range(min(16, video_count)))
                        else:
                            linked.positions.add(mode.vic_index)
                    if issues:
                        raise ValueError("Cannot copy ambiguous HDMI 3D references")
    return linked


def _reference_key(ref: int) -> int:
    return 161 if 161 <= ref <= 175 else ref


def check_isolated_links(source: EdidData, index: int) -> None:
    """An isolated block provides no evidence of the original modes in other slots."""
    _check_indexed_links(source, frozenset({index}), [source.extension(index).raw])


def _drm_key(document: EdidData, index: int) -> tuple[bool, int]:
    # Linux visits all physical CTA collections, then those inside DisplayID.
    return document.extension(index).tag == 0x70, index


def _drm_video(rows: list[_Video]) -> list[_Video]:
    # Keep file order within each group even when the owner numbers are translated.
    return sorted(rows, key=lambda row: row[0].collection >= 0)[:64]


def _donor_owners(doc: EdidData, supplied: int) -> dict[int, int]:
    """Identify the pasted block separately from the other CTAs and DisplayIDs."""
    owners = {0: 0, supplied: -1}
    for tag in (2, 0x70):
        others = (e.index for e in doc.extensions if e.tag == tag and e.index != supplied)
        owners.update({owner: number for number, owner in enumerate(others, 1)})
    return owners


def _append_origins(before: EdidData, after: EdidData, added: int) -> dict[int, int]:
    """Exclude the insertion and any new block maps when locating old extensions."""
    old = (e.index for e in before.extensions if e.tag != 0xF0)
    new = (e.index for e in after.extensions if e.tag != 0xF0 and e.index != added)
    return {0: 0, added: -1, **dict(zip(new, old, strict=True))}


def _remap_cta_timings(
    before: EdidData, after: EdidData, references: set[int], blocks: frozenset[int], *,
    old_owners: dict[int, int] | None = None, new_owners: dict[int, int] | None = None,
) -> EdidData:
    """Type VII/X share sixteen positions. Never borrow another copy if a slot disappears."""
    needed = {ref for ref in references if 145 <= ref <= 160}
    if not needed:
        return after
    _, original = _reference_targets(before, old_owners)
    _, current = _reference_targets(after, new_owners)
    available = {target: ref - 145 for ref, target in current.items() if 145 <= ref <= 160}
    if any(ref not in original or original[ref] not in available for ref in needed):
        raise ValueError("Paste would redirect a Type VII/X timing or move it beyond the first 16")
    positions = [available.get(original[ref]) for ref in range(145, 161) if ref in original]
    if all(positions[ref - 145] == ref - 145 for ref in needed):
        return after
    return remap_vtdb_references(after, positions, blocks=blocks)


def _remap_retained_timings(
    before: EdidData, after: EdidData, supplied: frozenset[int], *, origins: dict[int, int] | None = None,
) -> EdidData:
    """Keep each recipient link on its original block and local timing slot."""
    retained = frozenset(e.index for e in after.extensions if e.tag in (2, 0x70) and e.index not in supplied)
    blocks = [before.extension(origins[i] if origins else i).raw for i in retained]
    refs = _linked_positions(blocks, 0).references
    after = _remap_cta_timings(before, after, refs, retained, new_owners=origins)
    if not any(129 <= ref <= 144 for ref in refs):
        return after
    slots = {key: i for i, key in enumerate(_dtd_slots(before))}
    order = [
        slots.get((origins[owner] if origins else owner, slot, row))
        for owner, slot, row in _dtd_slots(after)
    ]
    if order == list(range(len(slots))):
        return after
    # A native prefix cannot skip a newly inserted timing, even an identical one.
    native = max((b[3] & 15 for b in blocks if b[0] == 2 and b[1] >= 2), default=0)
    if order[:native] != list(range(native)):
        raise ValueError(
            f"Paste would redirect a native detailed timing (native prefix count {native}). "
            "Copy all resolutions together with copy_resolutions."
        )
    if any(ref - 129 not in order for ref in refs if 129 <= ref <= 144):
        missing_refs = format_choices(sorted(ref - 128 for ref in refs if 129 <= ref <= 144 and ref - 129 not in order))
        raise ValueError(
            f"Paste would redirect a referenced detailed timing (DTD #{missing_refs}). "
            "Copy all resolutions together with copy_resolutions."
        )
    return remap_dtd_references(after, order, blocks=retained, preserve=True)


def _check_links(
    before: EdidData, after: EdidData, blocks: Sequence[bytes], *, retained: bool = False,
    old_owners: dict[int, int] | None = None, new_owners: dict[int, int] | None = None,
) -> None:
    """Default blocks keep literal ordinals. Paste remaps owned links before this check."""
    old, original = _reference_targets(before, old_owners)
    new, current = _reference_targets(after, new_owners)
    linked = _linked_positions(blocks, max(len(old), len(new)))
    if linked.hdmi_vics:
        linked.check_hdmi({vic for _, vic in new}, allow_unknown=True)
    positions = linked.positions
    shifted = sorted(i for i in positions if i >= min(len(old), len(new)) or old[i] != new[i])
    if shifted:
        i = shifted[0]
        was = format_vic(old[i][1]) if i < len(old) else "missing"
        now = format_vic(new[i][1]) if i < len(new) else "missing"
        raise ValueError(
            f"Paste would redirect a 4:2:0 or HDMI 3D reference at video slot {i} ({was} -> {now}). "
            "Copy all resolutions together with copy_resolutions."
        )
    if positions and drm_reads_vdb(after):
        # The document check above has already bounded every position.
        # Linux uses at most 64 map bits and 16 HDMI 3D slots.
        old_drm, new_drm = _drm_video(old), _drm_video(new)
        drm_shifted = sorted(i for i in positions if i < 64 and old_drm[i] != new_drm[i])
        if drm_shifted:
            i = drm_shifted[0]
            was = format_vic(old_drm[i][1]) if i < len(old_drm) else "missing"
            now = format_vic(new_drm[i][1]) if i < len(new_drm) else "missing"
            raise ValueError(
                f"Paste would redirect a Linux 4:2:0 or HDMI 3D reference at Linux video slot {i} "
                f"({was} -> {now}; Linux scans physical CTA blocks before embedded DisplayID 0x81). "
                "Copy all resolutions together with copy_resolutions."
            )
    for ref in linked.references:
        if (retained and 129 <= ref <= 160) or (old_owners is not None and 145 <= ref <= 160):
            # The retained records and supplied Type VII/X links have already been remapped.
            continue
        key = _reference_key(ref)
        if key not in original and key not in current:
            # A named VIC may move, but a restored preference still needs
            # the mode in the new ordinary or 4:2:0-only list.
            check_reference(after, ref)
            continue
        if key not in original or key not in current or original[key][0] != current[key][0]:
            raise ValueError(
                f"Paste would redirect a donor preference or native timing (reference {ref}) to another slot. "
                "Copy all resolutions together with copy_resolutions."
            )
        previous, revised = original[key][1], current[key][1]
        if previous == revised:
            continue
        # A reference selects one DMT or one rate of the first VFD, even
        # when the block containing it also advertises unrelated formats.
        if ref == 254 and _type8_code(previous) == _type8_code(revised):
            continue
        if key == 161 and resolve_video_reference(previous, ref) == resolve_video_reference(revised, ref):
            continue
        raise ValueError(
            f"Paste would redirect a video preference or native timing (reference {ref}). "
            "Copy all resolutions together with copy_resolutions."
        )


def _check_default_links(before: EdidData, after: EdidData, indices: Collection[int]) -> None:
    """A default keeps its physical slot and cannot supply a missing 2.x primary."""
    def first_v2(document: EdidData) -> int | None:
        return next((e.index for e in document.extensions if e.tag == 0x70 and e.raw[1] >> 4 == 2), None)

    # CRU can already use zero in the first header. Compare positions, not the use byte
    # or the section contents, since several continuations can be byte-identical.
    first = first_v2(after)
    if first is not None and first in indices and first != first_v2(before):
        raise ValueError("A default cannot promote a DisplayID 2.x continuation to the primary section")
    _check_links(before, after, [e.raw for e in after.extensions if e.index in indices])


def _check_indexed_links(
    donor: EdidData, indices: frozenset[int], blocks: list[bytes], *, template_defaults: tuple[int, ...] | None = None,
) -> None:
    """Prove the selected targets using the supplied base and block map when present."""
    video, links = _reference_targets(donor)
    if template_defaults is None:
        omitted = [(e.index, e.tag) for e in donor.extensions if e.index not in indices]
    else:
        # The retained map fixes omitted tags. Without it any omitted slot
        # might be a physical CTA, first in Linux order even after DisplayID.
        first_block = donor.extension(1).raw if 1 in indices else b""
        mapped = first_block[:1] == b"\xf0"
        omitted = [(i, first_block[i - 1] if mapped else 2) for i in template_defaults]
    missing_video = [(i, tag) for i, tag in omitted if tag in (2, 0x70)]
    missing = missing_video[0][0] if missing_video else len(donor.extensions) + 1
    # Only physical CTAs add extension DTDs.
    missing_cta = next((i for i, tag in missing_video if tag == 2), None)
    # An all-modes map or shared HDMI 3D flag could also claim the first unseen mode.
    unseen = template_defaults is not None and bool(missing_video)
    linked = _linked_positions(blocks, len(video) + int(unseen))
    positions = linked.positions
    if any(i >= len(video) or video[i][0].owner >= missing for i in positions):
        omitted_ids = format_choices(i for i, _ in missing_video)
        raise ValueError(
            f"A 4:2:0 or HDMI 3D reference may use another block (missing source block(s): {omitted_ids}). "
            "Supply the missing source blocks."
        )
    if positions and missing_video and drm_reads_vdb(donor):
        drm = _drm_video(video)
        first = min((tag == 0x70, i) for i, tag in missing_video)
        if any(_drm_key(donor, drm[i][0].owner) >= first for i in positions if i < 64):
            omitted_ids = format_choices(i for i, _ in missing_video)
            raise ValueError(
                f"A Linux 4:2:0 or HDMI 3D reference may use another block (missing source block(s): {omitted_ids}). "
                "Supply the source blocks."
            )
    regular = {vic for slot, vic in video if slot.owner in indices}
    linked.check_hdmi(regular, allow_unknown=template_defaults is not None)
    codes = regular | linked.only_420
    for ref in sorted(linked.references):
        if ref in CTA_MODES and ref not in codes:
            raise ValueError("A video preference needs its matching VIC in the supplied blocks")
        if template_defaults is None and 129 <= ref <= 144:
            # DTD numbering in extension-only files starts in the absent donor base block.
            raise ValueError("A preference or native timing can refer to another block. Supply the donor base block.")
        key = _reference_key(ref)
        limit = missing_cta if 129 <= ref <= 144 else missing
        if key in links and limit is not None and links[key][0].owner >= limit:
            raise ValueError("Cannot verify a video preference without its source blocks")


def copy_indexed_blocks(target: EdidData, donor: EdidData, indices: tuple[int, ...]) -> EdidData:
    """Localize validated same-slot donors in one pass, without renumbering other blocks."""
    from ..validation import validated_document

    selected = frozenset(indices)
    incoming = [donor.extension(i).raw for i in indices]
    _check_indexed_links(donor, selected, incoming)
    parts = [target.base.raw, *(e.raw for e in target.extensions)]
    for index, block in zip(indices, incoming, strict=True):
        local = parts[index]
        if local == block:
            continue
        localized = _local_section(target, donor, block, local)
        if block[:2] == b"\x02\x03":
            # The combined donor already agrees with any retained CTA headers.
            localized = _local_cta_header(donor, localized, local, index)
        parts[index] = localized
    # No intermediate mixture of the new lists and old maps is a candidate.
    result = _remap_retained_timings(target, parse_edid(b"".join(parts)), selected)
    for index in indices:
        result = _retain_hardware(target, result, index=index)
    result = validated_document(result.raw)
    _check_links(target, result, [e.raw for e in target.extensions if e.index not in selected], retained=True)
    _check_links(donor, result, incoming)
    return result


def replace_indexed_blocks(
    original: EdidData, donor: EdidData, indices: tuple[int, ...],
) -> EdidData:
    """An indexed file must prove the meaning of any links without a donor base or omitted blocks."""
    selected = frozenset(indices)
    _check_indexed_links(donor, selected, [donor.extension(i).raw for i in indices])
    reserved = frozenset(ext.index for ext in donor.extensions if ext.index not in selected)
    return _replace_sections(original, donor, donor.base.raw, reserved)


def _replace_sections(original: EdidData, donor: EdidData, base: bytes, reserved: frozenset[int]) -> EdidData:
    """Keep the original bytes of reserved slots and verify references from both sets of blocks."""
    from ..validation import validated_document

    for index in sorted(reserved):
        if not 1 <= index <= min(len(original.extensions), len(donor.extensions)):
            raise ValueError(
                f"Missing extension {index} (target has {len(original.extensions)} extension(s), "
                f"donor has {len(donor.extensions)}). Each display must supply the selected original block."
            )
    ext_bytes = _copy_extensions(original, donor, defaults=reserved)
    ext_count = len(ext_bytes) // 128
    if ext_count != base[126] and not (ext_bytes and cta_extension_override(ext_bytes[:128]) is not None):
        base = checksum_block(base[:126] + bytes([ext_count, 0]))
    raw = base + ext_bytes
    result = validated_document(_retain_hardware(original, parse_edid(raw), defaults=reserved).raw)
    for index in sorted(reserved):
        if result.extension(index).raw != original.extension(index).raw:
            raise ValueError(f"Cannot retain original extension {index} intact. Supply that block explicitly.")
    _check_default_links(original, result, reserved)
    _check_links(donor, result, [ext.raw for ext in donor.extensions if ext.index not in reserved])
    return result


def copy_model_resolutions(
    edid: EdidData, source: bytes, defaults: tuple[int, ...], *, match_descriptors: bool = False,
) -> EdidData:
    """A model transfer has the whole donor even when a recipient keeps its own selected blocks."""
    from ..validation import validated_document

    if not defaults:
        return copy_resolutions(edid, source, match_descriptors=match_descriptors)
    target = validated_document(edid.raw)
    donor = validated_document(source)
    base = _copy_base(target, donor, match_descriptors, cru_properties=False)
    return rebind_replacement(edid, _replace_sections(target, donor, base, frozenset(defaults)))


def _cru_base(base: bytes, rows: Sequence[bytes] | None = None) -> bytes:
    """CRU 1.5.3 filters established modes and emits range, name, then serial after timings."""
    result = pack_cru_properties(base, base_slots(base) if rows is None else rows, range_flag=True)
    # CRU DisplayClass::FixData marks the first detailed timing preferred.
    # In 1.4 the bit also declares the native format. Only the requested
    # CRU mode makes that assertion, and only for an actual first timing.
    if base[19] in (3, 4) and is_timing(bytes(result[54:72])):
        result[24] |= 2
    result[35:38] = _cru_established(base)
    return checksum_block(bytes(result))


def _retained_text(
    target: bytes, source: bytes, name: str | None, serial: str | None,
) -> list[bytes]:
    """A donor requests presence only. It never supplies the recipient's text."""
    rows = []
    for tag, label, text in ((0xFC, "Monitor name", name), (0xFF, "Monitor serial", serial)):
        if text is None:
            continue
        if matching_slots(base_slots(target), tag):
            raise ValueError(f"{label} is already present on the destination")
        row = _text_descriptor(tag, label, text, None)
        if matching_slots(base_slots(source), tag):
            rows.append(row)
    return rows


def _cru_file_base(
    target: bytes, source: EdidData, retained_name: str | None, retained_serial: str | None,
) -> bytes:
    """Apply the same selective base rules whether the donor supplies every extension or leaves defaults."""
    from ..validation import validated_document

    if not isinstance(target, bytes) or len(target) > 8 * 128:
        raise ValueError("CRU file layout requires a complete recipient of up to eight blocks")
    local = validated_document(target)
    if local.base.edid_revision < 3 or source.raw[18:20] not in (b"\x01\x03", b"\x01\x04"):
        raise ValueError("CRU file layout requires EDID 1.3 or 1.4")
    retained = _retained_text(target, source.raw, retained_name, retained_serial)
    return _copy_base(local, source, match_descriptors=True, cru_properties=True, file_layout=True, retained=retained)


def cru_file_copy(
    target: bytes, donor: bytes, *, retained_name: str | None = None, retained_serial: str | None = None,
) -> bytes:
    """Reproduce CRU selective file import before display normalization, for an offline draft only.

    The donor supplies the detailed timing sizes, manufacturer timing bits and
    entire extension list, including any HDMI address or panel identifiers.
    As with paste, requested name and serial text may come from hidden local fields.
    This file operation is deliberately outside the display edit registry.
    """
    from ..validation import validate_draft, validated_document

    if not isinstance(donor, bytes) or len(donor) > 8 * 128:
        raise ValueError("CRU file layout requires a complete donor of up to eight blocks")
    base = _cru_file_base(target, validated_document(donor), retained_name, retained_serial)
    candidate = base + donor[128:]
    validate_draft(candidate)
    return candidate


def copy_resolutions(
    edid: EdidData, source: bytes, *, match_descriptors: bool = False, cru_mask: bool = False,
    retained_name: str | None = None, retained_serial: str | None = None,
    restored_blocks: list[int] | None = None, preserve_cvt_range: bool = False,
) -> EdidData:
    """Copy a complete set of timings and extensions while retaining the local display.

    Always use local identity, geometry and connector details. With match_descriptors,
    omit local base name or serial text if the source lacks that descriptor.
    Retained text supplies previously excluded local values when the source
    requests those fields again. Existing local descriptors cannot be replaced.
    With cru_mask, match inclusion, pack property slots, set the range flag and filter established timings.
    Pass preserve_cvt_range=True with cru_mask to keep validated EDID 1.4 CVT 0xFD bytes on 1.4 -> 1.4 copies.
    For a resolved partial override, restored_blocks identifies unchanged
    physical slots. Keep them out of metadata matching and preserve their bytes.
    Copy related timing ranges and compatible digital color format fields together.
    A full file import instead returns every source byte, including its identity.
    """
    from ..validation import validated_document

    if type(match_descriptors) is not bool:
        raise ValueError("Matching descriptor inclusion must be a boolean")
    if type(cru_mask) is not bool:
        raise ValueError("CRU layout mask must be a boolean")
    if type(preserve_cvt_range) is not bool:
        raise ValueError("Preserving CVT range descriptor must be a boolean")
    if not isinstance(source, bytes):
        raise ValueError("A complete source EDID is required")
    target = validated_document(edid.raw)
    donor = target if source == edid.raw else validated_document(source)
    reserved: frozenset[int] = frozenset()
    if restored_blocks is not None:
        count = min(len(target.extensions), len(donor.extensions))
        if (not isinstance(restored_blocks, list) or not restored_blocks
                or any(type(i) is not int or not 1 <= i <= count for i in restored_blocks)
                or len(set(restored_blocks)) != len(restored_blocks)):
            raise ValueError("Choose distinct restored extensions present in both documents")
        if (target.raw[8:18] != source[8:18]
                or any(target.extension(i).raw != donor.extension(i).raw for i in restored_blocks)):
            raise ValueError("The resolved override must match the recipient identity and restored extensions")
        check_cid_match(target, donor)
        reserved = frozenset(restored_blocks)
    retained: list[bytes] = []
    if retained_name is not None or retained_serial is not None:
        if not (match_descriptors or cru_mask):
            raise ValueError("Retained text requires matching the source fields")
        retained = _retained_text(target.base.raw, donor.base.raw, retained_name, retained_serial)
    if source == edid.raw:
        if cru_mask:
            filtered = _cru_base(
                target.base.raw,
                _cru_range_slots(target.base.raw, source[19], preserve_cvt_range=preserve_cvt_range),
            ) + source[128:]
            if filtered != source:
                return rebind(edid, validated_document(filtered))
        return edid
    base = _copy_base(
        target, donor, match_descriptors or cru_mask, cru_properties=cru_mask,
        retained=retained, preserve_cvt_range=preserve_cvt_range,
    )
    if cru_mask:
        base = _cru_base(base)
    if reserved:
        checked = _replace_sections(target, donor, base, reserved)
        if checked.raw[128:] == target.raw[128:]:
            return rebind_replacement(edid, checked)
        origins = [ext.index if ext.index in reserved else None for ext in checked.extensions if ext.tag != 0xF0]
        return rebind(edid, checked, origins=origins)
    ext_bytes = _copy_extensions(target, donor)
    ext_count = len(ext_bytes) // 128
    if ext_count != base[126] and not (ext_bytes and cta_extension_override(ext_bytes[:128]) is not None):
        base = checksum_block(base[:126] + bytes([ext_count, 0]))
    result = parse_edid(base + ext_bytes)
    if extension_override(result.raw) is None:
        mapped = any(e.tag == 0xF0 for e in result.extensions)
        need_second = len(result.extensions) >= 128 and result.extension(128).tag != 0xF0
        if base[19] == 3 and len(result.extensions) > 1 and (not mapped or need_second):
            result = set_block_map(result, True)
        elif base[19] < 3 and mapped:
            result = set_block_map(result, False)
    checked = validated_document(_retain_hardware(target, result).raw)
    return rebind_replacement(edid, checked)


def _transfer_pair(
    target: EdidData, donor: EdidData, source_index: int, index: int | None,
) -> tuple[Extension, Extension | None]:
    incoming = donor.extension(source_index)
    previous = target.extension(index) if index is not None else None
    for ext in (incoming, previous):
        if ext and (ext.tag not in (2, 0x10, 0x70) or ext.tag == 2 and ext.raw[1] not in (1, 2, 3)):
            raise ValueError("Choose a CTA revision 1–3, VTB or DisplayID data extension, not a map or opaque block")
    return incoming, previous


def cru_extension_copy(target: bytes, donor: bytes, source_index: int, *, index: int | None = None) -> bytes:
    """Copy one complete source extension to a separate offline file, outside the display edit registry.

    The donor supplies all 128 bytes, including physical addresses and panel identifiers. The recipient
    supplies the base and every other data block. Keep references valid on both sides or refuse the paste.
    """
    from ..validation import validate_draft, validated_document

    if not isinstance(target, bytes) or not isinstance(donor, bytes):
        raise ValueError("A complete target EDID and a complete source EDID are required")
    local, source = validated_document(target), validated_document(donor)
    if min(local.base.edid_revision, source.base.edid_revision) < 3:
        raise ValueError("CRU extension file copy requires EDID 1.3 or 1.4")
    incoming, previous = _transfer_pair(local, source, source_index, index)
    for ext in (incoming, previous):
        if ext and ext.tag == 0x70 and (issue := displayid_version_issue(ext.raw[1])):
            raise ValueError(issue)
    # Changing enumeration can remove maps and shift the requested physical destination.
    if cta_extension_override(incoming.raw) is not None:
        if any(ext.tag == 0xF0 for ext in local.extensions):
            raise ValueError("Remove the block map before importing an extension count override")
    elif previous and cta_extension_override(previous.raw) is not None:
        raise ValueError("Disable the extension count override before replacing the first CTA")
    result = _paste_checked(local, source, source_index, incoming.raw, index, require_exact=True, file_copy=True)
    validate_draft(result.raw, edited_from=target)
    return result.raw


def copy_extension(
    edid: EdidData, source: bytes, source_index: int, *, index: int | None = None, require_exact: bool = False,
) -> EdidData:
    """Paste a data block, appending if index is omitted. Require exact to reject any change to its 128 bytes."""
    from ..validation import validated_document

    if not isinstance(source, bytes):
        raise ValueError("A complete source EDID is required")
    if type(require_exact) is not bool:
        raise ValueError("Require exact must be a boolean")
    target = rebind(edid, validated_document(edid.raw))
    donor = validated_document(source)
    incoming, previous = _transfer_pair(target, donor, source_index, index)
    if previous and previous.raw == incoming.raw and target.raw == donor.raw:
        return edid
    local = previous.raw if previous else None
    if previous and previous.tag != incoming.tag:
        if previous.tag == 0x70 and _display_identity(previous.raw):
            raise ValueError("Copy would remove DisplayID product or connector information")
        if previous.tag == 2:
            if cta_extension_override(previous.raw) is not None:
                raise ValueError("Disable the extension count override before replacing the first CTA")
            _copy_slots((), cta_descriptors(previous.raw), target, donor.base.edid_revision, capacity=0)
        local = None
    block = _local_section(target, donor, incoming.raw, local)
    if incoming.tag == 2 and block[1] == 3:
        block = _local_cta_header(target, block, local, index)
    elif incoming.tag == 2:
        # CEA 1/2 have no revision 3 data collection. Never repack their
        # reserved bytes as records, or silently drop the destination override.
        if local and cta_extension_override(local) is not None:
            raise ValueError("Disable the extension count override before pasting a legacy CTA block")
        if block[1] == 2:
            flags = next((e.raw[3] for e in target.extensions
                          if e.tag == 2 and e.index != index and e.raw[1] >= 2), block[3])
            block = checksum_block(block[:3] + bytes([flags]) + block[4:])
    elif incoming.tag == 0x70 and not block[3]:
        # Use the first section of the same generation for a pasted continuation.
        major = block[1] >> 4
        if not any(e.tag == 0x70 and e.raw[1] >> 4 == major for e in target.extensions):
            first = next(e for e in donor.extensions if e.tag == 0x70 and e.raw[1] >> 4 == major)
            block = _display_use(block, first.raw[3])
    return _paste_checked(target, donor, source_index, block, index, require_exact=require_exact)


def _paste_checked(
    target: EdidData, donor: EdidData, source_index: int, block: bytes, index: int | None, *,
    require_exact: bool, restore_local: bool = False, file_copy: bool = False,
) -> EdidData:
    """Keep both sets of references. Only a local reset or an offline file may skip localization."""
    from ..validation import validated_document

    incoming = donor.extension(source_index)
    pasted, destination = paste_block_with_index(target, block, index)
    if file_copy and incoming.tag == 0x70:
        # List edits normally retain the recipient's DisplayID product type and section count.
        # Prefer the donor's exact header here. The final validation checks the entire chain.
        pasted = replace_extension(pasted, destination, incoming.raw)
    elif restore_local and incoming.tag == 0x70:
        # Replacing a section can temporarily turn an older counted chain into
        # a single section. Restore its count only when it fits the chain again.
        major = block[1] >> 4
        count = displayid_chains(e.raw for e in donor.extensions)[major][0][4]
        chain = [e for e in pasted.extensions if e.tag == 0x70 and e.raw[1] >> 4 == major]
        if count and count == len(chain) - 1 and not chain[0].raw[4]:
            header = bytearray(chain[0].raw)
            header[4] = count
            pasted = replace_extension(pasted, chain[0].index, _recalculate_displayid_checksums(header))
    supplied = frozenset({destination})
    origins = _append_origins(target, pasted, destination) if index is None else None
    pasted = _remap_retained_timings(target, pasted, supplied, origins=origins)
    donor_owners = _donor_owners(donor, source_index)
    result_owners = _donor_owners(pasted, destination)
    incoming_refs = _linked_positions([incoming.raw], 0).references
    pasted = _remap_cta_timings(
        donor, pasted, incoming_refs, supplied, old_owners=donor_owners, new_owners=result_owners,
    )
    # A replacement owns one physical slot. Only an append has no existing slot to match.
    localized = pasted if restore_local or file_copy else _retain_hardware(target, pasted, index=index)
    # A complete donor can supply VTB standards before the recipient's base list is full.
    # Only the separate file download may introduce this draft layout.
    vtb_draft = file_copy and incoming.tag == 0x10 and incoming.raw[4] != 0 and len(target.base.standard_timings) < 8
    result = validated_document(
        localized.raw, draft=restore_local or vtb_draft, draft_origin=target.raw if vtb_draft else None,
    )
    retained = [e.raw for e in target.extensions if e.index != index]
    _check_links(target, result, retained, retained=True, new_owners=origins)
    _check_links(donor, result, [incoming.raw], old_owners=donor_owners, new_owners=result_owners)
    if require_exact and result.extension(destination).raw != incoming.raw:
        raise ValueError(
            f"Destination extension {destination} requires changes to the copied block "
            f"(from source extension {source_index}). Cannot paste all 128 bytes exactly."
        )
    return rebind(target if result.raw == target.raw else localized, result)
