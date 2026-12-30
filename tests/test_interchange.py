"""External interchange grammar and copy semantics, without any system I/O.

DAT layout follows Phoenix EDID Designer / Advantiv EEditGold.
INF records follow Microsoft "Using an INF file to override EDIDs".
All test bytes describe synthetic displays. No installer or driver is used.
"""

import pytest

from edid_wizard.interchange import (
    EXPORT_FORMATS,
    IMPORT_FORMATS,
    MAX_INPUT_BYTES,
    _check_sparse_copy,
    _indexed_layout,
    checked_default_extensions,
    copy_resolutions,
    default_extension_indices,
    encode_default_export,
    encode_default_template,
    export_edid,
    import_edid,
    load_edid,
    open_document,
    resolve_defaults,
    review_file_recovery,
    review_recovery,
)
from edid_wizard.layout import cta_records, displayid_records, encode_displayid, pack_displayid
from edid_wizard.modifier.transfer import copy_extension, copy_model_resolutions, cru_extension_copy, cru_file_copy
from edid_wizard.parser import parse_edid

_DTD = bytes.fromhex("02 3A 80 18 71 38 2D 40 58 2C 45 00 80 68 21 00 00 1E")
_SMALL = bytes.fromhex("01 1D 00 72 51 D0 1E 20 6E 28 55 00 11 22 00 00 00 1E")
_DUMMY = bytes.fromhex("00 00 00 10") + bytes(14)
_RANGE = bytes.fromhex("00 00 00 FD 00 30 78 1E 7D 18 00 0A") + b" " * 6
_NAME = b"\0\0\0\xfc\0Local panel\n "
_SERIAL = b"\0\0\0\xff\0Local 123\n   "
_MARKER = bytes.fromhex("71 42 12 83 54 24 95 66")


def _checked(body):
    assert len(body) <= 127
    return body.ljust(127, b"\0") + bytes([(-sum(body)) % 256])


def _doc(*blocks, rev=4, slots=None, standard=b"\1\1", donor=False):
    body = bytes.fromhex(
        "00 FF FF FF FF FF FF 00 04 6D 34 12 0D 0C 0B 0A 05 20 01"
    ) + bytes([rev]) + bytes.fromhex("A5 40 24 78 02") + bytes(10) + b"\x01\x00\x03"
    if slots is None:
        slots = [_DTD, _NAME, _SERIAL, _DUMMY]
    if donor:
        body = (body[:8] + bytes.fromhex("10 AC CD AB 0E 0D 0C 0B 12 21") + body[18:20]
                + bytes.fromhex("B2 12 10 78 1B") + b"\x12" * 10 + b"\x02\x01\x81")
        slots = [slot.replace(b"Local", b"Other") for slot in slots]
    base = body + standard + b"\1\1" * 7 + b"".join(slots) + bytes([len(blocks)])
    assert len(base) == 127
    return _checked(base) + b"".join(blocks)


def _cta(data="", desc=b""):
    data = bytes.fromhex(data)
    return _checked(bytes([2, 3, len(data) + 4, 0]) + data + desc)


def _display(*rows):
    return pack_displayid(b"\x70\x20\0\x02" + bytes(124), rows)


@pytest.mark.parametrize("fmt", EXPORT_FORMATS)
@pytest.mark.parametrize("raw", [_doc(), _doc(_cta()), _doc(_cta(), _cta()), _doc(*[_cta()] * 255)])
def test_auto_and_specific_round_trip(raw, fmt):
    encoded = export_edid(raw, fmt)
    assert import_edid(encoded, fmt) == raw
    assert import_edid(encoded) == raw


def test_reference_text_rows():
    raw = _doc()
    first = b"00 FF FF FF FF FF FF 00 04 6D 34 12 0D 0C 0B 0A"
    txt = export_edid(raw, "txt")
    assert txt.startswith(first + b"\r\n05 20 01 04 A5 40 24 78 02")
    assert txt.endswith(b"\r\n") and txt.count(b"\r\n") == 8
    assert export_edid(raw, "hex") == txt.replace(b" ", b"").replace(b"\r\n", b"") + b"\r\n"
    assert export_edid(raw, "bin") == raw
    csv = export_edid(_doc(_cta()), "csv")
    assert csv.startswith(first.replace(b" ", b",") + b",05,20")
    assert csv.count(b"\r\n") == 2 and csv.count(b",") == 254
    dat = export_edid(raw, "dat")
    assert dat.startswith(
        b"EDID BYTES:\r\n0x   00 01 02 03 04 05 06 07 08 09 0A 0B 0C 0D 0E 0F\r\n"
        b"    ------------------------------------------------\r\n00 | " + first + b"\r\n"
    )
    wide = export_edid(_doc(_cta(), _cta()), "dat")
    assert b"0x     00 01" in wide and b"\r\n0100 | 02 03 04 00" in wide


