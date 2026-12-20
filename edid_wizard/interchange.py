"""EDID interchange with CRU, Phoenix EDID Designer and Advantiv EEdit.

Ordinary imports require a complete document. Only resolve_defaults can
fill CRU default extensions from an explicitly supplied original display.
INF import only reads the EDID_OVERRIDE data. Installer import only reads the
bounded CRU data slot. No file is executed or installed by this module.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from hashlib import sha256
from io import StringIO
from pathlib import Path

from ._invariants import validate_complete_edid
from .layout import EDID_HEADER, MAX_EDID, extension_count, physical_blocks
from .modifier.transfer import _check_links, check_isolated_links, copy_extension, copy_indexed_blocks
from .modifier.transfer import copy_resolutions as copy_resolutions
from .parser import EdidData, parse_edid
from .parser.base import parse_base_block

EXPORT_FORMATS = ("bin", "dat", "txt", "csv", "inf", "hex")
IMPORT_FORMATS = ("auto", *EXPORT_FORMATS, "exe")
MAX_INPUT_BYTES = 4 * 1024 * 1024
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
DEFAULT_EXPORT_FORMATS = ("dat", "txt", "csv")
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


def _installer(data: bytes, original: bytes) -> bytes:
    """Read only the declared blocks. Unused slot bytes can contain other data."""
    start = data.find(_CRU_MARKER)
    if not data.startswith(b"MZ") or start < 2 or data.count(_CRU_MARKER) != 1:
        raise ValueError("Expected a single CRU installer EDID marker")
    start += len(_CRU_MARKER)
    slot = data[start:start + _CRU_SLOT]
    if len(slot) != _CRU_SLOT or not slot.startswith(EDID_HEADER):
        raise ValueError("Missing or truncated CRU installer EDID slot")
    length = 128 * (_declared_count(slot, original) + 1)
    if length > len(slot):
        raise ValueError("Declared EDID exceeds the CRU installer slot")
    if original and start == 40_920 and len(data) == 54_272:
        for index in range(4, length // 128):
            offset = index * 128
            if sha256(data[start + offset:]).hexdigest() == _CRU_153_SUFFIXES[index]:
                return slot[:offset]
    return slot[:length]


def _dat_rows(lines: list[str], *, indexed: bool = False) -> Iterator[tuple[int, bytes]]:
    # Phoenix and EEdit use a 16-byte table. CRU also reads ten-column tables.
    if (len(lines) < 4 or not _DAT_TITLE.fullmatch(lines[0])
            or not re.fullmatch(r"-{16,}", lines[2])):
        raise ValueError("Invalid DAT header or byte columns")
    header = lines[1].upper().split(None, 17)
    width = len(header) - 1
    if width not in (10, 16) or header != ["0X", *_COLUMNS.split()[:width]]:
        raise ValueError("Invalid DAT header or byte columns")
    if indexed and width != 16:
        raise ValueError("Indexed DAT requires 16 columns")
    for i, line in enumerate(lines[3:], 3):
        address, sep, row = line.partition("|")
        if not sep or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}){1,2}", address.strip()):
            raise ValueError("Expected a two- or four-digit hexadecimal DAT offset")
        values = row.split(None, width)
        last = width == 10 and i == len(lines) - 1 and 0 < len(values) < width
        if (len(values) != width and not last) or any(len(v) != 2 for v in values):
            raise ValueError(f"Expected {width} bytes per DAT row")
        yield int(address, 16), bytes.fromhex("".join(values))


def _dat(lines: list[str], *, sparse: bool) -> bytes:
    result = bytearray()
    for address, row in _dat_rows(lines):
        # CRU can skip whole blocks in addressed 16-column tables. Only
        # Resolve defaults has an original from which to fill those slots.
        if (sparse and len(row) == 16 and 128 <= len(result) < address <= MAX_EDID - 128
                and len(result) % 128 == address % 128 == 0):
            result.extend(bytes(address - len(result)))
        if address != len(result):
            raise ValueError(f"Expected DAT offset 0x{len(result):04X}")
        result.extend(row)
    return bytes(result)


def _indexed_dat(lines: list[str]) -> dict[int, bytes]:
    """CRU's addressed DAT can omit whole blocks, never rows within a block."""
    blocks: dict[int, bytes] = {}
    pending = bytearray()
    index = 0
    for address, row in _dat_rows(lines, indexed=True):
        if not pending:
            if address % 128 or not index < address // 128 <= 255:
                raise ValueError("Expected an ascending DAT extension offset from 0x0080 to 0x7F80")
            index = address // 128
        if address != index * 128 + len(pending):
            raise ValueError(f"Nonconsecutive DAT rows in extension {index}")
        pending.extend(row)
        if len(pending) == 128:
            blocks[index] = bytes(pending)
            pending.clear()
    if pending:
        raise ValueError(f"Incomplete DAT extension {index}")
    return blocks


