"""Synthetic E-EDID A1/A2 base and VTB-EXT boundary checks. No hardware or captures."""

import pytest

from edid_wizard import modifier as edit
from edid_wizard.parser import load_edid_file, parse_edid
from edid_wizard.parser.base import (
    base_declaration_issues,
    parse_cvt_timing,
    parse_range_limits,
    parse_standard_timing,
)
from edid_wizard.validation import validate_candidate, validate_draft, validate_export


def _block(payload):
    assert len(payload) <= 127
    return bytes(payload).ljust(127, b"\0") + bytes([-sum(payload) % 256])


_DUMMY = b"\0\0\0\x10" + bytes(14)
_NAME = b"\0\0\0\xfc\0Panel\n" + b" " * 7
_CTA = _block(bytes.fromhex("02 03 06 00 41 10"))
_CVT = bytes.fromhex("11 02 40 10 00 00 3c")
_RATES = dict(min_v_rate_hz=24, max_v_rate_hz=255, min_h_rate_khz=30, max_h_rate_khz=256)


def _source(revision=4, *, last=_DUMMY, extensions=(_CTA,)):
    # Synthetic ABC, product 0x1234, serial 0x56789abc, sRGB, 1080p60.
    b = bytearray.fromhex("00 ff ff ff ff ff ff 00 04 43 34 12 bc 9a 78 56")
    b += bytes([1, 34, 1, revision, 0xA1 if revision == 4 else 0x80, 53, 30, 120, 0xA6])
    b += bytes.fromhex("ee 91 a3 54 4c 99 26 0f 50 54 20 00 55") + b"\1\1" * 8
    b += bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 fd 1e 11 00 00 1e")
    b += bytes.fromhex("00 00 00 fd 00 18 4b 1e 64 11") + bytes([int(revision == 4)]) + b"\n      "
    b += _NAME + last + bytes([len(extensions)])
    assert len(b) == 127
    return parse_edid(_block(b) + b"".join(extensions))


def _expected(source, fields):
    base = bytearray(source.raw[:127])
    for pos, value in fields.items():
        base[pos:pos + len(value)] = value
    assert len(base) == 127
    return _block(base) + source.raw[128:]


def _refuse(source, operation, reason, *args, **kwargs):
    original = parse_edid(source.raw)
    with pytest.raises(ValueError, match=reason):
        operation(source, *args, **kwargs)
    assert source == original


@pytest.mark.parametrize("operation,value,offset,encoded", [
    (edit.set_manufacturer_id, "ZAZ", 8, b"\x68\x3a"),
    (edit.set_model_code, 0xFE01, 10, b"\x01\xfe"),
    (edit.set_model_code, 0xFFFF, 10, b"\xff\xff"),
    (edit.set_serial_number, 0, 12, bytes(4)),
    (edit.set_serial_number, 0xFFFFFFFF, 12, b"\xff" * 4),
])
def test_identity_file_roundtrip_is_distinct_from_activation(tmp_path, operation, value, offset, encoded):
    source = _source()
    path = tmp_path / "input.bin"
    path.write_bytes(source.raw)
    loaded = load_edid_file(str(path))
    changed = operation(loaded, value)
    expected = _expected(source, {offset: encoded})
    assert edit.serialize(changed) == expected
    assert loaded == source and path.read_bytes() == source.raw
    validate_export(source.raw, expected)
    with pytest.raises(ValueError, match="manufacturer, product or serial"):
        validate_candidate(source.raw, expected)
    draft = tmp_path / "edited.bin"
    draft.write_bytes(changed.raw)
    assert load_edid_file(str(draft)) == changed


@pytest.mark.parametrize("operation,value,reason", [
    (edit.set_manufacturer_id, "AB\u00c9", "uppercase ASCII"),
    (edit.set_manufacturer_id, "abc", "uppercase ASCII"),
    (edit.set_model_code, 65536, "Model code"),
    (edit.set_model_code, True, "Model code"),
    (edit.set_serial_number, -1, "Serial number"),
    (edit.set_serial_number, 2**32, "Serial number"),
    (edit.set_monitor_name, "Line\nbreak", "printable"),
    (edit.set_monitor_name, "A" * 14, "1-13"),
    (edit.set_monitor_serial, "Serial", "No monitor serial"),
])
def test_invalid_identity_does_not_touch_existing_draft(operation, value, reason):
    _refuse(edit.set_monitor_name(_source(), "Edited"), operation, reason, value)


