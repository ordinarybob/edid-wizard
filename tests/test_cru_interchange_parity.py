"""CRU file and copy boundaries. Synthetic data only, including inert EXE slots."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from edid_wizard import interchange
from edid_wizard import modifier as edit
from edid_wizard._invariants import validate_complete_edid
from edid_wizard.editor import edit_document, editor_catalog
from edid_wizard.interchange import EXPORT_FORMATS, copy_resolutions, export_edid, import_edid
from edid_wizard.modifier.transfer import copy_model_resolutions
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_draft, validate_export
from tests import browser_workspace

browser = browser_workspace.browser
display_page = browser_workspace.display_page

_HEADER = bytes.fromhex("00 FF FF FF FF FF FF 00")
_MARKER = bytes.fromhex("71 42 12 83 54 24 95 66")
_DTD = bytes.fromhex("02 3A 80 18 71 38 2D 40 58 2C 45 00 80 68 21 00 00 1E")
_DUMMY = b"\0\0\0\x10" + bytes(14)
_NAME = b"\0\0\0\xfc\0Local panel\n "
_SERIAL = b"\0\0\0\xff\0Local 123\n   "


def _block(content: bytes) -> bytes:
    assert len(content) <= 127
    return content.ljust(127, b"\0") + bytes([-sum(content) % 256])


def _edid(*blocks: bytes, descriptors: bytes = _NAME + _SERIAL + _DUMMY, rev: int = 4,
          count: int | None = None, foreign: bool = False) -> bytes:
    identity = bytes.fromhex("10 AC 81 29 04 03 02 01" if foreign else "04 6D 34 12 01 02 03 04")
    n = len(blocks) if count is None else count
    base = (_HEADER + identity + bytes([4, 30, 1, rev, 0x80, 64, 36, 120, 2]) + bytes(13)
            + b"\x01\x01" * 8 + _DTD + descriptors + bytes([n]))
    assert len(base) == 127
    return _block(base) + b"".join(blocks)


def _dat(raw: bytes, columns: int = 16) -> bytes:
    wide = len(raw) > 256
    labels = " ".join(f"{i:02X}" for i in range(columns))
    title = f"EDID BYTES:\r\n0x{'     ' if wide else '   '}{labels}\r\n"
    line = ("      " if wide else "    ") + "-" * 48 + "\r\n"
    rows = ""
    for offset in range(0, len(raw), columns):
        address = f"{offset:04X}" if wide else f"{offset:02X}"
        rows += address + " | " + " ".join(f"{x:02X}" for x in raw[offset:offset + columns]) + "\r\n"
    return (title + line + rows).encode("ascii")


def _reg(block: int, data: bytes) -> bytes:
    return f'HKR,EDID_OVERRIDE,"{block}",0x01,'.encode() + b",".join(f"0x{x:02X}".encode() for x in data)


@pytest.mark.parametrize("size", [1, 2, 3, 8])
def test_block_rows_and_widths_match_reference_file_formats(size: int) -> None:
    blocks = [_block(bytes([0xFF, i])) for i in range(1, size)]
    raw = _edid(*blocks)
    assert export_edid(raw, "dat") == _dat(raw)
    assert import_edid(_dat(raw, 10)) == raw
    inf_lines = export_edid(raw, "inf").splitlines()
    assert [r for r in inf_lines if r.startswith(b"HKR,EDID_OVERRIDE,")] == [
        _reg(i, raw[i * 128:i * 128 + 128]) for i in range(size)
    ]
    for fmt, stride, sep in (("txt", 16, " "), ("csv", 128, ",")):
        encoded = "".join(
            sep.join(f"{x:02X}" for x in raw[i:i + stride]) + "\r\n" for i in range(0, len(raw), stride)
        ).encode("ascii")
        assert export_edid(raw, fmt) == encoded and import_edid(encoded, fmt) == raw


def test_fixture_with_physical_map_and_foreign_metadata(lg_g4_raw: bytes) -> None:
    assert lg_g4_raw[128::128] == b"\xf0\x02\x70"
    for fmt in EXPORT_FORMATS:
        wire = export_edid(lg_g4_raw, fmt)
        assert import_edid(wire) == import_edid(wire, fmt) == lg_g4_raw
    assert import_edid(_dat(lg_g4_raw)) == lg_g4_raw
    header = b"[Monitor.DelReg]\r\nHKR,EDID_OVERRIDE\r\nHKR,MODES\r\n[Monitor.AddReg]\r\n"
    rows = [_reg(i, lg_g4_raw[i * 128:i * 128 + 128]) for i in (3, 2, 1, 0)]
    assert import_edid(header + b"\r\n".join(rows)) == lg_g4_raw


def test_continuations_keep_real_rows_and_comments_separate() -> None:
    raw = _edid()
    row = _reg(0, raw)
    prefix = b"[Display.AddReg]\r\n; comment ending in a backslash \\\r\n"
    split = row.replace(b"0xFF,", b"0xFF,\\ ; Continue the bytes here\r\n   ", 1)
    assert import_edid(prefix + split + b"\r\n") == raw
    assert import_edid((prefix + split).replace(b"\r\n", b"\r")) == raw
    for malformed in (
        row.replace(b"HKR", b'"HKR'), row.replace(b"HKR", b'HKR"'), row + b"\\\n",
        row + b"\r\n" + prefix + row,
    ):
        with pytest.raises(ValueError):
            import_edid(malformed)


@pytest.mark.parametrize("split", [b"HKR,", b"HKR,EDID_"])
def test_auto_inf_joins_keys_before_detecting_complete_or_indexed_rows(split: bytes) -> None:
    original, incoming = _edid(_cta("41 04")), _cta("41 10")
    continued = split + b"\\ ; key continues\r\n  "
    complete = _reg(0, _edid()).replace(split, continued)
    partial = _reg(0, original[:128]).replace(split, continued)
    indexed = _reg(1, incoming).replace(split, continued).decode().encode("utf-16")
    for fmt in ("auto", "inf"):
        assert import_edid(complete, fmt) == _edid()
        assert interchange.resolve_defaults(original, partial, fmt) == (original, (1,))
        assert interchange.copy_indexed_extensions(original, indexed, fmt) == (_edid(incoming), (1,))


def test_indexed_inf_rejects_binary_rows_referenced_only_for_deletion() -> None:
    target = _edid(_cta("41 04"))
    wire = b"[Old]\n" + _reg(1, _cta("41 10")) + b"\n[Install.HW]\nDelReg=Old\n"
    with pytest.raises(ValueError, match="AddReg"):
        interchange.inf_extension_source(target, wire, 1)
    for fmt in ("auto", "inf"):
        with pytest.raises(ValueError, match="AddReg"):
            interchange.copy_indexed_extensions(target, wire, fmt)


def test_alternate_byte_tables_require_real_offsets_and_valid_byte_values() -> None:
    raw = _edid()
    table = _dat(raw, 10)
    csv = ",".join(f"{x:X}" for x in raw).encode()
    assert import_edid(csv) == raw
    assert import_edid(csv.replace(b",", b" ")) == raw
    assert import_edid(" ".join(f"0x{x:X}" for x in raw).encode()) == raw
    assert import_edid(table.replace(b"EDID BYTES:", b"EDID BYTES : EEdit")) == raw
    for malformed in (table.replace(b"0A |", b"0B |"), table.replace(b" | 00 FF", b" | 00"),
                      csv + b",", csv.replace(b",FF", b",100", 1)):
        with pytest.raises(ValueError):
            import_edid(malformed)


@pytest.mark.parametrize(("fmt", "sep"), [("txt", b" "), ("csv", b",")])
def test_numbered_column_heading_preserves_complete_edid_checks(fmt: str, sep: bytes) -> None:
    raw = _edid(_block(b"\x10\x01"))
    heading = sep.join(f"{n:02X}".encode() for n in range(16)) + b"\r\n"
    body = b"".join(raw[i:i + 16].hex(sep).encode() + b"\r\n" for i in range(0, len(raw), 16))
    assert import_edid(heading + body) == raw
    assert import_edid(heading.lower() + body, fmt) == raw
    for wire in (
        heading, heading + heading + body, b"Unrecognized heading\n" + body,
        heading.replace(b"0F", b"0E") + body, heading + body.replace(b"10", b"11", 1),
        heading + body[:len(body) // 2], heading + body + body,
    ):
        with pytest.raises(ValueError):
            import_edid(wire, fmt)


def test_inert_installer_reads_only_declared_slot_across_marker_boundary() -> None:
    # CRU's template has a second header 512 bytes after the marker's payload.
    # It is outside the short document and can never supply a missing extension.
    prefix = b"MZ".ljust(4092, b".") + _MARKER
    first = _edid(_block(b"\x02\x03\x00\x00"))
    template = first.ljust(512, b"\0") + _edid(foreign=True).ljust(512, b"~")
    assert import_edid(prefix + template) == first
    full = _edid(_block(b"\x02\x03\x07\x00\xe2\x78\x07"), *[_block(b"\xff\x01")] * 6, count=1)
    assert len(full) == 1024 and import_edid(prefix + full, "exe") == full
    claimed = _edid(*[_block(b"\xff")] * 3, count=4) + template[512:]
    with pytest.raises(ValueError, match="base EDID"):
        import_edid(prefix + claimed)


def test_resolve_installer_defaults_requires_the_exact_unused_suffix(monkeypatch: pytest.MonkeyPatch) -> None:
    original = _edid(*(_block(bytes([0xFF, i])) for i in range(1, 8)))
    prefix = b"MZ".ljust(40_912, b".") + _MARKER
    supplied = original[:256] + bytes(128) + original[384:640] + _block(b"\xff\x50")
    # Keep the test entirely inert. Use a synthetic suffix with the same
    # geometry as a CRU export whose last supplied extension is block 5.
    suffix = b"!".ljust(54_272 - len(prefix) - len(supplied), b"~")
    image = prefix + supplied + suffix
    with pytest.raises(ValueError, match="Extension 6"):
        interchange.resolve_defaults(original, image)
    monkeypatch.setitem(interchange._CRU_153_SUFFIXES, 6, hashlib.sha256(suffix).hexdigest())
    expected = original[:640] + supplied[640:] + original[768:]
    assert interchange.resolve_defaults(original, image) == (expected, (2, 6, 7))
    with pytest.raises(ValueError):
        import_edid(image)
    for changed in (image[:-1] + b"!", image[:-1], image[:2] + image[3:] + b"~"):
        with pytest.raises(ValueError, match="Extension 6"):
            interchange.resolve_defaults(original, changed)


@pytest.mark.parametrize(("unused", "hdmi"), [(4, False), (5, True), (6, False), (7, True)])
def test_partial_installer_donor_requires_the_exact_unused_suffix(monkeypatch, unused, hdmi):
    vtb = _block(b"\x10\x01")
    target = _edid(_cta("e2 78 03"), vtb, vtb, count=1)
    # Never borrow the target's count when slot 1 is absent. An explicit HF-EEODB supplies its own count.
    blocks = [vtb] * (unused - 1)
    blocks[0] = _cta("e2 78 07") if hdmi else bytes(128)
    count = 1 if hdmi else 7
    supplied = _edid(*blocks, count=count, foreign=True)
    prefix = b"MZ".ljust(40_912, b".") + _MARKER
    suffix = b"!".ljust(54_272 - len(prefix) - len(supplied), b"~")
    image = prefix + supplied + suffix
    with pytest.raises(ValueError, match=f"checksum invalid for block {unused}"):
        interchange.cru_file_transfer(target, image)
    monkeypatch.setitem(interchange._CRU_153_SUFFIXES, unused, hashlib.sha256(suffix).hexdigest())
    copy = interchange.cru_file_transfer(target, image)
    assert copy == interchange.cru_file_transfer(target, image, "exe")
    assert copy.draft == _edid(*blocks, count=count) and copy.declared_count == 7 and copy.donor is None
    assert copy.copied_blocks == tuple(range(1 if hdmi else 2, unused))
    assert copy.default_extensions == (() if hdmi else (1,)) + tuple(range(unused, 8))
    with pytest.raises(ValueError):
        import_edid(image)
    damaged = supplied[:-1] + bytes([supplied[-1] ^ 1])
    for invalid in (image[:-1], image[:-1] + b"!", prefix + supplied, prefix + damaged + suffix):
        with pytest.raises(ValueError):
            interchange.cru_file_transfer(target, invalid)


@pytest.mark.parametrize("bogus", [bytes(128), _edid(foreign=True)])
def test_refuse_nested_displays_or_missing_slots_but_keep_inspection(bogus: bytes) -> None:
    raw = _edid(bogus)
    inspected = parse_edid(raw)
    assert inspected.extension(1).raw == bogus
    assert any("Extension 1" in w for w in inspected.parse_warnings)
    for operation in (validate_complete_edid, validate_draft, export_edid, import_edid):
        with pytest.raises(ValueError, match="Extension 1"):
            operation(raw)
    with pytest.raises(ValueError, match="Extension 1"):
        validate_export(_edid(), raw)
    with pytest.raises(ValueError, match="Extension 1"):
        copy_resolutions(parse_edid(_edid()), raw)
    for wire in (_dat(raw), _reg(0, raw[:128]) + b"\n" + _reg(1, bogus), raw.hex().encode()):
        with pytest.raises(ValueError, match="Extension 1"):
            import_edid(wire)


def test_maps_survive_reordering_across_127_and_129() -> None:
    plain = _edid(*[_block(bytes([0xFF, i])) for i in range(126)], _block(b"\x10\x01"), rev=3)
    mapped = edit.set_block_map(parse_edid(plain), True)
    assert mapped.raw[126] == 129
    assert mapped.extension(1).raw == _block(b"\xf0" + b"\xff" * 126)
    assert mapped.extension(128).raw == _block(b"\xf0\x10")
    swapped = edit.move_extension(mapped, 129, 127)
    assert swapped.extension(1).raw[126] == 0x10 and swapped.extension(128).raw[1] == 0xFF
    assert edit.move_extension(swapped, 127, 129).raw == mapped.raw
    reduced = edit.remove_extension(mapped, 129)
    assert reduced.raw[126] == 127 and reduced.raw[128:] == mapped.raw[128:128 * 128]
    assert import_edid(export_edid(mapped.raw, "inf")) == mapped.raw


def test_maps_cannot_leave_a_gap_or_claim_block_255() -> None:
    full = _block(b"\xff\x01")
    plain = parse_edid(_edid(*[full] * 252))
    mapped = edit.set_block_map(plain, True)
    assert mapped.raw[126] == 254 and edit.set_block_map(mapped, False).raw == plain.raw
    with pytest.raises(ValueError, match="252"):
        edit.add_extension(mapped, "cta")
    with pytest.raises(ValueError, match="255"):
        import_edid(_edid(*(e.raw for e in mapped.extensions), full))
    with pytest.raises(ValueError, match="first map"):
        import_edid(_edid(*[full] * 127, _block(b"\xf0\xff"), full))
    unlimited = _edid(*[full] * 255)
    assert import_edid(unlimited) == unlimited


def test_optional_map_in_14_survives_moves_while_13_uses_both() -> None:
    first = _block(b"\xf0" + b"\xff" * 126)
    blocks = [first, *[_block(b"\xff\x01")] * 126, _block(b"\x10\x01")]
    doc = parse_edid(import_edid(_edid(*blocks)))
    moved = edit.move_extension(doc, 128, 127)
    assert moved.raw[126] == 128 and moved.extension(128).tag == 0xFF
    assert moved.extension(1).raw[126] == 0x10
    assert edit.move_extension(moved, 127, 128).raw == doc.raw
    with pytest.raises(ValueError, match="second block map"):
        import_edid(_edid(*blocks, rev=3))
    legacy = copy_resolutions(parse_edid(_edid(rev=3)), doc.raw)
    assert legacy.raw[126] == 129 and legacy.extension(128).raw == _block(b"\xf0\x10")


def test_count_override_pinned_to_first_physical_extension() -> None:
    cta = _block(b"\x02\x03\x06\0\x41\x10")
    vtb = _block(b"\x10\x01")
    mapped = _edid(_block(b"\xf0\x02\x10"), cta, vtb, rev=3)
    forced = edit.set_extension_override(parse_edid(mapped), True)
    assert forced.raw[126] == 1 and forced.raw[132:137] == b"\xe2\x78\x02\x41\x10"
    assert edit.set_extension_override(forced, False).raw == mapped
    assert copy_resolutions(parse_edid(_edid(rev=3)), forced.raw).raw == forced.raw
    with pytest.raises(ValueError, match="first"):
        edit.add_extension(forced, "cta", before=1)
    with pytest.raises(ValueError, match="HF-EEODB"):
        edit.set_block_map(forced, True)
    bad = bytearray(forced.raw)
    bad[255] ^= 1
    with pytest.raises(ValueError, match="checksum"):
        edit.remove_extension(parse_edid(bytes(bad)), 2)


def test_do_not_repair_damaged_displayid_sibling_on_an_unrelated_deletion() -> None:
    bad = _block(b"\x70\x20\x7b\x02")
    doc = parse_edid(_edid(bad, _block(b"\x10\x01")))
    with pytest.raises(ValueError, match="length"):
        edit.remove_extension(doc, 2)
    assert edit.remove_extension(doc, 1).raw == _edid(_block(b"\x10\x01"))


def test_copy_inclusion_flags_remove_only_requested_base_text() -> None:
    target = parse_edid(_edid(descriptors=_DUMMY + _NAME + _SERIAL))
    other = _NAME.replace(b"Local", b"Other")
    donor = _edid(descriptors=other + _DUMMY * 2, foreign=True)
    assert copy_resolutions(target, donor).raw == target.raw
    matched = copy_resolutions(target, donor, match_descriptors=True)
    assert matched.raw == _edid(descriptors=_DUMMY + _NAME + _DUMMY)
    assert matched.raw[:35] == target.raw[:35] and b"Other" not in matched.raw
    assert copy_resolutions(matched, donor, match_descriptors=True).raw == matched.raw
    local = _edid(descriptors=_DUMMY * 3)
    assert copy_resolutions(parse_edid(local), donor, match_descriptors=True).raw == local
    with pytest.raises(ValueError, match="boolean"):
        copy_resolutions(target, donor, match_descriptors=1)


def test_copy_retains_local_cta_metadata_when_trailing_padding_has_room() -> None:
    local = _block(b"\x02\x03\x04\x00" + _NAME)
    target = parse_edid(_edid(local))
    assert copy_resolutions(target, _edid(_block(b"\x02\x03"))).raw == target.raw
    donor = _edid(_block(b"\x02\x03\x06\x00\x41\x04" + _DTD))
    copied = copy_resolutions(target, donor)
    assert copied.raw[128:] == _block(b"\x02\x03\x06\x00\x41\x04" + _DTD + _NAME)
    with pytest.raises(ValueError, match="descriptor slots"):
        copy_resolutions(target, _edid(_block(b"\x02\x03\x04\x00" + _DTD * 6)))


@pytest.mark.parametrize(("start", "expected"), [(109, 109), (110, 6), (127, 6)])
def test_copy_cta_reclaims_only_trailing_zero_fill_if_needed_for_local_text(start: int, expected: int) -> None:
    local = parse_edid(_edid(_block(b"\x02\x03\x04\0" + _NAME)))
    source = _block(bytes([2, 3, start, 0, 0x41, 4]))
    result = _edid(_block(bytes([2, 3, expected, 0, 0x41, 4]).ljust(expected, b"\0") + _NAME))
    assert copy_resolutions(local, _edid(source, foreign=True)).raw == result
    assert edit.copy_extension(local, _edid(source), 1, index=1).raw == result
    assert interchange.copy_indexed_extensions(local.raw, _reg(1, source)) == (result, (1,))


@pytest.mark.parametrize("size", [bytes(3), bytes.fromhex("40 b4 10")], ids=["unspecified", "second-image-size"])
def test_copy_vtb_keeps_exact_local_dtd_when_another_list_changes(size: bytes) -> None:
    # The base has the same sample grid at 640 x 360 mm.
    row = _DTD[:12] + size + _DTD[15:]
    local = parse_edid(_edid(_block(b"\x10\x01\x01\0\0" + row)))
    incoming = _block(b"\x10\x01\x01\x01\0" + row + bytes.fromhex("1b 24 3f"))
    donor = _edid(incoming, foreign=True)
    assert copy_resolutions(local, donor).raw == _edid(incoming)
    assert edit.copy_extension(local, donor, 1, index=1).raw == _edid(incoming)
    assert interchange.copy_indexed_extensions(local.raw, _reg(1, incoming)) == (_edid(incoming), (1,))


def test_vtb_declared_lists_end_before_the_checksum() -> None:
    body = b"\x10\x01\x06\x04\x01" + _DTD * 6 + bytes.fromhex("1b 24 3f") * 4 + b"\x81\xc0"
    assert len(body) == 127
    base = bytearray(_edid(_block(body))[:127])
    base[38:54] = b"".join(bytes([0x81, n]) for n in range(0xC0, 0xC8))
    header = _block(bytes(base))
    document = header + _block(body)
    validate_draft(document)
    for offset, value, issue in ((1, 2, "version"), (4, 2, "boundary"), (4, 0, "after VTB")):
        invalid = bytearray(body)
        invalid[offset] = value
        with pytest.raises(ValueError, match=issue):
            edit.copy_extension(parse_edid(document), header + _block(bytes(invalid)), 1, index=1)


def test_generic_record_and_copy_operations_cannot_replace_the_count_override() -> None:
    first = _cta("e2 78 02 41 10")
    local = parse_edid(_edid(first, _block(b"\x10\x01"), count=1))
    assert edit.set_extension_override(local, True) is local
    assert edit.edit_record(local, 1, "replace", position=0, wire=first[4:7]) is local
    with pytest.raises(ValueError, match="Only one HF-EEODB"):
        edit.add_extension(local, copy_from=1)
    with pytest.raises(ValueError, match="override control"):
        edit.edit_record(local, 1, "remove", position=0)
    with pytest.raises(ValueError, match="override control"):
        edit.edit_record(local, 1, "replace", position=0, wire=bytes.fromhex("e2 78 03"))


def test_extension_copy_cannot_import_or_discard_a_displayid_panel() -> None:
    body = bytes.fromhex("12 10 02 00 0c 00 0d") + bytes([1]) * 13
    panel = parse_edid(_edid(_block(b"\x70" + body + bytes([-sum(body) % 256]))))
    with pytest.raises(ValueError, match="No DisplayID records remain"):
        edit.copy_extension(parse_edid(_edid()), panel.raw, 1)
    with pytest.raises(ValueError, match="Incompatible DisplayID versions"):
        edit.copy_extension(panel, _edid(_nested("41 10")), 1, index=1)
    with pytest.raises(ValueError, match="remove DisplayID product"):
        edit.copy_extension(panel, _edid(_cta("41 10")), 1, index=1)


def test_copy_continuation_preserves_untouched_counted_primary_and_map() -> None:
    mapping = _block(b"\xf0\x70\x70")
    first = _nested("41 10", use=3, extra=1)
    local = parse_edid(_edid(mapping, first, _nested("41 04", use=0)))
    donor = _edid(_nested("41 1f"), foreign=True)
    changed = edit.copy_extension(local, donor, 1, index=3)
    assert changed.raw == _edid(mapping, first, _nested("41 1f", use=0))
    assert edit.remove_extension(changed, 3).raw == _edid(_nested("41 10", use=3))


def test_adding_a_section_checks_generation_order_and_minor_version() -> None:
    first = _block(bytes.fromhex("70 12 00 02 00 ec"))
    different = _block(bytes.fromhex("70 13 00 00 00 ed"))
    with pytest.raises(ValueError, match="section versions"):
        validate_draft(_edid(first, different))
    with pytest.raises(ValueError, match="section versions"):
        edit.copy_extension(parse_edid(_edid(first)), _edid(different), 1)
    both = parse_edid(_edid(_cta("41 10"), first, _nested("41 04")))
    with pytest.raises(ValueError, match="Mixed DisplayID"):
        edit.move_extension(both, 1, 3)


def test_native_dtd_count_uses_base_and_physical_cta_only() -> None:
    vtb = _block(b"\x10\x01\x01\0\0" + _DTD)

    def document(count: int) -> bytes:
        header = bytes([2, 3, 4, 0xA0 | count])
        return _edid(_block(header + _DTD), vtb, _block(header + _NAME))

    local = parse_edid(document(0)).with_extension(3)
    assert edit.set_cta_header(local, native_dtds=2).raw == document(2)
    with pytest.raises(ValueError, match="between 0 and 2"):
        edit.set_cta_header(local, native_dtds=3)


def test_copy_retains_displayid_panel_power_use_case_and_both_checksums() -> None:
    def section(use: int, value: int, vic: int) -> bytes:
        panel = b"\x0c\0\x0d" + bytes([value]) * 13
        power = b"\x0d\0\x06" + bytes([value]) * 6
        nested = b"\x81\x00\x02\x41" + bytes([vic])
        data = (panel + power + nested).ljust(42, b"\0")
        body = bytes([0x13, len(data), use, 0]) + data
        return _block(b"\x70" + body + bytes([-sum(body) % 256]))

    target = parse_edid(_edid(section(3, 1, 16)))
    copied = copy_resolutions(target, _edid(section(2, 2, 4)))
    assert copied.raw == _edid(section(3, 1, 4))


def _cta(rows: str) -> bytes:
    data = bytes.fromhex(rows)
    return _block(bytes([2, 3, len(data) + 4, 0]) + data)


def _nested(rows: str, use: int = 2, extra: int = 0) -> bytes:
    data = bytes.fromhex(rows)
    child = bytes([0x81, 0, len(data)]) + data
    body = bytes([0x20, len(child), use, extra]) + child
    return _block(b"\x70" + body + bytes([-sum(body) % 256]))


def _cru_text(raw: bytes, fmt: str) -> bytes:
    if fmt == "dat":
        return _dat(raw)
    width, separator = (16, " ") if fmt == "txt" else (128, ",")
    rows = [separator.join(f"{b:02X}" for b in raw[i:i + width]) for i in range(0, len(raw), width)]
    return ("".join(line + "\r\n" for line in rows)).encode("ascii")


@pytest.mark.parametrize("fmt", ["dat", "txt", "csv"])
def test_default_export_round_trips_map_holes_and_trailing_defaults(fmt: str) -> None:
    mapping = _block(b"\xf0\x02\x02")
    last = _cta("41 13")
    original = _edid(mapping, _cta("42 10 04"), last, rev=3)
    candidate = _edid(mapping, _cta("41 10"), last, rev=3)
    assert interchange.default_extension_indices(original, candidate) == [1, 3]
    sparse = interchange.encode_default_export(original, candidate, [3, 1], fmt)
    assert sparse == _cru_text(candidate[:128] + bytes(128) + candidate[256:384], fmt)
    assert interchange.resolve_defaults(original, sparse, fmt) == (candidate, (1, 3))
    assert interchange.resolve_defaults(original, sparse) == (candidate, (1, 3))
    with pytest.raises(ValueError):
        import_edid(sparse)
    # Identical extensions must still be explicit unless individually selected.
    assert interchange.encode_default_export(original, candidate, [3], fmt) == _cru_text(candidate[:384], fmt)
    assert export_edid(candidate, fmt) == _cru_text(candidate, fmt)


@pytest.mark.parametrize("fmt", ["dat", "txt", "csv"])
def test_default_export_trims_only_selected_defaults_and_limits_the_declared_extent(fmt: str) -> None:
    # An explicit blank CTA is real data. Only a complete zero block is an interior default.
    blank = _block(b"\x02\x03")
    original = _edid(blank, _cta("41 10"))
    assert interchange.encode_default_export(original, original, [2], fmt) == _cru_text(original[:256], fmt)
    base_only = interchange.encode_default_export(original, original, [1, 2], fmt)
    assert base_only == _cru_text(original[:128], fmt)
    assert interchange.resolve_defaults(original, base_only) == (original, (1, 2))
    with pytest.raises(ValueError, match="count"):
        import_edid(base_only)
    largest = _edid(*([_cta("")] * 7))
    hole = largest[:128] + bytes(128) + largest[256:]
    assert interchange.encode_default_export(largest, largest, [1], fmt) == _cru_text(hole, fmt)
    assert interchange.encode_default_export(largest, largest, [7], fmt) == _cru_text(largest[:-128], fmt)
    beyond = _edid(*([_cta("")] * 8))
    assert not interchange.default_extension_indices(beyond, beyond)
    with pytest.raises(ValueError, match="seven"):
        interchange.encode_default_export(beyond, beyond, [1], fmt)
    assert export_edid(beyond, fmt) == _cru_text(beyond, fmt)


@pytest.mark.parametrize("fmt", ["dat", "txt", "csv"])
def test_default_export_keeps_the_hdmi_count_visible_to_cru(fmt: str) -> None:
    original = _edid(_cta("e2 78 03"), _cta("41 04"), _cta("41 10"), count=1)
    assert interchange.default_extension_indices(original, original) == [2, 3]
    with pytest.raises(ValueError, match="Extension 1"):
        interchange.encode_default_export(original, original, [1], fmt)
    sparse = interchange.encode_default_export(original, original, [2, 3], fmt)
    assert sparse == _cru_text(original[:256], fmt)
    assert interchange.resolve_defaults(original, sparse) == (original, (2, 3))


def test_cru_bin_default_export_preserves_physical_slots_and_trims_only_the_tail() -> None:
    # CRU DisplayClass::ExportFile case 1 writes through the last non-default block.
    mapping, last = _block(b"\xf0\x02\x02"), _cta("41 13")
    original = _edid(mapping, _cta("42 10 04"), last, rev=3)
    candidate = _edid(mapping, _cta("41 10"), last, rev=3)
    assert export_edid(candidate, "bin") == candidate
    assert "cru-bin" not in EXPORT_FORMATS and "cru-bin" not in interchange.IMPORT_FORMATS
    with pytest.raises(ValueError):
        export_edid(candidate, "cru-bin")
    for indices, expected in (
        ([1], candidate[:128] + bytes(128) + candidate[256:]),
        ([3], candidate[:384]),
        ([3, 1], candidate[:128] + bytes(128) + candidate[256:384]),
    ):
        sparse = interchange.encode_default_export(original, candidate, indices, "cru-bin")
        assert sparse == expected
        assert interchange.resolve_defaults(original, sparse, "bin") == (candidate, tuple(sorted(indices)))
        with pytest.raises(ValueError):
            import_edid(sparse, "bin")
    assert interchange.encode_default_export(original, original, [1, 2, 3], "cru-bin") == original[:128]
    with pytest.raises(ValueError, match="Extension 2"):
        interchange.encode_default_export(original, candidate, [2], "cru-bin")
    counted = _edid(_cta("e2 78 03"), _cta("41 04"), last, count=1)
    with pytest.raises(ValueError, match="Extension 1"):
        interchange.encode_default_export(counted, counted, [1], "cru-bin")
    assert interchange.encode_default_export(counted, counted, [2, 3], "cru-bin") == counted[:256]


def test_cli_cru_bin_export_requires_defaults_and_stays_offline(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    from edid_wizard.cli import main

    source, partial, complete = [tmp_path / name for name in ("display.bin", "defaults.bin", "resolved.bin")]
    original = _edid(_cta("41 04"), _cta("41 10"), _cta("41 13"))
    source.write_bytes(original)
    args = ["modify", str(source), "-o", str(partial), "--json"]
    select = ["--default-extension", "3", "--default-extension", "1"]
    for options in (
        ["--output-format", "cru-bin"], ["--output-format", "bin", *select],
        ["--output-format", "cru-bin", *select, "--draft"],
    ):
        assert main([*args, *options, "--confirm"]) == 64
        assert "error" in json.loads(capsys.readouterr().out) and not partial.exists()
    expected = original[:128] + bytes(128) + original[256:384]
    for step in ("--dry-run", "--confirm"):
        assert main([*args, "--output-format", "cru-bin", *select, step]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["written"] == partial.exists() == (step == "--confirm")
        assert report["output_format"] == "cru-bin" and report["default_extensions"] == [1, 3]
        assert not report["can_activate"] and "Partial CRU BIN" in report["activation_errors"][0]
        assert report["sha256"] == hashlib.sha256(original).hexdigest()
        assert report["output_sha256"] == hashlib.sha256(expected).hexdigest()
    assert partial.read_bytes() == expected
    assert main(["validate", str(partial), "--json"]) != 0
    assert not json.loads(capsys.readouterr().out)["ok"]
    assert main(["modify", str(source), "--resolve-defaults", str(partial), "-o", str(complete), "--confirm"]) == 0
    assert complete.read_bytes() == source.read_bytes() == original


@pytest.mark.parametrize("fmt", ["bin", "hex", "INF", "exe", "auto", "TXT", "", None])
def test_default_export_rejects_ordinary_binary_and_unsupported_formats(fmt: str) -> None:
    original = _edid(_cta("41 10"))
    with pytest.raises(ValueError, match="DAT, TXT, CSV or INF"):
        interchange.encode_default_export(original, original, [1], fmt)


@pytest.mark.parametrize("indices", [None, (1,), [], [True], ["1"], [1.0], [[1]], [-1], [0], [1, 1], [2], [8]])
def test_default_export_requires_distinct_physical_slots(indices: list[int]) -> None:
    original = _edid(_cta("41 10"))
    with pytest.raises(ValueError):
        interchange.encode_default_export(original, original, indices, "dat")


def test_default_export_refuses_missing_changed_and_redirected_blocks() -> None:
    first, second = _cta("42 04 10"), _cta("e2 0f 01")
    original = _edid(first, second)
    # The unchanged second block selects a different VIC after the first list is reordered.
    for candidate in (
        _edid(first, second, foreign=True),
        _edid(second, first),
        _edid(_cta("42 10 04"), second),
        original[:-1],
    ):
        assert not interchange.default_extension_indices(original, candidate)
        with pytest.raises(ValueError):
            interchange.encode_default_export(original, candidate, [2], "dat")
    with pytest.raises(ValueError, match="Extension 2"):
        interchange.encode_default_export(_edid(first), original, [2], "dat")
    # Keeping the referenced VIC in place is sufficient, even if a later one is removed.
    retained = _edid(_cta("41 04"), second)
    assert interchange.default_extension_indices(original, retained) == [2]


@pytest.mark.parametrize("fmt", ["dat", "txt", "csv"])
def test_resolve_defaults_preserves_targets_of_omitted_video_maps(fmt: str) -> None:
    # The retained 4:2:0 map names the first ordinary VIC in another block.
    mapping = _cta("e2 0f 01")
    original = _edid(_cta("42 04 10"), mapping)
    reordered = _edid(_cta("42 10 04"), mapping)
    with pytest.raises(ValueError, match="redirect"):
        interchange.resolve_defaults(original, _cru_text(reordered[:256], fmt))
    shorter = _edid(_cta("41 04"), mapping)
    assert interchange.resolve_defaults(original, _cru_text(shorter[:256], fmt)) == (shorter, (2,))


def test_displayid_default_cannot_promote_a_continuation_to_the_primary_section() -> None:
    continuation = _nested("41 04", use=0)
    original = _edid(_nested("41 10", use=3), continuation, continuation)
    donor = _edid(_cta("41 10"), _nested("41 04", use=3), continuation)
    wire = interchange.encode_default_template(donor, [2, 3], "cru-bin")
    with pytest.raises(ValueError, match="Default extensions have ambiguous references"):
        interchange.resolve_defaults(original, wire)
    with pytest.raises(ValueError, match="DisplayID 2.x continuation"):
        copy_model_resolutions(parse_edid(original), donor, (2, 3))

    # The identical third section is still a continuation and can remain a default.
    promoted = _edid(_cta("41 10"), continuation, continuation)
    assert interchange.default_extension_indices(original, promoted) == [3]
    assert copy_model_resolutions(parse_edid(original), donor, (3,)).raw == donor


def test_displayid_default_keeps_an_imported_zero_primary_after_a_legacy_section_changes() -> None:
    legacy = _block(bytes.fromhex("70 12 00 03 00 eb"))
    primary = _nested("41 04", use=0)
    original = _edid(legacy, primary)
    donor = _edid(_cta("41 10"), primary)
    wire = interchange.encode_default_template(donor, [2], "cru-bin")
    assert interchange.resolve_defaults(original, wire) == (donor, (2,))
    assert interchange.default_extension_indices(original, donor) == [2]
    assert copy_model_resolutions(parse_edid(original), donor, (2,)).raw == donor


def test_displayid_default_can_follow_a_new_primary_in_its_original_slot() -> None:
    # Block 2 has a zero use case and count, so its header already fits a continuation.
    retained = _nested("41 04", use=0)
    original = _edid(_cta("41 10"), retained)
    donor = _edid(_nested("41 10", use=3), retained)
    assert interchange.default_extension_indices(original, donor) == [2]
    wire = interchange.encode_default_template(donor, [2], "cru-bin")
    assert wire == donor[:256]
    assert interchange.resolve_defaults(original, wire) == (donor, (2,))
    assert copy_model_resolutions(parse_edid(original), donor, (2,)).raw == donor


def test_resolve_defaults_checks_linux_order_for_interior_defaults() -> None:
    # In EDID order the map keeps naming VIC 16. Linux sees physical CTA first.
    nested = _nested("41 10 e2 0f 01")
    original = _edid(nested, _cta("41 04"))
    partial = original[:128] + bytes(128) + _cta("41 1f")
    with pytest.raises(ValueError, match="redirect"):
        interchange.resolve_defaults(original, _cru_text(partial, "dat"))
    retained = original[:256] + _cta("42 04 1f")
    assert interchange.resolve_defaults(original, _reg(0, original[:128]) + b"\n" + _reg(2, retained[256:])) == (
        retained, (1,),
    )


@pytest.mark.parametrize("link", ["e2 0d 81", "e2 08 81"])
def test_resolve_defaults_checks_base_timing_links_but_allows_size_edits(link: str) -> None:
    second = bytes.fromhex("01 1D 00 72 51 D0 1E 20 6E 28 55 00 80 68 21 00 00 1E")
    original = _edid(_cta(link), descriptors=second + _NAME + _DUMMY)
    reordered = _block(original[:54] + second + _DTD + original[90:127])
    with pytest.raises(ValueError, match="redirect"):
        interchange.resolve_defaults(original, reordered)
    resized = _block(original[:66] + b"\x81" + original[67:127])
    assert interchange.resolve_defaults(original, resized) == (resized + original[128:], (1,))


def test_default_export_does_not_turn_offline_drafts_into_checked_exports() -> None:
    kept = _block(b"\x10\x01")
    original = _edid(_block(bytes.fromhex("02 03 08 40 23 09 07 01")), kept)
    draft = _edid(_block(bytes.fromhex("02 03 08 40 23 fb 84 fd")), kept)
    validate_draft(draft)
    with pytest.raises(ValueError, match="Unsupported CTA audio extension 31"):
        interchange.encode_default_export(original, draft, [2], "dat")


@pytest.mark.parametrize("nested", [False, True])
def test_cta_copy_keeps_local_product_address_and_size_with_source_video(nested: bool) -> None:
    def doc(vic: str, label: str, address: str, size: str) -> bytes:
        records = f"41 {vic} 65 03 0c 00 {address} 00 eb 21 00 0c 03 00 {label.encode().hex()} 00 e7 08 {vic} 81 {size}"
        return _edid(_nested(records) if nested else _cta(records))

    target = parse_edid(doc("04", "Local", "10", "80 02 68 01"))
    donor = doc("10", "Other", "30", "40 01 b4 00")
    expected = doc("10", "Local", "10", "80 02 68 01")
    assert edit.copy_extension(target, donor, 1, index=1).raw == expected
    assert copy_resolutions(target, donor).raw == expected
    no_name = "41 10 65 03 0c 00 10 00"
    with pytest.raises(ValueError, match="image size"):
        copy_resolutions(target, _edid(_nested(no_name) if nested else _cta(no_name)))
    anonymous = parse_edid(_edid(_nested(no_name) if nested else _cta(no_name)))
    stripped = no_name + " e2 08 10"
    assert copy_resolutions(anonymous, donor).raw == _edid(_nested(stripped) if nested else _cta(stripped))


def test_legacy_display_and_localized_text_blocks_stay_with_target() -> None:
    di = bytes.fromhex("40 01 02 41 00 00 00 D0 24 19 A5 00 FF FF")
    ls = bytes.fromhex("50 01 00 32 00 0e 00 00 00 00 00 05")
    target = parse_edid(_edid(_block(di + b"\x01"), _block(ls + b"Local\0\0"), _cta("41 04")))
    donor = _edid(_block(di + b"\x02"), _block(ls + b"Other\0\0"), _cta("41 10"))
    assert copy_resolutions(target, donor).raw == target.raw[:384] + _cta("41 10")
    with pytest.raises(ValueError, match="Display Information|localized"):
        copy_resolutions(parse_edid(_edid()), donor)
    # Target-local DI-EXT and LS-EXT survive when donor omits them (D2.31).
    assert copy_resolutions(target, _edid()).raw == _edid(_block(di + b"\x01"), _block(ls + b"Local\0\0"))


def test_copy_a_continuation_into_a_new_or_existing_displayid_chain() -> None:
    donor = _edid(_nested("41 04", use=3, extra=1), _nested("41 10", use=0))
    fresh = edit.copy_extension(parse_edid(_edid()), donor, 2)
    assert fresh.raw == _edid(_nested("41 10", use=3))
    local = parse_edid(_edid(_nested("41 04", use=2)))
    pasted = edit.copy_extension(local, donor, 2)
    assert pasted.raw == _edid(_nested("41 04", use=2), _nested("41 10", use=0))


def test_replacement_keeps_existing_physical_numbers_even_with_unusual_maps() -> None:
    donor = _edid(_cta("41 04"))
    vtb = _block(b"\x10\x01")
    legacy = parse_edid(_edid(vtb, vtb, rev=3))
    assert edit.copy_extension(legacy, donor, 1, index=2).raw == _edid(vtb, _cta("41 04"), rev=3)
    one = parse_edid(_edid(_block(b"\xf0\x10"), vtb))
    assert edit.copy_extension(one, donor, 1, index=2).raw == _edid(_block(b"\xf0\x02"), _cta("41 04"))


@pytest.mark.parametrize("original,replacement", [
    (_block(b"\x10\x01"), _cta("41 04")),
    (_cta("41 04"), _block(b"\x10\x01")),
    (_nested("41 04"), _block(b"\x10\x01")),
])
def test_reset_one_replaced_extension_restores_map_and_keeps_sibling(original: bytes, replacement: bytes) -> None:
    block_map = _block(bytes([0xF0, 2, original[0]]))
    saved = _edid(block_map, _cta("41 10"), original)
    pasted = edit.copy_extension(parse_edid(saved), _edid(replacement), 1, index=3)
    changed = edit.edit_record(pasted, 2, "replace", position=0, wire=b"\x41\x1f")
    assert changed.extension(1).raw == _block(bytes([0xF0, 2, replacement[0]]))
    with pytest.raises(ValueError, match="differs"):
        edit.edit_list(changed, "records", "reset", block=3, source=saved)
    restored = edit.edit_list(changed, "extension", "reset", block=3, source=saved)
    assert restored.raw == _edid(block_map, _cta("41 1f"), original)


def test_reset_across_types_protects_hardware_links_and_shared_count() -> None:
    vtb = _block(b"\x10\x01")
    local = parse_edid(_edid(_cta("65 03 0c 00 10 00 41 04")))
    with pytest.raises(ValueError, match="physical address"):
        edit.edit_list(local, "extension", "reset", block=1, source=_edid(vtb))
    linked = parse_edid(_edid(_cta("41 04"), _cta("41 10 e2 0f 01")))
    with pytest.raises(ValueError, match="redirect"):
        edit.edit_list(linked, "extension", "reset", block=1, source=_edid(vtb, _cta("41 10")))
    override = _edid(_cta("e2 78 02 41 10"), vtb, count=1)
    with pytest.raises(ValueError, match="exactly"):
        edit.edit_list(parse_edid(_edid(vtb, vtb)), "extension", "reset", block=1, source=override)


def test_plan_paste_replaces_selected_physical_slot_and_keeps_hdmi_topology() -> None:
    target = _edid(_block(b"\xf0\x10\x02"), _block(b"\x10\x01"), _cta("65 03 0c 00 10 00 41 04"))
    donor = _edid(_block(b"\xf0\x02\x10"), _cta("65 03 0c 00 20 00 42 10 04"), _block(b"\x10\x01"), foreign=True)
    params = {"source": donor.hex(), "source_index": 2, "index": 3}
    copied = edit_document(target, [{"type": "copy_extension", "params": params}])
    assert copied.raw == target[:384] + _cta("65 03 0c 00 10 00 42 10 04")
    assert editor_catalog()["operations"]["copy_extension"]["params"]["source_index"]["required"]
    assert edit.copy_extension(copied, donor, 2, index=3).raw == copied.raw
    for i, j in ((1, 3), (2, 1), (0, 3), (2, 4), (True, 3)):
        with pytest.raises(ValueError):
            edit.copy_extension(copied, donor, i, index=j)
    with pytest.raises(ValueError, match="physical address"):
        edit.copy_extension(parse_edid(_edid()), donor, 2)
    with pytest.raises(ValueError, match="physical address"):
        edit.copy_extension(copied, donor, 3, index=3)


def test_paste_obeys_destination_count_and_replaces_instead_of_inserting() -> None:
    donor = _edid(_cta("e2 78 02 41 10"), _block(b"\x10\x01"), count=1)
    target = parse_edid(_edid(_block(b"\x10\x01"), rev=3))
    pasted = edit.copy_extension(target, donor, 1)
    assert pasted.raw == _edid(_block(b"\xf0\x10\x02"), _block(b"\x10\x01"), _cta("41 10"), rev=3)
    replaced = edit.copy_extension(pasted, donor, 2, index=3)
    assert replaced.raw == _edid(_block(b"\xf0\x10\x10"), _block(b"\x10\x01"), _block(b"\x10\x01"), rev=3)
    forced = edit.copy_extension(parse_edid(donor), _edid(_cta("41 04")), 1, index=1)
    assert forced.raw == _edid(_cta("e2 78 02 41 04"), _block(b"\x10\x01"), count=1)
    assert edit.copy_extension(forced, donor, 2).raw[132:135] == b"\xe2\x78\x03"
    with pytest.raises(ValueError, match="override"):
        edit.copy_extension(forced, donor, 2, index=1)
    full = parse_edid(_edid(*[_block(b"\xff\x01")] * 255))
    with pytest.raises(ValueError, match="255"):
        edit.copy_extension(full, donor, 2)


@pytest.mark.parametrize("link", ["e2 0f 01", "e2 0d 81", "e2 08 81"])
def test_paste_refuses_changed_reference_targets_even_when_ordinal_still_exists(link: str) -> None:
    first = _edid(_cta("41 04 " + link))
    local = _edid(_cta("41 10"))
    if link == "e2 0f 01":
        destination = parse_edid(local)
        assert edit.copy_extension(destination, first, 1, index=1).raw == first
    else:
        changed = bytearray(local)
        changed[54] += 1
        destination = parse_edid(_block(changed[:127]) + local[128:])
    with pytest.raises(ValueError, match="redirect"):
        edit.copy_extension(destination, first, 1)


def test_paste_rejects_retargeting_a_retained_map_in_another_block() -> None:
    target = parse_edid(_edid(_cta("41 04"), _cta("e2 0f 01")))
    with pytest.raises(ValueError, match="redirect"):
        edit.copy_extension(target, _edid(_cta("41 10")), 1, index=1)
    good = edit.copy_extension(target, _edid(_cta("42 04 10")), 1, index=1)
    assert good.extension(2).raw == target.extension(2).raw


def test_paste_rejects_retargeting_implicit_native_dtd_and_hdmi_3d() -> None:
    native = _edid(_block(b"\x02\x03\x04\x01"))
    changed = bytearray(_edid())
    changed[54] += 1
    with pytest.raises(ValueError, match="native"):
        edit.copy_extension(parse_edid(_block(changed[:127])), native, 1)
    hdmi = "6b 03 0c 00 10 00 00 00 20 80 01 00"
    target = parse_edid(_edid(_cta("41 04"), _cta(hdmi)))
    with pytest.raises(ValueError, match="3D"):
        edit.copy_extension(target, _edid(_cta("41 10")), 1, index=1)


@pytest.mark.parametrize("block", [_cta, _nested])
def test_indexed_inf_extension_is_a_donor_only(block) -> None:
    target = _edid(block("41 04 65 03 0c 00 10 00"))
    incoming = block("42 04 10 65 03 0c 00 20 00 e2 0f 02")
    row = _reg(1, incoming)
    text = "[Monitor.AddReg]\r\n" + row.decode().replace(",0x42,", ",\\\r\n0x42,", 1)
    for data in (row, text.encode("utf-8-sig"), text.encode("utf-16")):
        with pytest.raises(ValueError, match="base block 0"):
            import_edid(data)
        with pytest.raises(ValueError, match="base block 0"):
            interchange.resolve_defaults(target, data)
        donor = interchange.inf_extension_source(target, data, 1)
        assert donor == target[:128] + incoming
        params = {"source": donor.hex(), "source_index": 1, "index": 1}
        result = edit_document(target, [{"type": "copy_extension", "params": params}])
        assert result.raw == _edid(block("42 04 10 65 03 0c 00 10 00 e2 0f 02"))


def test_indexed_inf_extension_requires_one_valid_row_and_the_same_slot() -> None:
    first = _cta("41 04")
    target = _edid(first, _cta("41 10"))
    row = _reg(1, first)
    for wrong in (
        row + b"\n" + row, row + b"\n" + _reg(2, first), _reg(0, target[:128]) + b"\n" + row,
        _reg(2, first), _reg(0, target[:128]), _reg(1, first[:-1]), _reg(1, bytes(128)),
        _reg(1, _block(b"\x10\x01")), _reg(1, _block(b"\x02\x02\x04")), b"[Monitor.AddReg]",
        row + b"\\", row + b"\0", row + b"\n[Other.AddReg]\n" + _reg(2, first),
    ):
        with pytest.raises(ValueError):
            interchange.inf_extension_source(target, wrong, 1)
    for index in (0, -1, True, 1.0, "1", 3, 256):
        with pytest.raises(ValueError):
            interchange.inf_extension_source(target, row, index)
    for unsupported in (_block(b"\xff\x01"), _block(b"\xf0\x02"), _block(b"\x02\x04\x04")):
        with pytest.raises(ValueError):
            interchange.inf_extension_source(_edid(unsupported, first), _reg(1, unsupported), 1)
    with pytest.raises(ValueError, match="checksum"):
        interchange.inf_extension_source(target, _reg(1, first[:-1] + bytes([first[-1] ^ 1])), 1)
    with pytest.raises(ValueError, match="checksum"):
        interchange.inf_extension_source(target[:-1] + bytes([target[-1] ^ 1]), row, 1)
    with pytest.raises(ValueError, match="physical address"):
        interchange.inf_extension_source(_edid(_cta("41 04 65 03 0c 00 10 00")), row, 1)
    vtb = _block(b"\x10\x01\x01\0\0" + _DTD)
    plain = _edid(_block(b"\x10\x01"))
    assert interchange.inf_extension_source(plain, _reg(1, vtb), 1) == _edid(vtb)


def test_indexed_inf_extension_rejects_ambiguous_links() -> None:
    # A sibling could supply apparent targets for a row that lacks its own source context.
    first = _cta("41 04")
    for local, incoming in (
        (_cta("41 10"), _cta("41 10 e2 0f 01")),
        (_nested("41 10"), _nested("41 10 e2 0f 01")),
        (_cta("41 10"), _cta("41 10 e2 0d 81")),
    ):
        with pytest.raises(ValueError, match="another block"):
            interchange.inf_extension_source(_edid(first, local), _reg(2, incoming), 2)
    with pytest.raises(ValueError, match="native timing"):
        interchange.inf_extension_source(_edid(first), _reg(1, _block(b"\x02\x03\x04\x01")), 1)
    # A retained sibling must also keep the meaning of its original references.
    with pytest.raises(ValueError, match="redirect"):
        interchange.inf_extension_source(_edid(first, _cta("e2 0f 01")), _reg(1, _cta("41 10")), 1)


def _extension_table(raw: bytes, *indices: int) -> bytes:
    rows = _dat(raw).splitlines(keepends=True)
    return b"".join(rows[:3] + [rows[3 + i * 8 + j] for i in indices for j in range(8)])


def test_resolve_addressed_dat_keeps_physical_slots() -> None:
    first, last = _cta("41 04"), _cta("41 1f")
    original = _edid(first, _cta("41 10"), last)
    candidate = _edid(first, _cta("41 13"), last)
    sparse = _extension_table(candidate, 0, 2)
    for wire in (sparse, sparse.decode().encode("utf-16")):
        for fmt in ("auto", "dat"):
            assert interchange.resolve_defaults(original, wire, fmt) == (candidate, (1, 3))
            with pytest.raises(ValueError, match="DAT offset"):
                import_edid(wire, fmt)
            with pytest.raises(ValueError):
                interchange.copy_indexed_extensions(original, wire, fmt)
    # Ten-column tables have no addressed block selection in CRU.
    assert interchange.resolve_defaults(original, _dat(original[:128], 10)) == (original, (1, 2, 3))
    large = _edid(*[first] * 10)
    rows = _dat(large, 10).splitlines(keepends=True)
    with pytest.raises(ValueError, match="DAT offset"):
        interchange.resolve_defaults(large, b"".join(rows[:3 + 64] + rows[3 + 128:]))


def test_resolve_addressed_dat_checks_boundaries_and_complete_rows() -> None:
    block = _block(b"\xff\x01")
    full = _edid(*[block] * 255)
    edge = _extension_table(full, 0, 255)
    assert interchange.resolve_defaults(full, edge) == (full, tuple(range(1, 255)))
    with pytest.raises(ValueError, match="DAT offset"):
        interchange.resolve_defaults(full, edge.replace(b"7F80 |", b"8000 |"))
    original = _edid(block, block, block)
    table = _extension_table(original, 0, 2)
    rows = table.splitlines(keepends=True)
    for bad in (
        _extension_table(original, 2), _extension_table(original, 0, 2, 1), _extension_table(original, 0, 2, 2),
        b"".join(rows[:10] + rows[11:]), b"".join(rows[:13] + rows[14:]), b"".join(rows[:-1]),
        table.replace(b"0100 |", b"0110 |"),
        _extension_table(_edid(block, block, block, count=2), 0, 3),
        _extension_table(_edid(block, block, block, foreign=True), 0, 2),
        _extension_table(_edid(block, block[:-1] + bytes([block[-1] ^ 1]), block), 0, 2),
    ):
        with pytest.raises(ValueError):
            interchange.resolve_defaults(original, bad)


def test_resolve_addressed_dat_does_not_redirect_a_skipped_map() -> None:
    mapping, tail = _cta("e2 0f 01"), _cta("41 1f")
    original = _edid(_cta("42 04 10"), mapping, tail)
    reordered = _edid(_cta("42 10 04"), mapping, tail)
    with pytest.raises(ValueError, match="redirect"):
        interchange.resolve_defaults(original, _extension_table(reordered, 0, 1, 3))


def test_indexed_extensions_keep_physical_slots_product_and_cec() -> None:
    mapping = _block(b"\xf0\x02\x10\x70")
    vtb = _block(b"\x10\x01")

    def cta(vic: str, address: str, label: str) -> bytes:
        return _cta(f"41 {vic} 65 03 0c 00 {address} 00 eb 21 00 0c 03 00 {label.encode().hex()} 00")

    target = _edid(mapping, cta("04", "10", "Local"), vtb, _nested("41 10", use=3))
    first, second = cta("10", "20", "Other"), _nested("41 04", use=2)
    expected = _edid(mapping, cta("10", "10", "Local"), vtb, _nested("41 04", use=3))
    unordered = b"[Display.AddReg]\n" + _reg(4, second) + b"\n" + _reg(2, first)
    sparse = _extension_table(_edid(mapping, first, vtb, second), 2, 4)
    for fmt, data in (("dat", sparse), ("inf", unordered)):
        for wire in (data, data.decode().encode("utf-16")):
            assert interchange.copy_indexed_extensions(target, wire) == (expected, (2, 4))
            assert interchange.copy_indexed_extensions(target, wire, fmt) == (expected, (2, 4))
            assert interchange.copy_indexed_extensions(expected, wire) == (expected, (2, 4))
            with pytest.raises(ValueError):
                import_edid(wire)
            with pytest.raises(ValueError):
                interchange.resolve_defaults(target, wire)
    with pytest.raises(ValueError, match="exactly one"):
        interchange.inf_extension_source(target, unordered, 2)


def test_indexed_transfer_supports_two_digit_offsets_and_vtb_local_image_size() -> None:
    before, after = _cta("41 04"), _cta("41 10")
    wire = _extension_table(_edid(after), 1)
    assert b"\r\n80 |" in wire and b"\r\nF0 |" in wire
    assert interchange.copy_indexed_extensions(_edid(before), wire) == (_edid(after), (1,))
    vtb_header = b"\x10\x01\x01\0\0"
    foreign = _block(vtb_header + _DTD[:12] + b"\x40\xb4\x10" + _DTD[15:])
    target = _edid(before, _block(b"\x10\x01"))
    expected = _edid(after, _block(vtb_header + _DTD))
    for data in (_reg(1, after) + b"\n" + _reg(2, foreign), _extension_table(_edid(after, foreign), 1, 2)):
        assert interchange.copy_indexed_extensions(target, data) == (expected, (1, 2))


def test_indexed_transfer_validates_lists_and_maps_as_one_set() -> None:
    target = _edid(_cta("42 04 10"), _cta("e2 0f 02"))
    video, bitmap = _cta("41 1f"), _cta("e2 0f 01")
    # The new list alone leaves an orphaned bit. Together the supplied map
    # and list establish the target, regardless of the source row order.
    with pytest.raises(ValueError, match="missing video code"):
        interchange.copy_indexed_extensions(target, _reg(1, video))
    wire = _reg(2, bitmap) + b"\n" + _reg(1, video)
    assert interchange.copy_indexed_extensions(target, wire) == (_edid(video, bitmap), (1, 2))
    with pytest.raises(ValueError, match="redirect"):
        interchange.copy_indexed_extensions(target, _reg(1, _cta("42 04 1f")))
    with pytest.raises(ValueError, match="source blocks"):
        interchange.copy_indexed_extensions(target, _reg(2, bitmap))
    # A retained video can make a later position look local without proving
    # how many entries preceded it in the absent source section.
    with pytest.raises(ValueError, match="source blocks"):
        interchange.copy_indexed_extensions(target, _reg(2, _cta("41 1f e2 0f 04")))


def test_indexed_extension_links_need_their_original_order_even_across_empty_slots() -> None:
    first = _cta("41 10")
    second = _nested("41 04 e2 0f 02")
    complete = _edid(first, second)
    # The missing first section might have contributed to the ordinal. Its
    # empty counterpart in the destination cannot prove the donor's order.
    target = _edid(_cta(""), _nested("41 10"))
    with pytest.raises(ValueError, match="source blocks"):
        interchange.copy_indexed_extensions(target, _reg(2, _nested("41 04 e2 0f 01")))
    assert interchange.copy_indexed_extensions(target, _extension_table(complete, 1, 2)) == (complete, (1, 2))
    # A direct reference uses a VIC and does not depend on earlier list lengths.
    named = _nested("e2 0e 04 e2 0d 04")
    assert interchange.copy_indexed_extensions(target, _reg(2, named)) == (_edid(_cta(""), named), (2,))


def test_indexed_transfer_does_not_borrow_missing_source_timings_or_addresses() -> None:
    target = _edid(_cta("41 5f"), _cta("41 10 65 03 0c 00 10 00"))
    for rows, message in (
        ("41 10 65 03 0c 00 20 00 e2 0d 5f", "matching VIC"),
        ("41 10 65 03 0c 00 20 00 e2 0d 81", "donor base block"),
        ("41 10 6b 03 0c 00 20 00 00 44 20 00 20 01", "matching CTA code"),
    ):
        with pytest.raises(ValueError, match=message):
            interchange.copy_indexed_extensions(target, _reg(2, _cta(rows)))
    # Moving the sole HDMI block to a different slot must not transfer its CEC address.
    moved = _reg(1, _cta("41 5f 65 03 0c 00 20 00")) + b"\n" + _reg(2, _cta("41 10"))
    with pytest.raises(ValueError, match="physical address"):
        interchange.copy_indexed_extensions(target, moved)


def test_indexed_extensions_refuse_bad_geometry_in_final_block() -> None:
    target = _edid(_cta("41 04"), _block(b"\x10\x01"))
    no_sync = _DTD[:9] + b"\0" + _DTD[10:]
    donor = _edid(_cta("41 10"), _block(b"\x10\x01\x01\0\0" + no_sync))
    with pytest.raises(ValueError, match="timing geometry"):
        interchange.copy_indexed_extensions(target, _extension_table(donor, 1, 2))


def test_indexed_extensions_refuse_partial_duplicate_or_foreign_slots() -> None:
    first, last = _cta("41 04"), _cta("41 10")
    target = _edid(first, last)
    row = _reg(1, last)
    table = _extension_table(target, 1, 2)
    bad_sum = first[:-1] + bytes([first[-1] ^ 1])
    for data in (
        _dat(target), _dat(target, 10), _extension_table(target, 2, 1), _extension_table(target, 1, 1),
        table.replace(b"0080 |", b"0090 |"), table.replace(b"0090 |", b"00A0 |"),
        table.replace(b"0080 |", b"8000 |"), table.replace(b" | 02 03", b" | 02", 1),
        b"\n".join(table.splitlines()[:-1]), row + b"\n" + row, _reg(0, target[:128]) + b"\n" + row,
        row + b"\n" + _reg(2, bad_sum), row + b"\n" + _reg(2, _block(b"\x10\x01")),
        row + b"\n" + _reg(3, first), row + b"\n[second]\n" + _reg(2, first), row + b"\n" + table,
        b"[Monitor.AddReg]", b"\0", target,
    ):
        with pytest.raises(ValueError):
            interchange.copy_indexed_extensions(target, data)
    for fmt, data in (("bin", table), ("inf", table), ("dat", row)):
        with pytest.raises(ValueError):
            interchange.copy_indexed_extensions(target, data, fmt)
    with pytest.raises(ValueError, match="checksum"):
        interchange.copy_indexed_extensions(_edid(first, bad_sum), table)


@pytest.mark.parametrize("link", ["e2 0f 01", "6b 03 0c 00 10 00 00 44 20 80 01 00"], ids=["420-map", "3d"])
def test_indexed_copy_keeps_linux_position_on_the_same_vic(link: str) -> None:
    # EDID position 0 stays on embedded VIC 16. Linux scans physical CTA
    # first, so its 4:2:0 or frame-packing support would move from VIC 4 to 31.
    nested = _nested("41 10 " + link)
    target = _edid(nested, _cta("41 04"))
    data = _reg(2, _cta("41 1f"))
    with pytest.raises(ValueError, match="redirect"):
        interchange.copy_indexed_extensions(target, data)
    with pytest.raises(ValueError, match="redirect"):
        interchange.inf_extension_source(target, data, 2)


@pytest.mark.parametrize("link", ["e2 0f 01", "6b 03 0c 00 10 00 00 44 20 80 01 00"], ids=["420-map", "3d"])
@pytest.mark.parametrize("physical", ["41 04", ""], ids=["video", "empty"])
def test_indexed_copy_needs_earlier_linux_blocks_even_when_physically_later(link: str, physical: str) -> None:
    # The incoming record owns EDID slot 0 but the omitted physical block
    # could precede it in Linux, even if that block happens to be empty here.
    sibling = _cta(physical)
    target = _edid(_nested("41 10 " + link), sibling)
    incoming = _nested("41 1f " + link)
    data = _reg(1, incoming)
    with pytest.raises(ValueError):
        interchange.copy_indexed_extensions(target, data)
    with pytest.raises(ValueError):
        interchange.inf_extension_source(target, data, 1)
    both = data + b"\n" + _reg(2, sibling)
    assert interchange.copy_indexed_extensions(target, both) == (_edid(incoming, sibling), (1, 2))


@pytest.mark.parametrize("first, local, incoming", [
    ("e2 0e 04", "41 10", "41 10 e2 0d 04"),
    ("e2 0e 84", "41 10", "41 10 e2 08 04"),
    ("41 5f", "41 10 65 03 0c 00 10 00", "41 10 6b 03 0c 00 10 00 00 44 20 00 20 01"),
])
def test_single_inf_and_indexed_copy_reject_borrowed_named_vics(first: str, local: str, incoming: str) -> None:
    # Named references can include native Y420-only VIC 4 (wire byte 0x84).
    # An HDMI VIC, however, requires a regular VDB entry in the donor.
    peer = _cta(first)
    target = _edid(peer, _cta(local))
    data = _reg(2, _cta(incoming))
    with pytest.raises(ValueError):
        interchange.inf_extension_source(target, data, 2)
    with pytest.raises(ValueError):
        interchange.copy_indexed_extensions(target, data)
    both = _reg(1, peer) + b"\n" + data
    assert interchange.copy_indexed_extensions(target, both) == (_edid(peer, _cta(incoming)), (1, 2))


@pytest.mark.parametrize("slot", [15, 63, 64], ids=["3d-last", "map-last", "map-beyond-linux"])
def test_indexed_copy_checks_the_linux_reference_limits(slot: int) -> None:
    def videos(codes: bytes) -> str:
        assert len(codes) == 65
        return (b"\x5f" + codes[:31] + b"\x5f" + codes[31:62] + b"\x43" + codes[62:]).hex()

    if slot == 15:
        link = "6b 03 0c 00 10 00 00 44 20 80 01 f0"
    else:
        size = slot // 8 + 1
        link = (bytes([0xe1 + size, 0x0f]) + (1 << slot).to_bytes(size, "little")).hex()
    nested = _nested(videos(bytes(range(1, 66))) + " " + link)
    physical = bytes(range(66, 128)) + b"\xc1\xc2\xc3"
    target = _edid(nested, _cta(videos(physical)))
    revised = _cta(videos(physical[:slot] + b"\xc4" + physical[slot + 1:]))
    if slot < 64:
        with pytest.raises(ValueError, match="redirect a Linux"):
            interchange.copy_indexed_extensions(target, _reg(2, revised))
    else:
        # Only EDID ordering applies at slot 64. Its original owner is unchanged.
        assert interchange.copy_indexed_extensions(target, _reg(2, revised)) == (_edid(nested, revised), (2,))


def test_cli_copy_inf_extension_preserves_local_hardware(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    from edid_wizard.cli import main

    source, dest, output = [tmp_path / name for name in ("extension only.inf", "panel.bin", "out.bin")]
    mapping, vtb = _block(b"\xf0\x02\x10"), _block(b"\x10\x01")
    target = _edid(mapping, _cta("42 04 10 65 03 0c 00 10 00"), vtb)
    incoming = _reg(2, _cta("41 10 65 03 0c 00 20 00"))
    expected = _edid(mapping, _cta("41 10 65 03 0c 00 10 00"), vtb)
    source.write_bytes(incoming)
    dest.write_bytes(target)
    args = ["modify", str(dest), "-o", str(output), "--json"]
    flag = ["--copy-inf-extension", str(source), "2"]
    with pytest.raises(SystemExit) as exc:
        main([*args, *flag, *flag, "--confirm"])
    assert exc.value.code == 2 and not output.exists()
    assert "Supply a single --copy-inf-extension value" in capsys.readouterr().err
    for options in (
        [*flag, "--gamma", "2.3"], [*flag, "--plan", "-"],
        [*flag, "--resolve-defaults", str(source)], [*flag, "--copy-resolutions", str(dest)],
        [*flag, "--match-descriptors"], [*flag[:2], "0"], [*flag[:2], "2.0"], [*flag[:2], "256"],
    ):
        assert main([*args, *options, "--confirm"]) == 64
        assert "error" in json.loads(capsys.readouterr().out) and not output.exists()
    assert main([*args, *flag[:2], "1", "--draft", "--confirm"]) != 0
    assert "error" in json.loads(capsys.readouterr().out) and not output.exists()
    assert main([*args, *flag, "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not output.exists() and not preview["written"]
    assert preview["copied_blocks"] == [2] and preview["relinked_blocks"] == []
    assert preview["sha256"] == hashlib.sha256(expected).hexdigest()
    assert main([*args, *flag, "--confirm"]) == 0
    assert json.loads(capsys.readouterr().out)["written"] and output.read_bytes() == expected
    assert source.read_bytes() == incoming and dest.read_bytes() == target


def test_cli_extension_plan_preserves_receiver_and_fails_before_output(
    tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    from edid_wizard.cli import main

    plan, dst, output = [tmp_path / name for name in ("copy.json", "local.bin", "copied.bin")]
    dst.write_bytes(_edid(_cta("42 04 10")))
    donor = _edid(_cta("41 10"), foreign=True)
    args = ["modify", str(dst), "--plan", str(plan), "-o", str(output), "--json"]
    params = {"source": donor.hex(), "source_index": 2, "index": 1}
    plan.write_text(json.dumps([{"type": "copy_extension", "params": params}]), encoding="utf-8")
    assert main([*args, "--confirm"]) != 0 and not output.exists()
    assert "error" in json.loads(capsys.readouterr().out)
    params["source_index"] = 1
    plan.write_text(json.dumps([{"type": "copy_extension", "params": params}]), encoding="utf-8")
    assert main([*args, "--dry-run"]) == 0 and not output.exists()
    preview = json.loads(capsys.readouterr().out)
    assert main([*args, "--confirm"]) == 0
    assert output.read_bytes() == _edid(_cta("41 10"))
    assert preview["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()


def test_cli_copy_includes_local_text_only_and_obeys_preview(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    from edid_wizard.cli import main

    src, dst, output = [tmp_path / name for name in ("other.dat", "local.bin", "copied.bin")]
    donor = _edid(descriptors=_NAME.replace(b"Local", b"Other") + _DUMMY * 2, foreign=True)
    src.write_bytes(_dat(donor))
    dst.write_bytes(_edid())
    args = ["modify", str(dst), "-o", str(output), "--json"]
    assert main([*args, "--match-descriptors", "--confirm"]) != 0
    assert "requires --copy-resolutions" in json.loads(capsys.readouterr().out)["error"]
    flags = ["--copy-resolutions", str(src), "--match-descriptors"]
    assert main([*args, *flags, "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not preview["written"] and not output.exists()
    assert main([*args, *flags, "--confirm"]) == 0
    assert output.read_bytes() == _edid(descriptors=_NAME + _DUMMY * 2)
    assert hashlib.sha256(output.read_bytes()).hexdigest() == preview["sha256"]
    assert dst.read_bytes() == _edid() and src.read_bytes() == _dat(donor)


def _open_organizer_menu(page, label):
    details = page.locator("#organizer details.ew-menu").filter(
        has=page.locator("> summary", has_text=label),
    )
    if details.get_attribute("open") is None:
        details.locator("> summary").click()


@pytest.mark.e2e
def test_resolution_set_snapshot_review_restore_and_clear(display_page):
    from tests import test_organizer_browser as expert

    other = _NAME.replace(b"Local", b"Other")
    source_cta = _cta("41 10 65 03 0c 00 30 00")
    donor = _edid(source_cta, descriptors=other + _SERIAL + _DUMMY, foreign=True)
    copied = _edid(source_cta, descriptors=other + _DUMMY * 2, foreign=True)
    target = _edid(_cta("42 04 10 65 03 0c 00 10 00"))
    page = expert.start(display_page, donor)
    copy = page.locator("#copy-resolution-set")
    paste = page.locator("#paste-resolution-set")
    clear = page.locator("#clear-resolution-set")

    def apply(operation, **params):
        page.evaluate("""async op => {
            const w = EDIDWIZ.workspace;
            await w.commit(await w.prepare([op]));
        }""", {"type": operation, "params": params})

    def cancel():
        expert.dialog(page).get_by_role("button", name="Cancel", exact=True).click()
        page.locator(".ew-dialog").wait_for(state="detached")

    def wait_for_bytes(raw):
        page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=raw.hex())

    def assert_empty():
        _open_organizer_menu(page, "Import / Copy / Plan…")
        copy.wait_for()
        assert not page.locator("#paste-resolution-set:visible:enabled, #clear-resolution-set:visible:enabled").count()

    assert_empty()
    assert page.get_by_role("button", name="Copy from file", exact=True).is_visible()
    apply("remove_display_descriptor", slot=2)
    assert expert.current(page) == copied
    _open_organizer_menu(page, "Import / Copy / Plan…")
    copy.click()
    apply("remove_display_descriptor", slot=1)
    assert expert.current(page) != copied

    display_page.upload(target)
    page.locator("#replace-document").click()
    wait_for_bytes(target)

    # An old paste review must never replace the new target revision.
    paste.click()
    expert.review(page, direct=True)
    apply("set_base_features", gamma=2.3)
    before = edit.set_base_features(parse_edid(target), gamma=2.3).raw
    dialog = expert.dialog(page)
    dialog.get_by_role("button", name="Apply changes", exact=True).click()
    dialog.locator(".ew-error", has_text="document or form changed").wait_for()
    assert expert.current(page) == before
    cancel()

    expected = edit.set_base_features(parse_edid(
        _edid(_cta("41 10 65 03 0c 00 10 00"), descriptors=_NAME + _DUMMY * 2),
    ), gamma=2.3).raw
    assert copy_resolutions(parse_edid(before), copied, match_descriptors=True).raw == expected
    for accept in (False, True):
        paste.click()
        summary = expert.review(page, direct=True)
        assert hashlib.sha256(expected).hexdigest() in summary
        request = display_page.bodies("/api/modify")[-1]
        assert request["edid_hex"] == before.hex()
        assert request["modifications"] == [{
            "type": "copy_resolutions",
            "params": {"source": copied.hex(), "match_descriptors": True},
        }]
        assert expert.current(page) == before
        if accept:
            expert.accept(page)
        else:
            cancel()
            assert expert.current(page) == before
    assert expert.current(page) == expected

    browser_workspace.open_header_menu_item(page, "#history-btn")
    rows = page.locator("#history-drawer[open] article")
    assert rows.count() == 2
    rows.last.get_by_text("Review and restore", exact=True).click()
    page.locator("#diff-apply-btn").click()
    wait_for_bytes(before)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().original_hex") == target.hex()

    clear.click()
    assert_empty()
    assert expert.current(page) == before
    _open_organizer_menu(page, "Import / Copy / Plan…")
    copy.click()
    clear.wait_for()
    assert clear.is_enabled()
    assert before.hex() not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    page.reload()
    page.locator("#connector-select:enabled").wait_for(state="attached")
    expert.start(display_page, donor)
    assert_empty()
    assert not any(path.startswith(("/api/read/", "/api/write", "/api/persist", "/api/trial/"))
                   for path, _ in display_page.requests)


@pytest.mark.e2e
def test_browser_copy_matches_source_inclusion_only_after_review(display_page: browser_workspace.DisplayPage) -> None:
    from tests import test_organizer_browser as expert

    page = expert.start(display_page, _edid())
    donor = _edid(descriptors=_NAME.replace(b"Local", b"Other") + _DUMMY * 2, foreign=True)
    _open_organizer_menu(page, "Import / Copy / Plan…")
    expert.control(page, "copy_resolutions").click()
    dialog = expert.dialog(page)
    dialog.locator('input[type="file"]').set_input_files({
        "name": "donor.dat", "mimeType": "text/plain", "buffer": _dat(donor),
    })
    selector = dialog.get_by_label("Name and serial text", exact=True)
    assert selector.input_value() == "false"
    selector.select_option("true")
    summary = expert.review(page)
    assert expert.current(page) == _edid()
    expected = _edid(descriptors=_NAME + _DUMMY * 2)
    assert hashlib.sha256(expected).hexdigest() in summary
    expert.accept(page)
    assert expert.current(page) == expected
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("insert_map", [False, True], ids=["history", "insert-map"])
def test_reset_follows_a_moved_extension_after_editing(
    display_page: browser_workspace.DisplayPage, insert_map: bool,
) -> None:
    from tests import test_organizer_browser as expert

    # Both sections have the same tag and revision. Only B's original VIC belongs in the moved B.
    a, b, edited = _cta("41 04"), _cta("41 10"), _cta("41 1f")
    original, moved = _edid(a, b), _edid(b, a)
    page = expert.start(display_page, original)
    expert.view(page, "extensions")
    panel = page.locator("#organizer")

    def slot(number):
        return panel.locator(".ew-row").filter(has=page.locator(".ew-block-link", has_text=f"Block {number} ·"))

    slot(2).locator('button[aria-label$=" up"]').click()
    expert._check_and_apply(page, original, moved, direct=True)
    prefix: tuple[bytes, ...] = ()
    if insert_map:
        panel.get_by_text("Extension count and map", exact=True).click()
        panel.get_by_role("button", name="Add block map", exact=True).click()
        prefix = (_block(bytes.fromhex("f0 02 02")),)
        expert._check_and_apply(page, moved, _edid(*prefix, b, a), direct=True)
    expected = _edid(*prefix, b, a)

    def change(number, after):
        slot(number).locator(".ew-block-link").click()
        panel.get_by_label("Record…", exact=True).select_option(label="Edit hex bytes")
        expert.set_field(page, "wire", "41 1f")
        expert._check_and_apply(page, expected, after)

    def reset(number, before):
        slot(number).locator('select[aria-label="More…"]').select_option(label="Reset block")
        expert._check_and_apply(page, before, expected, direct=True)
        assert not slot(number).locator('select[aria-label="More…"] option', has_text="Reset block").count()

    position = 1 + len(prefix)
    changed_b = _edid(*prefix, edited, a)
    change(position, changed_b)
    reset(position, changed_b)
    if insert_map:
        # A now occupies a physical slot beyond the end of the original EDID.
        changed_a = _edid(*prefix, b, edited)
        change(3, changed_a)
        reset(3, changed_a)
    else:
        # Undo the reset via History, then reset B again from the restored edit.
        browser_workspace.open_header_menu_item(page, "#history-btn")
        entries = page.locator("#history-drawer[open] article")
        entries.nth(1).get_by_text("Review and restore", exact=True).click()
        page.locator("#diff-apply-btn").click()
        page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=changed_b.hex())
        reset(position, changed_b)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().original_hex") == original.hex()
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("reference", ["e20d81", "e20f01"], ids=["keep-base-dtd", "refuse-redirected-420"])
def test_reset_block_after_cross_type_paste_uses_the_original_slot(
    display_page: browser_workspace.DisplayPage, reference: str,
) -> None:
    from tests import test_organizer_browser as expert

    vtb = _block(bytes.fromhex("10 01"))
    original_map = _block(bytes.fromhex("f0 10 02 02"))
    pasted_map = _block(bytes.fromhex("f0 02 02 02"))
    original = _edid(original_map, vtb, _cta("41 10"), _cta("41 1f"))
    incoming = _cta("41 04")
    page = expert.start(display_page, _edid(incoming, foreign=True))
    expert.view(page, "extensions")
    panel = page.locator("#organizer")
    panel.locator('select[aria-label="More…"]').first.select_option(label="Copy block")
    display_page.upload(original)
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=original.hex())
    expert.view(page, "extensions")
    slot = panel.locator(".ew-row").filter(has=page.locator(".ew-block-link", has_text="Block 2 ·"))
    slot.locator('select[aria-label="More…"]').select_option(label="Paste here")
    expert._check_and_apply(page, original, _edid(pasted_map, incoming, _cta("41 10"), _cta("41 1f")), direct=True)

    # The first reference selects the base DTD. The second selects VIC 4 in the pasted block.
    page.evaluate("""async wire => {
        const ws = EDIDWIZ.workspace;
        await ws.commit(await ws.prepare([
            {type:"move_extension", params:{index:4, destination:3}},
            {type:"edit_record", params:{index:3, action:"add", wire}},
            {type:"set_serial_number", params:{serial:123}},
        ]));
    }""", reference)
    siblings = _cta("41 1f " + reference), _cta("41 10")
    identity = edit.set_serial_number(parse_edid(original), 123).raw[:128]
    before = identity + pasted_map + incoming + b"".join(siblings)
    assert expert.current(page) == before
    slot.locator(".ew-block-link").click()
    _open_organizer_menu(page, "Block actions…")
    menu = page.get_by_label("Data blocks list actions", exact=True)
    assert menu.is_visible()
    assert "Reset list" not in menu.locator("option").all_text_contents()
    slot.locator('select[aria-label="More…"]').select_option(label="Reset block")
    if reference == "e20f01":
        error = expert.dialog(page).locator(".ew-error:visible")
        assert "redirect" in error.inner_text()
        expert.dismiss(page)
        assert expert.current(page) == before
    else:
        expected = identity + original_map + vtb + b"".join(siblings)
        expert._check_and_apply(page, before, expected, direct=True)
        assert not slot.locator('select[aria-label="More…"] option', has_text="Reset block").count()
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [{
        "type": "edit_list",
        "params": {"group": "extension", "action": "reset", "source": original.hex(),
                   "block": 2, "restore_local": True},
    }]
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_extension_clipboard_survives_file_switch_and_can_be_cleared(
    display_page: browser_workspace.DisplayPage,
) -> None:
    from tests import test_organizer_browser as expert

    donor = _edid(_cta("41 10"), descriptors=_NAME.replace(b"Local", b"Other") + _DUMMY * 2, foreign=True)
    target = _edid(_cta("42 04 10"))
    page = expert.start(display_page, donor)
    expert.view(page, "extensions")
    panel = page.locator("#organizer")
    panel.locator('select[aria-label="More…"]').first.select_option(label="Copy block")
    display_page.upload(target)
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=target.hex())
    expert.view(page, "extensions")
    assert panel.get_by_text("from Other panel").is_visible()
    panel.locator('select[aria-label="More…"]').first.select_option(label="Paste here")
    summary = expert.review(page, direct=True)
    assert expert.current(page) == target
    expected = _edid(_cta("41 10"))
    assert hashlib.sha256(expected).hexdigest() in summary
    expert.accept(page)
    assert expert.current(page) == expected
    panel.get_by_role("button", name="Paste as new").click()
    expert.review(page, direct=True)
    expert.dismiss(page)
    assert expert.current(page) == expected
    panel.get_by_role("button", name="Clear copy").click()
    assert not panel.get_by_role("button", name="Paste as new").count()
    assert not panel.locator('select[aria-label="More…"] option', has_text="Paste here").count()
    assert not display_page.bodies("/api/write")
