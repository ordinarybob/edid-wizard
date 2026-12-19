"""Edits to VESA localized strings. Physical blocks are one-based, tables zero-based."""

from __future__ import annotations

from typing import Literal

from .._invariants import validate_complete_edid
from .._pnp_id_codec import encode_pnp_id
from ..layout import checksum_block
from ..parser import EdidData, LocalizedBlock
from ..parser.localized import ENCODINGS, string_codec, string_fields, validate_localized
from ._common import replace_extension
from .blocks import paste_block


def _tables(edid: EdidData, index: int) -> list[bytes]:
    section = edid.extension(index)
    if section.error or not isinstance(section.decoded, LocalizedBlock):
        raise ValueError(f"Extension {index} must be a readable LS-EXT section")
    return [section.raw[t.offset:t.offset + t.size] for t in section.decoded.tables]


def _check_index(table: int, limit: int) -> None:
    if type(table) is not int or not 0 <= table < limit:
        raise ValueError(f"LS-EXT table index {table} is out of range")


def _pack_table(header: bytes, values: tuple[str | None, ...], original: bytes | None = None) -> bytes:
    encoding = ENCODINGS[header[0]]
    previous = string_fields(original) if original is not None else iter((b"", b"", b""))
    result = bytearray(b"\0" + header)
    for value, field in zip(values, previous, strict=True):
        if value is not None or original is None:
            if not isinstance(value, str):
                raise ValueError("LS-EXT strings must be text")
            mark, codec = string_codec(encoding, field)
            if value != field[len(mark):].decode(codec):
                encoded = value.encode(codec)
                # A leading U+FEFF in the actual text must survive BOM detection.
                if not mark and string_codec(encoding, encoded)[0]:
                    mark = "\ufeff".encode(encoding)
                field = mark + encoded if value else b""
        if len(result) + 1 + len(field) > 122:
            raise ValueError("LS-EXT table exceeds the 122-byte capacity")
        result.append(len(field))
        result.extend(field)
    result[0] = len(result)
    return bytes(result)


def _commit(edid: EdidData, index: int | None, tables: list[bytes]) -> EdidData:
    validate_complete_edid(edid.raw)
    # The LS-EXT version field reserves just four bits for Unicode's major
    # version. Declare 15.1.0 for new blocks. Retain existing declarations.
    header = b"\x50\x01\x00\xf1\x00" if index is None else edid.extension(index).raw[:5]
    payload = b"".join(tables)
    if len(payload) > 122:
        raise ValueError(f"LS-EXT needs {len(payload)} bytes, only 122 fit. Use another LS-EXT block.")
    raw = checksum_block((header + payload).ljust(128, b"\0"))
    if index is None:
        return paste_block(edid, raw, None)
    result = replace_extension(edid, index, raw)
    validate_localized(result)
    return result


def set_localized_strings(
    edid: EdidData, extension_index: int, table: int, *,
    manufacturer: str | None = None, model: str | None = None, serial: str | None = None,
) -> EdidData:
    """Edit one table in place. An empty field clears it, an omitted field is retained."""
    if manufacturer is None and model is None and serial is None:
        raise ValueError("Choose at least one LS-EXT string to edit")
    tables = _tables(edid, extension_index)
    _check_index(table, len(tables))
    source = tables[table]
    tables[table] = _pack_table(source[1:6], (manufacturer, model, serial), source)
    return _commit(edid, extension_index, tables)


def add_localized_table(
    edid: EdidData, *, extension_index: int | None = None, before: int | None = None,
    language: str = "", country: int = 0, encoding: Literal["UTF-8", "UTF-16BE", "UTF-32BE"] = "UTF-8",
    manufacturer: str = "", model: str = "", serial: str = "",
) -> EdidData:
    """Insert a locale. Omitting the extension creates a new block at the end."""
    tables = [] if extension_index is None else _tables(edid, extension_index)
    if before is None:
        before = len(tables)
    else:
        _check_index(before, len(tables))
    if not isinstance(language, str) or language and not (
        len(language) == 3 and language.isascii() and language.isalpha()
    ):
        raise ValueError("Use three ASCII letters for the LS-EXT language or leave it empty")
    if type(country) is not int or not 0 <= country <= 999:
        raise ValueError("LS-EXT country must be a number from 0 to 999")
    if encoding not in ENCODINGS:
        raise ValueError("LS-EXT requires UTF-8, UTF-16BE or UTF-32BE")
    if not (manufacturer or model or serial):
        raise ValueError("Supply at least one LS-EXT string")
    letters = int.from_bytes(encode_pnp_id(language.upper()), "big") if language else 0
    locale = (country << 15 | letters).to_bytes(4, "big")
    header = bytes([ENCODINGS.index(encoding)]) + locale
    tables.insert(before, _pack_table(header, (manufacturer, model, serial)))
    return _commit(edid, extension_index, tables)


def remove_localized_table(edid: EdidData, extension_index: int, table: int) -> EdidData:
    """Remove one locale. Use remove_extension to remove a complete LS-EXT block."""
    tables = _tables(edid, extension_index)
    _check_index(table, len(tables))
    if len(tables) == 1:
        raise ValueError("Use remove_extension to remove the last LS-EXT table")
    del tables[table]
    return _commit(edid, extension_index, tables)
