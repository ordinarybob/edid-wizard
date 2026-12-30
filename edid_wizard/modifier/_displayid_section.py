"""Physical DisplayID record selection and descriptor framing for typed operations."""

from __future__ import annotations

import math
from dataclasses import replace
from decimal import Decimal

from ..layout import Record, displayid_records, pack_displayid
from ..parser.displayid import (
    _BITMAP_BYTES,
    _opaque_metadata,
    decode_displayid_timing,
    displayid_record_label,
    displayid_timing_issue,
    displayid_version_issue,
    validate_displayid_record,
)
from ..parser.models import EdidData
from ..signals import displayid_signals, displayid_slots
from ._common import format_choices, replace_extension


def _integer(name: str, value: int | None, low: int = 0, high: int = 255) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name}={value} out of range ({low}-{high})")
    return value


def _bool(name: str, value: bool) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")
    return value


def _scaled(name: str, value: float, multiplier: int, low: int, high: int) -> int:
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        raise ValueError(f"{name} must be a finite number (got {value!r})")
    lo_val, hi_val = low / multiplier, high / multiplier
    if type(value) is int and not low <= value * multiplier <= high:
        raise ValueError(f"{name}={value} is outside its representable range ({lo_val:g}–{hi_val:g})")
    result = Decimal(str(value)) * multiplier
    if result != int(result):
        raise ValueError(
            f"{name}={value} must use exact steps of 1/{multiplier} (range {lo_val:g}–{hi_val:g})"
        )
    return _integer(name, int(result), low, high)


def _find_displayid_block_index(edid: EdidData) -> int:
    if edid.displayid is None or edid.displayid_index is None:
        raise ValueError("No DisplayID extension block found (add one with add_extension('displayid-2'))")
    ext = edid.extension(edid.displayid_index)
    if ext.error or ext.raw != edid.displayid.raw or ext.tag != 0x70:
        raise ValueError("DisplayID selection no longer matches its source document")
    return ext.index


def pad_changed_bitmap(version: int, original: Record, data: bytes) -> bytes:
    """Use full 1.3 bitmap widths only when an editor changes the physical flags."""
    if version == 0x12 and original.tag in _BITMAP_BYTES and not original.revision and data != original.payload:
        return data.ljust(_BITMAP_BYTES[original.tag], b"\0")
    return data


