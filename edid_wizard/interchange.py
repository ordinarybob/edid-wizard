"""EDID interchange with CRU, Phoenix EDID Designer and Advantiv EEdit.

Ordinary imports require a complete document. Only explicit override workflows
fill CRU default extensions from the original display.
INF import only reads the EDID_OVERRIDE data. Installer import only reads the
bounded CRU data slot. No file is executed or installed by this module.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
from pathlib import Path
from typing import Any

from ._capabilities import check_cid_match, cid_manufacturer
from ._invariants import check_extension, framing_errors, validate_complete_edid
from ._pnp_id_codec import decode_pnp_id
from .layout import EDID_HEADER, MAX_EDID, checksum_block, cta_extension_override, extension_count, physical_blocks
from .modifier.transfer import (
    _check_default_links,
    _check_indexed_links,
    _cru_file_base,
    check_isolated_links,
    copy_extension,
    copy_indexed_blocks,
    cru_file_copy,
    replace_indexed_blocks,
)
from .modifier.transfer import copy_resolutions as copy_resolutions
from .parser import EdidData, parse_edid
from .parser.base import parse_base_block

EXPORT_FORMATS = ("bin", "dat", "txt", "csv", "inf", "hex")
IMPORT_FORMATS = ("auto", *EXPORT_FORMATS, "exe")
MAX_INPUT_BYTES = 4 * 1024 * 1024
_PROFILE_FORMAT = "edid-wizard-model-v1"
_PROFILE_LIMIT = 4 * MAX_EDID + 1024  # Two complete hex EDIDs, field names and up to seven defaults.
_CRU_MARKER = bytes.fromhex("71 42 12 83 54 24 95 66")
_CRU_SLOT = 8 * 128
# CRU 1.5.3 DisplayClass::ExportFile, case 6. Slots 1–3 start empty.
# Beyond them an omitted tail leaves an unrelated base header and strings.
# Each digest covers the untouched template from that slot through EOF.
_CRU_153_SUFFIXES = {
    4: "c27a7c27c1293ea3b2d2c09af9e498c55d8134e37983c9997f6e369d59243d2f",
    5: "089879c43e91ba1957dfa6cf58f4a837a88f9d05f95295d27152662bd124b2a3",
    6: "d8fae7f5241e10e16e4038e8bbd00e8b1bedd811a598ce056b7ed0ff150c1149",
    7: "dfb739c1f8df4295a2b9f20434b6ef7306f7f9b2f7203ee903c5313a173fd469",
}
# The CRU binary format can contain holes. Never offer it as a complete EDID.
DEFAULT_EXPORT_FORMATS = ("dat", "txt", "csv", "inf", "cru-bin")
_CRU_MAX_EXTENSIONS = 7  # CRU 1.5.3 EDIDListClass.h, including maps and omitted defaults.
_DEFAULT_EXTENSION = bytes(128)
_COLUMNS = " ".join(f"{column:02X}" for column in range(16))
_INF_KEY = re.compile(r'"?HKR"?[ \t]*,[ \t]*"?EDID_OVERRIDE\b', re.I | re.ASCII)
_INF_TARGET = re.compile(r'[ \t]*(?:"([^"]+)"[ \t]*|([^", \t][^",]*))(?:,|$)')
_DAT_TITLE = re.compile(r"EDID\s+BYTES\s*:.*", re.I)


def _declared_count(raw: bytes, original: bytes) -> int:
    # A default first extension can itself carry HDMI's extension count.
    if original and raw[126] and raw[128:256] in (b"", _DEFAULT_EXTENSION):
        return extension_count(raw[:128] + original[128:256])
    return extension_count(raw)


def _installer(data: bytes, original: bytes, *, sparse: bool) -> bytes:
    """Read only the declared blocks. Unused slot bytes can contain other data."""
    start = data.find(_CRU_MARKER)
    marker_count = data.count(_CRU_MARKER)
    if not data.startswith(b"MZ") or start < 2 or marker_count != 1:
        raise ValueError(
            f"Expected a single CRU installer EDID marker "
            f"(found {marker_count} marker(s), MZ header={data.startswith(b'MZ')}, offset={start}). "
            "Use a standard CRU .exe export or export as .bin, .dat, or .inf."
        )
    return _installer_slot(data, start + len(_CRU_MARKER), original, sparse=sparse)


def _installer_slot(data: bytes, start: int, original: bytes, *, sparse: bool = False) -> bytes:
    slot = data[start:start + _CRU_SLOT]
    if len(slot) != _CRU_SLOT:
        raise ValueError(
            f"Missing or truncated CRU installer EDID slot: got {len(slot)} of {_CRU_SLOT} bytes at offset {start}. "
            "Use .bin, .dat, or .inf instead."
        )
    if not slot.startswith(EDID_HEADER):
        raise ValueError(
            f"Missing or truncated CRU installer EDID slot: invalid header {slot[:8].hex(' ')} "
            f"(expected {EDID_HEADER.hex(' ')}). Use .bin, .dat, or .inf instead."
        )
    length = 128 * (_declared_count(slot, original) + 1)
    if length > len(slot):
        raise ValueError(
            f"Declared EDID ({length // 128} blocks, {length} bytes) exceeds the CRU installer .exe limit "
            f"of 8 blocks ({_CRU_SLOT} bytes). Export as .bin, .dat, or .inf instead."
        )
    # A sparse donor can omit this exact template tail without supplying
    # an original. Only resolution may borrow a count from the original.
    if sparse and start == 40_920 and len(data) == 54_272:
        for index in range(4, length // 128):
            offset = index * 128
            if sha256(data[start + offset:]).hexdigest() == _CRU_153_SUFFIXES[index]:
                return slot[:offset]
    return slot[:length]


def _dat_rows(
    lines: list[str], *, indexed: bool = False, line_numbers: list[int] | None = None,
) -> Iterator[tuple[int, bytes]]:
    def lineno(idx: int) -> int:
        return line_numbers[idx] if line_numbers is not None else idx + 1

    # Phoenix and EEdit use a 16-byte table. CRU also reads ten-column tables.
    if len(lines) < 4:
        raise ValueError(f"Invalid DAT header or byte columns: expected at least 4 lines, got {len(lines)}")
    if not _DAT_TITLE.fullmatch(lines[0]):
        raise ValueError(
            f"Invalid DAT header or byte columns at line {lineno(0)}: expected 'EDID BYTES:', got {lines[0]!r}"
        )
    if not re.fullmatch(r"-{16,}", lines[2]):
        raise ValueError(
            f"Invalid DAT header or byte columns at line {lineno(2)}: expected dashed separator, got {lines[2]!r}"
        )
    header = lines[1].upper().split(None, 17)
    width = len(header) - 1
    if width not in (10, 16) or header != ["0X", *_COLUMNS.split()[:width]]:
        raise ValueError(
            f"Invalid DAT header or byte columns at line {lineno(1)}: got {lines[1]!r}, "
            "expected '0x 00 .. 0F' (16 columns) or '0x 00 .. 09' (10 columns)"
        )
    if indexed and width != 16:
        raise ValueError(
            f"Indexed DAT requires 16 columns, got {width} columns at line {lineno(1)}. "
            "Re-export the DAT using 16 columns."
        )
    for i, line in enumerate(lines[3:], 3):
        ln = lineno(i)
        address, sep, row = line.partition("|")
        if not sep or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}){1,2}", address.strip()):
            raise ValueError(
                f"Line {ln}: expected a two- or four-digit hexadecimal DAT offset before '|', got {address.strip()!r}"
            )
        values = row.split(None, width)
        last = width == 10 and i == len(lines) - 1 and 0 < len(values) < width
        if len(values) != width and not last:
            raise ValueError(
                f"Line {ln} (offset {address.strip()}): expected {width} bytes per DAT row, got {len(values)}"
            )
        bad = [v for v in values if len(v) != 2]
        if bad:
            raise ValueError(
                f"Line {ln} (offset {address.strip()}): expected 2-digit hex bytes, "
                f"got {', '.join(repr(v) for v in bad)}"
            )
        yield int(address, 16), bytes.fromhex("".join(values))


def _dat(lines: list[str], *, sparse: bool, line_numbers: list[int] | None = None) -> bytes:
    result = bytearray()
    for row_idx, (address, row) in enumerate(_dat_rows(lines, line_numbers=line_numbers)):
        # CRU can skip whole blocks in addressed 16-column tables. Only
        # Resolve defaults has an original from which to fill those slots.
        if (sparse and len(row) == 16 and 128 <= len(result) < address <= MAX_EDID - 128
                and len(result) % 128 == address % 128 == 0):
            result.extend(bytes(address - len(result)))
        if address != len(result):
            ln = line_numbers[row_idx + 3] if line_numbers is not None else row_idx + 4
            hint = ""
            if not sparse and address > len(result) and address % 128 == 0 and len(result) % 128 == 0:
                hint = " Use Resolve defaults (with an original .bin) or Replace indexed extensions for sparse DAT."
            raise ValueError(
                f"Line {ln}: expected DAT offset 0x{len(result):04X}, got 0x{address:04X}.{hint}"
            )
        result.extend(row)
    return bytes(result)


def _indexed_dat(lines: list[str], *, line_numbers: list[int] | None = None) -> dict[int, bytes]:
    """CRU's addressed DAT can omit whole blocks, never rows within a block."""
    blocks: dict[int, bytes] = {}
    pending = bytearray()
    index = 0
    for row_idx, (address, row) in enumerate(_dat_rows(lines, indexed=True, line_numbers=line_numbers)):
        ln = line_numbers[row_idx + 3] if line_numbers is not None else row_idx + 4
        if not pending:
            if address % 128 or not index < address // 128 <= 255:
                raise ValueError(
                    f"Line {ln}: expected an ascending DAT extension offset from 0x0080 to 0x7F80 "
                    f"(multiple of 0x0080), got 0x{address:04X}"
                )
            index = address // 128
        expected = index * 128 + len(pending)
        if address != expected:
            raise ValueError(
                f"Line {ln}: nonconsecutive DAT rows in extension {index} "
                f"(got offset 0x{address:04X}, expected 0x{expected:04X})"
            )
        pending.extend(row)
        if len(pending) == 128:
            blocks[index] = bytes(pending)
            pending.clear()
    if pending:
        raise ValueError(f"Incomplete DAT extension {index}: got {len(pending)} of 128 bytes")
    return blocks


