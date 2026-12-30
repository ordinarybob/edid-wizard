"""Safe DisplayID field edits in the selected physical extension.

The editor repacks the same ordered records inspected by the parser.  Unknown
records, unrelated descriptors, extra sections and existing padding survive.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Iterable
from dataclasses import replace

from ..layout import Record, checksum_block, displayid_records
from ..modes import DMT_STANDARD_CODES
from ..parser.displayid import (
    _BITMAP_BYTES,
    _NATIVE_DEPTHS,
    _PRODUCT_TYPES,
    cru_tile_record,
    decode_displayid_timing,
    displayid_code,
    displayid_record_label,
    displayid_tag_issue,
    displayid_timing_issue,
    legacy_field_issues,
    validate_displayid_record,
)
from ..parser.models import EdidData
from ..signals import displayid_signals, displayid_slots
from ._common import format_choices, quantize_displayid_luminance, rebind, replace_extension
from ._displayid_compact import move_displayid_descriptor as move_displayid_descriptor
from ._displayid_compact import remove_displayid_descriptor as remove_displayid_descriptor
from ._displayid_compact import set_displayid_compact_timing as set_displayid_compact_timing
from ._displayid_controls import set_displayid_adaptive_sync as set_displayid_adaptive_sync
from ._displayid_controls import set_displayid_interface as set_displayid_interface
from ._displayid_controls import set_displayid_range as set_displayid_range
from ._displayid_formula import set_displayid_formula as set_displayid_formula
from ._displayid_section import _bool, _find_displayid_block_index, _flag, _integer, _scaled, _Section


def _manufacturer(value: str, v2: bool) -> bytes:
    if v2:
        if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}-){2}[0-9A-Fa-f]{2}", value):
            raise ValueError(
                "DisplayID 2.x manufacturer must be a 3-byte Organizationally Unique Identifier (OUI) "
                "such as AA-BB-CC"
            )
        return bytes.fromhex(value.replace("-", ""))
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z]{3}", value):
        raise ValueError("DisplayID 1.x manufacturer must be 3 uppercase ASCII letters (A–Z)")
    return value.encode("ascii")


def _find_displayid_data_block(block: bytes, target_tag: int) -> tuple[int, int, int] | None:
    """Return header offset, payload offset and length for the first matching record."""
    for r in displayid_records(block):
        if r.tag == target_tag:
            return r.offset, r.offset + 3, len(r.payload)
    return None


def _recalculate_displayid_checksums(block: bytearray) -> bytes:
    if len(block) != 128 or block[0] != 0x70 or block[2] > 121:
        raise ValueError("Invalid DisplayID section length or tag")
    end = 5 + block[2]
    block[end] = -sum(block[1:end]) & 255
    return checksum_block(bytes(block))


def _rebuild_displayid_edid(edid: EdidData, block_index: int, new_block: bytes) -> EdidData:
    if block_index != _find_displayid_block_index(edid):
        raise ValueError("Wrong DisplayID extension index")
    return replace_extension(edid, block_index, new_block)


def _blank(name: str, short: int | None, full: int | None) -> int | None:
    if short is not None and full is not None:
        raise ValueError(f"Specify {name} or {name}ing, not both")
    return short if short is not None else full


def _timing_clock(pixel_clock_khz: int, type7: bool) -> bytes:
    step = 1 if type7 else 10
    _integer("pixel_clock_khz", pixel_clock_khz, step, (1 << 24) * step)
    if pixel_clock_khz % step:
        raise ValueError("pixel_clock_khz must be a multiple of 10 for Type I")
    return (pixel_clock_khz // step - 1).to_bytes(3, "little")


def _convert_timing_record(record: Record, to_v2: bool) -> Record:
    """Type I and VII share bytes 3–19 only for this subset of revisions and flags."""
    flags = record.revision or 0
    if record.tag == 0x81 and not flags:
        return record
    if record.tag != (3 if to_v2 else 0x22) or flags not in (0, 1):
        raise ValueError(
            f"Cannot convert {displayid_record_label(record.tag)} (tag 0x{record.tag:02X}) with flags 0x{flags:02X}"
        )
    data = bytearray()
    for raw in displayid_slots(record.tag, flags, record.payload):
        t = decode_displayid_timing(raw, type7=not to_v2, flags=flags)
        if t.interlaced or t.stereo or t.aspect_code > 8:
            raise ValueError(
                f"Conversion requires progressive, non-stereo timings with aspect code 0–8 "
                f"(got interlaced={t.interlaced}, stereo={t.stereo}, aspect_code={t.aspect_code})"
            )
        h_total = t.h_active + t.h_blank
        v_total = t.v_active + t.v_blank
        if max(h_total, v_total) > 65535:
            raise ValueError(
                f"DisplayID timing totals exceed the Linux DRM limit of 65535 ({h_total}×{v_total})"
            )
        data.extend(_timing_clock(t.pixel_clock_khz, to_v2) + raw[3:])
    return replace(record, tag=0x22 if to_v2 else 3, payload=bytes(data))


def _detailed(
    raw: bytes, *, type7: bool, flags: int, pixel_clock_khz: int | None, h_active: int | None,
    h_blank: int | None, h_front_porch: int | None, h_sync_width: int | None, h_sync_positive: bool | None,
    v_active: int | None, v_blank: int | None, v_front_porch: int | None, v_sync_width: int | None,
    v_sync_positive: bool | None, interlaced: bool | None, preferred: bool | None, ycbcr420: bool | None,
    stereo: int | None, aspect_code: int | None,
) -> bytes:
    data = bytearray(raw)
    if pixel_clock_khz is not None:
        data[:3] = _timing_clock(pixel_clock_khz, type7)
    for offset, name, value in (
        (4, "h_active", h_active), (6, "h_blank", h_blank),
        (8, "h_front_porch", h_front_porch), (10, "h_sync_width", h_sync_width),
        (12, "v_active", v_active), (14, "v_blank", v_blank),
        (16, "v_front_porch", v_front_porch), (18, "v_sync_width", v_sync_width),
    ):
        if value is None:
            continue
        is_porch = offset in (8, 16)
        encoded = _integer(name, value, 1, 32768 if is_porch else 65536) - 1
        if is_porch:
            encoded |= (data[offset + 1] & 128) << 8
        data[offset:offset + 2] = encoded.to_bytes(2, "little")
    _flag(data, 9, h_sync_positive, 128, "h_sync_positive")
    _flag(data, 17, v_sync_positive, 128, "v_sync_positive")
    _flag(data, 3, interlaced, 16, "interlaced")
    if preferred is not None:
        _bool("preferred", preferred)
    if ycbcr420 is not None:
        _bool("ycbcr420", ycbcr420)
    if flags & 7 >= 2:
        if preferred:
            raise ValueError(
                f"Type VII revision {flags & 7} uses bit 7 for YCbCr 4:2:0, not preferred "
                "(set ycbcr420=False or omit record_index to move into a revision 0 record)"
            )
        _flag(data, 3, ycbcr420, 128, "ycbcr420")
    else:
        if ycbcr420:
            raise ValueError(
                "YCbCr 4:2:0 requires Type VII revision 2 "
                "(set preferred=False or omit record_index to move into a revision 2 record)"
            )
        _flag(data, 3, preferred, 128, "preferred")
    if stereo is not None:
        data[3] = (data[3] & ~0x60) | (_integer("stereo", stereo, 0, 2) << 5)
    if aspect_code is not None:
        data[3] = (data[3] & ~15) | _integer("aspect_code", aspect_code, 0, 8)
    result = bytes(data)
    # Check the merged geometry, including untouched fields and both porches.
    timing = decode_displayid_timing(result, type7=type7, flags=flags)
    if result != raw and timing.stereo == 3:
        raise ValueError("Reserved DisplayID stereo code 3 (allowed: 0 none, 1 field-sequential, 2 3D supported)")
    if timing.interlaced and timing.v_active % 2 and (interlaced is not None or v_active is not None):
        raise ValueError(f"Interlaced vertical active lines must be even (got {timing.v_active})")
    return result


def _coalesce_records(records: list[Record], rewritten: list[bool]) -> list[Record]:
    """Merge immediately adjacent rewritten timing records sharing (tag, revision)."""
    merged: list[Record] = []
    merged_flags: list[bool] = []
    for record, touched in zip(records, rewritten, strict=True):
        if (
            touched and merged and merged_flags[-1]
            and merged[-1].tag in (3, 0x22)
            and (merged[-1].tag, merged[-1].revision) == (record.tag, record.revision)
        ):
            merged[-1] = replace(merged[-1], payload=merged[-1].payload + record.payload)
        else:
            merged.append(record)
            merged_flags.append(touched)
    return merged


def _index(index: int, size: int) -> int:
    if size == 0:
        raise ValueError("No timing data block in DisplayID")
    if type(index) is not int or not 0 <= index < size:
        raise ValueError(f"Timing index {index} out of range (0-{size - 1})")
    return index


def set_displayid_timing(
    edid: EdidData, index: int, *,
    pixel_clock_khz: int | None = None,
    h_active: int | None = None, h_blank: int | None = None,
    h_front_porch: int | None = None, h_sync_width: int | None = None, h_sync_positive: bool | None = None,
    v_active: int | None = None, v_blank: int | None = None,
    v_front_porch: int | None = None, v_sync_width: int | None = None, v_sync_positive: bool | None = None,
    interlaced: bool | None = None, preferred: bool | None = None, ycbcr420: bool | None = None,
    stereo: int | None = None, aspect_code: int | None = None,
    h_blanking: int | None = None, v_blanking: int | None = None, record_index: int | None = None,
) -> EdidData:
    """Edit a Type I or VII timing in a selected list or in physical descriptor order."""
    section = _Section(edid)
    slots = section.timings(record_index)
    row, start, stride = slots[_index(index, len(slots))]
    record = section.records[row]
    if issue := displayid_tag_issue(section.raw[1], record.tag):
        raise ValueError(f"Selected timing {issue}")
    flags = (record.revision or 0) & 15
    raw_desc = record.payload[start:start + 20]
    existing_bit7 = bool(raw_desc[3] & 128)
    cross_to_y420 = (
        record.tag == 0x22 and (flags & 7) < 2 and ycbcr420 is True
        and (preferred is False or (preferred is None and not existing_bit7))
    )
    cross_to_pref = (
        record.tag == 0x22 and (flags & 7) >= 2 and preferred is True
        and (ycbcr420 is False or (ycbcr420 is None and not existing_bit7))
    )
    if (cross_to_y420 or cross_to_pref) and record_index is None:
        if preferred and ycbcr420:
            raise ValueError("Cannot enable both preferred and YCbCr 4:2:0 on the same Type VII timing")
        target_rev = 2 if cross_to_y420 else 0
        new_flags = ((record.revision or 0) & ~7) | target_rev
        updated_20 = _detailed(
            raw_desc, type7=True, flags=new_flags & 15,
            pixel_clock_khz=pixel_clock_khz, h_active=h_active, h_blank=_blank("h_blank", h_blank, h_blanking),
            h_front_porch=h_front_porch, h_sync_width=h_sync_width, h_sync_positive=h_sync_positive,
            v_active=v_active, v_blank=_blank("v_blank", v_blank, v_blanking), v_front_porch=v_front_porch,
            v_sync_width=v_sync_width, v_sync_positive=v_sync_positive, interlaced=interlaced,
            preferred=preferred, ycbcr420=ycbcr420, stereo=stereo, aspect_code=aspect_code,
        )
        new_rec = Record(0, 0x22, updated_20 + record.payload[start + 20:start + stride], new_flags)
        pieces: list[Record] = []
        if start > 0:
            pieces.append(replace(record, payload=record.payload[:start]))
        pieces.append(new_rec)
        if start + stride < len(record.payload):
            pieces.append(replace(record, payload=record.payload[start + stride:]))
        rewritten = [False] * len(section.records)
        section.records[row:row + 1] = pieces
        rewritten[row:row + 1] = [True] * len(pieces)
        section.records = _coalesce_records(section.records, rewritten)
        return section.commit()
    if (cross_to_y420 or cross_to_pref) and record_index is not None:
        meaning = "YCbCr 4:2:0" if (flags & 7) >= 2 else "preferred"
        needed = "revision 2" if cross_to_y420 else "revision 0 or 1"
        raise ValueError(
            f"Record {record_index} is Type VII revision {flags & 7} (bit 7 means {meaning}), "
            f"but this change requires {needed}. Omit record_index to move the timing into a matching record."
        )
    data = bytearray(record.payload)
    data[start:start + 20] = _detailed(
        raw_desc, type7=record.tag == 0x22, flags=flags,
        pixel_clock_khz=pixel_clock_khz, h_active=h_active, h_blank=_blank("h_blank", h_blank, h_blanking),
        h_front_porch=h_front_porch, h_sync_width=h_sync_width, h_sync_positive=h_sync_positive,
        v_active=v_active, v_blank=_blank("v_blank", v_blank, v_blanking), v_front_porch=v_front_porch,
        v_sync_width=v_sync_width, v_sync_positive=v_sync_positive, interlaced=interlaced,
        preferred=preferred, ycbcr420=ycbcr420, stereo=stereo, aspect_code=aspect_code,
    )
    return section.update(row, data)


def add_displayid_timing(
    edid: EdidData, *, pixel_clock_khz: int, h_active: int, h_front_porch: int, h_sync_width: int,
    v_active: int, v_front_porch: int, v_sync_width: int, h_blank: int | None = None, v_blank: int | None = None,
    h_sync_positive: bool = True, v_sync_positive: bool = True, interlaced: bool = False,
    timing_type: int | None = None, index: int | None = None, preferred: bool = False, ycbcr420: bool = False,
    stereo: int = 0, aspect_code: int = 8, h_blanking: int | None = None, v_blanking: int | None = None,
    record_index: int | None = None, create: bool = False, cru_type_i: bool = False,
) -> EdidData:
    """Append or insert in a physical list, create a separate list or use the flattened order."""
    section = _Section(edid)
    if _bool("create", create) and record_index is not None:
        raise ValueError("Choose a new timing list or an existing record_index")
    expected = 7 if section.v2 else 1
    if timing_type is not None and (type(timing_type) is not int or timing_type != expected):
        raise ValueError(f"This DisplayID extension requires timing_type={expected}")
    hb, vb = _blank("h_blank", h_blank, h_blanking), _blank("v_blank", v_blank, v_blanking)
    if hb is None or vb is None:
        raise ValueError("Both horizontal and vertical blanking counts are required")
    tag = 0x22 if section.v2 else 3
    row, start, target, flags = _timing_insertion(
        section, index=index, record_index=record_index, create=create, preferred=preferred, ycbcr420=ycbcr420,
        cru_type_i=cru_type_i,
    )
    raw = _detailed(
        bytes(20), type7=section.v2, flags=flags, pixel_clock_khz=pixel_clock_khz,
        h_active=h_active, h_blank=hb, h_front_porch=h_front_porch, h_sync_width=h_sync_width,
        h_sync_positive=h_sync_positive, v_active=v_active, v_blank=vb, v_front_porch=v_front_porch,
        v_sync_width=v_sync_width, v_sync_positive=v_sync_positive, interlaced=interlaced,
        preferred=preferred, ycbcr420=ycbcr420, stereo=stereo, aspect_code=aspect_code,
    )
    return _insert_descriptor(section, row, start, target, Record(0, tag, raw, flags))


def _timing_insertion(
    section: _Section, *, index: int | None, record_index: int | None, create: bool,
    preferred: bool, ycbcr420: bool, cru_type_i: bool = False,
) -> tuple[int, int, Record | None, int]:
    """Choose the list and flag meaning before packing, including automatic appends."""
    tag = 0x22 if section.v2 else 3
    # CRU 1.5.3 writes revision 1 for a new Type I list. Existing records
    # always keep their own revision and bit meanings.
    if _bool("cru_type_i", cru_type_i) and (not create or section.v2):
        raise ValueError("CRU revision 1 requires a new Type I list")
    flags = 1 if cru_type_i else (2 if ycbcr420 and section.v2 else 0)
    slots = [] if create else section.timings(record_index)
    at = len(slots) if index is None else _integer("index", index, 0, len(slots))
    row, start, target = _insertion_point(section, slots, at)
    if target and record_index is not None:
        # Never split or silently reroute a request for a particular record.
        flags = target.revision or 0
        if flags & 0x70:
            raise ValueError("This timing list has descriptor extensions. Create a separate list.")
    elif target and target.tag == tag and not (target.revision or 0) & 0x70:
        revision = (target.revision or 0) & 7
        if not (preferred and revision >= 2 or ycbcr420 and revision < 2):
            flags = target.revision or 0
    return row, start, target, flags


def _insertion_point(
    section: _Section, slots: list[tuple[int, int, int]], at: int,
) -> tuple[int, int, Record | None]:
    if not slots:
        return len(section.records), 0, None
    row, start, stride = slots[min(at, len(slots) - 1)]
    return row, start + (stride if at == len(slots) else 0), section.records[row]


def _insert_descriptor(
    section: _Section, row: int, start: int, target: Record | None, new: Record,
) -> EdidData:
    if target and target.tag == new.tag and target.revision == new.revision:
        data = bytearray(target.payload)
        data[start:start] = new.payload
        return section.update(row, data)
    if target and 0 < start < len(target.payload):
        # Different flag semantics require a separate record at the insertion point.
        section.records[row:row + 1] = [
            replace(target, payload=target.payload[:start]), new, replace(target, payload=target.payload[start:]),
        ]
    else:
        section.records.insert(row + int(start > 0), new)
    return section.commit()


def remove_displayid_timing(edid: EdidData, index: int, *, record_index: int | None = None) -> EdidData:
    section = _Section(edid)
    slots = section.timings(record_index)
    row, start, stride = slots[_index(index, len(slots))]
    data = bytearray(section.records[row].payload)
    del data[start:start + stride]
    if data:
        return section.update(row, data)
    del section.records[row]
    return section.commit()


def move_displayid_timing(
    edid: EdidData, index: int, to_index: int, *, copy: bool = False, destination_extension_index: int | None = None,
    record_index: int | None = None, destination_record_index: int | None = None,
) -> EdidData:
    """Move or duplicate a full descriptor including its units, flags and optional bytes."""
    section = _Section(edid)
    slots = section.timings(record_index)
    _index(index, len(slots))
    _bool("copy", copy)
    destination = section
    if destination_extension_index is not None:
        other = _integer("destination_extension_index", destination_extension_index, 1, len(edid.extensions))
        if other != section.index:
            if edid.extension(other).tag != 0x70:
                raise ValueError("Select a DisplayID extension for the destination")
            destination = _Section(edid.with_extension(other))
    if copy or destination is not section:
        i, offset, size = slots[index]
        source = section.records[i]
        if source.tag != (0x22 if destination.v2 else 3):
            raise ValueError("The timing format is incompatible with this DisplayID version")
        descriptor = replace(source, payload=source.payload[offset:offset + size])
        if destination is section and destination_record_index is None:
            destination_record_index = record_index
        receiving = destination.timings(destination_record_index)
        _integer("to_index", to_index, 0, len(receiving))
        point = _insertion_point(destination, receiving, to_index)
        target = point[2]
        if destination_record_index is not None and target and target.revision != source.revision:
            raise ValueError(
                f"The destination timing list (record {destination_record_index}, revision {target.revision or 0}) "
                f"uses different revision or descriptor flags than the source (revision {source.revision or 0}). "
                "Omit destination_record_index to split or create a matching list."
            )
        result = _insert_descriptor(destination, *point, descriptor)
        if destination is not section:
            result = rebind(edid, result)
        return result if copy else remove_displayid_timing(result, index, record_index=record_index)
    if destination_record_index is not None:
        raise ValueError("Use record_index to reorder a list. A destination record requires a copy or another section.")
    _index(to_index, len(slots))
    if index == to_index:
        return edid
    # Carry each descriptor's header along with it. Rebuild the affected rows
    # only, splitting a row if two adjacent descriptors need different flags,
    # then coalesce adjacent rewritten timing records sharing (tag, revision).
    descriptors = [
        replace(section.records[i], payload=section.records[i].payload[pos:pos + stride]) for i, pos, stride in slots
    ]
    descriptors.insert(to_index, descriptors.pop(index))
    rows: dict[int, list[Record]] = {}
    for (i, _, _), descriptor in zip(slots, descriptors, strict=True):
        entries = rows.setdefault(i, [])
        if entries and (entries[-1].tag, entries[-1].revision) == (descriptor.tag, descriptor.revision):
            entries[-1] = replace(entries[-1], payload=entries[-1].payload + descriptor.payload)
        else:
            entries.append(descriptor)
    rewritten = [False] * len(section.records)
    for i in reversed(rows):
        section.records[i:i + 1] = rows[i]
        rewritten[i:i + 1] = [True] * len(rows[i])
    section.records = _coalesce_records(section.records, rewritten)
    return section.commit()


def _first_displayid_index(section: _Section) -> int | None:
    return next(
        (ext.index for ext in section.edid.extensions
         if ext.tag == 0x70 and ext.index < section.index and ext.raw[1] >> 4 == section.raw[1] >> 4),
        None,
    )


def _continuation(section: _Section) -> bool:
    return _first_displayid_index(section) is not None


def set_displayid_product_type(edid: EdidData, product_type: int) -> EdidData:
    """Set the product type (1.x) or primary use case (2.x) of the first DisplayID section."""
    section = _Section(edid)
    if (first := _first_displayid_index(section)) is not None:
        raise ValueError(
            f"Only the first DisplayID section (extension {first}) may declare the product type; "
            f"extension {section.index} is a continuation."
        )
    block = bytearray(section.raw)
    block[3] = _integer("product_type", product_type, 1, len(_PRODUCT_TYPES[section.raw[1] >> 4]))
    return _rebuild_displayid_edid(edid, section.index, _recalculate_displayid_checksums(block))


def _check_legacy_fields(section: _Section, row: int, data: bytearray, added: bool) -> None:
    if section.v2:
        return
    version, record = section.raw[1], section.records[row]
    inherited = set() if added else set(legacy_field_issues(version, record.tag, record.payload))
    for issue in legacy_field_issues(version, record.tag, bytes(data)):
        if issue not in inherited:
            raise ValueError(f"{displayid_record_label(record.tag)} (1.x): {issue[0]}")


def set_displayid_product_identity(
    edid: EdidData, *, manufacturer: str | None = None, product_code: int | None = None,
    serial_number: int | None = None, model_year: int | None = None, model_string: str | None = None,
    week: int | None = None, create: bool = False, clear_model_year: bool = False,
) -> EdidData:
    """Write the three-byte vendor, little-endian numeric fields and length-delimited product ID."""
    _bool("clear_model_year", clear_model_year)
    section = _Section(edid)
    row, data, added = section.singleton((0, 0x20), create, "Product Identification", 12)
    if added and section.v2 and (first := _first_displayid_index(section)) is not None:
        raise ValueError(
            f"Create product identification in the first DisplayID 2.x section (extension {first}); "
            f"extension {section.index} is a continuation."
        )
    if added and (manufacturer is None or product_code is None):
        raise ValueError("A new product identity requires manufacturer and product_code")
    if added and not section.v2 and model_year is None:
        raise ValueError("A new DisplayID 1.x product identity requires model_year")
    if manufacturer is not None:
        data[:3] = _manufacturer(manufacturer, section.v2)
    if product_code is not None:
        data[3:5] = _integer("product_code", product_code, 0, 65535).to_bytes(2, "little")
    if serial_number is not None:
        data[5:9] = _integer("serial_number", serial_number, 0, 0xFFFFFFFF).to_bytes(4, "little")
    if week is not None:
        last_week = 52 if section.v2 else 54
        data[9] = _integer("week", week, 0, 255 if week == 255 else last_week)
    if clear_model_year:
        if not section.v2:
            raise ValueError("Clearing the model year (wire byte 0) is only supported in DisplayID 2.x")
        if model_year is not None:
            raise ValueError("Specify either model_year or clear_model_year, not both")
        if data[9] == 255:
            raise ValueError("Cannot clear model_year when week is 255 (model-year tag requires 2015–2255)")
        data[10] = 0
    elif model_year is not None:
        data[10] = _integer("model_year", model_year, 2015 if section.v2 else 2000, 2255) - 2000
    if model_string is not None:
        if not isinstance(model_string, str) or not model_string.isprintable():
            raise ValueError("Model string must contain printable characters")
        if section.v2 and not model_string.isascii():
            raise ValueError("DisplayID 2.x model string must contain printable ASCII")
        name = model_string.encode("utf-8")
        if len(name) > 106:
            raise ValueError(
                f"model_string too long for one DisplayID extension ({len(name)} UTF-8 bytes; maximum 106 bytes)"
            )
        data[12:12 + data[11]] = name
        data[11] = len(name)
        _check_legacy_fields(section, row, data, added)
    return section.update(row, data)


def _luminance(name: str, value: float, *, round_to_nearest: bool = False) -> bytes:
    encoded, unpacked = quantize_displayid_luminance(value, name)
    if round_to_nearest or unpacked == value:
        return encoded
    bits = struct.unpack("<H", encoded)[0]
    if unpacked < value:
        low_val = unpacked
        high_val = float(struct.unpack("<e", struct.pack("<H", bits + 1))[0]) if bits < 0x7BFF else unpacked
    else:
        high_val = unpacked
        low_val = float(struct.unpack("<e", struct.pack("<H", bits - 1))[0]) if bits > 1 else unpacked
    raise ValueError(
        f"{name} ({value:g} cd/m²) is not exactly representable in DisplayID 16-bit luminance format "
        f"(nearest values: {low_val:g} and {high_val:g} cd/m²). "
        f"Pass round_to_nearest=True to encode as {unpacked:g} cd/m²."
    )


def set_displayid_brightness(
    edid: EdidData, *, min_sdr_luminance: float | None = None,
    max_suggested_sdr_luminance: float | None = None, max_boost_sdr_luminance: float | None = None,
    clear_min_sdr_luminance: bool = False, clear_max_suggested_sdr_luminance: bool = False,
    clear_max_boost_sdr_luminance: bool = False, record_index: int | None = None, create: bool = False,
    round_to_nearest: bool = False,
) -> EdidData:
    """Edit SDR brightness limits in cd/m². Each limit can be cleared independently."""
    _bool("round_to_nearest", round_to_nearest)
    section = _Section(edid)
    row, added = section.select(0x2E, record_index, create, size=6)
    # DisplayID 2.1a Table 4-55 uses 0x8000 for each unspecified limit.
    missing = b"\x00\x80"
    data = bytearray(missing * 3 if added else section.records[row].payload)
    for offset, name, value, clear in (
        (0, "min_sdr_luminance", min_sdr_luminance, clear_min_sdr_luminance),
        (2, "max_suggested_sdr_luminance", max_suggested_sdr_luminance, clear_max_suggested_sdr_luminance),
        (4, "max_boost_sdr_luminance", max_boost_sdr_luminance, clear_max_boost_sdr_luminance),
    ):
        if _bool(f"clear_{name}", clear):
            if value is not None:
                raise ValueError(f"Specify either {name} or clear_{name}")
            data[offset:offset + 2] = missing
        elif value is not None:
            data[offset:offset + 2] = _luminance(name, value, round_to_nearest=round_to_nearest)
    return section.update(row, data)


def set_displayid_parameters(
    edid: EdidData, *, h_image_size_um: int | None = None, v_image_size_um: int | None = None,
    h_pixel_count: int | None = None, v_pixel_count: int | None = None, feature_bits: int | None = None,
    gamma: float | None = None, clear_gamma: bool = False, aspect_ratio: float | None = None,
    color_depth: int | None = None, native_color_depth: int | None = None,
    chromaticity: list[float] | None = None, max_luminance: float | None = None,
    peak_luminance: float | None = None, min_luminance: float | None = None,
    technology: int | None = None, dark_theme: bool | None = None, create: bool = False,
    clear_luminance: bool = False, round_to_nearest: bool = False, copy_base_chromaticity: bool = False,
) -> EdidData:
    """Edit RGBW coordinates in native units. Clear all three native luminance values together.

    When transitioning from all-unspecified native luminance (0x8000 × 3), supply
    max_luminance, peak_luminance, and min_luminance together for a valid panel declaration.
    """
    _bool("round_to_nearest", round_to_nearest)
    _bool("copy_base_chromaticity", copy_base_chromaticity)
    section = _Section(edid)
    row, data, added = section.singleton((1, 0x21), create, "Display Parameters", 29 if section.v2 else 12)
    flags = section.records[row].revision or 0
    gamma_at = 28 if section.v2 else 9
    if copy_base_chromaticity:
        if not section.v2:
            raise ValueError("copy_base_chromaticity requires DisplayID 2.x")
        if chromaticity is not None:
            raise ValueError("Specify either chromaticity or copy_base_chromaticity, not both")
        base_c = edid.base.chromaticity
        if base_c is None:
            raise ValueError("Base EDID has no chromaticity coordinates to copy")
        chromaticity = [
            base_c.red_x, base_c.red_y, base_c.green_x, base_c.green_y,
            base_c.blue_x, base_c.blue_y, base_c.white_x, base_c.white_y,
        ]
    if added:
        data[gamma_at] = 255
        if section.v2:
            if chromaticity is None:
                raise ValueError(
                    "A new 2.x parameter record requires chromaticity "
                    "(pass 8 xy floats or copy_base_chromaticity=True)"
                )
            if dark_theme is not None:
                flags = 1
                section.records[row] = replace(section.records[row], revision=flags)
        elif aspect_ratio is None or color_depth is None or native_color_depth is None:
            raise ValueError("New 1.x parameters require aspect_ratio, color_depth and native_color_depth")
    scale = 1000 if section.v2 and flags & 128 else 100
    for offset, name, value, unit in (
        (0, "h_image_size_um", h_image_size_um, scale), (2, "v_image_size_um", v_image_size_um, scale),
        (4, "h_pixel_count", h_pixel_count, 1), (6, "v_pixel_count", v_pixel_count, 1),
    ):
        if value is not None:
            _integer(name, value, 0, 65535 * unit)
            if value % unit:
                raise ValueError(
                    f"{name} ({value} µm) requires increments of {unit} micrometres"
                )
            data[offset:offset + 2] = (value // unit).to_bytes(2, "little")
    if any(data[4:6]) != any(data[6:8]):
        raise ValueError("Both native pixel counts (horizontal and vertical) must be specified together")
    if feature_bits is not None:
        data[8] = _integer("feature_bits", feature_bits)
        if section.v2 and feature_bits & 16:
            raise ValueError(
                f"DisplayID 2.x feature_bits (0x{feature_bits:02X}) specify a reserved luminance mode "
                "(bit 4 must be zero; allowed luminance modes are 0 or 1)"
            )
    if _bool("clear_luminance", clear_luminance):
        if not section.v2:
            raise ValueError("clear_luminance requires DisplayID 2.x")
        if any(v is not None for v in (max_luminance, peak_luminance, min_luminance)) or (feature_bits or 0) & 24:
            raise ValueError("Specify either clear_luminance or native luminance values and mode")
        data[8] &= ~24
    if section.v2 and (added or clear_luminance):
        data[21:27] = b"\x00\x80" * 3
    if _bool("clear_gamma", clear_gamma):
        if gamma is not None:
            raise ValueError("Specify gamma or clear_gamma, not both")
        data[gamma_at] = 255
    elif gamma is not None:
        data[gamma_at] = _scaled("gamma", gamma, 100, 100, 354) - 100
    if section.v2:
        if aspect_ratio is not None or color_depth is not None:
            raise ValueError("DisplayID 2.x has no aspect ratio or overall dynamic depth field")
        if native_color_depth is not None:
            if type(native_color_depth) is not int or native_color_depth not in _NATIVE_DEPTHS:
                raise ValueError(
                    f"native_color_depth ({native_color_depth}) must be one of "
                    f"{format_choices(_NATIVE_DEPTHS)} bpc"
                )
            data[27] = (data[27] & ~7) | _NATIVE_DEPTHS.index(native_color_depth)
        if chromaticity is not None:
            if not isinstance(chromaticity, (list, tuple)) or len(chromaticity) != 8:
                raise ValueError("Chromaticity requires eight xy coordinates (R, G, B, W)")
            coords = [_scaled("chromaticity", v, 4096, 0, 4095) for v in chromaticity]
            for i in range(4):
                pair = coords[2 * i] | (coords[2 * i + 1] << 12)
                data[9 + 3 * i:12 + 3 * i] = pair.to_bytes(3, "little")
        for at, name, luminance in (
            (21, "max_luminance", max_luminance), (23, "peak_luminance", peak_luminance),
            (25, "min_luminance", min_luminance),
        ):
            if luminance is not None:
                data[at:at + 2] = _luminance(name, luminance, round_to_nearest=round_to_nearest)
        if technology is not None:
            data[27] = (data[27] & ~0x70) | (_integer("technology", technology, 0, 2) << 4)
        if dark_theme is not None and not flags & 7:
            # Auto-upgrade revision 0 Display Parameters record to revision 1 (matching creation).
            flags = (flags & ~7) | 1
            section.records[row] = replace(section.records[row], revision=flags)
        _flag(data, 27, dark_theme, 128, "dark_theme")
    else:
        if any(value is not None for value in (
            chromaticity, max_luminance, peak_luminance, min_luminance, technology, dark_theme,
        )):
            raise ValueError("These parameter fields require DisplayID 2.x")
        if aspect_ratio is not None:
            data[10] = _scaled("aspect_ratio", aspect_ratio, 100, 100, 355) - 100
        if color_depth is not None:
            data[11] = (data[11] & 15) | ((_integer("color_depth", color_depth, 1, 16) - 1) << 4)
        if native_color_depth is not None:
            data[11] = (data[11] & 240) | (_integer("native_color_depth", native_color_depth, 1, 16) - 1)
    return section.update(row, data)


def set_displayid_tiled_topology(
    edid: EdidData, *, columns: int | None = None, rows: int | None = None, column: int | None = None,
    row: int | None = None, tile_width: int | None = None, tile_height: int | None = None,
    manufacturer: str | None = None, product_code: int | None = None, serial_number: int | None = None,
    single_enclosure: bool | None = None, single_tile_behavior: int | None = None,
    partial_tile_behavior: int | None = None, pixel_multiplier: int | None = None,
    top_bezel: int | None = None, bottom_bezel: int | None = None,
    right_bezel: int | None = None, left_bezel: int | None = None, create: bool = False,
    cru_layout: bool = False, record_index: int | None = None, reviewed_tile: bytes | None = None,
) -> EdidData:
    """Tile locations are zero-based. Bezel values are tenths of the pixel multiplier.

    A positive multiplier is required for multiple enclosures in 1.x and a single enclosure in 2.x.
    With cru_layout, positions start at 1, a six-digit vendor is raw hex, and serial 0 is blank.
    Product code remains an integer. The resulting record may require offline draft export.
    For repeated or nonstandard tiles, specify the physical record_index and the entire reviewed_tile.
    CRU rewrites that record as revision 0 and discards any bytes beyond its 22-byte payload.
    """
    _bool("cru_layout", cru_layout)
    if record_index is not None or reviewed_tile is not None:
        if not cru_layout or _bool("create", create) or record_index is None or reviewed_tile is None:
            raise ValueError("A CRU tile repair requires record_index and reviewed_tile without creation")
        section = _Section(edid, reviewed_tile=(record_index, reviewed_tile))
        index, data, added = record_index, bytearray(section.records[record_index].payload), False
    else:
        section = _Section(edid)
        index, data, added = section.singleton((0x12, 0x28), create, "Tiled Display Topology", 22)
    if cru_layout:
        if section.records[index].revision:
            raise ValueError("CRU layout requires a revision 0 tiled display record")
        if added:
            data[0] = 0x89  # One enclosure, show tiles at their location.
            if serial_number is None:
                serial_number = 0
        # CRU's dialog maps unsupported behaviors to Other, even after an unrelated edit.
        data[0] &= 0x80 | (0 if data[0] & 4 else 7) | (0 if data[0] & 16 else 8)
        if column is not None:
            column = _integer("column", column, 1, 64) - 1
        if row is not None:
            row = _integer("row", row, 1, 64) - 1
    required = (columns, rows, column, row, tile_width, tile_height, manufacturer, product_code, serial_number)
    if added and None in required:
        raise ValueError("New topology requires grid, location, dimensions and tile identity")
    _flag(data, 0, single_enclosure, 128, "single_enclosure")
    if single_tile_behavior is not None:
        data[0] = (data[0] & ~7) | _integer("single_tile_behavior", single_tile_behavior, 0, 3)
    if partial_tile_behavior is not None:
        # In both generations only a two-tile grid ignores bits 4:3. CRU offers codes 0 and 1.
        high = 1 if cru_layout else 3
        partial = _integer("partial_tile_behavior", partial_tile_behavior, 0, high)
        data[0] = (data[0] & ~24) | (partial << 3)
    for name, value, pos, lower, upper, bias in (
        ("columns", columns, 1, 4, 6, 1), ("rows", rows, 1, 0, 4, 1),
        ("column", column, 2, 4, 2, 0), ("row", row, 2, 0, 0, 0),
    ):
        if value is not None:
            packed = _integer(name, value, bias, 63 + bias) - bias
            data[pos] = (data[pos] & ~(15 << lower)) | ((packed & 15) << lower)
            data[3] = (data[3] & ~(3 << upper)) | ((packed >> 4) << upper)
    if tile_width is not None:
        data[4:6] = (_integer("tile_width", tile_width, 1, 65536) - 1).to_bytes(2, "little")
    if tile_height is not None:
        data[6:8] = (_integer("tile_height", tile_height, 1, 65536) - 1).to_bytes(2, "little")
    if pixel_multiplier is not None:
        data[8] = _integer("pixel_multiplier", pixel_multiplier)
    if pixel_multiplier is not None or cru_layout:
        _flag(data, 0, bool(data[8]), 64, "bezel")
    for at, name, size in (
        (9, "top_bezel", top_bezel), (10, "bottom_bezel", bottom_bezel),
        (11, "right_bezel", right_bezel), (12, "left_bezel", left_bezel),
    ):
        if size is not None:
            data[at] = _integer(name, size)
    if manufacturer is not None:
        if cru_layout and isinstance(manufacturer, str):
            manufacturer = manufacturer.strip().upper()
            if re.fullmatch("[0-9A-F]{6}", manufacturer):
                data[13:16] = bytes.fromhex(manufacturer)
            else:
                data[13:16] = _manufacturer(manufacturer, section.v2)
        else:
            data[13:16] = _manufacturer(manufacturer, section.v2)
    if product_code is not None:
        data[16:18] = _integer("product_code", product_code, 0, 65535).to_bytes(2, "little")
    if serial_number is not None:
        serial = _integer("serial_number", serial_number, 1 if section.v2 and not cru_layout else 0, 0xFFFFFFFF)
        data[18:22] = serial.to_bytes(4, "little")
    if cru_layout:
        record = replace(section.records[index], payload=bytes(data))
        if not cru_tile_record(record):
            reasons: list[str] = []
            if record.tag not in (0x12, 0x28):
                reasons.append(f"unexpected tag {displayid_record_label(record.tag)}")
            if record.revision != 0:
                reasons.append(f"revision must be 0 (got {record.revision})")
            if len(data) != 22:
                reasons.append(f"payload must be 22 bytes (got {len(data)})")
            else:
                if data[0] & 0x20:
                    reasons.append("reserved capability bit 5 is set")
                if data[0] & 0x04:
                    reasons.append(f"unsupported single-tile behavior {data[0] & 7} (allowed: 0–3)")
                if data[0] & 0x10:
                    reasons.append(f"unsupported partial-tile behavior {(data[0] >> 3) & 3} (CRU supports 0 or 1)")
                if bool(data[0] & 64) != bool(data[8]):
                    reasons.append(
                        f"bezel flag ({bool(data[0] & 64)}) disagrees with pixel multiplier ({data[8]})"
                    )
            detail = format_choices(reasons) or "unknown constraint"
            raise ValueError(f"Invalid CRU tiled display fields: {detail}")
        section.records[index] = record
        return section.commit()
    _check_legacy_fields(section, index, data, added)
    return section.update(index, data)


def _dmt_pairs(codes: list[int], previous: Iterable[bytes]) -> list[bytes]:
    """Encode Type VIII Standard Timing pairs, retaining imported legacy entries verbatim."""
    saved = {displayid_code(0x23, 8, item): item for item in previous if len(item) == 2}
    pairs: list[bytes] = []
    missing: list[int] = []
    for code in codes:
        pair = saved.get(code) or DMT_STANDARD_CODES.get(code)
        if pair is None:
            missing.append(code)
        else:
            pairs.append(pair)
    if missing:
        label = "code" if len(missing) == 1 else "codes"
        raise ValueError(
            f"DMT {label} {format_choices(missing)} have no two-byte Standard Timing code. "
            "Use one-byte timing codes or keep them in a separate one-byte sibling list."
        )
    return pairs


def set_displayid_codes(
    edid: EdidData, codes: list[int], *, family: str = "dmt", bitmap: bool = False,
    create: bool = False, occurrence: int = 0, wide: bool | None = None,
) -> EdidData:
    """Replace, create or clear a code list. Wide 2.x DMT entries use Standard Timing pairs."""
    section = _Section(edid)
    families = ("dmt", "cta", "hdmi")
    if family not in families:
        raise ValueError(f"Family must be one of {format_choices(families)} (got {family!r})")
    family_id = families.index(family)
    _bool("create", create)
    _bool("bitmap", bitmap)
    _integer("occurrence", occurrence)
    if bitmap and (section.v2 or family_id == 2):
        raise ValueError("Only 1.x DMT and CTA bitmaps exist")
    if wide is not None:
        _bool("wide", wide)
        if not section.v2 or family_id:
            raise ValueError("Only DisplayID 2.x DMT lists support changing the code width")
    tag = (7 + family_id) if bitmap else (0x23 if section.v2 else 6)
    matches = [
        i for i, r in enumerate(section.records)
        if r.tag == tag and (bitmap or (r.revision or 0) >> 6 == family_id)
    ]
    if occurrence >= len(matches):
        if not create or occurrence != len(matches) or not codes:
            raise ValueError(
                f"No such DisplayID code list ({family}, occurrence {occurrence}; "
                f"found {len(matches)} matching list(s)). Pass create=True to add one."
            )
        row = len(section.records)
        flags = 0 if bitmap else (family_id << 6) | (0 if section.v2 else 1)
        section.records.append(Record(0, tag, b"", flags))
    else:
        row = matches[occurrence]
        validate_displayid_record(section.records[row])
        flags = section.records[row].revision or 0
    if issue := displayid_timing_issue(tag, flags):
        raise ValueError(issue)
    if not isinstance(codes, (tuple, list)) or any(type(code) is not int for code in codes):
        raise ValueError("Timing codes must be a list of integers")
    if len(codes) != len(set(codes)):
        seen: set[int] = set()
        dups: list[int] = []
        for code in codes:
            if code in seen and code not in dups:
                dups.append(code)
            seen.add(code)
        raise ValueError(f"Duplicate DisplayID timing codes: {format_choices(dups)}")
    if not codes:
        del section.records[row]
        return section.commit()
    original = section.records[row]
    if wide is not None:
        flags = (flags & ~8) | (8 if wide else 0)
        section.records[row] = replace(original, revision=flags)
    if bitmap:
        size = _BITMAP_BYTES[tag]
        existing = len(section.records[row].payload)
        for code in codes:
            _integer("code", code, 1, 8 * size)
        data = bytearray(max(existing, (max(codes) + 7) // 8) if existing else size)
        for code in codes:
            data[(code - 1) // 8] |= 1 << ((code - 1) % 8)
    elif tag == 0x23 and not family_id and flags & 8:
        old = original.payload if (original.revision or 0) & 8 else b""
        pairs = _dmt_pairs(codes, (old[i:i + 2] for i in range(0, len(old), 2)))
        data = bytearray(b"".join(pairs))
    else:
        width = 2 if tag == 0x23 and flags & 8 else 1
        data = bytearray()
        for code in codes:
            data.extend(_integer("code", code, 1, 256**width - 1).to_bytes(width, "little"))
    tuple(displayid_signals(tag, flags, bytes(data)))
    return section.update(row, data)