class _Section:
    def __init__(self, edid: EdidData, *, reviewed_tile: tuple[int, bytes] | None = None) -> None:
        self.index = _find_displayid_block_index(edid)
        self.edid = edid
        self.raw = edid.extension(self.index).raw
        if issue := displayid_version_issue(self.raw[1]):
            raise ValueError(issue)
        self.v2 = self.raw[1] >> 4 == 2
        self.records = list(displayid_records(self.raw))
        if reviewed_tile is not None:
            # Match the whole original row, including the exact bytes the dialog says will be discarded.
            row, wire = reviewed_tile
            _integer("record_index", row, 0, len(self.records) - 1)
            tile = self.records[row]
            if tile.tag != (0x28 if self.v2 else 0x12) or len(tile.payload) < 22:
                raise ValueError("Select a native tile with at least 22 payload bytes")
            if not isinstance(wire, bytes) or tile.wire != wire:
                raise ValueError("The reviewed tile does not match this record")
            # CRU reads the first 22 bytes and always writes the revision 0 layout.
            self.records[row] = replace(tile, revision=0, payload=tile.payload[:22])
        # Validate only targeted records on edit (preserving framing via displayid_records).

    def commit(self) -> EdidData:
        updated = pack_displayid(self.raw, (r.wire for r in self.records))
        if updated == self.raw:
            return self.edid
        return replace_extension(self.edid, self.index, updated)

    def singleton(self, tags: tuple[int, int], create: bool, name: str, size: int) -> tuple[int, bytearray, bool]:
        _bool("create", create)
        expected = tags[int(self.v2)]
        matches = [i for i, entry in enumerate(self.records) if entry.tag in tags]
        if len(matches) > 1:
            indices = format_choices(matches)
            raise ValueError(
                f"Ambiguous duplicate {name} records in DisplayID extension {self.index} "
                f"(record indices {indices}); remove duplicates first."
            )
        if not matches:
            if not create:
                raise ValueError(
                    f"No {name} data block in DisplayID extension {self.index} (pass create=True to add one)"
                )
            row = 0 if expected in (0, 0x20) else len(self.records)
            self.records.insert(row, Record(0, expected, bytes(size), 0))
            return row, bytearray(size), True
        row = matches[0]
        record = self.records[row]
        if record.tag != expected:
            ver = f"{self.raw[1] >> 4}.{self.raw[1] & 15}"
            raise ValueError(
                f"{name} record {row} ({displayid_record_label(record.tag)}) belongs to another DisplayID version "
                f"(extension {self.index} is DisplayID {ver})"
            )
        flags = record.revision or 0
        if _opaque_metadata(record.tag, flags):
            raise ValueError(
                f"Unsupported {name} revision or flags 0x{flags:02X} in DisplayID record {row} "
                f"(extension {self.index})"
            )
        validate_displayid_record(record)
        return row, bytearray(record.payload), False

    def update(self, row: int, data: bytearray) -> EdidData:
        original = self.records[row]
        entry = replace(original, payload=pad_changed_bitmap(self.raw[1], original, bytes(data)))
        validate_displayid_record(entry, content=True)
        self.records[row] = entry
        return self.commit()

    def select(self, tag: int, row: int | None, create: bool, size: int = 0) -> tuple[int, bool]:
        """Address a physical row; when row is None and create=True, append unless exactly one matches."""
        _bool("create", create)
        label = displayid_record_label(tag)
        if self.v2 != (tag >= 0x20):
            ver = f"{self.raw[1] >> 4}.{self.raw[1] & 15}"
            raise ValueError(
                f"DisplayID record {label} belongs to another section version "
                f"(extension {self.index} is DisplayID {ver})"
            )
        if row is None:
            matches = [i for i, r in enumerate(self.records) if r.tag == tag]
            if len(matches) != 1:
                if not create:
                    if len(matches) > 1:
                        indices = format_choices(matches)
                        raise ValueError(
                            f"Ambiguous {label} records in extension {self.index} "
                            f"(matching record indices: {indices}); select a physical record_index"
                        )
                    raise ValueError(
                        f"No DisplayID record for {label} in extension {self.index}. Pass create=True to add one."
                    )
                self.records.append(Record(0, tag, bytes(size), 0))
                return len(self.records) - 1, True
            row = matches[0]
        _integer("record_index", row, 0, len(self.records) - 1)
        record = self.records[row]
        if record.tag != tag:
            actual = displayid_record_label(record.tag)
            raise ValueError(
                f"DisplayID record {row} is not tag 0x{tag:02X} ({label}); found {actual}"
            )
        flags = record.revision or 0
        if issue := displayid_timing_issue(tag, flags):
            raise ValueError(issue)
        if _opaque_metadata(tag, flags):
            raise ValueError(
                f"Unsupported revision or flags 0x{flags:02X} in DisplayID record {row} ({label})"
            )
        validate_displayid_record(record, content=True)
        return row, False

    def descriptors(self, tag: int, row: int | None, index: int, create: bool) -> tuple[int, list[bytes]]:
        """Read validated physical slots and optionally make room for a new descriptor."""
        matches = [i for i, r in enumerate(self.records) if r.tag == tag]
        row, added = self.select(tag, row, create)
        if added and index != 0:
            indices = format_choices(matches)
            label = displayid_record_label(tag)
            if len(matches) > 1:
                raise ValueError(
                    f"Ambiguous {label} records in extension {self.index} "
                    f"(matching record indices: {indices}); select a physical record_index for index {index}"
                )
        record = self.records[row]
        flags = record.revision or 0
        items = [] if added else list(displayid_slots(tag, flags, record.payload))
        _integer("index", index, 0, len(items) if create else len(items) - 1)
        if create:
            items.insert(index, b"")
        return row, items

    def write_descriptors(self, row: int, items: list[bytes]) -> EdidData:
        if not items:
            del self.records[row]
            return self.commit()
        record = self.records[row]
        if record.tag == 0x2A:
            # A longer Type X descriptor changes stride for every slot in that record.
            width = max(map(len, items))
            record = replace(record, revision=(width - 6) << 4)
            self.records[row] = record
            items = [item.ljust(width, b"\0") for item in items]
        payload = b"".join(items)
        if record.tag != 0x2B:
            tuple(displayid_signals(record.tag, record.revision or 0, payload))
        return self.update(row, bytearray(payload))

    def timings(self, record_index: int | None = None) -> list[tuple[int, int, int]]:
        """Keep the historical flattened order unless a physical list is selected."""
        if record_index is not None:
            self.select(0x22 if self.v2 else 3, record_index, False)
        result = []
        for i, record in enumerate(self.records):
            if record_index is not None and i != record_index:
                continue
            if record.tag not in (3, 0x22):
                continue
            flags = record.revision or 0
            if issue := displayid_timing_issue(record.tag, flags):
                raise ValueError(issue)
            validate_displayid_record(record)
            for slot, raw in enumerate(displayid_slots(record.tag, flags, record.payload)):
                decode_displayid_timing(raw, type7=record.tag == 0x22, flags=flags)
                result.append((i, slot * len(raw), len(raw)))
        return result


def _flag(data: bytearray, pos: int, value: bool | None, mask: int, name: str) -> None:
    if value is not None:
        data[pos] = data[pos] | mask if _bool(name, value) else data[pos] & ~mask


def _reject(version: str, **params: object) -> None:
    names = [name for name, value in params.items() if value is not None]
    if names:
        raise ValueError(f"{format_choices(names)} cannot be set in {version}")


def _required(**params: object) -> None:
    names = [name for name, value in params.items() if value is None]
    if names:
        raise ValueError(f"Missing required fields: {format_choices(names)}")