def _inf_lines_numbered(text: str) -> Iterator[tuple[int, str]]:
    """Strip comments on physical lines before joining continued INF values."""
    parts: list[str] = []
    start_line = 0
    for lineno, line in enumerate(StringIO(text, newline=None), 1):
        if ";" in line:
            for token in re.finditer(r'^[ \t]*\[[^\]]+\]|"[^"]*"|%[^%]*%|;', line):
                if token[0] == ";":
                    line = line[:token.start()]
                    break
        line = line.strip()
        if not line:
            continue
        if line.endswith("\\"):
            if not parts:
                start_line = lineno
            parts.append(line[:-1])
            continue
        if parts:
            line = "".join(parts) + line
            parts.clear()
            yield start_line, line
        else:
            yield lineno, line
    if parts:
        raise ValueError(f"Line {start_line}: unfinished trailing backslash line continuation in INF file")


def _inf_lines(text: str) -> Iterator[str]:
    """Strip comments on physical lines before joining continued INF values."""
    for _, line in _inf_lines_numbered(text):
        yield line


def _is_inf(text: str, form: str) -> bool:
    """A continuation can split even the HKR,EDID_OVERRIDE key."""
    if form != "auto":
        return form == "inf"
    return any(_INF_KEY.match(line) for line in _inf_lines(text))


def _inf_targets(value: str, lineno: int = 0) -> Iterator[str]:
    """AddReg and DelReg each reference a list of possibly quoted section names."""
    prefix = f"Line {lineno}: " if lineno else ""
    if not value or value.endswith(","):
        raise ValueError(f"{prefix}missing INF registry section name in {value!r}")
    pos = 0
    while pos < len(value):
        match = _INF_TARGET.match(value, pos)
        if not match:
            raise ValueError(f"{prefix}invalid INF registry section name near {value[pos:]!r}")
        yield (match[1] or match[2].rstrip()).casefold()
        pos = match.end()


def _inf_blocks(text: str) -> dict[int, bytes]:
    """Microsoft EDID_OVERRIDE AddReg entries, indexed by physical block."""
    blocks: dict[int, bytes] = {}
    section = ""
    origin: str | None = None
    additions: set[str] = set()
    deletions: set[str] = set()
    clears: set[str] = set()
    for lineno, line in _inf_lines_numbered(text):
        if re.fullmatch(r"\[[^\[\]]+\]", line):
            section = line[1:-1].casefold()
            continue
        if not _INF_KEY.match(line):
            directive = re.match(r"(?i)(addreg|delreg)[ \t]*=(.*)", line)
            if directive and section.partition(".")[0] != "strings":
                targets = additions if directive[1].casefold() == "addreg" else deletions
                targets.update(_inf_targets(directive[2], lineno))
                continue
            if "=" in line or re.match(r"(?i)^HK(?:R|LM|CU|CR|U)\s*,", line):
                continue
            raise ValueError(f"Line {lineno}: unexpected data in INF file: {line!r}")
        fields = [f.strip() for f in line.split(",", 132)]
        if (not re.fullmatch(r'(?i)(?:HKR|"HKR")', fields[0])
                or not re.fullmatch(r'(?i)(?:EDID_OVERRIDE|"EDID_OVERRIDE")', fields[1])):
            raise ValueError(
                f"Line {lineno}: invalid INF override key {','.join(fields[:2])!r}; expected HKR,EDID_OVERRIDE"
            )
        if len(fields) == 2:
            clears.add(section)
            continue
        if len(fields) != 132:
            raise ValueError(
                f"Line {lineno}: expected an INF binary override with a block index, flag, and 128 bytes "
                f"(132 comma-separated fields), got {len(fields)} field(s) ({max(0, len(fields) - 4)} data byte(s))"
            )
        if not re.fullmatch(r'(?:[0-9]{1,3}|"[0-9]{1,3}")', fields[2]):
            raise ValueError(f"Line {lineno}: invalid INF override block index {fields[2]!r} (expected 0–255)")
        if not re.fullmatch(r"(?i)(?:0x)?0{0,7}1", fields[3]):
            raise ValueError(
                f"Line {lineno}: invalid INF override flag {fields[3]!r} "
                "(expected 0x01 / FLG_ADDREG_BINVALUETYPE)"
            )
        index = int(fields[2].strip('"'))
        if index > 255:
            raise ValueError(f"Line {lineno}: INF override block index {index} exceeds maximum 255")
        if index in blocks:
            raise ValueError(f"Line {lineno}: duplicate INF override block {index}")
        if origin is not None and section != origin:
            raise ValueError(
                f"Line {lineno}: INF override block {index} in section [{section}] mixes with earlier "
                f"overrides in [{origin}]"
            )
        origin = section
        for byte_idx, field in enumerate(fields[4:]):
            if not re.fullmatch(r"(?i)(?:0x)?[0-9a-f]{1,2}", field):
                raise ValueError(
                    f"Line {lineno}: invalid INF data byte {field!r} at byte {byte_idx} in block {index}"
                )
        blocks[index] = bytes(int(field, 16) for field in fields[4:])

    # References may follow the rows. CRU fragments without directives use
    # [Monitor.DelReg] for a key deletion and may omit the AddReg header.
    if additions or deletions:
        if origin is not None and (origin not in additions or origin in deletions):
            raise ValueError(
                f"INF binary overrides in [{origin}] require an unambiguous AddReg section "
                f"(AddReg={sorted(additions)}, DelReg={sorted(deletions)})"
            )
        if not clears <= deletions or not clears.isdisjoint(additions):
            raise ValueError(
                f"INF key deletion in {sorted(clears)} requires an unambiguous DelReg section "
                f"(AddReg={sorted(additions)}, DelReg={sorted(deletions)})"
            )
    elif ((origin is not None and origin.rsplit(".", 1)[-1] == "delreg")
          or any(name.rsplit(".", 1)[-1] != "delreg" for name in clears)):
        raise ValueError(
            f"Expected only a key deletion in an INF DelReg section "
            f"(override section={origin!r}, deletion sections={sorted(clears)})"
        )
    return blocks