def test_advantiv_dat_and_bom():
    title = "EDID BYTES: EEditGold 1.01.0070 4/3/2018 10:12:34 AM\n"
    header = "0x 00 01 02 03 04 05 06 07 08 09 0A 0B 0C 0D 0E 0F\n" + "-" * 48 + "\n"
    raw = _doc()
    body = "\n".join(f"{i:04x} | " + raw[i:i + 16].hex(" ") for i in range(0, 128, 16))
    for encoding in ("ascii", "utf-8-sig", "utf-16"):
        assert import_edid((title + header + body).encode(encoding)) == raw


@pytest.mark.parametrize("delimiter", [", ", " ", "\t"])
def test_hex_editor_inputs(delimiter):
    raw = _doc()
    text = "EDID (in hex):\n" + delimiter.join(f"0x{x:02x}" for x in raw)
    assert import_edid(text.encode()) == raw


def test_monitor_inf_rejects_reserved_manufacturer_bit_even_with_default_extensions():
    source = _doc(_cta("41 10"))
    base = bytearray(source[:127])
    base[8] |= 0x80
    raw = _checked(bytes(base)) + source[128:]
    # Both IDs decode as ACM, but the damaged one cannot identify a monitor in an INF.
    assert parse_edid(raw).base.manufacturer_id == "ACM"
    assert export_edid(raw, "bin") == raw
    assert encode_default_export(raw, raw, [1], "cru-bin") == raw[:128]
    with pytest.raises(ValueError, match="manufacturer"):
        export_edid(raw, "inf")
    with pytest.raises(ValueError, match="manufacturer"):
        encode_default_export(raw, raw, [1], "inf")


def test_monitor_inf_indexed_override_and_real_cru_delreg():
    raw = _doc(_cta())
    body = export_edid(raw, "inf")
    assert body.count(b"MONITOR\\ACM1234\r\n") == 2
    assert b'HKR,EDID_OVERRIDE,"0",0x01,0x00,0xFF,0xFF' in body
    assert b'HKR,EDID_OVERRIDE,"1",0x01,0x02,0x03,0x04' in body
    assert b"Local 123" not in body
    # Independent AddReg grammar, reversed order with continuation.
    rows = [
        "[Monitor.DelReg]", "HKR,EDID_OVERRIDE", "HKR,MODES", "[Monitor.AddReg]",
        "HKR, EDID_OVERRIDE, 1, 1, " + raw[128:].hex(","),
        'hkr, "EDID_OVERRIDE", "0", 0x1, ' + raw[:64].hex(",") + ",\\",
        "  " + raw[64:128].hex(",") + " ; comment",
    ]
    assert import_edid("\r\n".join(rows).encode("utf-16")) == raw


@pytest.mark.parametrize("directives_first", [True, False])
def test_inf_directives_determine_section_roles_regardless_of_names_and_order(directives_first):
    raw = _doc()
    directives = (
        b"[Monitor.Install.HW]\r\ndElReG = Other,\\ ; cleanup\r\n DEL_CURRENT_REG\r\n"
        b'AddReg = DPMS, "Panel,Data;1", Monitor.DelReg\r\n'
    )
    entries = (
        b"[del_current_reg]\r\nHKR,EDID_OVERRIDE\r\n"
        b"[Panel,DATA;1]\r\nHKR,EDID_OVERRIDE,0,1," + raw.hex(",").encode() + b"\r\n"
    )
    for rows in (entries, entries.replace(b"[Panel,DATA;1]", b"[Monitor.DelReg]")):
        wire = directives + rows if directives_first else rows + directives
        assert import_edid(wire) == import_edid(wire, "inf") == raw


