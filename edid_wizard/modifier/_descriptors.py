"""Shared physical framing for base descriptors and VTB timing lists."""

from __future__ import annotations

from collections.abc import Sequence

from ..layout import checksum_block, vtb_sections
from ._common import DESCRIPTOR_TAG_NAMES, EdidData, format_choices, rebuild_base_edid, replace_extension

DUMMY = b"\0\0\0\x10" + bytes(14)


def integer(name: str, value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in {low}-{high}, got {value!r}")
    return value


def boolean(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def base_slots(raw: bytes) -> list[bytes]:
    return [bytes(raw[i:i + 18]) for i in range(54, 126, 18)]


def is_padding(row: bytes) -> bool:
    return row == DUMMY or row == bytes(18)


def is_timing(row: bytes) -> bool:
    return row[:2] != b"\0\0"


def write_slots(edid: EdidData, slots: Sequence[bytes]) -> EdidData:
    if len(slots) != 4 or any(len(row) != 18 for row in slots):
        raise ValueError("A base block requires four 18-byte descriptor slots")
    base = edid.base.raw
    if b"".join(slots) == base[54:126]:
        return edid
    return rebuild_base_edid(edid, checksum_block(base[:54] + b"".join(slots) + base[126:]))


class InvalidDescriptorHeader(ValueError):
    """A list cannot even be cleared until the malformed descriptor is removed."""


def matching_slots(slots: Sequence[bytes], tag: int, *, multiple: bool = False) -> list[int]:
    """Reject ambiguous singleton records and malformed headers before editing."""
    matches = [i for i, row in enumerate(slots) if not is_timing(row) and row[3] == tag]
    label = DESCRIPTOR_TAG_NAMES.get(tag, f"descriptor 0x{tag:02X}")
    if not multiple and len(matches) > 1:
        slots_text = format_choices(i + 1 for i in matches)
        raise ValueError(
            f"Ambiguous base descriptor ({label}) in slots {slots_text}. "
            "Remove duplicate descriptors before editing."
        )
    for i in matches:
        if slots[i][2] or (tag != 0xFD and slots[i][4]):
            raise InvalidDescriptorHeader(
                f"Invalid header in base descriptor slot {i + 1} ({label}). "
                "In Four descriptor slots, remove that descriptor, then re-enter the valid rows."
            )
    return matches


def pack_cru_properties(base: bytes, slots: Sequence[bytes], *, range_flag: bool) -> bytearray:
    """Pack without dropping a descriptor or changing the order of detailed timings."""
    if len(slots) > 4 or any(len(row) != 18 for row in slots):
        raise ValueError("Up to four complete base descriptors are required")
    properties = [i for tag in (0xFD, 0xFC, 0xFF) for i in matching_slots(slots, tag)]
    timings = [row for row in slots if is_timing(row)]
    other = [row for i, row in enumerate(slots)
             if i not in properties and not is_timing(row) and not is_padding(row)]
    # Preserve additional timing and opaque descriptors that CRU might otherwise drop.
    packed = timings + other + [slots[i] for i in properties]
    result = bytearray(base)
    result[54:126] = b"".join(packed) + DUMMY * (4 - len(packed))
    if range_flag:
        # CRU PropertiesClass::WriteRangeLimits ties bit 0 to a fitted EDID 1.4 range.
        included = any(not is_timing(row) and row[3] == 0xFD for row in packed)
        result[24] = (result[24] & 0xFE) | int(result[19] == 4 and included)
    return result


def replace_descriptors(edid: EdidData, tag: int, records: list[bytes], *, multiple: bool = False) -> EdidData:
    """Retain existing slots, using only empty/dummy records for growth."""
    slots = base_slots(edid.base.raw)
    matches = matching_slots(slots, tag, multiple=multiple)
    if [slots[i] for i in matches] == records:
        return edid
    if len(matches) < len(records):
        available = [i for i, row in enumerate(slots) if is_padding(row) and (i or edid.base.edid_revision < 3)]
        matches.extend(available[:len(records) - len(matches)])
        matches.sort()
    if len(matches) < len(records):
        raise ValueError(
            "No room for another base descriptor (all 4 slots are occupied). "
            "Remove or replace an existing descriptor first."
        )
    for j, index in enumerate(matches):
        slots[index] = records[j] if j < len(records) else DUMMY
    return write_slots(edid, slots)


def vtb_index(edid: EdidData, extension_index: int | None) -> int:
    if extension_index is None:
        indices = [e.index for e in edid.extensions if e.tag == 0x10]
        if len(indices) != 1:
            detail = f"found extensions {format_choices(indices)}" if indices else "none found"
            raise ValueError(
                f"Choose one VTB-EXT extension by physical extension_index ({detail})"
            )
        extension_index = indices[0]
    ext = edid.extension(extension_index)
    if ext.tag != 0x10 or ext.error:
        raise ValueError(f"Extension {extension_index} is not a readable VTB-EXT block")
    return extension_index


def write_vtb(edid: EdidData, index: int, section: int, records: Sequence[bytes]) -> EdidData:
    """Preserve every record outside the selected 18-, 3- or 2-byte section."""
    raw = edid.extension(index).raw
    sections = list(vtb_sections(raw))
    expected_len = (18, 3, 2)[section]
    if any(len(record) != expected_len for record in records):
        raise ValueError(
            f"Wrong VTB timing record length (expected {expected_len} bytes for "
            f"{('detailed', 'CVT', 'standard')[section]} section)"
        )
    if sections[section] == tuple(records):
        return edid
    sections[section] = tuple(records)
    data = b"".join(record for group in sections for record in group)
    if len(data) > 122:
        raise ValueError(
            f"No room in the VTB-EXT timing area (extension {index}): "
            f"need {len(data)} bytes, only 122 bytes available ({len(data) - 122} bytes over). "
            "Remove a timing or move it to another extension."
        )
    payload = raw[:2] + bytes(map(len, sections)) + data
    return replace_extension(edid, index, checksum_block(payload.ljust(128, b"\0")))


def validate_vtb_links(edid: EdidData, *, allow_partial_base: bool = False) -> None:
    """VTB-EXT A §§1.1 and 2.6 require a modern base and priority for its eight slots."""
    for ext in edid.extensions:
        if ext.tag != 0x10:
            continue
        if edid.base.edid_revision < 3:
            raise ValueError(f"VTB-EXT requires EDID 1.3 or newer (extension {ext.index})")
        if ext.raw[4] and len(edid.base.standard_timings) < 8 and not allow_partial_base:
            raise ValueError(
                f"VTB-EXT (extension {ext.index}) has {ext.raw[4]} standard timing(s), so fill all eight "
                f"base standard timings (currently {len(edid.base.standard_timings)}/8) or clear the VTB list first"
            )