def _inf(text: str, *, sparse: bool) -> bytes:
    blocks = _inf_blocks(text)
    if 0 not in blocks:
        present = ", ".join(str(i) for i in sorted(blocks)) or "none"
        raise ValueError(
            f"An INF override must include base block 0 (found block(s): {present}). "
            "For extension-only INF files, use Replace indexed extensions."
        )
    if not sparse and len(blocks) != max(blocks) + 1:
        missing = ", ".join(str(i) for i in range(max(blocks) + 1) if i not in blocks)
        raise ValueError(
            f"A complete INF override must include consecutive blocks starting at zero "
            f"(missing block(s): {missing}). Use Resolve defaults (with an original .bin) or "
            "Replace indexed extensions."
        )
    # CRU omits an AddReg row for a default. Explicit rows are overrides,
    # so a zero-valued row cannot stand in for a missing record.
    if sparse and _DEFAULT_EXTENSION in blocks.values():
        zeros = ", ".join(str(i) for i, b in sorted(blocks.items()) if b == _DEFAULT_EXTENSION)
        raise ValueError(
            f"An INF override cannot supply an all-zero EDID block (block(s): {zeros}). "
            "Omit default rows instead of writing zeroes."
        )
    return b"".join(blocks.get(i, _DEFAULT_EXTENSION) for i in range(max(blocks) + 1))


def _hex(lines: list[str], form: str, *, line_numbers: list[int] | None = None) -> bytes:
    start = 0
    if lines and re.fullmatch(r"(?i)EDID(?: BYTES| \(HEX\)| \(IN HEX\))?:", lines[0]):
        start = 1
        lines = lines[1:]
    elif lines:
        # CRU skips one heading. Recognize only an exact numbered column row
        # so neither display bytes nor arbitrary leading text can be hidden.
        heading = lines[0].upper()
        columns = ([v.strip() for v in heading.split(",", 16)] if form == "csv"
                   else heading.split(None, 16))
        if columns == _COLUMNS.split():
            start = 1
            lines = lines[1:]
    if not lines:
        raise ValueError("No EDID bytes found")
    nums = line_numbers[start:] if line_numbers is not None else list(range(start + 1, start + 1 + len(lines)))
    if form == "csv":
        count = sum(line.count(",") + 1 for line in lines)
        if count > MAX_EDID:
            raise ValueError(f"Too many EDID bytes: got {count} comma-separated entries (maximum {MAX_EDID})")
        fields: list[str] = []
        field_lines: list[int] = []
        for ln, line in zip(nums, lines, strict=True):
            parts = [value.strip() for value in line.split(",")]
            if len(parts) <= 1 and len(lines) == 1:
                raise ValueError(f"Line {ln}: expected comma-separated EDID bytes, got {line!r}")
            fields.extend(parts)
            field_lines.extend([ln] * len(parts))
        if len(fields) <= len(lines):
            raise ValueError(f"Line {nums[0]}: expected comma-separated EDID bytes")
    else:
        text = " ".join(lines)
        if not lines[0].lower().startswith("0x"):
            try:
                return bytes.fromhex(text)
            except ValueError:
                # An unpadded single hex digit is also valid as a separate byte.
                pass
        fields = []
        field_lines = []
        for ln, line in zip(nums, lines, strict=True):
            parts = line.split(None, MAX_EDID + 1 - len(fields))
            fields.extend(parts)
            field_lines.extend([ln] * len(parts))
            if len(fields) > MAX_EDID:
                break
    if len(fields) > MAX_EDID:
        raise ValueError(f"Too many EDID bytes: got more than {MAX_EDID} byte tokens")
    prefix = "0x" if fields[0].lower().startswith("0x") else ""
    pattern = re.compile(prefix + r"[0-9A-F]{1,2}", re.I)
    for idx, (ln, field) in enumerate(zip(field_lines, fields, strict=True)):
        if not pattern.fullmatch(field):
            has_prefix = field.lower().startswith("0x")
            if has_prefix != bool(prefix):
                raise ValueError(
                    f"Line {ln}: expected consistently formatted hexadecimal bytes "
                    f"(mixed '0x' prefix at token {field!r}, byte index {idx})"
                )
            raise ValueError(
                f"Line {ln}: expected consistently formatted hexadecimal bytes "
                f"(invalid token {field!r} at byte index {idx})"
            )
    return bytes(int(field, 16) for field in fields)


def _looks_binary_edid(data: bytes) -> bool:
    """Detect raw binary EDID buffers even when the 8-byte header is damaged."""
    if len(data) < 128 or len(data) % 128 or data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return False
    return b"\x00" in data or any(b < 32 and b not in (9, 10, 13) for b in data[:128])


def _decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise ValueError(
                "Invalid UTF-16 EDID text encoding or binary header. "
                "If this is a raw binary capture, select binary format (bin) or use Review file recovery."
            ) from exc
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = data.decode("cp1252")
            except UnicodeDecodeError as exc:
                raise ValueError(
                    "Invalid EDID text encoding or binary header. "
                    "If this is a raw binary capture, select binary format (bin) or use Review file recovery."
                ) from exc
    if "\0" in text:
        raise ValueError(
            "Unexpected NUL in EDID text. "
            "If this is a raw binary capture, select binary format (bin) or use Review file recovery."
        )
    return text


def _numbered_rows(text: str) -> tuple[list[str], list[int]]:
    lines: list[str] = []
    line_numbers: list[int] = []
    for lineno, line in enumerate(StringIO(text, newline=None), 1):
        stripped = line.strip()
        if stripped:
            lines.append(stripped)
            line_numbers.append(lineno)
            if len(lines) > MAX_EDID + 1:
                raise ValueError(f"Too many EDID rows: exceeded maximum of {MAX_EDID + 1} non-empty rows")
    if not lines:
        raise ValueError("Empty EDID text")
    return lines, line_numbers


def _text_rows(text: str) -> list[str]:
    return _numbered_rows(text)[0]


def _text(data: bytes, form: str, *, sparse: bool) -> bytes:
    text = _decode_text(data)
    if _is_inf(text, form):
        return _inf(text, sparse=sparse)
    lines, line_numbers = _numbered_rows(text)
    if form == "auto":
        if _DAT_TITLE.fullmatch(lines[0]) and any("|" in line for line in lines):
            form = "dat"
        else:
            form = "csv" if "," in text else "hex"
    if form == "dat":
        return _dat(lines, sparse=sparse, line_numbers=line_numbers)
    return _hex(lines, form, line_numbers=line_numbers)


def _check_input(data: bytes) -> None:
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_INPUT_BYTES:
        raise ValueError(f"Expected 1 to {MAX_INPUT_BYTES} bytes of EDID input")


def _decode(data: bytes, format: str, original: bytes = b"", *, sparse: bool = False) -> bytes:
    if format not in IMPORT_FORMATS:
        raise ValueError(f"Unknown EDID input format {format!r}")
    _check_input(data)
    if format == "bin" or (format == "auto" and data.startswith(EDID_HEADER)):
        return data
    sparse = sparse or bool(original)
    if format == "exe" or (format == "auto" and data.startswith(b"MZ")):
        return _installer(data, original, sparse=sparse)
    if format == "auto" and _looks_binary_edid(data):
        raise ValueError(
            f"Invalid binary EDID header (got {data[:8].hex(' ')}, expected {EDID_HEADER.hex(' ')}). "
            "Select binary format (bin) or check the capture source."
        )
    return _text(data, format, sparse=sparse)


def import_edid(data: bytes, format: str = "auto") -> bytes:
    """Decode one complete EDID, including all declared extension blocks."""
    raw = _decode(data, format)
    validate_complete_edid(raw)
    return raw


class UnchangedModel(ValueError):
    """A model profile must specify an actual edit."""


def _pnp_device_id(raw: bytes) -> str:
    base = parse_base_block(raw[:128])
    if raw[8] & 128 or not re.fullmatch("[A-Z]{3}", base.manufacturer_id):
        raise ValueError("A valid three-letter manufacturer ID is required for a device ID")
    return f"{base.manufacturer_id}{base.model_code:04X}"


def model_selector(raw: bytes) -> str:
    """Keep the EDID's product number and disambiguate manufacturers using the CID placeholder."""
    model = _pnp_device_id(raw)
    if model.startswith("CID"):
        validate_complete_edid(raw)
        return f"{model}-{cid_manufacturer(parse_edid(raw))}"
    return model