def test_text_serial_is_separate_from_numeric_serial_and_name():
    source = _source()
    full = edit.set_monitor_serial(source, "1234567890ABC", create=True)
    assert full.raw == _expected(source, {108: b"\0\0\0\xff\0" + b"1234567890ABC"})
    short = edit.set_monitor_serial(full, "X")
    assert short.raw == _expected(source, {108: b"\0\0\0\xff\0X\n" + b" " * 11})
    assert (short.base.monitor_serial, short.base.serial_number) == ("X", 0x56789ABC)
    _refuse(short, edit.set_display_text, "No room", "Other", create=True)
    assert edit.remove_display_descriptor(short, 3).raw == source.raw


def test_required_descriptor_can_only_be_removed_when_a_duplicate_survives():
    old = _source(3)
    for index in (0, 3):
        _refuse(old, edit.remove_display_descriptor, "live display descriptor", index)
    for index in (1, 2):
        _refuse(old, edit.remove_display_descriptor, "requires the selected descriptor", index)
    duplicate = _source(3, last=_NAME)
    _refuse(duplicate, edit.set_monitor_name, "Ambiguous", "Other")
    assert edit.remove_display_descriptor(duplicate, 3).raw == old.raw
    modern = edit.set_base_features(_source(), continuous_frequency=True)
    _refuse(modern, edit.remove_display_descriptor, "requires the selected descriptor", 1)


def test_input_nibbles_and_date_are_revision_specific():
    modern = _source()
    dp = edit.set_base_features(modern, digital_interface=5, model_year=2245)
    assert dp.raw == _expected(modern, {16: b"\xff\xff", 20: b"\xa5"})
    assert dp.base.features.video_input.interface == "DisplayPort"
    assert dp.base.features.model_year == 2245 and dp.base.features.manufacture_year is None
    _refuse(dp, edit.set_base_features, "manufacture year", manufacture_week=54)
    dated = edit.set_base_features(dp, manufacture_week=54, manufacture_year=2006)
    assert dated.raw == _expected(dp, {16: b"\x36\x10"})
    old = _source(3)
    dfp = edit.set_base_features(old, dfp_compatible=True, manufacture_week=53)
    assert dfp.raw == _expected(old, {16: b"\x35", 20: b"\x81"})
    assert dfp.base.features.video_input.dfp_compatible is True
    assert edit.set_base_features(dfp, dfp_compatible=False, manufacture_week=1).raw == old.raw


def test_relabelled_edid_does_not_decode_or_edit_the_dfp_bit():
    source = parse_edid(_expected(_source(3), {18: bytes.fromhex("02 03 81")}))
    assert source.base.features.video_input.dfp_compatible is None
    _refuse(source, edit.set_base_features, "DFP compatibility", dfp_compatible=False)
    with pytest.raises(ValueError, match="Unsupported EDID version"):
        validate_export(source.raw, source.raw)


@pytest.mark.parametrize("revision,change,reason", [
    (3, dict(manufacture_week=54), "manufacture_week"),
    (3, dict(continuous_frequency=True), "EDID 1.4"),
    (3, dict(preferred_timing_native=True), "EDID 1.4"),
    (3, dict(aspect_ratio=1.5), "aspect-only"),
    (4, dict(model_year=2005), "model_year"),
    (4, dict(dfp_compatible=True), "DFP compatibility"),
    (4, dict(default_gtf=True), "continuous frequency"),
    (4, dict(digital_interface=6), "digital_interface"),
    (2, dict(gamma_unspecified=True), "clearing gamma"),
    (4, dict(gamma=2.201), "steps"),
    (4, dict(gamma=2.2, gamma_unspecified=True), "cannot be set together"),
    (4, dict(aspect_ratio=1.5, screen_height_cm=10), "aspect-only"),
])
def test_failed_feature_edit_keeps_prior_draft(revision, change, reason):
    draft = edit.set_model_code(_source(revision), 9)
    _refuse(draft, edit.set_base_features, reason, dpms_standby=False, **change)