@pytest.mark.parametrize("header", [
    b"[Monitor.Install.HW]\nDelReg=Monitor.DelReg\n[Monitor.DelReg]",
    b"[Monitor.Install.HW]\nAddReg=Other\n[Unreferenced]",
    b"[Monitor.Install.HW]\nAddReg=Data\nDelReg=Extra,DATA\n[Data]",
    b"[Monitor.Install.HW]\nAddReg=Data\n[Data]\nHKR,EDID_OVERRIDE",
    b"[Monitor.DelReg]",
    b"[NotDelReg]\nHKR,EDID_OVERRIDE\n[Data]",
    b"[Monitor.Install.HW]\nAddReg=Data,\n[Data]",
    b'[Monitor.Install.HW]\nAddReg="Data\n[Data]',
])
def test_inf_rejects_misplaced_overrides_and_ambiguous_section_references(header):
    wire = header + b"\nHKR,EDID_OVERRIDE,0,1," + _doc().hex(",").encode()
    for fmt in ("auto", "inf"):
        with pytest.raises(ValueError):
            import_edid(wire, fmt)


@pytest.mark.parametrize("problem", ["duplicate", "missing", "oversized", "bad-flag", "two-models", "extra"])
def test_refuse_ambiguous_inf(problem):
    inf = export_edid(_doc(_cta()), "inf")
    first, second = [line for line in inf.splitlines(keepends=True) if line.startswith(b"HKR,")]
    replacement = {
        "duplicate": first, "missing": b"", "oversized": second.replace(b"0x02", b"0x100"),
        "bad-flag": second.replace(b"0x01", b"0x02", 1), "two-models": b"[Other]\n" + second,
        "extra": second + b"00 ff ff ff ff ff ff 00\n",
    }[problem]
    with pytest.raises(ValueError):
        import_edid(inf.replace(second, replacement))


def _sparse_inf(*records):
    rows = ["[Monitor.DelReg]", "HKR,EDID_OVERRIDE", "[Monitor.AddReg]"]
    for index, block in records:
        values = ",".join(f"0x{byte:02X}" for byte in block)
        rows.append(f'HKR,EDID_OVERRIDE,"{index}",0x01,{values}')
    return ("\r\n".join(rows) + "\r\n").encode("ascii")


@pytest.mark.parametrize("fmt", ["bin", "dat", "txt", "csv", "hex", "inf", "exe"])
def test_explicit_defaults_preserve_every_supplied_byte_and_original_slot(fmt):
    # CRU DisplayClass::ExportFile omits trailing defaults. INF also skips
    # internal defaults. Construct the input without the app's exporter.
    first, last = _cta("41 04"), _cta("41 1f")
    original = _doc(first, _cta("41 10"), last)
    replacement = _cta("41 13")
    expected = _doc(first, replacement, last, standard=b"\x81\x80")
    base = expected[:128]
    partial = base + bytes(128) + replacement
    rows = [partial[i:i + 16].hex(" ").upper() for i in range(0, len(partial), 16)]
    if fmt == "inf":
        data = _sparse_inf((0, base), (2, replacement))
    elif fmt == "exe":
        # The last declared slot is empty. Unrelated bytes follow it.
        data = b"MZ data " + _MARKER + (partial + bytes(128)).ljust(1024, b"~")
    elif fmt == "dat":
        header = ["EDID BYTES:", "0x     " + bytes(range(16)).hex(" ").upper(), "      " + "-" * 48]
        data = "\r\n".join(header + [f"{16 * i:04X} | {row}" for i, row in enumerate(rows)]).encode()
    elif fmt == "csv":
        data = "\r\n".join(b.hex(",").upper() for b in (base, bytes(128), replacement)).encode()
    elif fmt == "txt":
        data = "\r\n".join(rows).encode()
    elif fmt == "hex":
        data = partial.hex().encode()
    else:
        data = partial
    for form in ("auto", fmt):
        with pytest.raises(ValueError):
            import_edid(data, form)
        assert resolve_defaults(original, data, form) == (expected, (1, 3))


def test_defaults_use_physical_inf_indices_and_require_an_unambiguous_base():
    original = _doc(_cta("41 04"), _cta("41 10"), _cta("41 1f"))
    base, edit = (0, original[:128]), (2, _cta("41 13"))
    expected = original[:256] + edit[1] + original[384:]
    data = _sparse_inf(edit, base).decode().encode("utf-16")
    assert resolve_defaults(original, data) == (expected, (1, 3))
    for records in (
        (edit,), (base, base), (base, edit, edit), (base, edit, (1, bytes(128))),
        (base, (4, _cta())), (base, (256, _cta())), (base, (1, _cta()[:-1])),
    ):
        with pytest.raises(ValueError):
            resolve_defaults(original, _sparse_inf(*records))