def checked_model_data(
    original: bytes, candidate: bytes, slots: list[int], *, check_activation: bool = True,
) -> tuple[str, bytes, bytes, tuple[int, ...]]:
    """Apply the same checks to a profile and to two separately imported EDIDs."""
    from .validation import validate_candidate

    model = model_selector(original)
    if candidate == original:
        raise UnchangedModel("Supply a separate candidate with changes from the unedited original")
    if check_activation:
        validate_candidate(original, candidate)
    else:
        validate_complete_edid(original)
        validate_complete_edid(candidate)
        if original[8:16] != candidate[8:16]:
            raise ValueError("Display manufacturer, product or serial differs from the target")
        if original[18:20] != candidate[18:20] or (original[20] ^ candidate[20]) & 128:
            raise ValueError("EDID version or analog/digital interface differs from the target")
    defaults = checked_default_extensions(original, candidate, slots) if slots else ()
    return model, original, candidate, defaults


def decode_model_profile(
    raw: bytes, *, check_activation: bool = True,
) -> tuple[str, bytes, bytes, tuple[int, ...]]:
    """Read only monitor data. A profile cannot specify commands, locations or approvals."""
    from .editor import strict_json

    if not isinstance(raw, bytes) or not 0 < len(raw) <= _PROFILE_LIMIT:
        raise ValueError(f"Expected a model profile of 1 to {_PROFILE_LIMIT} bytes")
    data = strict_json(raw.decode("utf-8"))
    keys = {"format", "original_hex", "candidate_hex", "default_extensions"}
    if not isinstance(data, dict) or set(data) != keys or data["format"] != _PROFILE_FORMAT:
        raise ValueError("Expected a version 1 EDID Wizard model profile with exactly four fields")
    slots = data["default_extensions"]
    if not isinstance(slots, list):
        raise ValueError("Expected a list of default extension numbers")

    def decode(value: object) -> bytes:
        if (not isinstance(value, str) or not 256 <= len(value) <= 2 * MAX_EDID
                or len(value) % 256 or not re.fullmatch("[0-9a-fA-F]+", value)):
            raise ValueError("Expected complete hexadecimal EDID blocks in the model profile")
        return import_edid(bytes.fromhex(value), "bin")

    return checked_model_data(
        decode(data["original_hex"]), decode(data["candidate_hex"]), slots,
        check_activation=check_activation,
    )


def open_document(data: bytes, format: str = "auto") -> tuple[bytes, dict[str, Any] | None]:
    """Open an offline document. A profile supplies its complete edited EDID and review metadata.

    Default slots describe installation on other displays. Opening the document
    never substitutes their contents or binds the embedded original to a device.
    """
    _check_input(data)
    if format == "auto" and data.lstrip().startswith(b"{"):
        model, original, candidate, defaults = decode_model_profile(data, check_activation=False)
        return candidate, {
            "model": model, "original_sha256": sha256(original).hexdigest(),
            "candidate_sha256": sha256(candidate).hexdigest(), "default_extensions": list(defaults),
        }
    return import_edid(data, format), None


def _recover_speakers(raw: bytes) -> tuple[bytes, list[dict[str, Any]]]:
    """CRU 1.5.3 SpeakerSetupClass reads at least three bytes and writes the low 20 bits."""
    from .layout import Record, encode_cta
    from .modifier._cta_records import rewrite_collections
    from .parser.models import CtaBlock, CtaRecord, DisplayIdBlock, DisplayIdCtaRecord

    document = parse_edid(raw)
    changes: list[dict[str, Any]] = []
    for ext in document.extensions:
        rows: list[CtaRecord] | list[DisplayIdCtaRecord]
        if isinstance(ext.decoded, CtaBlock):
            rows = ext.decoded.records
        elif isinstance(ext.decoded, DisplayIdBlock):
            rows = ext.decoded.nested_cta_records
        else:
            continue
        repairs = [
            {"offset": ext.index * 128 + row.offset, "discarded": row.payload[3:].hex(" "),
             "cleared_mask": row.payload[2] & 0xF0}
            for row in rows if row.tag == 4 and len(row.payload) > 3
        ]
        if repairs:
            # Recovery review reconstructs the input hash from the changed
            # blocks. Moving neighboring records also changes framing bytes.
            changes.append({"block": ext.index, "before": ext.raw.hex(), "records": repairs})
    if not changes:
        return raw, []

    def trim(row: Record) -> bytes:
        p = row.payload
        if row.tag == 4 and len(p) > 3:
            return encode_cta(4, p[:2] + bytes([p[2] & 0x0F]))
        return row.wire

    affected = frozenset(change["block"] for change in changes)
    return rewrite_collections(document, trim, blocks=affected).raw, changes


def review_recovery(data: bytes, format: str = "auto") -> tuple[dict[str, Any], bytes | None]:
    """Inspect complete physical blocks without accepting a prefix or issuing a display baseline."""
    from .validation import validate_draft

    _check_input(data)
    if format == "exe" or data.startswith(b"MZ"):
        raise ValueError("Recovery requires an EDID file, not an installer")
    raw = _decode(data, format)
    if not 0 < len(raw) <= MAX_EDID:
        raise ValueError("Expected one EDID containing at most 256 blocks")
    count, trailing = divmod(len(raw), 128)
    blocks = [raw[i * 128:(i + 1) * 128] for i in range(count)]
    corrections = [
        {"block": i, "offset": i * 128 + 127, "stored": block[127], "computed": -sum(block[:127]) & 255}
        for i, block in enumerate(blocks) if sum(block) & 255
    ]
    issues = framing_errors(raw) if not trailing else [f"Incomplete block {count} contains {trailing} of 128 bytes"]
    candidate = None
    speaker_repairs: list[dict[str, Any]] = []
    if not trailing:
        corrected = b"".join(checksum_block(block) for block in blocks)
        try:
            # Never combine a lossy speaker repair with damage to the input checksums.
            if issues and not corrections:
                corrected, speaker_repairs = _recover_speakers(raw)
        except ValueError as exc:
            if str(exc) not in issues:
                issues.append(str(exc))
        else:
            remaining_framing = framing_errors(corrected)
            if remaining_framing:
                for err in remaining_framing:
                    if err not in issues:
                        issues.append(err)
            else:
                # Separate binary framing/checksum repair from non-framing spec warnings
                # so lossless checksum repairs remain downloadable, while lossy speaker
                # repair must still produce a valid draft.
                draft_ok = True
                try:
                    validate_draft(corrected)
                except ValueError as exc:
                    draft_ok = False
                    if str(exc) not in issues:
                        issues.append(str(exc))
                if (corrections and not speaker_repairs) or (speaker_repairs and draft_ok):
                    candidate = corrected
    report = {
        "input_sha256": sha256(data).hexdigest(), "decoded_sha256": sha256(raw).hexdigest(),
        "size_bytes": len(raw), "complete_blocks": count, "trailing_bytes": trailing,
        "checksums": corrections, "issues": issues, "can_repair": candidate is not None,
        "draft_sha256": sha256(candidate).hexdigest() if candidate else None, "can_activate": False,
    }
    if candidate and speaker_repairs:
        report["speaker_repairs"] = speaker_repairs
    return report, candidate


def _repeated_slots(data: bytes) -> tuple[bytes, int]:
    """Require every complete, non-overlapping CRU slot to declare the same EDID."""
    previous = None
    end = 2
    count = 0
    for marker in re.finditer(re.escape(_CRU_MARKER), data):
        if marker.start() < end:
            raise ValueError("Overlapping installer slots")
        raw = _installer_slot(data, marker.end(), b"")
        if previous is not None and raw != previous:
            raise ValueError("Conflicting EDIDs in installer slots")
        previous = raw
        count += 1
        end = marker.end() + _CRU_SLOT
    if count < 2 or previous is None:
        raise ValueError("Expected at least two complete CRU slots")
    return previous, count


