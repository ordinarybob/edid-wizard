"""Select and replace one record in a physical CTA extension."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence

from ..layout import (
    Record,
    checksum_block,
    cta_collection,
    cta_records,
    displayid_records,
    encode_cta,
    encode_displayid,
    pack_cta,
    pack_displayid,
    record_groups,
    requires_basic_audio,
)
from ..parser.displayid import displayid_version_issue
from ..parser.models import EdidData
from ._common import CTA_TAG_NAMES, find_cta_block_index, format_choices, replace_extension
from ._descriptors import boolean, integer


def _cta_label(tag: int, prefix: bytes = b"") -> str:
    base = CTA_TAG_NAMES.get(tag, f"tag {tag}")
    if tag == 7 and prefix:
        return f"{base} (code 0x{prefix[0]:02X})"
    return base


def _check_collection_edit(raw: bytes, child: Record) -> None:
    """Linux scans tag 81h by tag alone. Only the defined revision is editable."""
    if issue := displayid_version_issue(raw[1]):
        raise ValueError(issue)
    if child.revision:
        raise ValueError(
            f"Unsupported DisplayID CTA collection header revision 0x{child.revision:02X}. "
            "Repair or remove the entire record."
        )


def selected(edid: EdidData) -> tuple[int, bytes, tuple[Record, ...]]:
    if edid.cta_collection_index is not None:
        index = edid.displayid_index
        if index is None or edid.displayid is None or edid.extension(index).raw != edid.displayid.raw:
            raise ValueError("DisplayID collection selection does not match the document")
        raw = edid.displayid.raw
        rows = displayid_records(raw)
        pos = edid.cta_collection_index
        if type(pos) is not int or not 0 <= pos < len(rows) or rows[pos].tag != 0x81:
            raise ValueError("Invalid DisplayID CTA collection")
        _check_collection_edit(raw, rows[pos])
        payload = rows[pos].payload
        return index, raw, tuple(cta_collection(payload, 0, len(payload)))
    index = find_cta_block_index(edid)
    if index is None:
        raise ValueError("No CTA-861 block found in EDID")
    raw = edid.extension(index).raw
    if raw[1] != 3:
        raise ValueError("A revision 3 CTA extension is required to edit data blocks")
    return index, raw, cta_records(raw)


def preceding_groups(edid: EdidData, index: int) -> Iterator[tuple[Record, ...]]:
    """Earlier CTA collections in the document, including siblings in one DisplayID."""
    for ext in edid.extensions[:index - 1]:
        yield from record_groups(ext.raw)
    if edid.cta_collection_index is not None:
        for row in displayid_records(edid.extension(index).raw)[:edid.cta_collection_index]:
            if row.tag == 0x81:
                yield tuple(cta_collection(row.payload, 0, len(row.payload)))


def enable_basic_audio(edid: EdidData) -> EdidData:
    """Embedded CTA has no header, so mirror audio across all physical CTA headers if present."""
    result = edid
    for ext in edid.extensions:
        if ext.tag == 2 and ext.raw[1] >= 2 and not ext.raw[3] & 64:
            if ext.error:
                raise ValueError("Cannot update a damaged CTA audio header")
            patched = bytearray(result.extension(ext.index).raw)
            patched[3] |= 64
            result = replace_extension(result, ext.index, checksum_block(patched))
    return result


def _pack_embedded(child: Record, before: Sequence[Record], rows: Sequence[bytes]) -> bytes:
    """Preserve trailing CTA fill on fixed-size edits so the next DisplayID record stays in place."""
    payload = b"".join(rows)
    # Embedded offsets start at zero. The parser stops at the first byte of trailing fill.
    if before and len(payload) == before[-1].end:
        payload = payload.ljust(len(child.payload), b"\0")
    return encode_displayid(0x81, child.revision or 0, payload)


def write_records(edid: EdidData, rows: Sequence[bytes], *, audio: bool = False) -> EdidData:
    """Pack a selected collection, preserving DisplayID framing and sibling records."""
    index, raw, before = selected(edid)
    pos = edid.cta_collection_index
    if pos is None:
        return replace_extension(edid, index, pack_cta(raw, rows, flags=raw[3] | (64 if audio else 0)))
    children = displayid_records(raw)
    updated = [r.wire for r in children]
    if rows:
        updated[pos] = _pack_embedded(children[pos], before, rows)
    else:
        del updated[pos]
    result = replace_extension(edid, index, pack_displayid(raw, updated))
    if audio:
        result = enable_basic_audio(result)
    if rows:
        return result.with_cta_collection(index, pos)
    return result


def find_record(
    edid: EdidData, tag: int, prefix: bytes = b"", record_index: int | None = None,
) -> tuple[int, Record] | None:
    """Absolute zero-based record position. An omitted selector must be unambiguous."""
    _, _, rows = selected(edid)
    matches = [(i, r) for i, r in enumerate(rows) if r.tag == tag and r.payload.startswith(prefix)]
    if record_index is not None:
        for index, row in matches:
            if type(record_index) is int and index == record_index:
                return index, row
        available = format_choices(i for i, _ in matches) if matches else "none in this CTA collection"
        raise ValueError(
            f"CTA record_index {record_index} does not select a {_cta_label(tag, prefix)} data block "
            f"(matching record_index values: {available})"
        )
    if len(matches) > 1:
        indices = format_choices(i for i, _ in matches)
        raise ValueError(
            f"Ambiguous CTA {_cta_label(tag, prefix)} data block (matching record_index values: {indices}); "
            "specify record_index"
        )
    return matches[0] if matches else None


def write_record(edid: EdidData, record_index: int | None, tag: int, payload: bytes | None) -> EdidData:
    """None position appends a new record. None payload removes an existing record."""
    _, _, rows = selected(edid)
    records = [row.wire for row in rows]
    if record_index is None:
        if payload is None:
            return edid
        records.append(encode_cta(tag, payload))
    elif (type(record_index) is not int or not 0 <= record_index < len(rows)
          or rows[record_index].tag != tag):
        actual = (
            f"found {_cta_label(rows[record_index].tag)}"
            if type(record_index) is int and 0 <= record_index < len(rows)
            else f"valid range: 0–{len(rows) - 1}" if rows else "CTA collection is empty"
        )
        raise ValueError(
            f"CTA record_index {record_index!r} must identify a {_cta_label(tag)} record ({actual})"
        )
    elif payload is None:
        del records[record_index]
    else:
        if rows[record_index].payload == payload:
            return edid
        records[record_index] = encode_cta(tag, payload)
    audio = payload is not None and requires_basic_audio(tag, payload)
    return write_records(edid, records, audio=audio)


def list_items(
    edid: EdidData, tag: int, record_index: int | None, *, prefix: bytes = b"",
) -> list[tuple[int, int, bytes]]:
    """Resolve list slots, excluding the extended tag from each descriptor list."""
    _, _, records = selected(edid)
    if record_index is not None:
        find_record(edid, tag, prefix, record_index)
    stride = 3 if tag == 1 else 1
    items = []
    for i, row in enumerate(records):
        if row.tag != tag or record_index not in (None, i) or not row.payload.startswith(prefix):
            continue
        content = row.payload[len(prefix):]
        if len(content) % stride:
            raise ValueError(
                f"Audio Data Block at record_index {i} has {len(content)} bytes, "
                "which must contain complete three-byte descriptors"
            )
        for offset in range(0, len(content), stride):
            items.append((i, offset // stride, content[offset:offset + stride]))
    return items


def item_at(items: list[tuple[int, int, bytes]], index: int) -> tuple[int, int, bytes]:
    if type(index) is not int or not 0 <= index < len(items):
        span = f"valid: 0–{len(items) - 1}, " if items else ""
        raise ValueError(f"Descriptor index {index} out of range ({span}{len(items)} entries)")
    return items[index]


def insert_item(
    edid: EdidData, tag: int, data: bytes, record_index: int | None, position: int | None,
    *, prefix: bytes = b"", create: bool = False,
) -> tuple[EdidData, int]:
    """Insert one SAD or SVD. An unselected full tail splits into a separate record."""
    if boolean("create", create) and record_index is not None:
        raise ValueError("Choose a record_index to edit, or create a new block")
    items = list_items(edid, tag, record_index, prefix=prefix)
    if create:
        if position is not None:
            integer("position", position, 0, 0)
        # All existing items in this collection precede the new list.
        return write_record(edid, None, tag, prefix + data), len(items)
    _, _, rows = selected(edid)
    matches = [i for i, row in enumerate(rows) if row.tag == tag and row.payload.startswith(prefix)]
    local = len(items) if position is None else integer("position", position, 0, len(items))
    if local < len(items):
        index, slot, _ = items[local]
    else:
        index = record_index if record_index is not None else matches[-1] if matches else len(rows)
        slot = (len(rows[index].payload) - len(prefix)) // len(data) if index < len(rows) else 0
    payload = rows[index].payload if index < len(rows) else prefix
    start = len(prefix) + slot * len(data)
    ordinal = sum((len(rows[i].payload) - len(prefix)) // len(data) for i in matches if i < index) + slot
    if len(payload) + len(data) > 31:
        if record_index is not None:
            raise ValueError(
                f"No room in this CTA data block (record_index {index}: {len(payload)} bytes used, "
                f"need {len(payload) + len(data)} bytes; 31-byte payload limit). "
                "Omit record_index to overflow into a sibling block."
            )
        if local < len(items):
            stride = len(data)
            combined = payload[:start] + data + payload[start:]
            max_front = ((31 - len(prefix)) // stride) * stride
            first_payload = combined[:len(prefix) + max_front]
            second_payload = prefix + combined[len(prefix) + max_front:]
            records = [row.wire for row in rows]
            records[index:index + 1] = [encode_cta(tag, first_payload), encode_cta(tag, second_payload)]
            audio = requires_basic_audio(tag, first_payload) or requires_basic_audio(tag, second_payload)
            return write_records(edid, records, audio=audio), ordinal
        index, slot, payload = len(rows), 0, prefix
        start = len(prefix)
    wire = payload[:start] + data + payload[start:]
    return write_record(edid, index if index < len(rows) else None, tag, wire), ordinal


def replace_item(
    edid: EdidData, tag: int, index: int, slot: int, data: bytes, *, prefix: bytes = b"",
) -> EdidData:
    _, _, records = selected(edid)
    stride = 3 if tag == 1 else 1
    p = records[index].payload[len(prefix):]
    payload = p[:slot * stride] + data + p[(slot + 1) * stride:]
    return write_record(edid, index, tag, prefix + payload if payload else None)


def move_item(
    edid: EdidData, tag: int, index: int, new_index: int, record_index: int | None,
    *, prefix: bytes = b"",
) -> EdidData:
    """Move across repeated records without shifting headers, padding or other records."""
    items = list_items(edid, tag, record_index, prefix=prefix)
    item_at(items, index)
    item_at(items, new_index)
    if index == new_index:
        return edid
    _, _, rows = selected(edid)
    updated = [data for _, _, data in items]
    updated.insert(new_index, updated.pop(index))
    records = [bytearray(r.wire) for r in rows]
    for (row, slot, _), data in zip(items, updated, strict=True):
        pos = 1 + len(prefix) + len(data) * slot
        records[row][pos:pos + len(data)] = data
    return write_records(edid, [bytes(r) for r in records])


def indexed_records(edid: EdidData) -> Iterator[tuple[tuple[int, int | None, int], Record]]:
    """Yield ((ext_index, collection_index, record_index), record) across CTA collections."""
    for ext in edid.extensions:
        if ext.tag == 2:
            for rec_idx, record in enumerate(cta_records(ext.raw)):
                yield (ext.index, None, rec_idx), record
        elif ext.tag == 0x70:
            for col_idx, child in enumerate(displayid_records(ext.raw)):
                if child.tag != 0x81:
                    continue
                for rec_idx, record in enumerate(cta_collection(child.payload, 0, len(child.payload))):
                    yield (ext.index, col_idx, rec_idx), record


def rewrite_indexed_collections(
    edid: EdidData,
    transform: Callable[[tuple[int, int | None, int], Record], bytes | None],
    *,
    blocks: frozenset[int] | None = None,
    supplied: tuple[int, int] | None = None,
) -> EdidData:
    """Apply a location-aware record transform across direct and embedded CTA collections."""
    result = edid
    for ext in edid.extensions:
        if blocks is not None and ext.index not in blocks:
            continue
        raw = ext.raw
        if ext.tag == 2:
            records = cta_records(raw)
            rows = [
                wire
                for rec_idx, r in enumerate(records)
                if (wire := transform((ext.index, None, rec_idx), r)) is not None
            ]
            if rows != [r.wire for r in records]:
                result = replace_extension(result, ext.index, pack_cta(raw, rows))
        elif ext.tag == 0x70:
            children = displayid_records(raw)
            rows = [child.wire for child in children]
            for n, child in enumerate(children):
                if child.tag != 0x81 or supplied == (ext.index, n):
                    continue
                group = tuple(cta_collection(child.payload, 0, len(child.payload)))
                changed = [
                    wire
                    for rec_idx, r in enumerate(group)
                    if (wire := transform((ext.index, n, rec_idx), r)) is not None
                ]
                if changed != [r.wire for r in group]:
                    _check_collection_edit(raw, child)
                    rows[n] = _pack_embedded(child, group, changed) if changed else b""
            if rows != [r.wire for r in children]:
                kept = [i for i, wire in enumerate(rows) if wire]
                block = pack_displayid(raw, (rows[i] for i in kept))
                result = replace_extension(result, ext.index, block, record_order=kept)
    return result


def rewrite_collections(
    edid: EdidData, transform: Callable[[Record], bytes | None], *, blocks: frozenset[int] | None = None,
    supplied: tuple[int, int] | None = None,
) -> EdidData:
    """Apply a positional-reference change to direct and embedded CTA collections."""
    return rewrite_indexed_collections(
        edid, lambda _loc, r: transform(r), blocks=blocks, supplied=supplied,
    )
