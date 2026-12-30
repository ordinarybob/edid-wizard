"""Position-preserving EDID framing shared by inspection, editing and validation.

Offsets are relative to the physical 128-byte block. Extension indices start at
one. A CTA record includes the extended tag or vendor OUI in its payload.
A DisplayID record retains the entire revision/flags byte.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .parser import EdidData
from dataclasses import dataclass

BLOCK_SIZE = 128
MAX_EDID = BLOCK_SIZE * 256
EDID_HEADER = b"\x00\xff\xff\xff\xff\xff\xff\x00"
EXTENSIONS = {
    0x00: "Unresolved extension",
    0x02: "CTA-861",
    0x10: "VTB-EXT",
    0x20: "EDID 2.0",
    0x40: "DI-EXT",
    0x50: "LS-EXT",
    0x60: "DPVL-EXT",
    0x70: "DisplayID",
    0xF0: "Block map",
    0xFF: "Manufacturer extension",
}


class ExtensionSpaceError(ValueError):
    """Well-formed records and descriptors do not fit in one extension."""


def _block(raw: bytes, tag: int) -> None:
    if len(raw) != BLOCK_SIZE or raw[0] != tag:
        raise ValueError(f"Expected a 128-byte {EXTENSIONS[tag]} extension")


def checksum_block(raw: bytes | bytearray) -> bytes:
    if len(raw) != BLOCK_SIZE:
        raise ValueError(f"Block must be {BLOCK_SIZE} bytes, got {len(raw)}")
    return bytes(raw[:127]) + bytes([-sum(raw[:127]) & 255])


def physical_blocks(data: bytes) -> tuple[bytes, ...]:
    if not data:
        raise ValueError("EDID data is empty")
    if len(data) % BLOCK_SIZE:
        raise ValueError(f"EDID data length {len(data)} is not a multiple of {BLOCK_SIZE}")
    if len(data) > MAX_EDID:
        raise ValueError("EDID cannot contain more than 255 extensions")
    return tuple(bytes(data[i:i + BLOCK_SIZE]) for i in range(0, len(data), BLOCK_SIZE))


def cta_extension_override(block: bytes) -> int | None:
    """Recognize HF-EEODB only inside the CTA collection, never in a DTD clock."""
    if (len(block) == BLOCK_SIZE and block[0] == 2 and block[1] >= 3
            and 7 <= block[2] <= 127 and block[4:6] == b"\xe2\x78"):
        return block[6]
    return None


def extension_override(data: bytes) -> int | None:
    """Like Linux DRM, read an override only in the first record of block one."""
    return cta_extension_override(data[128:256]) if len(data) >= 256 and data[126] else None


def extension_count(data: bytes) -> int:
    # Preserve a raw zero for diagnostics. DRM ignores it when counting blocks.
    # Structural checks still reject the malformed override.
    return extension_override(data) or data[126]


@dataclass(frozen=True, slots=True)
class Record:
    offset: int
    tag: int
    payload: bytes
    revision: int | None = None

    @property
    def end(self) -> int:
        return self.offset + (1 if self.revision is None else 3) + len(self.payload)

    @property
    def wire(self) -> bytes:
        if self.revision is None:
            return encode_cta(self.tag, self.payload)
        return encode_displayid(self.tag, self.revision, self.payload)


def encode_cta(tag: int, payload: bytes) -> bytes:
    if not 0 <= tag <= 7 or len(payload) > 31:
        raise ValueError("CTA requires a three-bit tag and at most 31 payload bytes")
    if tag == 7 and not payload:
        raise ValueError("Missing extended CTA tag")
    return bytes([(tag << 5) | len(payload)]) + bytes(payload)


def requires_basic_audio(tag: int, payload: bytes) -> bool:
    """CTA audio and speaker declarations share the physical Basic Audio flag."""
    return tag in (1, 4) or tag == 7 and bool(payload) and payload[0] in (17, 18, 19, 20)


def encode_displayid(tag: int, revision: int, payload: bytes) -> bytes:
    if len(payload) > 118:
        used = len(payload)
        raise ExtensionSpaceError(
            f"DisplayID payload exceeds one EDID extension: "
            f"need {used} bytes, limit 118 bytes ({used - 118} bytes over). "
            "Remove unused entries or place the record in another DisplayID extension."
        )
    return bytes([tag, revision, len(payload)]) + bytes(payload)


def cta_collection(raw: bytes, start: int, end: int) -> Iterator[Record]:
    """Parse a bounded collection, including one embedded inside DisplayID."""
    if not 0 <= start <= end <= len(raw):
        raise ValueError("Invalid CTA collection bounds")
    offset = start
    while offset < end:
        header = raw[offset]
        if header == 0 and not any(raw[offset:end]):
            return
        stop = offset + 1 + (header & 31)
        if stop > end:
            raise ValueError(
                f"CTA data block at offset {offset} crosses collection boundary {end} (ends at byte {stop})"
            )
        if header == 0xE0:
            raise ValueError(f"Missing CTA extended tag at offset {offset}")
        yield Record(offset, header >> 5, bytes(raw[offset + 1:stop]))
        offset = stop


def cta_start(raw: bytes) -> int:
    _block(raw, 2)
    if raw[2] == 0:
        if any(raw[4:127]):
            raise ValueError("CTA offset zero hides nonempty data in bytes 4–126")
        return 4
    if not 4 <= raw[2] <= 127:
        raise ValueError(f"CTA detailed-timing start offset (dtd_offset) {raw[2]} must be 0 or 4–127")
    return raw[2]


def cta_records(raw: bytes) -> tuple[Record, ...]:
    boundary = cta_start(raw)
    if raw[1] < 3:
        # CEA 1 and 2 do not carry the revision 3 data block collection.
        return ()
    return tuple(cta_collection(raw, 4, boundary))


def cta_descriptors(raw: bytes) -> tuple[bytes, ...]:
    """Keep all live 18-byte descriptors, including *non-timing* descriptors."""
    offset = cta_start(raw)
    descriptors = []
    while offset + 18 <= 127:
        d = raw[offset:offset + 18]
        if not any(d):
            break
        descriptors.append(bytes(d))
        offset += 18
    if any(raw[offset:127]):
        raise ValueError(f"Nonzero CTA padding or incomplete descriptor at offset {offset}")
    return tuple(descriptors)


def pack_cta(
    raw: bytes,
    records: Iterable[bytes],
    descriptors: Iterable[bytes] | None = None,
    *,
    flags: int | None = None,
) -> bytes:
    """Repack records and descriptors as one bounded collection."""
    _block(raw, 2)
    if raw[1] != 3:
        raise ValueError("Only revision 3 CTA collections can be repacked")
    rows = list(records)
    for r in rows:
        if not r or len(r) != 1 + (r[0] & 31):
            raise ValueError("CTA record has an inconsistent length")
    db = b"".join(rows)
    desc = cta_descriptors(raw) if descriptors is None else tuple(descriptors)
    if any(len(d) != 18 for d in desc):
        raise ValueError("CTA descriptors require exactly 18 bytes")
    used = len(db) + 18 * len(desc)
    if used > 123:
        raise ExtensionSpaceError(
            f"Not enough space for data blocks and descriptors in CTA extension: "
            f"need {used} bytes, limit 123 bytes ({used - 123} bytes over). "
            "Remove unused DTDs or data blocks, or place records in another extension."
        )
    if flags is None:
        flags = raw[3]
    # Keep the existing collection and any reserved padding on a fixed-size edit.
    if len(db) == sum(len(r.wire) for r in cta_records(raw)) and cta_start(raw) + 18 * len(desc) <= 127:
        db = db.ljust(cta_start(raw) - 4, b"\0")
    boundary = 4 + len(db) if db or desc or raw[2] else 0
    content = raw[:2] + bytes([boundary, flags]) + db + b"".join(desc)
    return checksum_block(content.ljust(128, b"\0"))


def displayid_chains(blocks: Iterable[bytes]) -> dict[int, list[bytes]]:
    """EDID can carry both DisplayID generations, each with its own first section."""
    groups: dict[int, list[bytes]] = {}
    for block in blocks:
        if block[0] == 0x70:
            groups.setdefault(block[1] >> 4, []).append(block)
    return groups


def displayid_order_issue(blocks: Iterable[bytes]) -> str | None:
    """DisplayID 2.1a §2.1 imposes this order when both structures coexist."""
    ranks = []
    mapping = b""
    for i, block in enumerate(blocks):
        if not i and block[0] == 0xF0:
            mapping = block
        elif block[0] == 2 or (block[0] == 0 and i < len(mapping) and mapping[i] == 2):
            # A map can already fix an omitted block's position as CTA.
            ranks.append(0)
        elif block[0] == 0x70:
            ranks.append(block[1] >> 4)
    if 1 in ranks and 2 in ranks and ranks != sorted(ranks):
        return "Mixed DisplayID versions must follow CTA, with DisplayID 1.x before 2.x"
    return None


def displayid_header_issue(sections: list[bytes], *, missing: int = 0) -> str | None:
    """Also read older files that count following sections in the first header."""
    if any(s[1] != sections[0][1] for s in sections[1:]):
        return "DisplayID section versions differ within a structure"
    count = sections[0][4]
    bad_count = count and not len(sections) <= count + 1 <= len(sections) + missing
    message = "Inconsistent DisplayID section count or continuation header"
    for number, section in enumerate(sections[1:], 2):
        if section[3]:
            return f"{message}. Section {number} has product type {section[3]}, expected 0."
    if bad_count:
        return (
            f"{message} (first section declares {count + 1} total section(s), "
            f"found {len(sections)})"
        )
    for number, section in enumerate(sections[1:], 2):
        if section[4]:
            return f"{message}. Section {number} declares {section[4]} following section(s), expected 0."
    return None


def displayid_records(raw: bytes) -> tuple[Record, ...]:
    _block(raw, 0x70)
    length = raw[2]
    if length > 121:
        raise ValueError(
            f"DisplayID payload length {length} exceeds maximum 121 bytes ({length - 121} bytes over)"
        )
    end = 5 + length
    if sum(raw[1:end + 1]) & 255:
        stored = raw[end]
        expected = (-sum(raw[1:end])) & 255
        raise ValueError(
            f"DisplayID block checksum invalid (stored 0x{stored:02X}, expected 0x{expected:02X} "
            f"at section byte {end}). Run 'edid-wizard repair' or use Review file recovery (--repair-checksums)."
        )
    if any(raw[end + 1:127]):
        raise ValueError(f"Nonzero padding after DisplayID section checksum (starting at byte {end + 1})")
    offset = 5
    records = []
    while offset < end and any(raw[offset:end]):
        if offset + 3 > end:
            raise ValueError(
                f"Truncated DisplayID header at byte {offset} "
                f"(fewer than 3 header bytes before section end at byte {end})"
            )
        tag, flags, size = raw[offset:offset + 3]
        if tag == size == 0:
            raise ValueError(f"Invalid DisplayID padding (zero tag and zero length) at byte {offset}")
        stop = offset + 3 + size
        if stop > end:
            raise ValueError(
                f"DisplayID data block at byte {offset} is truncated "
                f"(ends at byte {stop}, section ends at byte {end})"
            )
        records.append(Record(offset, tag, bytes(raw[offset + 3:stop]), flags))
        offset = stop
    return tuple(records)


def pack_displayid(raw: bytes, records: Iterable[bytes]) -> bytes:
    _block(raw, 0x70)
    parts = list(records)
    if any(len(r) < 3 or len(r) != r[2] + 3 for r in parts):
        raise ValueError("DisplayID record has an inconsistent length")
    data = b"".join(parts)
    if len(data) > 121:
        used = len(data)
        raise ExtensionSpaceError(
            f"Not enough space in DisplayID extension: "
            f"need {used} bytes, limit 121 bytes ({used - 121} bytes over). "
            "Remove unused records or place them in another DisplayID extension."
        )
    # Fixed EDID sections keep their fill even after editing a completely full
    # collection. Preserve an imported compact layout instead of rewriting it.
    length = 121 if raw[2] == 121 else len(data)
    if length < raw[2] and sum(len(r.wire) for r in displayid_records(raw)) < raw[2]:
        length = raw[2]
    head = raw[:2] + bytes([length]) + raw[3:5]
    section = head + data.ljust(length, b"\0")
    section += bytes([-sum(section[1:]) & 255])
    return checksum_block(section.ljust(128, b"\0"))


def vtb_sections(raw: bytes) -> tuple[tuple[bytes, ...], tuple[bytes, ...], tuple[bytes, ...]]:
    _block(raw, 0x10)
    if raw[1] != 1:
        raise ValueError(f"Unsupported VTB-EXT version {raw[1]}")
    pos = 5

    def read(count: int, size: int) -> tuple[bytes, ...]:
        nonlocal pos
        end = pos + count * size
        if end > 127:
            raise ValueError(f"VTB-EXT records exceed the 128-byte block boundary (end at byte {end}, limit 127)")
        records = tuple(raw[i:i + size] for i in range(pos, end, size))
        pos = end
        return records

    result = read(raw[2], 18), read(raw[3], 3), read(raw[4], 2)
    if any(raw[pos:127]):
        raise ValueError(f"Unexpected bytes after VTB-EXT timings starting at byte {pos}")
    return result


def range_records(document: EdidData, *, drm: bool = False) -> list[bytes]:
    """Use strict framing for edits and physical Linux slots for timing predictions."""
    base = document.base.raw
    rows = [base[i:i + 18] for i in range(54, 126, 18)]
    for ext in document.extensions:
        if drm:
            # drm_for_each_detailed_block also visits slots after a blank.
            raw = ext.raw
            if ext.tag == 2 and 4 <= raw[2] <= 127:
                rows.extend(raw[i:i + 18] for i in range(raw[2], 110, 18))
            elif ext.tag == 0x10 and raw[1] == 1:
                rows.extend(raw[i:i + 18] for i in range(5, 5 + 18 * min(raw[2], 6), 18))
        elif ext.tag == 2:
            rows.extend(cta_descriptors(ext.raw))
        elif ext.tag == 0x10:
            rows.extend(vtb_sections(ext.raw)[0])
    return [row for row in rows if row[:2] == b"\0\0" and row[3] == 0xFD and (not drm or row[2] == 0)]


def record_groups(raw: bytes) -> Iterator[tuple[Record, ...]]:
    """All CTA collections in one physical extension, including nested 0x81."""
    if raw[0] == 2:
        yield cta_records(raw)
    elif raw[0] == 0x70:
        for child in displayid_records(raw):
            if child.tag == 0x81:
                yield tuple(cta_collection(child.payload, 0, len(child.payload)))


def collections(edid: EdidData) -> Iterator[tuple[Record, ...]]:
    """CTA positions are assigned across all collections in physical order."""
    for ext in edid.extensions:
        yield from record_groups(ext.raw)