def review_copy_recovery(data: bytes, format: str = "auto") -> tuple[dict[str, Any], bytes]:
    """Extract only an unambiguous complete copy, or supply one absent final checksum."""
    from .validation import validate_draft

    _check_input(data)
    copies = 1
    checksums = []
    if format in ("auto", "bin") and data.startswith(EDID_HEADER):
        if 255 <= len(data) < MAX_EDID and len(data) % 128 == 127:
            kind = "missing-checksum"
            computed = -sum(data[-127:]) & 255
            checksums.append({"block": len(data) // 128, "offset": len(data), "stored": None, "computed": computed})
            raw = data
            candidate = data + bytes([computed])
        elif (len(data) == 256 and data[:126] == data[128:254] and data[126] in (0, 1)
              and not sum(data[:128]) & 255 and data[254] == 0):
            # A second valid base is never interpreted as an extension.
            kind = "duplicate-base"
            copies = 2
            raw = candidate = data[128:]
        else:
            raise ValueError("Expected two matching base blocks or one missing final extension checksum")
    elif format in ("auto", "exe") and data.startswith(b"MZ"):
        kind = "repeated-slot"
        raw, copies = _repeated_slots(data)
        candidate = raw
    elif format in ("auto", "inf"):
        # The first nonzero occurrence in a doubled input gives the smallest
        # exact period. This also handles a BOM on each independent INF.
        width = (data + data).find(data, 1)
        copies, remainder = divmod(len(data), width)
        if copies < 2 or remainder or not re.match(r"(?i)\s*\[version\][ \t]*[\r\n]", _decode_text(data[:width])):
            raise ValueError("Expected repeated identical complete monitor INF documents")
        kind = "repeated-inf"
        raw = candidate = import_edid(data[:width], "inf")
    else:
        raise ValueError("Copy recovery requires binary EDID, monitor INF or CRU installer data")

    validate_draft(candidate)
    report: dict[str, Any] = {
        "kind": kind, "copies": copies, "input_bytes": len(data), "input_sha256": sha256(data).hexdigest(),
        "decoded_sha256": sha256(raw).hexdigest(), "size_bytes": len(candidate),
        "complete_blocks": len(raw) // 128, "trailing_bytes": len(raw) % 128,
        "checksums": checksums, "issues": [], "can_repair": True, "can_activate": False,
        "draft_sha256": sha256(candidate).hexdigest(),
    }
    if kind == "duplicate-base":
        report["first_extension_count"] = data[126]
    return report, candidate


def review_file_recovery(data: bytes, format: str = "auto") -> tuple[dict[str, Any], bytes | None]:
    """Keep ordinary repair diagnostics unless a separate, unambiguous copy exists."""
    try:
        return review_copy_recovery(data, format)
    except ValueError:
        if format == "exe" or data.startswith(b"MZ"):
            raise
        return review_recovery(data, format)


def _indexed_blocks(data: bytes, format: str) -> dict[int, bytes]:
    _check_input(data)
    if format not in ("auto", "inf", "dat"):
        raise ValueError("Indexed extensions require an INF or DAT file")
    text = _decode_text(data)
    if _is_inf(text, format):
        blocks = _inf_blocks(text)
        if _DEFAULT_EXTENSION in blocks.values():
            zeros = ", ".join(str(i) for i, b in sorted(blocks.items()) if b == _DEFAULT_EXTENSION)
            raise ValueError(
                f"An INF override cannot supply an all-zero EDID block (block(s): {zeros}). "
                "Omit default rows instead of writing zeroes."
            )
        return blocks
    lines, line_numbers = _numbered_rows(text)
    return _indexed_dat(lines, line_numbers=line_numbers)


def _check_indexed_data_block(block: bytes, index: int) -> None:
    from .parser.displayid import displayid_version_issue

    if block[0] == 0x70:
        if issue := displayid_version_issue(block[1]):
            raise ValueError(issue)
    elif block[:2] not in (b"\x02\x01", b"\x02\x02", b"\x02\x03", b"\x10\x01"):
        raise ValueError(f"Choose a CTA revision 1–3, VTB version 1 or DisplayID data extension at block {index}")


def _indexed_layout(
    base: bytes, data: bytes, format: str, *, original_first: bytes | None = None,
) -> tuple[bytes, dict[int, bytes], int]:
    """Only resolved replacement can borrow the original's first CTA and its effective count."""
    blocks = _indexed_blocks(data, format)
    if not blocks or 0 in blocks:
        raise ValueError("Supply one or more indexed extensions without a base block")
    last = max(blocks)
    # A DAT can contain a zero-filled default. An INF omits the keyed row.
    blocks = {i: b for i, b in blocks.items() if b != _DEFAULT_EXTENSION}
    first = blocks.get(1, original_first)
    override = cta_extension_override(first) if first is not None else None
    count = last if override is None else override
    if count < last:
        raise ValueError(
            f"The first CTA extension count (HF-EEODB={override}) excludes indexed block {last} "
            f"(maximum allowed index: {count})"
        )
    if (override is None and base[18:20] == b"\x01\x03" and count > 1
            and first is not None and first[:1] != b"\xf0"):
        raise ValueError("Supply the EDID 1.3 block map at position 1 before the indexed data extensions")
    header = checksum_block(base[:126] + bytes((1 if override is not None else count, 0)))
    return header, blocks, count


class OriginalRequired(ValueError):
    """The selected operation would use edited bytes as an original display capture."""


def replace_indexed_extensions(
    original: bytes, data: bytes, format: str = "auto", *, current: bytes | None = None, allow_defaults: bool = True,
) -> tuple[bytes, tuple[int, ...], tuple[int, ...]]:
    """Replace the override set. Keep the working base and resolve every default at its original position."""
    from .validation import validate_draft, validated_document

    receiver = validated_document(original)
    base = receiver.base.raw
    if current is not None and current != original:
        working = validated_document(current)
        base = working.base.raw
        if base[8:20] != original[8:20] or (base[20] ^ original[20]) & 128 or base[21:23] != original[21:23]:
            raise ValueError("Restore the original display identity, revision, input type and dimensions first")
        check_cid_match(receiver, working)
    first = original[128:256] if allow_defaults else None
    header, blocks, count = _indexed_layout(base, data, format, original_first=first)
    restored = tuple(i for i in range(1, count + 1) if i not in blocks)
    if restored and not allow_defaults:
        raise OriginalRequired("Supply an independent original EDID to restore default slots.")
    indices = tuple(sorted(blocks))
    for i in indices:
        block = blocks[i]
        if block[0] != 0xF0:
            _check_indexed_data_block(block, i)
    for i in restored:
        if i > len(receiver.extensions):
            raise ValueError(f"The original display has no extension {i} to supply")
        blocks[i] = receiver.extension(i).raw
    donor = validated_document(header + b"".join(blocks[i] for i in range(1, count + 1)))
    result = replace_indexed_blocks(receiver, donor, indices)
    validate_draft(result.raw)
    return result.raw, indices, restored


def _indexed_source(target: bytes, blocks: dict[int, bytes]) -> tuple[EdidData, EdidData]:
    """Check the whole set before transferring any record or borrowing local metadata."""
    from .modifier.transfer import _remap_retained_timings
    from .validation import validated_document

    if not isinstance(target, bytes):
        raise ValueError("Supply a complete destination EDID")
    if not blocks or 0 in blocks:
        raise ValueError("Supply one or more indexed extensions without a base block")
    destination = validated_document(target)
    parts = [destination.base.raw, *(ext.raw for ext in destination.extensions)]
    for index in sorted(blocks):
        local = destination.extension(index).raw
        incoming = blocks[index]
        if local[:2] != incoming[:2]:
            raise ValueError(f"Extension {index} must match the destination block type and version")
        _check_indexed_data_block(incoming, index)
        parts[index] = incoming
    raw = b"".join(parts)
    validate_complete_edid(raw)
    # A retained reference can be beyond the shorter list until its original
    # detailed or CTA timing has been located in the combined donor.
    combined = _remap_retained_timings(destination, parse_edid(raw), frozenset(blocks))
    return destination, validated_document(combined.raw)


def _checked_relinks(
    destination: EdidData, donor: EdidData, candidate: EdidData, indices: tuple[int, ...],
) -> tuple[int, ...]:
    """Outside the supplied rows, accept only the links already remapped in _indexed_source."""
    if candidate.base.raw != destination.base.raw or len(candidate.raw) != len(destination.raw):
        raise ValueError("The indexed copy changed the base or extension count")
    relinked = []
    for local, expected, actual in zip(destination.extensions, donor.extensions, candidate.extensions, strict=True):
        if local.index in indices:
            continue
        if actual.raw != expected.raw:
            raise ValueError(f"The indexed copy changed unrelated data in extension {local.index}")
        if expected.raw != local.raw:
            relinked.append(local.index)
    return tuple(relinked)


def inf_extension_source(target: bytes, data: bytes, index: int) -> bytes:
    """Build a donor for copy_extension only. Its raw bytes still carry the source hardware fields."""
    return review_inf_extension(target, data, index)[0]


def review_inf_extension(target: bytes, data: bytes, index: int) -> tuple[bytes, bytes, tuple[int, ...]]:
    """Return the donor, localized copy and retained blocks with updated timing references."""
    _check_input(data)
    blocks = _inf_blocks(_decode_text(data))
    if type(index) is not int or blocks.keys() != {index}:
        raise ValueError(f"Supply exactly one INF override for extension {index}, without a base block")
    destination, donor = _indexed_source(target, blocks)
    check_isolated_links(donor, index)
    candidate = copy_extension(destination, donor.raw, index, index=index)
    relinked = _checked_relinks(destination, donor, candidate, (index,))
    return donor.raw, candidate.raw, relinked


def copy_indexed_extensions(target: bytes, data: bytes, format: str = "auto") -> tuple[bytes, tuple[int, ...]]:
    """Transfer an extension-only INF or addressed DAT as one edit to matching physical slots."""
    candidate, indices, _ = review_indexed_extensions(target, data, format)
    return candidate, indices


def review_indexed_extensions(
    target: bytes, data: bytes, format: str = "auto",
) -> tuple[bytes, tuple[int, ...], tuple[int, ...]]:
    """Return the localized copy, supplied positions and retained positions whose timing references moved."""
    from .validation import validate_draft

    blocks = _indexed_blocks(data, format)
    destination, donor = _indexed_source(target, blocks)
    indices = tuple(sorted(blocks))
    candidate = copy_indexed_blocks(destination, donor, indices)
    relinked = _checked_relinks(destination, donor, candidate, indices)
    validate_draft(candidate.raw)
    return candidate.raw, indices, relinked


def _default_link_context(original: bytes, candidate: bytes) -> tuple[EdidData, EdidData] | None:
    """A retained block can follow a different ordinal after a timing or list edit."""
    # A base revision change can alter the timing of a byte-identical bordered DTD.
    same_lists = (original[18:20] == candidate[18:20] and original[54:126] == candidate[54:126]
                  and original[128:] == candidate[128:])
    if same_lists and decode_pnp_id(original[8:10]) != "CID":
        return None
    before = parse_edid(original)
    after = before if original == candidate else parse_edid(candidate)
    check_cid_match(before, after)
    return None if same_lists else (before, after)


def _missing_first_map(raw: bytes) -> bool:
    """For complete files, a physical 1.3 count above one requires a map in slot 1."""
    return raw[18:20] == b"\x01\x03" and raw[126] > 1 and raw[128] != 0xF0


def _identity_date_diffs(original: bytes, other: bytes) -> list[str]:
    diffs: list[str] = []
    if original[8:10] != other[8:10]:
        diffs.append(f"manufacturer {decode_pnp_id(other[8:10])} != {decode_pnp_id(original[8:10])}")
    if original[10:12] != other[10:12]:
        orig_prod = int.from_bytes(original[10:12], "little")
        other_prod = int.from_bytes(other[10:12], "little")
        diffs.append(f"product 0x{other_prod:04X} != 0x{orig_prod:04X}")
    if original[12:16] != other[12:16]:
        orig_ser = int.from_bytes(original[12:16], "little")
        other_ser = int.from_bytes(other[12:16], "little")
        diffs.append(f"serial 0x{other_ser:08X} != 0x{orig_ser:08X}")
    if original[16] != other[16]:
        diffs.append(f"manufacture week {other[16]} != {original[16]}")
    if original[17] != other[17]:
        diffs.append(f"manufacture year {other[17] + 1990} != {original[17] + 1990}")
    return diffs


def resolve_defaults(original: bytes, data: bytes, format: str = "auto") -> tuple[bytes, tuple[int, ...]]:
    """Resolve a CRU override against one complete binary EDID.

    Return the checked document and the one-based extension indices copied
    from the original. If the first restored CTA carries the same explicit
    count, switch the base to HDMI's count-one encoding. No map, extension
    or invalid checksum is repaired. The caller must still review the result.
    """
    from .validation import _check_draft_document

    import_edid(original, "bin")
    raw = _decode(data, format, original)
    blocks = physical_blocks(raw)
    if raw[8:18] != original[8:18]:
        diffs = "; ".join(_identity_date_diffs(original, raw))
        raise ValueError(
            f"The override identity and manufacture date must match the original display ({diffs})"
        )
    count = _declared_count(raw, original)
    if len(blocks) > count + 1:
        raise ValueError(
            f"The override supplies {len(blocks) - 1} extension(s) ({len(blocks)} blocks) "
            f"beyond its declared extension count ({count})"
        )

    # DisplayClass::ExportFile stops at the last non-default block. Inside
    # that span only a whole zero block can represent a default extension.
    restored = tuple(i for i in range(1, count + 1) if i >= len(blocks) or blocks[i] == _DEFAULT_EXTENSION)
    if not restored:
        raise ValueError("The override has no default extensions to resolve. Open the complete file directly.")
    result = bytearray(raw.ljust((count + 1) * 128, b"\0"))
    # A sparse copy cannot rely on a hidden HF-EEODB. Once the original supplies
    # it, the same total must be encoded with byte 126 set to one. Never mask
    # conflicting counts, a bad checksum or an invalid explicit first CTA.
    if 1 in restored and raw[126] > 1 and cta_extension_override(original[128:256]) is not None:
        if raw[126] != count:
            raise ValueError(
                f"The override base count (byte 126={raw[126]}) disagrees with the original "
                f"HDMI extension count (HF-EEODB={count})"
            )
        if sum(blocks[0]) & 255:
            raise ValueError("EDID checksum invalid for block 0")
        result[:128] = checksum_block(raw[:126] + b"\x01\0")
    for index in restored:
        start = index * 128
        if start >= len(original):
            raise ValueError(f"The original display has no extension {index} to supply")
        result[start:start + 128] = original[start:start + 128]
    complete = bytes(result)
    validate_complete_edid(complete)
    if 1 in restored and _missing_first_map(complete):
        raise ValueError("The original must supply the EDID 1.3 block map at position 1")
    if context := _default_link_context(original, complete):
        before, after = context
        try:
            _check_default_links(before, after, restored)
        except ValueError as exc:
            raise ValueError(
                "Default extensions have ambiguous references, would redirect a timing or would promote "
                f"a DisplayID continuation. Supply the affected blocks explicitly. Details: {exc}"
            ) from exc
    else:
        after = parse_edid(complete)
    # The defaulted blocks retained their targets. Check the explicit
    # records as well, including links supplied in third-party files.
    _check_draft_document(after)
    return complete, restored


def _default_extension_reason(original: bytes, candidate: bytes, index: int) -> str:
    """Explain the specific reason one slot is ineligible as a CRU default."""
    if not isinstance(original, bytes) or not isinstance(candidate, bytes):
        return "original and candidate must be raw EDID bytes"
    if not 128 < len(candidate) <= 128 * (1 + _CRU_MAX_EXTENSIONS):
        count = max(0, len(candidate) // 128 - 1)
        return f"document has {count} extension(s), outside the CRU limit of one to seven (1–{_CRU_MAX_EXTENSIONS})"
    if original[8:18] != candidate[8:18]:
        return f"display identity/date differs ({'; '.join(_identity_date_diffs(original, candidate))})"
    try:
        validate_complete_edid(candidate)
        if original != candidate:
            validate_complete_edid(original)
    except ValueError as exc:
        return str(exc)
    blocks = physical_blocks(candidate)
    if index >= len(blocks):
        return f"slot {index} does not exist (document has {len(blocks) - 1} extension(s))"
    first = 1 if candidate[126] == len(blocks) - 1 and not _missing_first_map(candidate) else 2
    if index < first:
        if candidate[126] != len(blocks) - 1:
            return f"byte 126 ({candidate[126]}) differs from physical count ({len(blocks) - 1}; HF-EEODB active)"
        return "EDID 1.3 requires the block map at slot 1"
    if blocks[index] != original[index * 128:(index + 1) * 128]:
        return "block bytes differ from the original display"
    try:
        context = _default_link_context(original, candidate)
        if context is not None:
            _check_default_links(context[0], context[1], (index,))
    except ValueError as exc:
        return str(exc)
    return "ineligible as a CRU default"


def default_extension_indices(original: bytes, candidate: bytes) -> list[int]:
    """Find unchanged physical slots available for a reviewed CRU 1.5.3 export."""
    if (not isinstance(original, bytes) or not isinstance(candidate, bytes)
            or not 128 < len(candidate) <= 128 * (1 + _CRU_MAX_EXTENSIONS)
            or original[8:18] != candidate[8:18]):
        return []
    try:
        validate_complete_edid(candidate)
        if original != candidate:
            validate_complete_edid(original)
    except ValueError:
        return []
    blocks = physical_blocks(candidate)
    # ExtensionBlockListClass::Read only sees HF-EEODB when CTA block 1 is
    # explicit. Our resolver can borrow a missing count, but CRU cannot.
    first = 1 if candidate[126] == len(blocks) - 1 and not _missing_first_map(candidate) else 2
    matched = [i for i in range(first, len(blocks)) if blocks[i] == original[i * 128:(i + 1) * 128]]
    if not matched:
        return []
    try:
        context = _default_link_context(original, candidate)
    except ValueError:
        return []
    if context is None:
        return matched
    before, after = context
    eligible = []
    for i in matched:
        try:
            _check_default_links(before, after, (i,))
        except ValueError:
            continue
        eligible.append(i)
    return eligible


def _default_slots(indices: list[int]) -> tuple[int, ...]:
    if (not isinstance(indices, list) or not 1 <= len(indices) <= _CRU_MAX_EXTENSIONS
            or any(type(i) is not int or not 1 <= i <= _CRU_MAX_EXTENSIONS for i in indices)
            or len(set(indices)) != len(indices)):
        raise ValueError("Choose distinct physical extension numbers from 1 to 7 for CRU defaults")
    return tuple(sorted(indices))


def checked_default_extensions(original: bytes, candidate: bytes, indices: list[int]) -> tuple[int, ...]:
    """Require eligible, distinct physical slots and preserve their meaning in this display's EDID."""
    selected = _default_slots(indices)
    eligible = default_extension_indices(original, candidate)
    for index in selected:
        if index not in eligible:
            reason = _default_extension_reason(original, candidate, index)
            raise ValueError(f"Extension {index} cannot be a CRU default: {reason}.")
    return selected


def _check_default_format(format: str) -> None:
    if not isinstance(format, str) or format not in DEFAULT_EXPORT_FORMATS:
        raise ValueError("CRU defaults require cru-bin, DAT, TXT, CSV or INF output")


def _pack_defaults(blocks: list[bytes], selected: tuple[int, ...], format: str) -> bytes:
    # DisplayClass::ExportFile keeps interior holes and trims trailing defaults.
    for index in selected:
        blocks[index] = _DEFAULT_EXTENSION
    while blocks[-1] == _DEFAULT_EXTENSION:
        blocks.pop()
    payload = b"".join(blocks)
    return payload if format == "cru-bin" else _encode_text(payload, format)


def _template_links(blocks: list[bytes], defaults: tuple[int, ...], *, indexed: bool = False) -> None:
    """Only supplied video and timing records can establish a template's references."""
    supplied = frozenset(i for i in range(1, len(blocks)) if i not in defaults)
    if not supplied and not indexed:
        return
    # Resolution must return a map in the first slot of a multi-extension
    # EDID 1.3. Exclude it only if it wasn't a timing source before omission.
    if (defaults and defaults[0] == 1 and len(blocks) > 2 and blocks[0][18:20] == b"\x01\x03"
            and (blocks[1][0] == 0xF0 or blocks[1] == _DEFAULT_EXTENSION)):
        defaults = defaults[1:]
    explicit = [blocks[i] for i in sorted(supplied)]
    document = parse_edid(b"".join(blocks))
    if indexed:
        from .validation import _check_draft_document

        # Anonymous slots add no records. A known map bounds the number
        # and positions of DisplayID continuations that may still arrive.
        missing = tuple(i for i in defaults if blocks[1][0] != 0xF0 or blocks[1][i - 1] == 0x70)
        _check_draft_document(document, missing_sections=missing)
    _check_indexed_links(document, supplied, explicit, template_defaults=defaults)


def _check_sparse_copy(blocks: list[bytes], defaults: tuple[int, ...]) -> None:
    """Validate every supplied block without assuming any contents for an omitted physical slot."""
    count = len(blocks) - 1
    for index, block in enumerate(blocks[1:], 1):
        if index in defaults:
            continue
        check_extension(block, index)
        if block[0] != 0xF0:
            continue
        if index != 1:
            raise ValueError(
                f"Block map does not match the declared positions or supplied extensions "
                f"(block map at extension {index}, expected slot 1)"
            )
        trailing = [j for j in range(count, 127) if block[j]]
        if trailing:
            slot = trailing[0]
            raise ValueError(
                f"Block map does not match the declared positions or supplied extensions "
                f"(unexpected tag 0x{block[slot]:02X} at unused slot {slot + 1} for {count} extension(s))"
            )
        for i in range(2, count + 1):
            tag = block[i - 1]
            if not tag or tag == 0xF0:
                raise ValueError(
                    f"Block map does not match the declared positions or supplied extensions "
                    f"(invalid tag 0x{tag:02X} at slot {i})"
                )
            if i not in defaults and tag != blocks[i][0]:
                raise ValueError(
                    f"Block map does not match the declared positions or supplied extensions "
                    f"(slot {i}: map has 0x{tag:02X}, extension has 0x{blocks[i][0]:02X})"
                )
    _template_links(blocks, defaults, indexed=True)


@dataclass(frozen=True)
class CruFileTransfer:
    """Only a complete donor can supply a decoded EDID digest and a full comparison."""

    draft: bytes
    donor: bytes | None = None
    model_profile: dict[str, Any] | None = None
    default_extensions: tuple[int, ...] = ()

    @property
    def declared_count(self) -> int:
        return extension_count(self.draft)

    @property
    def copied_blocks(self) -> tuple[int, ...]:
        return tuple(i for i in range(1, self.declared_count + 1) if i not in self.default_extensions)

    def encode_partial(self, format: str) -> bytes:
        if format == "bin":
            raise ValueError("A complete binary needs every extension. Use cru-bin for unresolved defaults.")
        _check_default_format(format)
        return self.draft if format == "cru-bin" else _encode_text(self.draft, format)


def cru_file_transfer(
    target: bytes, data: bytes, format: str = "auto", *, retained_name: str | None = None,
    retained_serial: str | None = None,
) -> CruFileTransfer:
    """Selectively copy a file with a base. Omitted extensions remain unresolved in the offline draft."""
    _check_input(data)
    profile = None
    if format == "auto" and data.lstrip().startswith(b"{"):
        raw, profile = open_document(data, format)
    else:
        raw = _decode(data, format, sparse=True)
    blocks = list(physical_blocks(raw))
    count = extension_count(raw)
    if count > _CRU_MAX_EXTENSIONS or len(blocks) > count + 1:
        raise ValueError(
            f"The donor exceeds seven extensions or supplies blocks beyond its declared count "
            f"(declared={count}, supplied={len(blocks) - 1}, limit={_CRU_MAX_EXTENSIONS})"
        )
    blocks.extend([_DEFAULT_EXTENSION] * (count + 1 - len(blocks)))
    defaults = tuple(i for i, block in enumerate(blocks[1:], 1) if block == _DEFAULT_EXTENSION)
    if not defaults:
        draft = cru_file_copy(target, raw, retained_name=retained_name, retained_serial=retained_serial)
        return CruFileTransfer(draft, raw, profile)

    # A selective transfer has no original for resolving defaults. Only its own
    # explicit first CTA may override the count in the donor's base.
    if not raw.startswith(EDID_HEADER) or sum(blocks[0]) & 255:
        raise ValueError("Invalid donor base header or checksum")
    if cta_extension_override(blocks[1]) is not None and raw[126] != 1:
        raise ValueError("HF-EEODB requires a base extension count of one")
    source = parse_edid(b"".join(blocks))
    blocks[0] = _cru_file_base(target, source, retained_name, retained_serial)
    if 1 not in defaults and (_missing_first_map(raw) or _missing_first_map(blocks[0] + blocks[1])):
        raise ValueError("Supply the EDID 1.3 block map at position 1 before the data extensions")
    _check_sparse_copy(blocks, defaults)
    if 1 in defaults and count > 1 and raw[19] == 4 and blocks[0][19] == 3:
        # A 1.3 recipient must restore a map, but the donor's first extension
        # could have contributed timings before the supplied records.
        _template_links([source.base.raw, *blocks[1:]], defaults)
    return CruFileTransfer(_pack_defaults(blocks, defaults, "cru-bin"), default_extensions=defaults)


def cru_indexed_copy(
    target: bytes, data: bytes, format: str = "auto", *, output_format: str = "cru-bin",
) -> tuple[bytes, tuple[int, ...], tuple[int, ...], int]:
    """Make a separate CRU file. Preserve indexed bytes and leave missing positions unresolved."""
    from .validation import validate_draft

    if not isinstance(target, bytes) or len(target) > 128 * (1 + _CRU_MAX_EXTENSIONS):
        raise ValueError("CRU indexed file copy requires a working EDID with at most seven extensions")
    validate_draft(target)
    header, rows, count = _indexed_layout(target[:128], data, format)
    if count > _CRU_MAX_EXTENSIONS:
        raise ValueError("CRU indexed file copy supports up to seven physical extensions")
    defaults = tuple(i for i in range(1, count + 1) if i not in rows)
    if output_format == "bin":
        if defaults:
            raise ValueError("A complete binary needs every extension. Use cru-bin for unresolved defaults.")
    else:
        _check_default_format(output_format)
    blocks = [header, *(rows.get(i, _DEFAULT_EXTENSION) for i in range(1, count + 1))]
    if defaults:
        _check_sparse_copy(blocks, defaults)
    else:
        validate_draft(b"".join(blocks))
    wire = _pack_defaults(blocks, defaults, "cru-bin" if output_format == "bin" else output_format)
    return wire, tuple(sorted(rows)), defaults, count


def encode_default_template(
    candidate: bytes, indices: list[int], format: str, *, edited_from: bytes | None = None,
) -> bytes:
    """Omit existing or append new slots in an offline draft. Never change the source."""
    from .validation import validate_draft

    _check_default_format(format)
    selected = _default_slots(indices)
    _check_input(candidate)
    validate_draft(candidate, edited_from=edited_from)
    blocks = list(physical_blocks(candidate))
    existing = len(blocks) - 1
    count = max(existing, selected[-1])
    if count > _CRU_MAX_EXTENSIONS:
        raise ValueError(
            f"A CRU template can have at most seven extensions, including the block map (got {count})"
        )
    missing = [i for i in range(existing + 1, count + 1) if i not in selected]
    if missing:
        raise ValueError(
            f"Select each new default extension in order after the last existing block ({existing}); "
            f"missing extension(s): {', '.join(str(i) for i in missing)}"
        )
    blocks.extend([_DEFAULT_EXTENSION] * (count - existing))

    # CRU ExtensionBlockListClass::Write changes only the effective count.
    mapped = blocks[1][0] == 0xF0
    needs_map = count > 1 and candidate[18:20] == b"\x01\x03"
    if cta_extension_override(blocks[1]) is not None:
        if count > 1 and 1 in selected:
            raise ValueError("Keep the first CTA explicit because it carries the HDMI extension count")
        if count > existing:
            blocks[1] = checksum_block(blocks[1][:6] + bytes([count]) + blocks[1][7:])
    else:
        if 1 not in selected and ((mapped and count > existing) or (needs_map and not mapped)):
            raise ValueError("Select block 1 as a default so the matching original supplies the block map")
        if count > existing:
            blocks[0] = checksum_block(blocks[0][:126] + bytes([count, 0]))

    _template_links(blocks, selected)
    return _pack_defaults(blocks, selected, format)


def encode_default_export(original: bytes, candidate: bytes, indices: list[int], format: str) -> bytes:
    """Write an offline CRU file with selected defaults. Restore it before use."""
    from .validation import validate_export

    _check_default_format(format)
    selected = checked_default_extensions(original, candidate, indices)
    validate_export(original, candidate)
    encoded = _pack_defaults(list(physical_blocks(candidate)), selected, format)
    decoding = "bin" if format == "cru-bin" else format
    resolved, resolved_slots = resolve_defaults(original, encoded, decoding)
    if (resolved, resolved_slots) != (candidate, selected):
        if resolved_slots != selected:
            raise ValueError(
                f"The CRU file cannot reproduce the reviewed EDID and default positions "
                f"(resolved defaults {list(resolved_slots)} != selected {list(selected)})"
            )
        if len(resolved) != len(candidate):
            raise ValueError(
                f"The CRU file cannot reproduce the reviewed EDID and default positions "
                f"(resolved size {len(resolved)} bytes != expected {len(candidate)} bytes)"
            )
        off = next(i for i, (a, b) in enumerate(zip(resolved, candidate, strict=True)) if a != b)
        raise ValueError(
            f"The CRU file cannot reproduce the reviewed EDID and default positions "
            f"(first difference at 0x{off:04X}: got 0x{resolved[off]:02X}, expected 0x{candidate[off]:02X})"
        )
    return encoded


def read_input(path: str | Path) -> bytes:
    """Bound the read even if the file grows or has no reported size."""
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_INPUT_BYTES + 1)
    _check_input(data)
    return data


def load_edid(path: str | Path, format: str = "auto") -> bytes:
    return import_edid(read_input(path), format)


def _monitor_inf(raw: bytes) -> list[str]:
    # Keep all display-provided text out of directive names, IDs and strings.
    model = _pnp_device_id(raw)
    lines = [
        "[Version]", 'Signature="$Windows NT$"', "Class=Monitor",
        "ClassGUID={4d36e96e-e325-11ce-bfc1-08002be10318}", "Provider=%MFR%", "",
        "[Manufacturer]", "%MFR%=Monitor,NTx86,NTamd64", "",
    ]
    for platform in ("NTx86", "NTamd64"):
        lines.extend([f"[Monitor.{platform}]", f"%MODEL%=Monitor.Install,MONITOR\\{model}", ""])
    lines.extend(["[Monitor.Install]", "", "[Monitor.Install.HW]", "AddReg=Monitor.AddReg", "", "[Monitor.AddReg]"])
    for i, block in enumerate(physical_blocks(raw)):
        # A partial file leaves holes at physical offsets. INF omits their
        # keys. A complete EDID cannot contain a zero extension.
        if i and block == _DEFAULT_EXTENSION:
            continue
        values = ",".join(f"0x{byte:02X}" for byte in block)
        lines.append(f'HKR,EDID_OVERRIDE,"{i}",0x01,{values}')
    lines.extend(["", "[Strings]", 'MFR="EDID Override"', f'MODEL="{model}"'])
    return lines


def export_edid(data: bytes, format: str = "bin") -> bytes:
    """Encode the supplied bytes exactly. This does not authorize hardware use."""
    if format not in EXPORT_FORMATS:
        raise ValueError(f"Unknown EDID output format {format!r}")
    raw = import_edid(data, "bin")
    if format == "bin":
        return raw
    return _encode_text(raw, format)


def _encode_text(raw: bytes, format: str) -> bytes:
    if format == "inf":
        lines = _monitor_inf(raw)
    elif format == "csv":
        lines = [block.hex(",").upper() for block in physical_blocks(raw)]
    elif format == "hex":
        lines = [raw.hex().upper()]
    else:
        lines = [raw[i:i + 16].hex(" ").upper() for i in range(0, len(raw), 16)]
        if format == "dat":
            width = 2 if len(raw) <= 256 else 4
            prefix = " " * (width + 1)
            header = ["EDID BYTES:", "0x" + prefix + _COLUMNS, prefix + " " + "-" * 48]
            lines = header + [f"{i * 16:0{width}X} | {line}" for i, line in enumerate(lines)]
    return ("\r\n".join(lines) + "\r\n").encode("ascii")