def _inf_lines(text: str) -> Iterator[str]:
    """Strip comments on physical lines before joining continued INF values."""
    parts: list[str] = []
    for line in StringIO(text, newline=None):
        if ";" in line:
            for token in re.finditer(r'^[ \t]*\[[^\]]+\]|"[^"]*"|%[^%]*%|;', line):
                if token[0] == ";":
                    line = line[:token.start()]
                    break
        line = line.strip()
        if not line:
            continue
        if line.endswith("\\"):
            parts.append(line[:-1])
            continue
        if parts:
            line = "".join(parts) + line
            parts.clear()
        yield line
    if parts:
        raise ValueError("Unfinished line continuation in INF file")


def _is_inf(text: str, form: str) -> bool:
    """A continuation can split even the HKR,EDID_OVERRIDE key."""
    if form != "auto":
        return form == "inf"
    return any(_INF_KEY.match(line) for line in _inf_lines(text))


def _inf_targets(value: str) -> Iterator[str]:
    """AddReg and DelReg each reference a list of possibly quoted section names."""
    if not value or value.endswith(","):
        raise ValueError("Missing INF registry section name")
    pos = 0
    while pos < len(value):
        match = _INF_TARGET.match(value, pos)
        if not match:
            raise ValueError("Invalid INF registry section name")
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
    for line in _inf_lines(text):
        if re.fullmatch(r"\[[^\[\]]+\]", line):
            section = line[1:-1].casefold()
            continue
        if not _INF_KEY.match(line):
            directive = re.match(r"(?i)(addreg|delreg)[ \t]*=(.*)", line)
            if directive and section.partition(".")[0] != "strings":
                targets = additions if directive[1].casefold() == "addreg" else deletions
                targets.update(_inf_targets(directive[2]))
                continue
            if "=" in line or re.match(r"(?i)^HK(?:R|LM|CU|CR|U)\s*,", line):
                continue
            raise ValueError("Unexpected data in INF file")
        fields = [f.strip() for f in line.split(",", 132)]
        if (not re.fullmatch(r'(?i)(?:HKR|"HKR")', fields[0])
                or not re.fullmatch(r'(?i)(?:EDID_OVERRIDE|"EDID_OVERRIDE")', fields[1])):
            raise ValueError("Invalid INF override key")
        if len(fields) == 2:
            clears.add(section)
            continue
        if (len(fields) != 132 or not re.fullmatch(r'(?:[0-9]{1,3}|"[0-9]{1,3}")', fields[2])
                or not re.fullmatch(r"(?i)(?:0x)?0{0,7}1", fields[3])):
            raise ValueError("Expected an INF binary override with a block index and 128 hexadecimal bytes")
        index = int(fields[2].strip('"'))
        if index > 255 or index in blocks or (origin is not None and section != origin):
            raise ValueError("Duplicate, mixed or invalid INF override blocks")
        origin = section
        if any(not re.fullmatch(r"(?i)(?:0x)?[0-9a-f]{1,2}", field) for field in fields[4:]):
            raise ValueError(f"Invalid INF data byte in block {index}")
        blocks[index] = bytes(int(field, 16) for field in fields[4:])

    # References may follow the rows. CRU fragments without directives use
    # [Monitor.DelReg] for a key deletion and may omit the AddReg header.
    if additions or deletions:
        if origin is not None and (origin not in additions or origin in deletions):
            raise ValueError("INF binary overrides require an unambiguous AddReg section")
        if not clears <= deletions or not clears.isdisjoint(additions):
            raise ValueError("INF key deletion requires an unambiguous DelReg section")
    elif ((origin is not None and origin.rsplit(".", 1)[-1] == "delreg")
          or any(name.rsplit(".", 1)[-1] != "delreg" for name in clears)):
        raise ValueError("Expected only a key deletion in an INF DelReg section")
    return blocks


