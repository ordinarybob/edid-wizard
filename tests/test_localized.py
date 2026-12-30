"""Independent synthetic LS-EXT blocks, including malformed length and locale fields."""

from __future__ import annotations

import codecs

import pytest

from edid_wizard import modifier as edit
from edid_wizard.editor import edit_document, editor_catalog, inspect_document, review_document
from edid_wizard.format import format_all_fields
from edid_wizard.parser import LocalizedBlock, LocalizedTable, parse_edid, parse_localized_block
from edid_wizard.signals import inventory
from edid_wizard.validation import validate_candidate, validate_draft, validate_export

_HEADER = bytes.fromhex("50 01 00 32 01")
_JPN = bytes.fromhex("00 c4 2a 0e")  # country 392 in bits 29:15, JPN in bits 14:0


def _block(data: bytes) -> bytes:
    assert len(data) <= 127
    return data.ljust(127, b"\0") + bytes([-sum(data) & 255])


def _edid(*blocks: bytes, revision: int = 4) -> bytes:
    base = bytes.fromhex("00 ff ff ff ff ff ff 00 04 43 34 12 00 00 00 00 05 20 01")
    dtd = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 80 68 21 00 00 1e")
    descriptor = b"\0\0\0\x10" + bytes(14)
    return _block(base + bytes([revision, 128, 64, 36, 120, 2]) + bytes(13)
                  + b"\x01\x01" * 8 + dtd + descriptor * 3 + bytes([len(blocks)])) + b"".join(blocks)


def _row(maker: bytes, model: bytes = b"", serial: bytes = b"", *, fmt: int = 0, locale: bytes = bytes(4)) -> bytes:
    fields = b"".join(bytes([len(text)]) + text for text in (maker, model, serial))
    return bytes([6 + len(fields), fmt]) + locale + fields


@pytest.mark.parametrize("fmt,encoding", [(0, "UTF-8"), (1, "UTF-16BE"), (2, "UTF-32BE")])
def test_multilingual_identity_is_not_an_unknown_timing(fmt: int, encoding: str) -> None:
    default = _row(b"Line", b"Desk")
    name, model, serial = "水色", "📺-É", "１２"
    row = _row(name.encode(encoding), model.encode(encoding), serial.encode(encoding), fmt=fmt, locale=_JPN)
    data = _edid(_block(_HEADER + default + row))
    doc = parse_edid(data)
    block = doc.extension(1).decoded
    assert isinstance(block, LocalizedBlock) and not block.parse_warnings
    assert block.raw == data[128:] and (block.version, block.revision, block.unicode_version) == (1, 0, "3.2.1")
    assert block.tables == (
        LocalizedTable(5, len(default), "UTF-8", "", 0, "Line", "Desk", ""),
        LocalizedTable(5 + len(default), len(row), encoding, "JPN", 392, name, model, serial),
    )
    assert edit.serialize(doc) == data
    assert inventory(doc) == inventory(parse_edid(_edid()))
    assert inspect_document(doc)["extensions"][0]["decoded"]["tables"][1]["model"] == model
    fields = dict(format_all_fields(doc))
    assert fields["LS-EXT Table 1 Model"] == model and "JPN/392" in fields["LS-EXT Table 1"]
    assert edit.set_localized_strings(doc, 1, 1, model=model).raw == data
    changed = edit.set_localized_strings(doc, 1, 1, manufacturer="A", model="")
    assert changed.raw == _edid(_block(_HEADER + default + _row(
        "A".encode(encoding), b"", serial.encode(encoding), fmt=fmt, locale=_JPN,
    )))
    validate_draft(changed.raw)
    validate_export(data, changed.raw)
    validate_candidate(data, changed.raw)
    assert review_document(data, data)["can_activate"]