def test_defaults_use_declared_extent_even_if_no_extensions_were_exported():
    original = _doc(_cta("41 04"), _cta("41 10"), _cta("41 1f"))
    limited = _doc(_cta("41 04"), _cta("41 10"))
    base = limited[:128]
    for data in (base, _sparse_inf((0, base))):
        with pytest.raises(ValueError):
            import_edid(data)
        assert resolve_defaults(original, data) == (limited, (1, 2))
    # An explicitly supplied copy of the original is still override data.
    assert resolve_defaults(original, limited[:256]) == (limited, (2,))
    # CRU's WriteBlankExtension emits a real empty CTA, distinct from a default.
    blank = b"\x02\x03" + bytes(125) + b"\xfb"
    expected = base + blank + limited[256:]
    assert resolve_defaults(original, _sparse_inf((0, base), (1, blank))) == (expected, (2,))


@pytest.mark.parametrize("offset", range(8, 18))
def test_defaults_refuse_changes_to_each_display_identity_byte(offset):
    original = _doc(_cta())
    body = bytearray(original[:127])
    body[offset] ^= 1
    with pytest.raises(ValueError, match="identity"):
        resolve_defaults(original, _checked(bytes(body)))


def test_defaults_are_not_a_corruption_repair_or_a_generic_import():
    original = _doc(_cta("41 04"), _cta("41 10"))
    base = original[:128]
    second = original[256:]
    broken = second[:-1] + bytes([second[-1] ^ 1])
    for invalid in (
        b"", base[:-1], base + bytes(127), base + bytes(257), base + bytes(384),
        base[:127] + bytes([base[127] ^ 1]), base + _checked(b"\0\1"), base + _doc(),
        base + bytes(128) + broken, original, _doc(), b" " * (MAX_INPUT_BYTES + 1),
    ):
        with pytest.raises(ValueError):
            resolve_defaults(original, invalid)
    # Even an original extension that would be replaced must be intact.
    for invalid in (b"", original[:-1], original[:256] + broken, base + bytes(128) + second):
        with pytest.raises(ValueError):
            resolve_defaults(invalid, base + bytes(128) + second)
    with pytest.raises(ValueError):
        resolve_defaults(_doc(_cta()), base)


def test_defaults_check_the_result_against_the_resolved_block_map():
    block_map = _checked(b"\xf0\x02\x02")
    original = _doc(block_map, _cta("41 04"), _cta("41 10"), rev=3)
    partial = original[:128] + bytes(128) + _cta("41 13")
    assert resolve_defaults(original, partial) == (original[:256] + _cta("41 13") + original[384:], (1, 3))
    with pytest.raises(ValueError, match="map"):
        resolve_defaults(original, original[:128] + bytes(128) + _display())
    with pytest.raises(ValueError, match="map"):
        resolve_defaults(original, original[:128] + _checked(b"\xf0\x02\x70"))


def test_restore_first_extension_before_evaluating_hdmi_forum_count():
    original = _doc(_cta("e2 78 03")) + _cta("41 04") + _cta("41 10")
    base, edit = original[:128], _cta("41 13")
    expected = original[:256] + edit + original[384:]
    partial = base + bytes(128) + edit
    for data in (partial, _sparse_inf((0, base), (2, edit)), b"MZ" + _MARKER + partial.ljust(1024, b"\0")):
        assert resolve_defaults(original, data) == (expected, (1, 3))
    assert resolve_defaults(original, base) == (original, (1, 2, 3))
    # The explicit override can also limit how many original blocks are used.
    smaller = base + _cta("e2 78 02")
    assert resolve_defaults(original, smaller) == (smaller + original[256:384], (2,))
    with pytest.raises(ValueError):
        resolve_defaults(original, base + _cta("e2 78 04"))
    with pytest.raises(ValueError):
        resolve_defaults(original, _sparse_inf((0, base), (4, edit)))
    large = _doc(_cta("e2 78 08")) + _cta() * 7
    with pytest.raises(ValueError):
        resolve_defaults(large, b"MZ" + _MARKER + large[:128].ljust(1024, b"\0"))


def test_inert_marker_data_only():
    # This byte sequence deliberately has no PE header or executable structure.
    raw = _doc(_cta("e2 78 02")) + _cta("41 10")
    inert = b"MZ data " + _MARKER + raw.ljust(1024, b"~")
    assert import_edid(inert) == import_edid(inert, "exe") == raw
    assert "exe" in IMPORT_FORMATS and "exe" not in EXPORT_FORMATS
    for bad in (inert[:-1], inert + _MARKER, inert[2:], inert.replace(_MARKER, b""), b"MZ" + _MARKER + b"0" * 1024,
                b"MZ" + _MARKER + _doc(*[_cta()] * 8)):
        with pytest.raises(ValueError):
            import_edid(bad, "exe")
    with pytest.raises(ValueError):
        export_edid(raw, "exe")