def _inf(text: str, *, sparse: bool) -> bytes:
    blocks = _inf_blocks(text)
    if 0 not in blocks:
        raise ValueError("An INF override must include base block 0")
    if not sparse and len(blocks) != max(blocks) + 1:
        raise ValueError("A complete INF override must include consecutive blocks starting at zero")
    # CRU omits an AddReg row for a default. Explicit rows are overrides,
    # so a zero-valued row cannot stand in for a missing record.
    if sparse and _DEFAULT_EXTENSION in blocks.values():
        raise ValueError("An INF override cannot supply an all-zero EDID block")
    return b"".join(blocks.get(i, _DEFAULT_EXTENSION) for i in range(max(blocks) + 1))


def _hex(lines: list[str], form: str) -> bytes:
    if lines and re.fullmatch(r"(?i)EDID(?: BYTES| \(HEX\)| \(IN HEX\))?:", lines[0]):
        lines = lines[1:]
    elif lines:
        # CRU skips one heading. Recognize only an exact numbered column row
        # so neither display bytes nor arbitrary leading text can be hidden.
        heading = lines[0].upper()
        columns = ([v.strip() for v in heading.split(",", 16)] if form == "csv"
                   else heading.split(None, 16))
        if columns == _COLUMNS.split():
            lines = lines[1:]
    if not lines:
        raise ValueError("No EDID bytes found")
    if form == "csv":
        if sum(line.count(",") + 1 for line in lines) > MAX_EDID:
            raise ValueError("Too many EDID bytes")
        fields = [value.strip() for line in lines for value in line.split(",")]
        if len(fields) <= len(lines):
            raise ValueError("Expected comma-separated EDID bytes")
    else:
        text = " ".join(lines)
        if not lines[0].lower().startswith("0x"):
            try:
                return bytes.fromhex(text)
            except ValueError:
                # An unpadded single hex digit is also valid as a separate byte.
                pass
        fields = text.split(None, MAX_EDID)
    prefix = "0x" if fields[0].lower().startswith("0x") else ""
    pattern = re.compile(prefix + r"[0-9A-F]{1,2}", re.I)
    if len(fields) > MAX_EDID or any(not pattern.fullmatch(field) for field in fields):
        raise ValueError("Expected consistently formatted hexadecimal bytes")
    return bytes(int(field, 16) for field in fields)


def _decode_text(data: bytes) -> str:
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ValueError("Invalid EDID text encoding or binary header") from exc
    if "\0" in text:
        raise ValueError("Unexpected NUL in EDID text")
    return text


def _text_rows(text: str) -> list[str]:
    lines = []
    for line in StringIO(text, newline=None):
        if line.strip():
            lines.append(line.strip())
            if len(lines) > MAX_EDID + 1:
                raise ValueError("Too many EDID rows")
    if not lines:
        raise ValueError("Empty EDID text")
    return lines


def _text(data: bytes, form: str, *, sparse: bool) -> bytes:
    text = _decode_text(data)
    if _is_inf(text, form):
        return _inf(text, sparse=sparse)
    lines = _text_rows(text)
    if form == "auto":
        if _DAT_TITLE.fullmatch(lines[0]) and any("|" in line for line in lines):
            form = "dat"
        else:
            form = "csv" if "," in text else "hex"
    if form == "dat":
        return _dat(lines, sparse=sparse)
    return _hex(lines, form)