@pytest.mark.parametrize("fmt,mark,codec", [
    (0, codecs.BOM_UTF8, "UTF-8"),
    (1, codecs.BOM_UTF16_BE, "UTF-16BE"),
    (1, codecs.BOM_UTF16_LE, "UTF-16LE"),
    (2, codecs.BOM_UTF32_BE, "UTF-32BE"),
    (2, codecs.BOM_UTF32_LE, "UTF-32LE"),
])
def test_bom_is_per_field_and_survives_an_edit(fmt: int, mark: bytes, codec: str) -> None:
    default = ("UTF-8", "UTF-16BE", "UTF-32BE")[fmt]
    other = "製品".encode(default)
    first = _row(mark + "Æ".encode(codec), other, fmt=fmt)
    last = _row(b"Other", locale=_JPN)
    doc = parse_edid(_edid(_block(_HEADER + first + last)))
    block = doc.extension(1).decoded
    assert isinstance(block, LocalizedBlock)
    assert (block.tables[0].manufacturer, block.tables[0].model) == ("Æ", "製品")
    changed = edit.set_localized_strings(doc, 1, 0, manufacturer="海辺")
    assert changed.raw == _edid(_block(_HEADER + _row(mark + "海辺".encode(codec), other, fmt=fmt) + last))
    leading = edit.set_localized_strings(changed, 1, 0, model="\ufeffLake")
    assert parse_localized_block(leading.extension(1).raw).tables[0].model == "\ufeffLake"


def test_unchanged_unusual_country_and_new_revision_are_inspectable_and_preserved() -> None:
    # A value outside numeric-3 must not be silently shifted to another country.
    header = bytes.fromhex("50 01 02 f0 04")
    row = _row(b"North", locale=bytes.fromhex("02 00 15 c7"))
    data = _edid(_block(header + row))
    doc = parse_edid(data)
    block = doc.extension(1).decoded
    assert isinstance(block, LocalizedBlock)
    assert (block.revision, block.unicode_version) == (2, "15.0.4")
    assert (block.tables[0].country, block.tables[0].language) == (1024, "ENG")
    assert any("1024" in w for w in doc.parse_warnings)
    assert any("LS-EXT 1.2" in w for w in doc.parse_warnings)
    changed = edit.set_localized_strings(doc, 1, 0, model="Hill")
    assert changed.raw[128:133] == header and changed.raw[134:139] == row[1:6]
    validate_export(data, changed.raw)


@pytest.mark.parametrize("table,reason", [
    (b"", "no string tables"),
    (b"\x08", "table size"),
    (b"\x7b", "table size"),
    (b"\x09" + bytes(5) + b"\x03XX", "manufacturer"),
    (b"\x09" + bytes(6) + b"\x01X", "serial"),
    (b"\x09" + bytes(7) + b"\x01" + _row(b"Next"), "serial"),
    (b"\x0a" + bytes(9), "three string lengths"),
    (_row(b"X") + b"\0" + _row(b"Y"), "padding"),
    (_row(b"X", fmt=8), "Reserved table"),
    (_row(b"X", fmt=3), "Reserved encoding"),
    (_row(b"X", locale=bytes.fromhex("40 00 00 00")), "Reserved language"),
    (_row(b"X", locale=bytes.fromhex("00 00 00 01")), "compressed language"),
    (_row(b"X", locale=bytes.fromhex("00 00 7f ff")), "compressed language"),
    (_row(b"\xc0\x80"), "Invalid UTF-8"),
    (_row(b"", b"\xd8\x00", fmt=1), "Invalid UTF-16BE"),
    (_row(b"", b"\xff\xfeZ", fmt=1), "Invalid UTF-16LE"),
    (_row(b"", b"", b"\x00\x11\0\0", fmt=2), "Invalid UTF-32BE"),
])
def test_invalid_content_cannot_consume_neighbors_or_be_delivered(table: bytes, reason: str) -> None:
    broken = _block(_HEADER + table)
    good = _block(_HEADER + _row(b"Ok", locale=_JPN))
    data = _edid(broken, good)
    doc = parse_edid(data)
    assert doc.extension(1).raw == broken and reason in (doc.extension(1).error or "")
    assert any(reason in warning for warning in doc.parse_warnings)
    assert isinstance(doc.extension(2).decoded, LocalizedBlock)
    assert inspect_document(doc)["extensions"][0]["raw"] == broken.hex()
    with pytest.raises(ValueError, match=reason):
        validate_draft(data)
    with pytest.raises(ValueError, match=reason):
        validate_export(_edid(), data)
    with pytest.raises(ValueError, match="readable LS-EXT"):
        edit.set_localized_strings(doc, 1, 0, model="X")
    assert edit.remove_extension(doc, 1).raw == _edid(good)