@pytest.mark.parametrize("revision", [3, 4])
def test_unspecified_gamma_clears_only_srgb_and_requires_transfer_in_14(revision):
    source = _source(revision)
    draft = edit.set_base_features(source, gamma_unspecified=True)
    assert draft.raw == _expected(source, {23: b"\xff\xa2"})
    assert draft.base.features.gamma is None
    validate_draft(draft.raw)
    if revision == 4:
        with pytest.raises(ValueError, match="gamma 0xFF requires transfer"):
            validate_export(source.raw, draft.raw)
    else:
        validate_export(source.raw, draft.raw)
    assert edit.set_base_features(draft, gamma=2.2, srgb_default=True).raw == source.raw


def test_cvt_range_offsets_and_clock_precision_change_independently():
    source = _source()
    empty = edit.remove_display_descriptor(source, 1)
    assert empty.raw == _expected(source, {72: _DUMMY})
    _refuse(empty, edit.set_base_features, "requires a display range", continuous_frequency=True)
    _refuse(empty, edit.set_display_range_limits, "No display range", **_RATES)
    _refuse(empty, edit.set_display_range_limits, "max_pixel_clock_mhz is required", create=True, **_RATES)
    cvt = edit.set_display_range_limits(
        empty, create=True, timing_support=4, formula_data=_CVT, max_pixel_clock_mhz=160.25, **_RATES,
    )
    # 256 kHz uses the +255 offset. 160.25 MHz = 170 MHz minus 39 quarter MHz.
    row = bytes.fromhex("00 00 00 fd 08 18 ff 1e 01 11 04 11 9e 40 10 00 00 3c")
    assert cvt.raw == _expected(empty, {24: b"\xa7", 72: row})
    assert cvt.base.display_range_limits.max_pixel_clock_mhz == 160.25
    changed = edit.set_display_range_limits(cvt, max_v_rate_hz=510, max_h_rate_khz=255)
    assert changed.raw == _expected(cvt, {76: b"\x02", 80: b"\xff"})
    limits = changed.base.display_range_limits
    assert (limits.max_v_rate_hz, limits.max_h_rate_khz) == (510, 255)
    _refuse(changed, edit.set_base_features, "range limits only", continuous_frequency=False)
    _refuse(changed, edit.set_display_range_limits, "multiple of 10", timing_support=1)
    plain = edit.set_display_range_limits(changed, timing_support=1, max_pixel_clock_mhz=170)
    assert plain.raw == _expected(changed, {82: b"\x01\n      "})
    assert edit.set_base_features(plain, continuous_frequency=False).raw == _expected(plain, {24: b"\xa6"})


@pytest.mark.parametrize("revision,fields,reason", [
    (3, dict(timing_support=1), "Unsupported timing_support"),
    (3, dict(max_v_rate_hz=256), "max_v_rate_hz"),
    (4, dict(max_v_rate_hz=511), "max_v_rate_hz"),
    (4, dict(max_h_rate_khz=29), "min_h_rate_khz"),
    (4, dict(timing_support=3), "Unsupported timing_support"),
    (4, dict(timing_support=2), "Supply formula_data"),
    (4, dict(timing_support=2, formula_data=b"\x01" + bytes(6)), "zero reserved byte"),
    (4, dict(timing_support=4, formula_data=_CVT[:-1]), "seven bytes"),
    (4, dict(timing_support=4, formula_data=_CVT[:1] + b"\x06" + _CVT[2:]), "clock precision"),
    (4, dict(timing_support=4, formula_data=_CVT[:-1] + b"\0"), "nonzero preferred"),
    (4, dict(formula_data=_CVT), "seven bytes"),
])
def test_range_refusals_preserve_input_and_decoded_limits(revision, fields, reason):
    _refuse(_source(revision), edit.set_display_range_limits, reason, **fields)


@pytest.mark.parametrize("revision,offset,data,reason", [
    (3, 16, b"\x36", "manufacture week 54"),
    (3, 20, b"\x82", "Reserved EDID 1.3 digital input bits"),
    (4, 20, b"\x0c", "lacks vertical serration"),
    (4, 27, b"\xa2", "chromaticity coordinates differ from sRGB"),
    (4, 108, bytes.fromhex("000000fb00 02f1505478 0000000000 0a2020"), "Reserved white point bits"),
    (4, 108, bytes.fromhex("000000fb00 0201505478 0000000000 0a2000"), "must end in LF"),
    (4, 108, bytes.fromhex("000000f70009") + bytes(12), "Reserved Established Timings III revision"),
])
def test_bad_declaration_survives_inspection_and_is_repairable(revision, offset, data, reason):
    source = _source(revision)
    wire = _expected(source, {offset: data})
    damaged = parse_edid(wire)
    assert edit.serialize(damaged) == wire
    assert any(reason in issue for issue in base_declaration_issues(damaged))
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=reason):
            validate(source.raw, wire)
    validate_export(wire, source.raw)