def _check_input(data: bytes) -> None:
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_INPUT_BYTES:
        raise ValueError(f"Expected 1 to {MAX_INPUT_BYTES} bytes of EDID input")


def _decode(data: bytes, format: str, original: bytes = b"") -> bytes:
    if format not in IMPORT_FORMATS:
        raise ValueError(f"Unknown EDID input format {format!r}")
    _check_input(data)
    if format == "bin" or (format == "auto" and data.startswith(EDID_HEADER)):
        return data
    if format == "exe" or (format == "auto" and data.startswith(b"MZ")):
        return _installer(data, original)
    return _text(data, format, sparse=bool(original))


def import_edid(data: bytes, format: str = "auto") -> bytes:
    """Decode one complete EDID, including all declared extension blocks."""
    raw = _decode(data, format)
    validate_complete_edid(raw)
    return raw


def _indexed_source(target: bytes, blocks: dict[int, bytes]) -> tuple[EdidData, EdidData]:
    """Check the whole set before transferring any record or borrowing local metadata."""
    from .modifier.transfer import _remap_retained_timings
    from .parser.displayid import displayid_version_issue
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
        if local[0] == 0x70:
            if issue := displayid_version_issue(local[1]):
                raise ValueError(issue)
        elif local[:2] not in (b"\x02\x03", b"\x10\x01"):
            raise ValueError("Choose a CTA revision 3, VTB version 1 or DisplayID data extension")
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
    _check_input(data)
    blocks = _inf_blocks(_decode_text(data))
    if type(index) is not int or blocks.keys() != {index}:
        raise ValueError(f"Supply exactly one INF override for extension {index}, without a base block")
    destination, donor = _indexed_source(target, blocks)
    check_isolated_links(donor, index)
    candidate = copy_extension(destination, donor.raw, index, index=index)
    _checked_relinks(destination, donor, candidate, (index,))
    return donor.raw


def copy_indexed_extensions(target: bytes, data: bytes, format: str = "auto") -> tuple[bytes, tuple[int, ...]]:
    """Transfer an extension-only INF or addressed DAT as one edit to matching physical slots."""
    candidate, indices, _ = review_indexed_extensions(target, data, format)
    return candidate, indices


def review_indexed_extensions(
    target: bytes, data: bytes, format: str = "auto",
) -> tuple[bytes, tuple[int, ...], tuple[int, ...]]:
    """Return the localized copy, supplied positions and retained positions whose timing references moved."""
    from .validation import validate_draft

    _check_input(data)
    if format not in ("auto", "inf", "dat"):
        raise ValueError("Indexed extensions require an INF or DAT file")
    text = _decode_text(data)
    blocks = _inf_blocks(text) if _is_inf(text, format) else _indexed_dat(_text_rows(text))
    destination, donor = _indexed_source(target, blocks)
    indices = tuple(sorted(blocks))
    candidate = copy_indexed_blocks(destination, donor, indices)
    relinked = _checked_relinks(destination, donor, candidate, indices)
    validate_draft(candidate.raw)
    return candidate.raw, indices, relinked


def _default_link_context(original: bytes, candidate: bytes) -> tuple[EdidData, EdidData] | None:
    """A retained block can follow a different ordinal after a timing or list edit."""
    if original[54:126] == candidate[54:126] and original[128:] == candidate[128:]:
        return None
    return parse_edid(original), parse_edid(candidate)


