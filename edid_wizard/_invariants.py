"""Common serialization boundary for EDID export, override and installation.

Inspection is lossless and can report several faults in one document. Delivery
is stricter. Editing a known block with invalid framing is never permitted.
Known DisplayID record boundaries are shared with the decoder.
"""

from __future__ import annotations

from .layout import (
    EDID_HEADER,
    Record,
    cta_collection,
    cta_descriptors,
    cta_records,
    displayid_records,
    extension_count,
    extension_override,
    physical_blocks,
    vtb_sections,
)


def _check_cta_record(r: Record) -> None:
    p = r.payload
    size = len(p)
    if r.tag == 1 and (not size or size % 3):
        raise ValueError(f"Incomplete CTA audio descriptors at offset {r.offset}")
    if r.tag == 2 and not size:
        raise ValueError(f"Empty video block at offset {r.offset}")
    if r.tag == 3:
        minimum = {b"\x03\x0c\x00": 5, b"\xd8\x5d\xc4": 7, b"\x1a\x00\x00": 7}.get(p[:3], 3)
        if size < minimum:
            raise ValueError(f"Truncated CTA vendor block at offset {r.offset}")
        if p[:3] == b"\x03\x0c\x00" and size >= 8:
            flags = p[7]
            if flags & 0x40 and not flags & 0x80:
                raise ValueError("HDMI interlaced latency requires progressive latency")
            offset = 8 + (2 if flags & 0x80 else 0) + (2 if flags & 0x40 else 0)
            if flags & 0x20:
                if offset + 2 > size:
                    raise ValueError("Truncated HDMI video header")
                lengths = p[offset + 1]
                offset += 2 + (lengths >> 5) + (lengths & 31)
            if offset > size:
                raise ValueError(f"Truncated HDMI fields at offset {r.offset}")
    if r.tag == 4 and size != 3:
        raise ValueError("CTA speaker allocation requires three bytes")
    if r.tag == 6:
        from .video_formats import decode_video_formats

        decode_video_formats(p)
    if r.tag != 7:
        return
    ext = p[0]
    if size < {0: 2, 1: 4, 5: 3, 6: 3, 7: 4, 13: 2, 14: 2, 17: 4, 0x78: 2, 0x79: 7}.get(ext, 1):
        raise ValueError(f"Truncated extended CTA 0x{ext:02x} at offset {r.offset}")
    if ext in (0x22, 0x23, 0x2A):
        from .parser.displayid import validate_displayid_record

        if size < 3:
            raise ValueError(f"Incomplete CTA DisplayID timing at offset {r.offset}")
        validate_displayid_record(Record(r.offset, ext, p[2:], p[1]))
    if ext == 7:
        pos = 1
        while pos < size:
            length = p[pos]
            if length < 2 or pos + 1 + length > size:
                raise ValueError(f"Invalid dynamic HDR record at offset {r.offset + pos + 1}")
            pos += 1 + length


def check_extension(block: bytes, index: int) -> None:
    """Validate framing independently of a decoder's ability to display it."""
    if len(block) != 128 or sum(block) & 255:
        raise ValueError(f"EDID checksum invalid for block {index} (offset {index * 128})")
    tag = block[0]
    if tag == 0:
        if block.startswith(EDID_HEADER):
            raise ValueError("Another base EDID occupies an extension slot. Supply one complete display.")
        raise ValueError("Unresolved default extension. Read the complete display before applying changes.")
    if tag == 2:
        cta_descriptors(block)
        for r in cta_records(block):
            _check_cta_record(r)
            if r.tag == 7 and r.payload[0] == 0x78 and (
                index != 1 or r.offset != 4 or len(r.payload) != 2 or not r.payload[1]
            ):
                raise ValueError("HF-EEODB must occupy bytes 4..6 of the first extension with a nonzero count")
    elif tag == 0x70:
        from .parser.displayid import validate_displayid_record

        for r in displayid_records(block):
            validate_displayid_record(r)
            if r.tag == 0x81:
                for nested in cta_collection(r.payload, 0, len(r.payload)):
                    _check_cta_record(nested)
                    if nested.tag == 7 and nested.payload[0] == 0x78:
                        raise ValueError("HF-EEODB cannot be nested in DisplayID")
    elif tag == 0x10:
        vtb_sections(block)


def framing_errors(data: bytes) -> list[str]:
    """Return all physical and linked-block errors for an aligned EDID."""
    blocks = physical_blocks(data)
    errors = []
    base = blocks[0]
    if base[:8] != EDID_HEADER:
        errors.append(f"EDID header magic invalid: got {base[:8].hex(' ')}, expected {EDID_HEADER.hex(' ')}")
    if sum(base) & 255:
        errors.append(f"EDID checksum invalid for block 0 (offset 0): sum mod 256 = {sum(base) & 255}, expected 0")
    for idx, block in enumerate(blocks[1:], 1):
        try:
            check_extension(block, idx)
        except ValueError as error:
            errors.append(f"Extension {idx} (0x{block[0]:02X}): {error}")
            continue
        if block[0] == 0xF0:
            if idx not in (1, 128):
                errors.append(f"Block map at extension {idx} must be in block 1 or 128")
            else:
                # VESA E-EDID A2, tables 2.4 and 2.6. Two maps describe
                # blocks 2..127 and 129..254. No entry can cover block 255.
                if idx == 128 and blocks[1][0] != 0xF0:
                    errors.append("Block map at extension 128 requires a first map at extension 1")
                if idx == 1 and base[18:20] == b"\x01\x03" and len(blocks) > 128 and blocks[128][0] != 0xF0:
                    errors.append("EDID 1.3 requires a second block map at extension 128")
                if idx == 1 and len(blocks) == 256:
                    errors.append("Block maps cannot describe extension 255")
                tags = bytes(b[0] for b in blocks[idx + 1:idx + 127]).ljust(126, b"\0")
                if block[1:127] != tags:
                    errors.append(f"Block map at extension {idx} does not match the following extension tags")
    count = extension_count(data)
    if extension_override(data) is not None and base[126] != 1:
        errors.append("HF-EEODB requires a base extension count of one")
    if count != len(blocks) - 1:
        source = "HF-EEODB" if extension_override(data) is not None else "byte[126]"
        errors.append(
            f"EDID extension count mismatch: {source}={count} but payload contains "
            f"{len(blocks) - 1} extension block(s) ({len(blocks)} total block(s))"
        )
    return errors


def validate_complete_edid(data: bytes) -> None:
    """Reject corrupt or inconsistent bytes before any outside effect."""
    if not data:
        raise ValueError("EDID payload is empty")
    if len(data) % 128:
        raise ValueError(f"EDID length must be a multiple of 128 bytes, got {len(data)}")
    errors = framing_errors(data)
    if errors:
        raise ValueError(" | ".join(errors))
