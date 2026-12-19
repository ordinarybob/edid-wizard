"""Copy timings and extension lists while keeping the local display identity."""

from __future__ import annotations

from collections.abc import Sequence

from .._capabilities import drm_reads_vdb
from ..layout import (
    Record,
    checksum_block,
    collections,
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
from ..parser import EdidData, parse_edid
from ..parser._common import OUI_HDMI
from ..parser.base import _parse_detailed_timing, parse_range_limits, parse_standard_timing
from ..parser.cta import _parse_3d_from_hdmi_vsdb
from ..signals import HDMI_VICS, hdmi_codes, video_code
from ..video_formats import resolve_video_reference
from ._common import rebind, rebind_replacement
from ._cta_records import rewrite_collections
from ._cta_video import _type8_code, _vtdb_targets
from ._descriptors import DUMMY, base_slots, is_padding, is_timing, matching_slots
from .blocks import paste_block, set_block_map
from .dtd import _image_size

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
    if row in local:
        return row
    w, h = _image_size(target, timing.h_active, timing.frame_v_active)
    return row[:12] + bytes([w & 255, h & 255, (w >> 8) << 4 | (h >> 8)]) + row[15:]


def _copy_slots(
    rows: Sequence[bytes], local: Sequence[bytes], target: EdidData, revision: int,
    *, capacity: int, match_descriptors: bool = False,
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


def _copy_base(target: EdidData, donor: EdidData, match_descriptors: bool) -> bytes:
    base = bytearray(target.base.raw)
    source = donor.base.raw
    old, new = source[19], base[19]
    _standards(source[38:54], old, new)
    base[35:54] = source[35:54]
    base[37] = (source[37] & 128) | (target.base.raw[37] & 127)  # manufacturer-specific modes
    base[54:126] = _copy_slots(
        base_slots(source), base_slots(target.base.raw), target, old, capacity=4, match_descriptors=match_descriptors,
    )
    preferred = is_timing(bytes(base[54:72]))
    if new >= 3 and not preferred:
        raise ValueError("The destination requires a preferred detailed timing in the first base slot")
    if old == new == 4 and source[20] & base[20] & 0x80:
        # CRU copies color depth and color encodings between digital 1.4 displays.
        # The interface nibble and physical characteristics belong to the target.
        base[20] = (base[20] & 0x8F) | (source[20] & 0x70)
        base[24] = (base[24] & 0xE7) | (source[24] & 0x18)
    if (old == 4) == (new == 4):
        base[24] = (base[24] & 0xFC) | (source[24] & 3)
    elif new == 4:
        # 1.3 "preferred present" doesn't guarantee the 1.4 native flag.
        base[24] = (base[24] & 0xFC) | int(donor.base.display_range_limits is not None)
    else:
        base[24] = (base[24] & 0xFC) | (2 if preferred else 0)
    base[126] = source[126]
    return checksum_block(base)


def _display_identity(raw: bytes) -> list[bytes]:
    return [r.wire for r in displayid_records(raw) if r.tag in _DISPLAY_RECORDS]


def _display_use(raw: bytes, use: int) -> bytes:
    """Set the first section's product type or primary use case."""
    section = bytearray(raw)
    section[3] = use
    end = 5 + section[2]
    section[end] = -sum(section[1:end]) & 255
    return checksum_block(section)


def _copy_displayid(raw: bytes, local: bytes | None) -> bytes:
    saved = _display_identity(local) if local is not None else []
    if local and saved and local[1] >> 4 != raw[1] >> 4:
        raise ValueError("Incompatible DisplayID versions for the destination product and interface records")
    if local and local[1] >> 4 == raw[1] >> 4 and local[3] != raw[3]:
        raw = _display_use(raw, local[3])
    if _display_identity(raw) == saved:
        return raw
    # Place product information before mode lists, keeping all other records in order.
    rows = saved + [r.wire for r in displayid_records(raw) if r.tag not in _DISPLAY_RECORDS]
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


def _copy_extensions(target: EdidData, donor: EdidData) -> bytes:
    cta = [e.raw for e in target.extensions if e.tag == 2]
    vtb = (e.raw for e in target.extensions if e.tag == 0x10)
    did = displayid_chains(e.raw for e in target.extensions)
    # DI-EXT and LS-EXT carry display properties and localized identity text.
    # Their complete local blocks can be kept when both lists have matching slots.
    local_info = {tag: [e.raw for e in target.extensions if e.tag == tag] for tag in (0x40, 0x50)}
    result = []
    for ext in donor.extensions:
        if ext.tag in local_info:
            if not local_info[ext.tag]:
                raise ValueError("Cannot copy foreign display information or localized strings")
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
    if any(local_info.values()):
        raise ValueError("Copy would remove display information or localized strings")
    if any(_display_identity(raw) for chain in did.values() for raw in chain):
        raise ValueError("Copy would remove DisplayID product or connector information")
    for raw in cta:
        _copy_slots((), cta_descriptors(raw), target, donor.base.edid_revision, capacity=0)
    return b"".join(result)


def _hardware(edid: EdidData, index: int | None = None) -> tuple[list[bytes], dict[int, list[bytes]]]:
    """Collect CEC addresses, video-device and product records, and native image sizes."""
    addresses: list[bytes] = []
    fields: dict[int, list[bytes]] = {2: [], 0x21: [], 8: []}
    groups = collections(edid) if index is None else record_groups(edid.extension(index).raw)
    for group in groups:
        for r in group:
            p = r.payload
            if r.tag == 3 and p.startswith(OUI_HDMI):
                addresses.append(p[3:5])
            elif r.tag == 7 and p[0] in fields:
                fields[p[0]].append(p[2:] if p[0] == 8 else r.wire)
    return addresses, fields


def _retain_hardware(target: EdidData, result: EdidData, *, index: int | None = None) -> EdidData:
    current, local = _hardware(target, index)
    incoming, copied = _hardware(result, index)
    if current == incoming and local == copied:
        return result
    if bool(current) != bool(incoming):
        raise ValueError("Both displays must have HDMI support to preserve the local CEC physical address")
    if len(set(current)) == 1:
        current = current[:1] * len(incoming)
    if len(current) != len(incoming):
        raise ValueError("Ambiguous HDMI physical addresses across the selected extensions")
    addresses = iter(current)
    for tag, entries in local.items():
        if any(any(entry) for entry in entries) and len(entries) != len(copied[tag]):
            raise ValueError("Cannot preserve the destination CTA product, device or image size information")
    saved = {tag: iter(entries) for tag, entries in local.items()}

    def keep_local(record: Record) -> bytes | None:
        p = record.payload
        if record.tag == 3 and p.startswith(OUI_HDMI):
            return record.wire[:4] + next(addresses) + p[5:]
        if record.tag == 7 and p[0] == 8:
            # Only the first byte after the tag references a timing.
            return encode_cta(7, p[:2] + next(saved[8], b""))
        if record.tag == 7 and p[0] in saved:
            return next(saved[p[0]], None)
        return record.wire

    return rewrite_collections(result, keep_local, blocks=frozenset({index}) if index is not None else None)


def _local_cta_header(target: EdidData, block: bytes, local: bytes | None, index: int | None) -> bytes:
    """The receiver owns the count override and the shared CTA header."""
    rows = [r.wire for r in cta_records(block)]
    if cta_extension_override(block) is not None:
        del rows[0]
    if local and cta_extension_override(local) is not None:
        rows.insert(0, local[4:7])
    flags = next((e.raw[3] for e in target.extensions if e.tag == 2 and e.index != index and e.raw[1] >= 2), block[3])
    return pack_cta(block, rows, flags=flags)


def _reference_targets(doc: EdidData) -> tuple[list[tuple[int, int]], dict[int, tuple[int, bytes]]]:
    """Resolve ordinal targets to physical owners and mode bytes, excluding local image sizes."""
    dtds = [(0, row) for row in base_slots(doc.base.raw) if is_timing(row)]
    for ext in doc.extensions:
        if ext.tag == 2:
            dtds.extend((ext.index, row) for row in cta_descriptors(ext.raw) if is_timing(row))
    links = {129 + i: (owner, row[:12] + row[15:]) for i, (owner, row) in enumerate(dtds[:16])}
    video: list[tuple[int, int]] = []
    timing = 145
    for ext in doc.extensions:
        for group in record_groups(ext.raw):
            for r in group:
                p = r.payload
                if r.tag == 2:
                    video.extend((ext.index, video_code(v)) for v in p)
                elif r.tag == 6:
                    links.setdefault(161, (ext.index, p))
                elif r.tag == 7 and p[0] == 0x23:
                    links.setdefault(254, (ext.index, p))
                elif r.tag == 7 and p[0] in (0x22, 0x2A):
                    for target in _vtdb_targets(r):
                        if timing <= 160:
                            links[timing] = (ext.index, target)
                            timing += 1
    return video, links


def _linked_positions(blocks: Sequence[bytes], video_count: int) -> tuple[set[int], set[int]]:
    positions: set[int] = set()
    references: set[int] = set()
    for block in blocks:
        if block[0] == 2 and block[1] >= 2:
            # The native count is an implicit reference to the first N DTDs.
            references.update(range(129, 129 + (block[3] & 15)))
        for group in record_groups(block):
            for r in group:
                p = r.payload
                if r.tag == 7 and p[0] in (8, 13):
                    references.update(p[1:2] if p[0] == 8 else p[1:])
                elif r.tag == 7 and p[0] == 15:
                    if len(p) == 1:
                        positions.update(range(video_count))
                    else:
                        mask = int.from_bytes(p[1:], "little")
                        positions.update(i for i in range(mask.bit_length()) if mask & 1 << i)
                elif r.tag == 3 and p.startswith(OUI_HDMI):
                    issues: list[str] = []
                    for mode in _parse_3d_from_hdmi_vsdb(p, issues):
                        if mode.vic_index == -1:
                            positions.update(range(min(16, video_count)))
                        else:
                            positions.add(mode.vic_index)
                    if issues:
                        raise ValueError("Cannot copy ambiguous HDMI 3D references")
    return positions, references


def _reference_key(ref: int) -> int:
    return 161 if 161 <= ref <= 175 else ref


def check_isolated_links(source: EdidData, index: int) -> None:
    """An isolated block provides no evidence of the original modes in other slots."""
    _check_indexed_links(source, frozenset({index}), [source.extension(index).raw])


def _drm_key(document: EdidData, index: int) -> tuple[bool, int]:
    # Linux visits all physical CTA collections, then those inside DisplayID.
    return document.extension(index).tag == 0x70, index


def _drm_video(document: EdidData, rows: list[tuple[int, int]]) -> list[tuple[int, int]]:
    return sorted(rows, key=lambda row: _drm_key(document, row[0]))[:64]


def _check_links(before: EdidData, after: EdidData, blocks: Sequence[bytes]) -> None:
    """A valid ordinal can silently point at a different mode after a paste."""
    old, original = _reference_targets(before)
    new, current = _reference_targets(after)
    positions, references = _linked_positions(blocks, max(len(old), len(new)))
    if any(i >= min(len(old), len(new)) or old[i][1] != new[i][1] for i in positions):
        raise ValueError("Paste would redirect a 4:2:0 or HDMI 3D reference. Copy all resolutions together.")
    if positions and drm_reads_vdb(after):
        # The document check above has already bounded every position.
        # Linux uses at most 64 map bits and 16 HDMI 3D slots.
        old_drm, new_drm = _drm_video(before, old), _drm_video(after, new)
        if any(old_drm[i][1] != new_drm[i][1] for i in positions if i < 64):
            raise ValueError("Paste would redirect a Linux 4:2:0 or HDMI 3D reference. Copy all resolutions together.")
    for ref in references:
        key = _reference_key(ref)
        previous = original[key][1] if key in original else None
        revised = current[key][1] if key in current else None
        if previous == revised:
            continue
        # A reference selects one DMT or one rate of the first VFD, even
        # when the block containing it also advertises unrelated formats.
        if ref == 254 and _type8_code(previous) == _type8_code(revised):
            continue
        if (key == 161 and previous and revised
                and resolve_video_reference(previous, ref) == resolve_video_reference(revised, ref)):
            continue
        raise ValueError("Paste would redirect a video preference or native timing. Copy all resolutions together.")


def _check_indexed_links(donor: EdidData, indices: frozenset[int], blocks: list[bytes]) -> None:
    """An indexed file proves only the modes in the supplied physical blocks."""
    video, links = _reference_targets(donor)
    positions, refs = _linked_positions(blocks, len(video))
    # Positions depend on earlier collections. An omitted CTA or DisplayID
    # section could contain video even if its local counterpart has none.
    omitted = [e.index for e in donor.extensions if e.tag in (2, 0x70) and e.index not in indices]
    missing = omitted[0] if omitted else len(donor.extensions) + 1
    if any(i >= len(video) or video[i][0] >= missing for i in positions):
        raise ValueError("A 4:2:0 or HDMI 3D reference may use another block. Supply the missing source blocks.")
    if positions and omitted and drm_reads_vdb(donor):
        drm = _drm_video(donor, video)
        first = min(_drm_key(donor, index) for index in omitted)
        if any(_drm_key(donor, drm[i][0]) >= first for i in positions if i < 64):
            raise ValueError("A Linux 4:2:0 or HDMI 3D reference may use another block. Supply the source blocks.")
    regular = {vic for index, vic in video if index in indices}
    codes = regular.copy()
    for block in blocks:
        for group in record_groups(block):
            for record in group:
                p = record.payload
                if record.tag == 7 and p[0] == 14:
                    codes.update(video_code(v) for v in p[1:])
                if record.tag == 3 and p.startswith(OUI_HDMI) and any(
                    HDMI_VICS.get(code) not in regular for code in hdmi_codes(p)
                ):
                    raise ValueError("An HDMI resolution needs its matching CTA code in the supplied blocks")
    for ref in sorted(refs):
        if ref in CTA_MODES and ref not in codes:
            raise ValueError("A video preference needs its matching VIC in the supplied blocks")
        if 129 <= ref <= 144:
            # DTD numbering always starts in the absent donor base block.
            raise ValueError("A preference or native timing can refer to another block. Supply the donor base block.")
        key = _reference_key(ref)
        if key in links and links[key][0] >= missing:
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
        if block[0] == 2:
            # The combined donor already agrees with any retained CTA headers.
            localized = _local_cta_header(donor, localized, local, index)
        parts[index] = localized
    # No intermediate mixture of the new lists and old maps is a candidate.
    result = parse_edid(b"".join(parts))
    for index in indices:
        result = _retain_hardware(target, result, index=index)
    result = validated_document(result.raw)
    _check_links(target, result, [e.raw for e in target.extensions if e.index not in selected])
    _check_links(donor, result, incoming)
    return result


def copy_resolutions(edid: EdidData, source: bytes, *, match_descriptors: bool = False) -> EdidData:
    """Copy a complete set of timings and extensions while retaining the local display.

    Always use local identity, geometry and connector details. With match_descriptors,
    omit local base name or serial text if the source lacks that descriptor.
    Copy related timing ranges and compatible digital color format fields together.
    A full file import instead returns every source byte, including its identity.
    """
    from ..validation import validated_document

    if type(match_descriptors) is not bool:
        raise ValueError("match_descriptors must be a boolean")
    if not isinstance(source, bytes):
        raise ValueError("A complete source EDID is required")
    target = validated_document(edid.raw)
    if source == edid.raw:
        return edid
    donor = validated_document(source)
    base = _copy_base(target, donor, match_descriptors)
    result = parse_edid(base + _copy_extensions(target, donor))
    if extension_override(result.raw) is None:
        mapped = any(e.tag == 0xF0 for e in result.extensions)
        need_second = len(result.extensions) >= 128 and result.extension(128).tag != 0xF0
        if base[19] == 3 and len(result.extensions) > 1 and (not mapped or need_second):
            result = set_block_map(result, True)
        elif base[19] < 3 and mapped:
            result = set_block_map(result, False)
    checked = validated_document(_retain_hardware(target, result).raw)
    return rebind_replacement(edid, checked)


def copy_extension(edid: EdidData, source: bytes, source_index: int, *, index: int | None = None) -> EdidData:
    """Paste one extension from a complete EDID. Omit index to append a new block."""
    from ..validation import validated_document

    if not isinstance(source, bytes):
        raise ValueError("A complete source EDID is required")
    target = rebind(edid, validated_document(edid.raw))
    donor = validated_document(source)
    incoming = donor.extension(source_index)
    previous = target.extension(index) if index is not None else None
    for ext in (incoming, previous):
        if ext and (ext.tag not in (2, 0x10, 0x70) or ext.tag == 2 and ext.raw[1] != 3):
            raise ValueError("Choose a CTA revision 3, VTB or DisplayID data extension, not a map or opaque block")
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
    if incoming.tag == 2:
        block = _local_cta_header(target, block, local, index)
    elif incoming.tag == 0x70 and not block[3]:
        # Use the first section of the same generation for a pasted continuation.
        major = block[1] >> 4
        if not any(e.tag == 0x70 and e.raw[1] >> 4 == major for e in target.extensions):
            first = next(e for e in donor.extensions if e.tag == 0x70 and e.raw[1] >> 4 == major)
            block = _display_use(block, first.raw[3])
    pasted = paste_block(target, block, index)
    localized = _retain_hardware(target, pasted)
    result = validated_document(localized.raw)
    retained = [e.raw for e in target.extensions if e.index != index]
    _check_links(target, result, retained)
    _check_links(donor, result, [incoming.raw])
    return rebind(edid if result.raw == edid.raw else localized, result)