@pytest.mark.parametrize("fmt", EXPORT_FORMATS)
def test_no_repairs_or_trailing_mixed_files(fmt):
    raw = _doc(_cta("41 04"))
    corrupt = raw[:-1] + bytes([raw[-1] ^ 1])
    with pytest.raises(ValueError, match="checksum"):
        export_edid(corrupt, fmt)
    with pytest.raises(ValueError, match="checksum"):
        import_edid(corrupt)
    with pytest.raises(ValueError):
        import_edid(export_edid(raw, fmt) + b"\r\njunk")
    with pytest.raises(ValueError):
        import_edid(export_edid(raw, fmt) + export_edid(_doc(), "txt"))


def test_malformed_input_and_bounded_path(tmp_path):
    raw = _doc()
    dat = export_edid(raw, "dat")
    csv = export_edid(raw, "csv")
    for value in (
        b"", b"\x00" * 128, raw[:-1], raw + _cta(), dat.replace(b"10 |", b"20 |"),
        dat.replace(b" 0E 0F", b" 0F 0E"), dat.replace(b" | 00 FF", b" | 00"),
        csv.replace(b"00,FF", b"00,0xFF", 1), b"xyz " + raw.hex().encode(), b"\xff\x01", b"\0junk",
    ):
        with pytest.raises(ValueError):
            import_edid(value)
    with pytest.raises(ValueError):
        import_edid(raw, "something")
    path = tmp_path / "edid.dat"
    path.write_bytes(dat)
    assert load_edid(path) == load_edid(str(path), "dat") == raw
    path.write_bytes(raw.hex().encode() + b" " * MAX_INPUT_BYTES)
    with pytest.raises(ValueError, match="bytes of EDID input"):
        load_edid(path)


def test_copy_modes_keeps_recipient_identity_geometry_and_interface():
    dst = parse_edid(_doc(_cta("65 03 0c 00 21 00 41 04")))
    source = _doc(
        _cta("65 03 0c 00 30 00 42 10 04", _SMALL),
        donor=True, standard=b"\x81\x80", slots=[_SMALL, _RANGE, _NAME, _SERIAL],
    )
    result = copy_resolutions(dst, source)
    assert result.raw[:20] == dst.raw[:20] and result.raw[21:24] == dst.raw[21:24]
    assert result.raw[20] == 0xB5 and result.raw[24] == 0x1B
    assert result.raw[25:35] == dst.raw[25:35]
    assert result.raw[35:40] == bytes.fromhex("02 01 83 81 80")
    assert result.raw[54:72] == _SMALL[:12] + _DTD[12:15] + _SMALL[15:]
    assert result.raw[72:126] == _RANGE + _NAME + _SERIAL
    assert result.extensions[0].raw == _cta("65 03 0c 00 21 00 42 10 04", result.raw[54:72])
    assert b"Other" not in result.raw
    assert copy_resolutions(result, source).raw == result.raw
    assert import_edid(source) == source and dst.raw != result.raw


def test_legacy_retains_source_and_destination_capabilities_separately():
    src = _doc(_cta("41 10"), _cta("41 04"), donor=True, standard=b"\x81\x80")
    dst = parse_edid(_doc(rev=3))
    copied = copy_resolutions(dst, src)
    assert copied.base.raw[18:24] == dst.raw[18:24]
    assert copied.raw[24] == 2 and copied.raw[38:40] == src[38:40]
    assert copied.raw[126] == 3 and copied.raw[128:131] == b"\xf0\2\2"
    assert copied.raw[256:] == src[128:]
    assert copy_resolutions(parse_edid(_doc(rev=2)), copied.raw).raw[128:] == src[128:]