def test_bad_checksum_unknown_extension_and_wrong_shape_are_distinct() -> None:
    wire = _block(_HEADER + _row(b"X"))
    bad = wire[:-1] + bytes([wire[-1] ^ 1])
    unknown = _block(b"\xee\x01")
    doc = parse_edid(_edid(bad, unknown))
    assert "checksum" in (doc.extension(1).error or "")
    assert doc.extension(2).raw == unknown and doc.extension(2).decoded is None
    assert inventory(doc).unresolved == ["Block 2: Unrecognized timing content in extension 0xee"]
    for malformed in (wire[:-1], wire + b"\0", bad, unknown):
        with pytest.raises(ValueError):
            parse_localized_block(malformed)


def test_authoring_and_removal_follow_physical_block_and_table_order() -> None:
    original = _edid(_block(bytes.fromhex("02 03 04 00")), revision=3)
    ops = editor_catalog()["operations"]
    assert ops["add_localized_table"]["params"]["encoding"]["choices"] == ["UTF-8", "UTF-16BE", "UTF-32BE"]
    result = edit_document(original, [
        {"type": "add_localized_table", "params": {
            "language": "jpn", "country": 392, "encoding": "UTF-16BE", "model": "緑",
        }},
        {"type": "add_localized_table", "params": {"extension_index": 3, "before": 0, "manufacturer": "Co"}},
        {"type": "add_localized_table", "params": {"extension_index": 3, "country": 840, "serial": "West"}},
        {"type": "add_localized_table", "params": {"language": "JPN", "encoding": "UTF-32BE", "model": "空"}},
        {"type": "set_localized_strings", "params": {"extension_index": 3, "table": 1, "serial": "青"}},
        {"type": "remove_localized_table", "params": {"extension_index": 3, "table": 2}},
    ])
    assert result.extension(1).raw == _block(bytes.fromhex("f0 02 50 50"))
    assert result.extension(2).raw == original[128:]
    primary = _row(b"Co") + _row(b"", "緑".encode("UTF-16BE"), "青".encode("UTF-16BE"), fmt=1, locale=_JPN)
    assert result.extension(3).raw == _block(bytes.fromhex("50 01 00 f1 00") + primary)
    secondary = _row(b"", "空".encode("UTF-32BE"), fmt=2, locale=bytes.fromhex("00 00 2a 0e"))
    assert result.extension(4).raw == _block(bytes.fromhex("50 01 00 f1 00") + secondary)
    assert "Extension 4 · LS-EXT Table 0 Model" in dict(format_all_fields(result))
    validate_export(original, result.raw)
    with pytest.raises(ValueError, match="remove_extension"):
        edit.remove_localized_table(result, 4, 0)
    assert edit.remove_extension(edit.remove_extension(result, 4), 3).raw == original


def test_links_are_validated_across_blocks_without_treating_empty_fields_as_terminators() -> None:
    neutral = _row(b"", b"", b"A")
    specific = _row(b"", b"X", locale=_JPN)
    cta = _block(bytes.fromhex("02 03 04 00"))
    for bad, reason in [
        (_edid(_block(_HEADER + specific + specific)), "duplicate locale"),
        (_edid(_block(_HEADER + specific), cta, _block(_HEADER + specific)), "duplicate locale"),
        (_edid(_block(_HEADER + specific + neutral)), "neutral table"),
        (_edid(_block(_HEADER + specific), cta, _block(_HEADER + neutral)), "neutral table"),
        (_edid(_block(_HEADER + _row(b""))), "nonempty string"),
        (_edid(_block(_HEADER + neutral), revision=2), "EDID 1.3"),
    ]:
        assert any(reason in w for w in parse_edid(bad).parse_warnings)
        with pytest.raises(ValueError, match=reason):
            validate_draft(bad)
        with pytest.raises(ValueError, match=reason):
            validate_candidate(_edid(), bad)
    single = parse_edid(_edid(_block(_HEADER + specific)))
    with pytest.raises(ValueError, match="duplicate locale"):
        edit.add_localized_table(single, language="JPN", country=392, model="B")
    with pytest.raises(ValueError, match="neutral table"):
        edit.add_localized_table(single, extension_index=1, manufacturer="C")
    with pytest.raises(ValueError, match="nonempty"):
        edit.set_localized_strings(single, 1, 0, model="")


def test_generic_extension_edits_preserve_locale_constraints() -> None:
    neutral = _block(_HEADER + _row(b"North"))
    specific = _block(_HEADER + _row(b"East", locale=_JPN))
    cta = _block(bytes.fromhex("02 03 04 00"))
    doc = parse_edid(_edid(neutral, cta, specific))
    with pytest.raises(ValueError, match="duplicate locale"):
        edit.add_extension(doc, copy_from=3)
    with pytest.raises(ValueError, match="neutral table"):
        edit.move_extension(doc, 1, 3)
    assert edit.move_extension(doc, 1, 2).raw == _edid(cta, neutral, specific)
    assert edit.remove_extension(doc, 1).raw == _edid(cta, specific)