@pytest.mark.parametrize("offset,data,reason,field,minimum", [
    (77, b"\x4c", "Inverted vertical display range", "min_v_rate_hz", 24),
    (79, b"\x65", "Inverted horizontal display range", "min_h_rate_khz", 30),
])
def test_inverted_range_is_no_evidence_for_an_expanded_operating_range(offset, data, reason, field, minimum):
    source = _source()
    damaged = parse_edid(_expected(source, {offset: data}))
    assert any(reason in issue for issue in base_declaration_issues(damaged))
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=reason):
            validate(source.raw, damaged.raw)
    # Hypothetical repair is an offline draft. Invalid lower bounds cannot establish the real minimum.
    draft = edit.set_display_range_limits(damaged, **{field: minimum})
    assert draft.raw == source.raw
    validate_draft(draft.raw)
    with pytest.raises(ValueError, match=field + " expands"):
        validate_export(damaged.raw, draft.raw)


def test_displayid_sampled_transfer_supports_unspecified_base_gamma():
    # The 0Eh record uses revision 0 and declares a white curve with its final sample implicit.
    section = bytes.fromhex("13 08 02 00 0e 00 05 80 04 00 40 80")
    displayid = _block(b"\x70" + section + bytes([-sum(section) % 256]))
    source = _source(extensions=(displayid,))
    assert source.displayid.eotf.curves == (b"\x00\x40\x80",)
    draft = edit.set_base_features(source, gamma_unspecified=True)
    assert draft.raw == _expected(source, {23: b"\xff\xa2"})
    assert not list(base_declaration_issues(draft))
    validate_export(source.raw, draft.raw)


def test_established_and_standard_lists_preserve_vendor_bits_and_holes():
    source = _source()
    established = edit.set_established_timings(source, ["1152x870@75Hz"])
    assert established.raw == _expected(source, {35: bytes.fromhex("00 00 d5")})
    draft = parse_edid(_expected(established, {40: b"\x81\xc0", 44: b"\0\0", 50: b"\x61\x40"}))
    changed = edit.set_standard_timings(draft, [(256, "16:9", 60), (2288, "16:9", 123)])
    assert changed.raw == _expected(draft, {40: b"\x01\xc0", 50: b"\xff\xff"})
    assert [t.h_active for t in changed.base.standard_timings] == [256, 2288]


@pytest.mark.parametrize("revision,operation,rows,options,reason", [
    (4, edit.set_established_timings, "640x480@60", {}, "list of established"),
    (4, edit.set_established_timings, ["640x480@60", 1], {}, "timing labels"),
    (3, edit.set_established_timings_iii, [1], {}, "requires EDID 1.4"),
    (4, edit.set_established_timings_iii, [True], {}, "DMT codes"),
    (4, edit.set_standard_timings, None, {}, "list of standard"),
    (4, edit.set_standard_timings, [(1280, 60)], {}, "width, aspect ratio"),
    (4, edit.set_standard_timings, [(1281, "16:9", 60)], {}, "steps of 8"),
    (4, edit.set_standard_timings, [], dict(extension_index=1), "requires target"),
    (4, edit.set_standard_timings, [], dict(target="cta"), "additional"),
    (1, edit.set_standard_timings, [], dict(target="additional"), "EDID 1.2"),
    (3, edit.set_cvt_timings, [], {}, "require EDID 1.4"),
    (4, edit.set_cvt_timings, None, {}, "list of CVT"),
    (4, edit.set_cvt_timings, [], dict(extension_index=1), "base or VTB"),
    (4, edit.set_cvt_timings, [(1080, "16:9", 60)], {}, "CVT requires height"),
    (4, edit.set_cvt_timings, [(1079, "16:9", 60, [60], False)], {}, "even height"),
    (4, edit.set_cvt_timings, [(1080, "16:9", 61, [60], False)], {}, "preferred rate"),
    (4, edit.set_cvt_timings, [(1080, "16:9", 60, [60, 61], False)], {}, "supported rates"),
    (4, edit.set_cvt_timings, [(1080, "16:9", 60, [75], False)], {}, "must be supported"),
])
def test_timing_lists_reject_invalid_rows_and_targets_without_clearing(revision, operation, rows, options, reason):
    _refuse(_source(revision), operation, reason, rows, **options)