@pytest.mark.parametrize("old,new", [(2, 3), (3, 2), (2, 4), (4, 2)])
@pytest.mark.parametrize("location", ["base", "additional", "vtb", "cta"])
def test_no_silent_standard_aspect_reinterpretation(location, old, new):
    # 1280x800 on 1.3+, 1280x1280 on 1.2.
    pair = b"\x81\0"
    extra = b"\0\0\0\xfa\0" + pair + b"\1\1" * 5 + b"\n"
    src = {
        "base": _doc(rev=old, standard=pair),
        "additional": _doc(rev=old, slots=[_DTD, _NAME, _SERIAL, extra]),
        "vtb": _doc(_checked(b"\x10\1\0\0\1" + pair), rev=old),
        "cta": _doc(_cta(desc=extra), rev=old),
    }[location]
    reason = "Standard timing aspect ratio"
    if location == "vtb":
        # VTB-EXT A §2.6 gives the base eight slots priority. Use 5:4
        # entries with the same meaning on either side of the 1.3 boundary.
        filled = b"".join(bytes([i, 0x80]) for i in range(0x60, 0x68))
        src = _checked(src[:38] + filled + src[54:127]) + src[128:]
        if old < 3:
            # The source is itself invalid under §1.1, before conversion.
            reason = "VTB-EXT requires EDID 1.3"
    with pytest.raises(ValueError, match=reason):
        copy_resolutions(parse_edid(_doc(rev=new)), src)


@pytest.mark.parametrize("old,new", [(3, 4), (4, 3)])
@pytest.mark.parametrize("borders", [b"\x04\0", b"\0\x02"])
def test_resolution_copy_refuses_to_reinterpret_base_borders(old, new, borders):
    # The second DTD changes its totals if the same bytes cross the 1.4 boundary.
    row = _DTD[:15] + borders + _DTD[17:]
    source = _doc(_cta(), rev=old, slots=[_SMALL, row, _NAME, _SERIAL])
    target = parse_edid(_doc(_cta(), rev=new))
    for options in ({}, {"cru_mask": True}, {"restored_blocks": [1]}):
        with pytest.raises(ValueError, match="Base timing borders"):
            copy_resolutions(target, source, **options)
    with pytest.raises(ValueError, match="Base timing borders"):
        copy_model_resolutions(target, source, (1,))

    assert copy_resolutions(parse_edid(_doc(rev=old)), source).raw[72:90] == row
    assert cru_file_copy(target.raw, source)[72:90] == row


@pytest.mark.parametrize("old,new", [(3, 4), (4, 3)])
def test_resolution_copy_keeps_extension_borders_across_base_revisions(old, new):
    row = _DTD[:15] + b"\x04\x02" + _DTD[17:]
    target = parse_edid(_doc(rev=new))
    for block in (_cta(desc=row), _checked(b"\x10\x01\x01\0\0" + row)):
        result = copy_resolutions(target, _doc(block, rev=old))
        assert result.raw[54:72] == _DTD
        assert result.raw[128:] == block


@pytest.mark.parametrize("old,new", [(3, 4), (4, 3)])
@pytest.mark.parametrize("linked", [_cta("e2 0d 81"), _cta("e2 08 81"), _checked(b"\x02\x03\x04\x01")],
                         ids=["preference", "native-reference", "native-count"])
def test_cta_links_cannot_change_the_totals_of_an_identical_base_dtd(old, new, linked):
    slots = [_DTD[:15] + b"\x04\x02" + _DTD[17:], _NAME, _SERIAL, _DUMMY]
    source = _doc(linked, rev=old, slots=slots)
    target = _doc(_cta(), rev=new, slots=slots)
    changed = target[:128] + linked
    with pytest.raises(ValueError, match="redirect a video preference or native timing"):
        copy_extension(parse_edid(target), source, 1, index=1)
    with pytest.raises(ValueError, match="redirect a video preference or native timing"):
        cru_extension_copy(target, source, 1, index=1)
    assert default_extension_indices(source, changed) == []
    with pytest.raises(ValueError, match="redirect a timing"):
        resolve_defaults(source, changed[:128], "bin")


@pytest.mark.parametrize("old,new", [(3, 4), (4, 3), (2, 3), (4, 4)])
def test_cta_links_keep_compatible_base_and_extension_targets(old, new):
    bordered = _DTD[:15] + b"\x04\x02" + _DTD[17:]
    # An unreferenced bordered base DTD cannot invalidate the next two references.
    slots = [bordered, _SMALL, _NAME, _SERIAL]
    links = "e3 0d 82 83" if (old == 4) != (new == 4) else "e4 0d 81 82 83"
    linked = _cta(links, desc=bordered)
    source = _doc(linked, rev=old, slots=slots)
    target = _doc(_cta(), rev=new, slots=slots)
    expected = target[:128] + linked
    assert copy_extension(parse_edid(target), source, 1, index=1).raw == expected
    assert default_extension_indices(source, expected) == [1]
    assert resolve_defaults(source, expected[:128], "bin") == (expected, (1,))