def test_selective_transfer_retains_all_local_strings_even_when_sections_shift() -> None:
    neutral = _block(_HEADER + _row(codecs.BOM_UTF8 + b"Mine", b"", b"One"))
    specific = _block(_HEADER + _row(b"", "水".encode("UTF-16BE"), fmt=1, locale=_JPN))
    cta = _block(bytes.fromhex("02 03 06 00 41 04"))
    source_cta = _block(bytes.fromhex("02 03 06 00 41 10"))
    target = parse_edid(_edid(neutral, cta, specific))
    donor = _edid(source_cta, _block(_HEADER + _row(b"Other")), _block(_HEADER + _row(b"Two", locale=_JPN)))
    assert edit.copy_resolutions(target, donor).raw == _edid(source_cta, neutral, specific)
    assert edit.copy_extension(target, donor, 1, index=2).raw == _edid(neutral, source_cta, specific)
    # Target-local DI-EXT and LS-EXT survive when donor omits them (D2.31).
    assert edit.copy_resolutions(target, _edid()).raw == _edid(neutral, specific)
    with pytest.raises(ValueError, match="Choose a CTA"):
        edit.copy_extension(target, donor, 2, index=1)
    with pytest.raises(ValueError, match="table size"):
        edit.copy_resolutions(target, _edid(source_cta, _block(_HEADER + b"\xff"), specific))


def test_extension_count_override_and_odd_country_do_not_change_the_language() -> None:
    # Read an inherited redundant override. Adding a table makes it useful.
    cta = _block(bytes.fromhex("02 03 07 00 e2 78 01"))
    doc = parse_edid(_edid(cta))
    result = edit.add_localized_table(doc, language="eng", country=833, model="A")
    assert result.base.extension_count == 1 and result.effective_extension_count == 2
    assert result.extension(1).raw == _block(bytes.fromhex("02 03 07 00 e2 78 02"))
    row = parse_localized_block(result.extension(2).raw).tables[0]
    assert (row.language, row.country) == ("ENG", 833)  # English, Isle of Man
    assert result.extension(2).raw[7:11] == bytes.fromhex("01 a0 95 c7")
    assert edit.remove_extension(result, 2).raw == _edid(_block(bytes.fromhex("02 03 04 00")))


def test_terminal_control_characters_are_escaped_without_changing_the_data() -> None:
    text = "測試\x1b[31m\nLCD"
    wire = _block(_HEADER + _row(b"", text.encode()))
    doc = parse_edid(_edid(wire))
    assert parse_localized_block(wire).tables[0].model == text
    assert dict(format_all_fields(doc))["LS-EXT Table 0 Model"] == repr(text)
    assert edit.set_localized_strings(doc, 1, 0, model=text).raw == doc.raw


def test_capacity_is_measured_in_encoded_bytes_and_indices_are_checked() -> None:
    full = edit.add_localized_table(parse_edid(_edid()), serial="ü" * 56 + "a")
    assert full.extension(1).raw[5] == 122
    assert full.extension(1).raw[126] == ord("a")
    with pytest.raises(ValueError, match="122"):
        edit.set_localized_strings(full, 1, 0, serial="ü" * 57)
    with pytest.raises(ValueError, match="122"):
        edit.add_localized_table(full, extension_index=1, language="JPN", serial="Y")
    for index, table in ((0, 0), (1, -1), (1, 1), (1, False), (2, 0)):
        with pytest.raises(ValueError, match="index"):
            edit.set_localized_strings(full, index, table, serial="Y")
    for params in ({"language": "EN"}, {"language": "A ß"}, {"country": 1000}, {"country": -1},
                   {"country": True}, {"encoding": "UTF-32LE"}, {"before": 1}, {"model": "\ud800"}):
        with pytest.raises(ValueError):
            edit_document(_edid(), [{"type": "add_localized_table", "params": {"model": "A", **params}}])
    with pytest.raises(ValueError, match="Supply"):
        edit.add_localized_table(parse_edid(_edid()))
    with pytest.raises(ValueError, match="Choose"):
        edit.set_localized_strings(full, 1, 0)