@pytest.mark.parametrize("tag,operation,reason", [
    (0xF7, edit.set_established_timings_iii, "Established Timings III"),
    (0xF8, edit.set_cvt_timings, "CVT"),
])
def test_unknown_descriptor_revision_cannot_be_silently_erased(tag, operation, reason):
    source = _source(last=bytes([0, 0, 0, tag, 0, 2]) + bytes(12))
    _refuse(source, operation, reason, [])


def test_vtb_standard_priority_prevents_a_partial_base_edit():
    vtb = _block(bytes.fromhex("10 01 00 00 00"))
    base = _source(extensions=(vtb,))
    timings = [(width, "16:9", 60) for width in (640, 800, 1024, 1152, 1280, 1360, 1600, 1920)]
    full = edit.set_standard_timings(base, timings)
    linked = edit.set_standard_timings(full, [(1440, "16:10", 60)], target="vtb")
    assert linked.raw == full.base.raw + _block(bytes.fromhex("10 01 00 00 01 95 00"))
    _refuse(linked, edit.set_standard_timings, "Remove VTB", timings[:-1])
    assert edit.set_standard_timings(linked, [], target="vtb").raw == full.raw


def test_cvt_rate_fallback_applies_only_inside_vtb():
    # Preferred 60 missing, 75 advertised. VTB-EXT selects 75. The base descriptor must warn.
    code = bytes.fromhex("1b 24 24")
    base = _source(last=bytes.fromhex("00 00 00 f8 00 01") + code + bytes(9))
    assert not base.base.cvt_timings
    assert any("preferred CVT refresh rate is not supported" in w for w in base.parse_warnings)
    vtb = _block(bytes.fromhex("10 01 00 01 00") + code)
    source = _source(extensions=(vtb,))
    timing, = source.extension(1).decoded.cvt_timings
    assert (timing.h_active, timing.v_active, timing.preferred_rate) == (1920, 1080, 75)
    assert edit.set_cvt_timings(source, [(1080, "16:9", 60, [], True)]).raw == _expected(
        source, {108: bytes.fromhex("00 00 00 f8 00 01 1b 24 21") + bytes(9)},
    )


@pytest.mark.parametrize("vtb,reason", [
    ("10 01 00 01 00 1b 2c 28", "reserves aspect code 3"),
    ("10 01 00 01 00 00 00 00", "unused timing"),
    ("10 01 00 00 01 01 01", "unused timing"),
])
def test_counted_vtb_data_is_preserved_for_inspection_but_refused_for_output(vtb, reason):
    block = _block(bytes.fromhex(vtb))
    source = _source(extensions=(block,))
    assert source.extension(1).raw == block and reason in source.extension(1).error
    with pytest.raises(ValueError, match=reason):
        validate_draft(source.raw)


@pytest.mark.parametrize("reader,args,reason", [
    (parse_range_limits, (_NAME, 4), "range limits descriptor"),
    (parse_range_limits, (bytes.fromhex("000000fd") + bytes(13), 4), "range limits descriptor"),
    (parse_standard_timing, (b"\x81", 4), "two-byte"),
    (parse_cvt_timing, (b"\x1b\x24",), "three-byte"),
])
def test_truncated_or_mistagged_fields_must_not_decode(reader, args, reason):
    with pytest.raises(ValueError, match=reason):
        reader(*args)


def test_edid_13_block_map_boundaries():
    block_map = _block(b"\xf0" + b"\x02" * 126)
    first = (block_map,) + (_CTA,) * 126
    complete = first + first
    for extensions, issue in (
        ((_block(b"\xf0"),), "map 1 has no following data"),
        (first + (_CTA,), "second block map at block 128"),
        (first + (_block(b"\xf0"),), "map 128 has no following data"),
        (complete + (_CTA,), "at most 254 extension blocks"),
    ):
        document = _source(3, extensions=extensions)
        assert any(issue in message for message in base_declaration_issues(document))
    assert list(base_declaration_issues(_source(3, extensions=complete))) == []