def test_incompatible_descriptors_and_capacity_refused():
    dst = parse_edid(_doc())
    assert copy_resolutions(dst, dst.raw) is dst
    with pytest.raises(ValueError, match="slots"):
        copy_resolutions(dst, _doc(slots=[_SMALL, _DTD, _RANGE, _NAME]))
    for special in (b"\xf7", b"\xf8"):
        tag = b"\0\0\0" + special + bytes(14)
        with pytest.raises(ValueError, match="1.4"):
            copy_resolutions(parse_edid(_doc(rev=3)), _doc(slots=[_SMALL, _NAME, _SERIAL, tag]))
    with pytest.raises(ValueError, match="checksum"):
        copy_resolutions(dst, _doc()[:100] + b"\x08" * 28)


def test_nested_displayid_identity_and_cec_address():
    product = encode_displayid(0x20, 0, bytes.fromhex("03 0c 00 01 02 03 04 05 06 12 10 03") + b"OEM")
    other = product[:-3] + b"BAD"
    local = encode_displayid(0x81, 0, bytes.fromhex("65 03 0c 00 20 00 41 04"))
    source = encode_displayid(0x81, 0, bytes.fromhex("65 03 0c 00 41 00 41 10"))
    dst = parse_edid(_doc(_display(product, local)))
    actual = copy_resolutions(dst, _doc(_display(other, source))).extensions[0].raw
    identity, nested = displayid_records(actual)
    assert identity.wire == product
    assert nested.payload == bytes.fromhex("65 03 0c 00 20 00 41 10")
    with pytest.raises(ValueError, match="CEC physical address"):
        copy_resolutions(dst, _doc())
    product_only = parse_edid(_doc(_display(product)))
    preserved = copy_resolutions(product_only, _doc()).extensions[0].raw
    assert displayid_records(preserved)[0].wire == product


def test_duplicate_hdmi_and_ambiguous_topology():
    target = parse_edid(_doc(_cta("65 03 0c 00 20 00"), _cta("65 03 0c 00 10 00")))
    source = _doc(_cta("65 03 0c 00 40 00 41 04"), _cta("65 03 0c 00 40 00 41 10"))
    result = copy_resolutions(target, source)
    assert [cta_records(e.raw)[0].payload[3:5] for e in result.extensions] == [b"\x20\0", b"\x10\0"]
    with pytest.raises(ValueError, match="Ambiguous HDMI"):
        copy_resolutions(target, _doc(_cta("65 03 0c 00 40 00 41 10")))
    with pytest.raises(ValueError, match="physical address"):
        copy_resolutions(target, _doc())
    with pytest.raises(ValueError, match="physical address"):
        copy_resolutions(parse_edid(_doc()), source)


def test_stage3a_corrupted_binary_header_and_cp1252_inf():
    raw = _doc(_cta("41 04"))
    flipped = bytes([raw[0] ^ 1]) + raw[1:]
    for fn in (lambda data: import_edid(data, "auto"), lambda data: review_file_recovery(data, "auto")):
        with pytest.raises(ValueError, match=r"Invalid binary EDID header.*01 ff ff ff ff ff ff 00"):
            fn(flipped)

    inf = export_edid(raw, "inf").decode("ascii")
    cp1252_inf = ("; Copyright © 2026 Vendor®\r\n" + inf).encode("cp1252")
    assert import_edid(cp1252_inf, "auto") == raw
    assert import_edid(cp1252_inf, "inf") == raw


def test_stage3a_review_file_recovery_preserves_exe_slot_errors():
    raw_a = _doc(_cta("41 04"))
    raw_b = _doc(_cta("41 10"))
    slot_a = _MARKER + raw_a.ljust(1024, b"\0")
    slot_b = _MARKER + raw_b.ljust(1024, b"\0")
    with pytest.raises(ValueError, match="Conflicting EDIDs in installer slots"):
        review_file_recovery(b"MZ" + slot_a + slot_b)
    with pytest.raises(ValueError, match="Expected at least two complete CRU slots"):
        review_file_recovery(b"MZ" + slot_a)


