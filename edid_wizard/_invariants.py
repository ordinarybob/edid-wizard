"""Common serialization boundary for EDID export, override and installation.

Inspection is lossless and can report several faults in one document. Delivery
is stricter. Editing a known block with invalid framing is never permitted.
Known DisplayID record boundaries are shared with the decoder.
"""

from __future__ import annotations

from .layout import (
    EDID_HEADER,
    EXTENSIONS,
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

_CTA_EXTENDED_NAMES = {
    0: "Video capability", 1: "Vendor video", 5: "Colorimetry",
    6: "Static HDR metadata", 7: "Dynamic HDR metadata", 8: "Native video resolution",
    13: "Video format preference", 14: "4:2:0-only video", 15: "4:2:0 capability map",
    17: "Vendor audio", 18: "HDMI audio", 19: "Room configuration", 20: "Speaker location",
    0x22: "DisplayID Type VII timing", 0x23: "DisplayID Type VIII timing",
    0x2A: "DisplayID Type X timing", 0x78: "Extension count override (HF-EEODB)",
    0x79: "HDMI Forum Sink Capability (HF-SCDB)",
}
_VENDOR_NAMES = {
    b"\x03\x0c\x00": "HDMI", b"\xd8\x5d\xc4": "HDMI Forum", b"\x1a\x00\x00": "AMD FreeSync",
}


def _checksum_error(block: bytes, index: int) -> str:
    if len(block) != 128:
        return f"EDID checksum invalid for block {index} (expected 128 bytes, got {len(block)})"
    stored = block[127]
    expected = (-sum(block[:127])) & 255
    return (
        f"EDID checksum invalid for block {index} (offset {index * 128}) "
        f"(stored 0x{stored:02X}, expected 0x{expected:02X}). "
        "Run 'edid-wizard repair' or use Review file recovery (--repair-checksums)."
    )


def _check_cta_record(r: Record) -> None:
    p = r.payload
    size = len(p)
    if r.tag == 1 and (not size or size % 3):
        raise ValueError(
            f"Incomplete CTA audio data block at byte {r.offset} "
            f"(got {size} bytes; must be a nonempty multiple of 3)"
        )
    if r.tag == 2 and not size:
        raise ValueError(f"Empty video block (CTA Video Data Block) at byte {r.offset}")
    if r.tag == 3:
        minimum = {b"\x03\x0c\x00": 5, b"\xd8\x5d\xc4": 7, b"\x1a\x00\x00": 7}.get(p[:3], 3)
        vendor = _VENDOR_NAMES.get(p[:3], "vendor")
        if size < minimum:
            raise ValueError(
                f"Truncated CTA {vendor} block at byte {r.offset} "
                f"(got {size} bytes, need at least {minimum})"
            )
        if p[:3] == b"\x03\x0c\x00" and size >= 8:
            flags = p[7]
            if flags & 0x40 and not flags & 0x80:
                raise ValueError("HDMI interlaced latency requires progressive latency to be declared first")
            offset = 8 + (2 if flags & 0x80 else 0) + (2 if flags & 0x40 else 0)
            if flags & 0x20:
                if offset + 2 > size:
                    raise ValueError(f"Truncated HDMI video header at byte {r.offset}")
                lengths = p[offset + 1]
                offset += 2 + (lengths >> 5) + (lengths & 31)
            if offset > size:
                raise ValueError(
                    f"Truncated HDMI fields at byte {r.offset} (need {offset} bytes, block has {size})"
                )
    if r.tag == 4 and size != 3:
        raise ValueError(f"CTA speaker allocation requires three bytes (got {size} at byte {r.offset})")
    if r.tag == 6:
        from .video_formats import check_video_formats_framing

        check_video_formats_framing(p)
    if r.tag != 7:
        return
    ext = p[0]
    ext_name = _CTA_EXTENDED_NAMES.get(ext, f"tag 0x{ext:02X}")
    minimum = {0: 2, 1: 4, 5: 3, 6: 3, 7: 4, 13: 2, 14: 2, 17: 4, 0x78: 2, 0x79: 7}.get(ext, 1)
    if size < minimum:
        raise ValueError(
            f"Truncated extended CTA {ext_name} block at byte {r.offset} "
            f"(got {size} bytes, need at least {minimum})"
        )
    if ext in (0x22, 0x23, 0x2A):
        from .parser.displayid import validate_displayid_record

        if size < 3:
            raise ValueError(
                f"Incomplete CTA {ext_name} block at byte {r.offset} (got {size} bytes, need at least 3)"
            )
        validate_displayid_record(Record(r.offset, ext, p[2:], p[1]))
    if ext == 7:
        pos = 1
        while pos < size:
            length = p[pos]
            if length < 2 or pos + 1 + length > size:
                raise ValueError(
                    f"Invalid dynamic HDR metadata record at byte {r.offset + pos + 1} "
                    f"(length {length}, available {size - pos - 1} bytes)"
                )
            pos += 1 + length


def check_extension(block: bytes, index: int) -> None:
    """Validate framing independently of a decoder's ability to display it."""
    if len(block) != 128 or sum(block) & 255:
        raise ValueError(_checksum_error(block, index))
    tag = block[0]
    if tag == 0:
        if block.startswith(EDID_HEADER):
            raise ValueError("Another base EDID occupies an extension slot. Supply one complete display.")
        raise ValueError(
            "Unresolved default extension. Read the complete display or use Resolve defaults "
            "(resolve-defaults) before applying changes."
        )
    if tag == 2:
        cta_descriptors(block)
        for r in cta_records(block):
            _check_cta_record(r)
            if r.tag == 7 and r.payload[0] == 0x78 and (
                index != 1 or r.offset != 4 or len(r.payload) != 2 or not r.payload[1]
            ):
                raise ValueError(
                    "HDMI Forum extension count override (HF-EEODB) must occupy bytes 4–6 "
                    "of the first extension with a nonzero count"
                )
    elif tag == 0x70:
        from .parser.displayid import validate_displayid_record

        for r in displayid_records(block):
            validate_displayid_record(r)
            if r.tag == 0x81:
                for nested in cta_collection(r.payload, 0, len(r.payload)):
                    _check_cta_record(nested)
                    if nested.tag == 7 and nested.payload[0] == 0x78:
                        raise ValueError(
                            "HDMI Forum extension count override (HF-EEODB) cannot be nested in DisplayID"
                        )
    elif tag == 0x10:
        vtb_sections(block)


def framing_errors(data: bytes) -> list[str]:
    """Return all physical and linked-block errors for an aligned EDID."""
    blocks = physical_blocks(data)
    errors = []
    base = blocks[0]
    if base[:8] != EDID_HEADER:
        errors.append(
            f"EDID header magic invalid: got {base[:8].hex(' ')}, expected {EDID_HEADER.hex(' ')}. "
            "The file may be truncated, corrupt, or not a raw binary EDID."
        )
    if sum(base) & 255:
        errors.append(_checksum_error(base, 0))
    for idx, block in enumerate(blocks[1:], 1):
        try:
            check_extension(block, idx)
        except ValueError as error:
            ext_name = EXTENSIONS.get(block[0], f"Unknown extension 0x{block[0]:02X}")
            errors.append(f"Extension {idx} ({ext_name}): {error}")
            continue
        if block[0] == 0xF0:
            if idx not in (1, 128):
                errors.append(f"Block map at extension {idx} must be in extension 1 or 128")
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
                    mismatches = [
                        f"extension {idx + 1 + pos} (map lists {EXTENSIONS.get(exp, f'0x{exp:02X}')}, "
                        f"found {EXTENSIONS.get(got, f'0x{got:02X}')})"
                        for pos, (exp, got) in enumerate(zip(block[1:127], tags, strict=True))
                        if exp != got
                    ]
                    shown = ", ".join(mismatches[:4])
                    if len(mismatches) > 4:
                        shown += f", and {len(mismatches) - 4} more slot(s)"
                    errors.append(
                        f"Block map at extension {idx} does not match the following extension tags: {shown}."
                    )
    count = extension_count(data)
    if extension_override(data) is not None and base[126] != 1:
        errors.append("HDMI Forum extension count override (HF-EEODB) requires a base extension count of 1")
    if count != len(blocks) - 1:
        actual = len(blocks) - 1
        source = (
            "extension count override (HF-EEODB)"
            if extension_override(data) is not None
            else "base extension count (byte 126)"
        )
        hint = (
            "The file may be truncated or missing extension blocks."
            if actual < count
            else "The file may contain trailing extra blocks or need its extension count updated."
        )
        errors.append(
            f"EDID extension count mismatch: {source} (byte[126]={count}) declares {count} extension block(s), "
            f"but the payload contains {actual} ({len(blocks)} total block(s)). {hint}"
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
        raise ValueError("\n".join(errors))