def resolve_defaults(original: bytes, data: bytes, format: str = "auto") -> tuple[bytes, tuple[int, ...]]:
    """Resolve a CRU override against one complete binary EDID.

    Return the checked document and the one-based extension indices copied
    from the original. No checksum or map is regenerated. As with import_edid,
    the caller still needs to review the result against the target display.
    """
    import_edid(original, "bin")
    raw = _decode(data, format, original)
    blocks = physical_blocks(raw)
    if raw[8:18] != original[8:18]:
        raise ValueError("The override identity and manufacture date must match the original display")
    count = _declared_count(raw, original)
    if len(blocks) > count + 1:
        raise ValueError("The override supplies blocks beyond its declared extension count")

    # DisplayClass::ExportFile stops at the last non-default block. Inside
    # that span only a whole zero block can represent a default extension.
    restored = tuple(i for i in range(1, count + 1) if i >= len(blocks) or blocks[i] == _DEFAULT_EXTENSION)
    if not restored:
        raise ValueError("The override has no default extensions to resolve. Open the complete file directly.")
    result = bytearray(raw.ljust((count + 1) * 128, b"\0"))
    for index in restored:
        start = index * 128
        if start >= len(original):
            raise ValueError(f"The original display has no extension {index} to supply")
        result[start:start + 128] = original[start:start + 128]
    complete = bytes(result)
    validate_complete_edid(complete)
    if context := _default_link_context(original, complete):
        before, after = context
        try:
            _check_links(before, after, [after.extension(i).raw for i in restored])
        except ValueError as exc:
            raise ValueError(
                "Default extensions have ambiguous references or would redirect a timing. "
                "Supply the referenced lists and their links explicitly."
            ) from exc
    return complete, restored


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
    first = 1 if candidate[126] == len(blocks) - 1 else 2
    matched = [i for i in range(first, len(blocks)) if blocks[i] == original[i * 128:(i + 1) * 128]]
    if not matched or not (context := _default_link_context(original, candidate)):
        return matched
    before, after = context
    eligible = []
    for i in matched:
        try:
            _check_links(before, after, [blocks[i]])
        except ValueError:
            continue
        eligible.append(i)
    return eligible


def encode_default_export(original: bytes, candidate: bytes, indices: list[int], format: str) -> bytes:
    """Write an offline CRU text file with selected defaults. Restore it before use."""
    from .validation import validate_export

    if not isinstance(format, str) or format not in DEFAULT_EXPORT_FORMATS:
        raise ValueError("CRU defaults require DAT, TXT or CSV output")
    if (not isinstance(indices, list) or not 1 <= len(indices) <= _CRU_MAX_EXTENSIONS
            or any(type(i) is not int or not 1 <= i <= _CRU_MAX_EXTENSIONS for i in indices)
            or len(set(indices)) != len(indices)):
        raise ValueError("Choose distinct physical extension numbers from 1 to 7 for CRU defaults")
    selected = tuple(sorted(indices))
    eligible = default_extension_indices(original, candidate)
    for index in selected:
        if index not in eligible:
            raise ValueError(
                f"Extension {index} cannot be a CRU default. Use the same display and up to seven extensions. "
                "Keep changed blocks, redirected references and the HDMI extension count explicit."
            )
    validate_export(original, candidate)
    # DisplayClass::ExportFile keeps interior holes and trims trailing defaults.
    blocks = list(physical_blocks(candidate))
    for index in selected:
        blocks[index] = _DEFAULT_EXTENSION
    while blocks[-1] == _DEFAULT_EXTENSION:
        blocks.pop()
    encoded = _encode_text(b"".join(blocks), format)
    if resolve_defaults(original, encoded, format) != (candidate, selected):
        raise ValueError("The CRU file cannot reproduce the reviewed EDID and default positions")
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
    base = parse_base_block(raw[:128])
    if not re.fullmatch("[A-Z]{3}", base.manufacturer_id):
        raise ValueError("A valid three-letter manufacturer ID is required for a monitor INF")
    model = f"{base.manufacturer_id}{base.model_code:04X}"
    lines = [
        "[Version]", 'Signature="$Windows NT$"', "Class=Monitor",
        "ClassGUID={4d36e96e-e325-11ce-bfc1-08002be10318}", "Provider=%MFR%", "",
        "[Manufacturer]", "%MFR%=Monitor,NTx86,NTamd64", "",
    ]
    for platform in ("NTx86", "NTamd64"):
        lines.extend([f"[Monitor.{platform}]", f"%MODEL%=Monitor.Install,MONITOR\\{model}", ""])
    lines.extend(["[Monitor.Install]", "", "[Monitor.Install.HW]", "AddReg=Monitor.AddReg", "", "[Monitor.AddReg]"])
    for i, block in enumerate(physical_blocks(raw)):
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