def test_stage3a_dat_inf_and_hex_errors_include_lines_tokens_and_routing():
    raw = _doc(_cta("41 04"), _cta("41 10"))
    sparse_dat = export_edid(raw, "dat").splitlines(keepends=True)
    # Remove extension 1 rows (8 rows starting at line 12 index 11).
    with pytest.raises(ValueError, match=r"Line 12:.*0x0080.*0x0100.*Resolve defaults.*Replace indexed"):
        import_edid(b"".join(sparse_dat[:11] + sparse_dat[19:]))

    sparse_inf_text = _sparse_inf((0, raw[:128]), (2, raw[256:]))
    with pytest.raises(ValueError, match=r"missing block\(s\): 1.*Resolve defaults.*Replace indexed"):
        import_edid(sparse_inf_text)

    short_row = b"HKR,EDID_OVERRIDE,0,0x01," + raw[:127].hex(",").encode()
    with pytest.raises(ValueError, match=r"Line 1:.*127 data byte"):
        import_edid(short_row, "inf")

    dup_inf = _sparse_inf((0, raw[:128]), (0, raw[:128]))
    with pytest.raises(ValueError, match=r"Line 5: duplicate INF override block 0"):
        import_edid(dup_inf, "inf")

    zero_inf = _sparse_inf((0, raw[:128]), (1, bytes(128)))
    with pytest.raises(ValueError, match=r"all-zero EDID block \(block\(s\): 1\)"):
        resolve_defaults(raw, zero_inf, "inf")

    mixed_hex = b"00 FF\n0x01 02\n"
    with pytest.raises(ValueError, match=r"Line 2:.*mixed '0x' prefix at token '0x01'"):
        import_edid(mixed_hex, "hex")


def test_stage3a_cru_default_and_export_errors_preserve_root_causes():
    first, second = _cta("41 04"), _cta("41 10")
    original = _doc(first, second)
    week_changed = bytearray(original[:127])
    week_changed[16] = (week_changed[16] % 50) + 1
    with pytest.raises(ValueError, match=r"manufacture week \d+ != \d+"):
        resolve_defaults(original, _checked(bytes(week_changed)))

    edited = _doc(first, _cta("41 13"))
    with pytest.raises(ValueError, match="block bytes differ from the original display"):
        checked_default_extensions(original, edited, [2])

    nine_blocks = _doc(*[_cta()] * 8)
    with pytest.raises(ValueError, match=r"exceeds the CRU installer \.exe limit of 8 blocks \(1024 bytes\)"):
        import_edid(b"MZ data " + _MARKER + nine_blocks[:1024], "exe")

    with pytest.raises(ValueError, match=r"HF-EEODB=2.*excludes indexed block 3"):
        _indexed_layout(original[:128], _sparse_inf((1, _cta("e2 78 02")), (3, second)), "inf")

    bad_map = _checked(b"\xf0\x70\x02")
    with pytest.raises(ValueError, match=r"unexpected tag 0x02 at unused slot 3"):
        _check_sparse_copy([original[:128], bad_map, first], ())

    with pytest.raises(ValueError, match=r"missing extension\(s\): 3"):
        encode_default_template(original, [4], "cru-bin")

    source = _doc(_cta("42 04 10"), _cta("e2 0f 01"))
    redirected = _doc(_cta("42 10 04"), _cta("e2 0f 01"))
    with pytest.raises(ValueError, match=r"Default extensions have ambiguous references.*Details: "):
        resolve_defaults(source, redirected[:256], "bin")


def test_stage3a_open_document_and_review_recovery_non_activation():
    import json

    original = _doc(_cta("41 04 65 03 0c 00 10 00"), rev=4)
    # Add an HDMI Forum VSDB capability not present in original so validate_candidate rejects it.
    candidate = _doc(_cta("41 04 65 03 0c 00 10 00 67 d8 5d c4 01 78 80 00"), rev=4)
    profile = json.dumps({
        "format": "edid-wizard-model-v1",
        "original_hex": original.hex(),
        "candidate_hex": candidate.hex(),
        "default_extensions": [],
    }).encode()
    loaded, meta = open_document(profile)
    assert loaded == candidate and meta is not None and meta["default_extensions"] == []

    # Bad checksum on block 0 with an unrelated stale CTA 4:2:0 reference (non-framing draft warning).
    quirky = _doc(_cta("41 04 e2 0f 80"))
    damaged = bytes([quirky[i] ^ (1 if i == 127 else 0) for i in range(len(quirky))])
    report, draft = review_recovery(damaged, "bin")
    assert report["can_repair"] is True and report["can_activate"] is False
    assert draft == quirky
    assert any("4:2:0" in issue or "VIC" in issue or "video" in issue.lower() for issue in report["issues"])
