"""DisplayID chain declarations, independently encoded flags and offline editing."""

import pytest

from edid_wizard._capabilities import cta_420_vics, drm_420_vics
from edid_wizard.diagnostics import _displayid_420_signals, drm_mode_signal, observations
from edid_wizard.editor import edit_document, inspect_document, review_document
from edid_wizard.format import format_displayid
from edid_wizard.layout import checksum_block
from edid_wizard.modifier import (
    add_extension,
    copy_extension,
    edit_record,
    move_extension,
    move_video_mode,
    remove_video_mode,
    set_displayid_adaptive_sync,
    set_displayid_codes,
    set_displayid_compact_timing,
    set_displayid_interface,
    set_displayid_parameters,
    set_displayid_product_identity,
    set_displayid_product_type,
    set_displayid_timing,
    set_video_mode,
)
from edid_wizard.parser import parse_edid
from edid_wizard.parser.displayid import displayid_timing_issue
from edid_wizard.signals import inventory
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_cta_records import _cta
from tests.test_displayid_records import (
    _PRIMARIES,
    _TIMING,
    _UNRELATED,
    _add,
    _did,
    _document,
    _record,
    _section,
    _timing,
)
from tests.test_range_limits import _document as _range_document


def _issues(doc):
    return "\n".join(issue for issue in observations(doc) if "DisplayID" in issue)


def test_lg_tv_use_case_does_not_invent_parameters(lg_g4):
    before = lg_g4.raw
    assert lg_g4.displayid.raw[1:5] == bytes.fromhex("12 79 00 00")
    assert format_displayid(lg_g4)["DID Product Type Name"] == "Extension section"
    assert _issues(lg_g4).count("product type 0") == _issues(lg_g4).count("preferred timing") == 1
    tv = set_displayid_product_type(lg_g4, 4)
    assert format_displayid(tv)["DID Product Type Name"] == "Television receiver"
    assert "product type 0" not in _issues(tv) and "preferred timing" in _issues(tv)
    assert tv.raw[:387] == before[:387] and tv.raw[388:510] == before[388:510]
    marked = set_displayid_timing(tv, 0, preferred=True)
    assert marked.raw[395] == before[395] | 128
    review = review_document(before, marked.raw)
    assert review["valid_export"] and review["can_activate"] and review["can_draft"]
    assert not any("omits its display parameters" in message for message in review["new_warnings"])
    assert "preferred timing" not in _issues(marked)
    assert lg_g4.raw == before


@pytest.mark.parametrize("tag,option,hex_data", [
    (3, 3, "013a00 04 7f07 1701 5780 2b00 3704 2c00 0380 0400"),
    (4, 3, "013a00 0c ef 44 a4 3704 2c 34"),
    (5, 0, "14 ef 3b"),
    (0x11, 0, "00 00 7f07 3704 3b"),
    (0x13, 2, "134402 7f87 3784 175701 2b2c0304"),
])
def test_legacy_preference_is_checked_across_sections(tag, option, hex_data):
    descriptor = bytearray.fromhex(hex_data)
    unmarked = _record(tag, bytes(descriptor))
    first = _section(unmarked, version=0x12, product=3)
    second = _section(unmarked, version=0x12, product=0)
    doc = _document(first, second).with_extension(2)
    assert format_displayid(doc)["DID Product Type Name"] == "Extension section"
    assert "product type 0" not in _issues(doc)
    assert _issues(doc).count("preferred timing") == 1
    descriptor[option] |= 128
    last = _section(_record(tag, bytes(descriptor)), version=0x12, product=0)
    preferred = _document(first, last)
    assert "preferred timing" not in _issues(preferred)
    assert not any("preferred timing" in w for w in review_document(doc.raw, preferred.raw)["warnings"])
    review = review_document(preferred.raw, doc.raw)
    assert sum("preferred timing" in w for w in review["new_warnings"]) == 1


def test_legacy_preference_requires_complete_decoding_and_a_preference_bit():
    unmarked = _record(3, bytes.fromhex("013a00 04") + _TIMING[4:])
    # A nested CTA VIC, a 1.x code and bitmaps do not carry a legacy preference bit.
    for record in (
        _record(0x81, b"\x41\x10"), _record(6, b"\x52", 1),
        _record(7, b"\x08" + bytes(9)), _record(8, b"\x00\x80" + bytes(6)),
    ):
        doc = _did(record, version=0x12)
        assert not doc.displayid.parse_warnings
        assert doc.displayid.enumerated_timings
        assert "preferred timing" not in _issues(doc)
    unsupported = _record(3, _TIMING, 2)
    doc = _did(unmarked, unsupported, version=0x12)
    assert doc.displayid.parse_warnings and "preferred timing" not in _issues(doc)
    first = _section(unmarked, version=0x12)
    other = _section(_record(0x22, _TIMING))
    assert "preferred timing" not in _issues(_document(first, other))
    # A damaged earlier section must not promote a continuation into a base.
    damaged = _document(first[:-1] + b"\x91", _section(unmarked, version=0x12, product=0))
    assert damaged.displayid_index == 2 and damaged.extension(1).error
    assert not any("edid-decode" in warning for warning in observations(damaged))


@pytest.mark.parametrize(("kind", "version"), [("displayid-1", 0x12), ("displayid-2", 0x20)])
def test_new_display_sections_can_be_built_in_steps(kind, version):
    blank = edit_document(_document().raw, [{"type": "add_extension", "params": {"kind": kind}}])
    assert blank.displayid.raw[1] == version
    assert blank.displayid.raw[2] == 121 and blank.displayid.raw[127] == 0x90
    if version == 0x20:
        assert "Type VII detailed timing" in _issues(blank)
        assert "display parameters" in _issues(blank) and "preferred timing" in _issues(blank)
    else:
        assert "product type 0" in _issues(blank) and "preferred timing" not in _issues(blank)
    validate_draft(blank.raw)
    timed = _add(blank, preferred=True)
    assert "preferred timing" not in _issues(timed) and "detailed timing" not in _issues(timed)
    validate_draft(timed.raw)
    fields = (dict(chromaticity=_PRIMARIES) if version == 0x20 else
              dict(aspect_ratio=1.78, color_depth=8, native_color_depth=8))
    complete = set_displayid_parameters(timed, create=True, h_pixel_count=1920, v_pixel_count=1080, **fields)
    validate_draft(complete.raw)
    assert _issues(complete) == (_issues(blank) if version == 0x12 else "")
    identified = set_displayid_product_type(complete, 3)
    assert not _issues(identified)
    assert format_displayid(identified)[
        "DID Primary Use Case" if version == 0x20 else "DID Product Type Name"
    ] == ("Television" if version == 0x20 else "Standalone display")


@pytest.mark.parametrize(("version", "product"), [(0x12, 7), (0x20, 9)])
def test_reserved_product_type_is_visible(version, product):
    doc = _document(_section(version=version, product=product))
    assert "reserved product type" in _issues(doc)
    assert "omits" not in _issues(doc)
    assert "reserved product type" not in _issues(set_displayid_product_type(doc, 1))


def test_requirements_can_span_a_chain_and_survive_reordering_of_records():
    # DisplayID 2.1a §4.2.5 encodes absent native luminance as negative zero.
    params = bytes(21) + b"\0\x80" * 3 + bytes(2)
    first = _section(_record(0x21, params).ljust(121, b"\0"))
    last = _section(_record(0x22, _TIMING).ljust(121, b"\0"), product=0)
    doc = _document(first, last)
    assert not _issues(doc)
    assert format_displayid(doc.with_extension(2))["DID Primary Use Case"] == "Same as first section"
    nested = _record(0x81, b"\xf6\x22\x02" + _TIMING)
    missing = _issues(_document(first, _section(nested, product=0)))
    assert "Type VII detailed timing" in missing and "preferred timing" in missing
    # The CTA timing declares 4:2:0 but cannot replace a native Type VII descriptor.
    assert "without display interface features" in missing


def test_revision_two_bit_seven_never_supplies_preference():
    doc = _did(_record(0x22, _TIMING, 10))
    t, = doc.displayid.timings
    assert t.ycbcr420 and not t.preferred and t.dsc_passthrough
    # The first descriptor already has first priority, without an explicit flag.
    assert "preferred timing" not in _issues(doc)
    fields = format_displayid(doc)
    assert fields["DID Timing 1 YCbCr 4:2:0"] == "True" and "DID Timing 1 Preferred" not in fields
    assert set_displayid_timing(doc, 0, preferred=False).raw == doc.raw
    other = _add(doc, preferred=True)
    assert [r.revision for r in other.displayid.data_blocks] == [10, 0]
    assert "preferred timing" not in _issues(other)
    assert format_displayid(other)["DID Timing 2 Preferred"] == "True"


@pytest.mark.parametrize("tag,flags,payload", [
    (0x22, 2, _TIMING), (0x23, 0x21, b"\x52"), (0x2A, 0, bytes.fromhex("83 7f07 3704 3b")),
])
def test_every_420_encoding_uses_interface_features(tag, flags, payload):
    record = _record(tag, payload, flags)
    doc = _document(_section(record, following=1), _section(product=0))
    assert "without display interface features" in _issues(doc)
    rgb = set_displayid_interface(doc.with_extension(2), create=True, rgb=[8])
    assert "no interface specifies a 4:2:0 color depth" in _issues(rgb)
    high = set_displayid_interface(rgb, ycbcr420=[10], minimum_420_khz=297000)
    assert "below the minimum" in _issues(high)
    low = set_displayid_interface(high, minimum_420_khz=74250)
    assert "4:2:0" not in _issues(low)


def test_preference_and_stereo_on_compact_and_formula_timings():
    for tag, data in ((4, "01 3a 00 ac ef 44 a4 37 04 2c 34"), (0x11, "b0 00 7f07 3704 3b")):
        row = _record(tag, bytes.fromhex(data))
        missing = _issues(_did(row, version=0x13))
        assert "preferred timing" not in missing and "Type I detailed timing" not in missing
        assert "without a stereo" in missing
        companion = _record(0x10, bytes.fromhex("02 00 00"), 1)
        assert "without a stereo" not in _issues(_did(row, companion, version=0x13))


_LEGACY_STEREO_FIELDS = (
    (3, 3, "013a00 84 7f07 1701 5780 2b00 3704 2c00 0380 0400"),
    (4, 3, "013a00 8c ef 44 a4 3704 2c 34"),
    (0x11, 0, "90 00 7f07 3704 3b"),
    (0x13, 13, "134482 7f87 3784 17570127 2c0304"),
    (0x13, 13, "1344c2 7f87 3784 17570127 2c0304 010000"),
)


@pytest.mark.parametrize(("tag", "field", "data"), _LEGACY_STEREO_FIELDS)
def test_legacy_reserved_stereo_is_preserved_without_granting_support(tag, field, data):
    fallback = _record(3, bytes.fromhex("013a00") + _TIMING[3:])
    payload = bytearray.fromhex(data)
    payload[field] |= 0x60
    clean = _did(fallback, version=0x13)
    inherited = _did(fallback, _record(tag, bytes(payload)), version=0x13)
    modes = inventory(inherited)
    modes.require_complete()
    assert list(modes.reserved_stereo) == [modes.modes[1]]
    assert list(modes.supported()) == [modes.modes[0]]
    validate_draft(inherited.raw)
    for check in (validate_export, validate_candidate):
        check(inherited.raw, inherited.raw)
        check(inherited.raw, clean.raw)
        with pytest.raises(ValueError, match="Reserved.*stereo"):
            check(clean.raw, inherited.raw)


@pytest.mark.parametrize("flags,options,feature", [(2, 0x84, "4:2:0"), (10, 0x04, "DSC")])
def test_reserved_type_vii_stereo_cannot_supply_transport_features(flags, options, feature):
    def timing(revision, field):
        return _record(0x22, _TIMING[:3] + bytes([field]) + _TIMING[4:], revision)

    # The valid duplicate already proves the exact signal, but lacks the transport feature.
    inherited = _did(timing(2, 0x04), timing(flags, options | 0x60))
    promoted = _did(timing(flags, options))
    validate_candidate(inherited.raw, inherited.raw)
    validate_export(inherited.raw, promoted.raw)
    with pytest.raises(ValueError, match=feature):
        validate_candidate(inherited.raw, promoted.raw)


@pytest.mark.parametrize(("tag", "field", "data"), _LEGACY_STEREO_FIELDS)
def test_legacy_stereo_methods_are_confined_to_their_displayid_chain(tag, field, data):
    method = _record(0x10, bytes.fromhex("02 00 00"), 1)
    payload = bytearray.fromhex(data)
    mono = _record(tag, bytes(payload))
    payload[field] |= 0x20
    stereo = _record(tag, bytes(payload))
    old = _did(mono, method, version=0x13)
    new = _did(stereo, method, version=0x13)
    validate_export(old.raw, new.raw)
    with pytest.raises(ValueError, match="stereo"):
        validate_candidate(old.raw, new.raw)
    wrong = _document(_section(stereo, version=0x13), _section(_record(0x27, bytes.fromhex("02 00 00"))))
    with pytest.raises(ValueError, match="without a stereo"):
        validate_export(new.raw, wrong.raw)
    continued = _document(_section(stereo, version=0x13, following=1), _section(method, version=0x13, product=0))
    validate_export(new.raw, continued.raw)


def test_image_sizes_compare_like_units_and_skip_absent_base_size():
    params = _record(0x21, bytes.fromhex("58 02 54 01") + bytes(25), 0x80)
    same = _record(0x81, bytes.fromhex("e7 08 10 01 70 17 48 0d"))
    different = _record(0x81, bytes.fromhex("e7 08 10 01 71 17 48 0d"))
    doc = _did(params, same)
    assert "image size" not in _issues(doc)
    assert "CTA native image size" in _issues(_did(params, different))
    base = bytearray(doc.base.raw)
    base[21:23] = bytes([59, 34])
    assert "base EDID size" in _issues(parse_edid(checksum_block(base) + doc.raw[128:]))
    base[21] = 60
    assert "base EDID size" not in _issues(parse_edid(checksum_block(base) + doc.raw[128:]))


def test_native_dimensions_and_duplicate_parameter_records_across_sections():
    params = _record(1, bytes.fromhex("0000 0000 8007 3804 00 ff 4e 77"))
    device = _record(0x0C, bytes.fromhex("0000 7f07 3704") + bytes(7))
    first = _section(params, version=0x13, following=1)
    assert "disagree" not in _issues(_document(first, _section(device, version=0x13, product=0)))
    second = _section(params, device, version=0x13, product=0)
    doc = _document(first, second)
    assert "More than one" in _issues(doc)
    assert "disagree" in _issues(set_displayid_parameters(doc, h_pixel_count=1921))
    partial = _record(1, bytes.fromhex("0000 0000 8007") + bytes(6))
    assert "both horizontal and vertical" in _issues(_did(partial, version=0x13))


@pytest.mark.parametrize("version", [0, 0x14, 0x22, 0x30, 0xFF])
def test_unknown_section_preserves_content_for_inspection_and_draft_only(version):
    doc = _did(_record(0x22, _TIMING), version=version)
    assert doc.displayid.data_blocks[0].payload == _TIMING
    assert not doc.displayid.timings and _issues(doc).count("Unsupported DisplayID section version") == 1
    assert inventory(doc).unresolved
    validate_draft(doc.raw)
    with pytest.raises(ValueError, match="version"):
        set_displayid_product_type(doc, 2)
    with pytest.raises(ValueError, match="version"):
        validate_export(doc.raw, doc.raw)


def test_unsupported_timing_keeps_neighbour_and_its_original_ordinal():
    unknown = _record(0x22, _TIMING, 3)
    good = _record(0x22, _TIMING)
    doc = _did(unknown, good)
    assert doc.displayid.timings[0].record_index == 1 and len(doc.displayid.timings) == 1
    assert _issues(doc).count("Unsupported DisplayID Type VII timing") == 1
    modes = inventory(doc)
    assert modes.unresolved and [mode.record for mode in modes.modes] == [1]
    validate_draft(doc.raw)
    with pytest.raises(ValueError, match="revision"):
        set_displayid_timing(doc, 0, preferred=False)
    assert set_displayid_product_type(doc, 3).displayid.raw[5:28] == unknown


@pytest.mark.parametrize("tag,flags", [(0x22, 0), (0x22, 10), (0x23, 0), (0x23, 0x41), (0x2A, 32)])
def test_cta_transport_has_its_own_revision_constraints(tag, flags):
    assert displayid_timing_issue(tag, flags) is None
    assert displayid_timing_issue(tag, flags, cta=True)


@pytest.mark.parametrize(("version", "tag"), [(0x13, 6), (0x20, 0x23)])
def test_reserved_code_family_cannot_shadow_a_following_cta_list(version, tag):
    # 10h is a known VIC, but selector 11b gives it no defined code family.
    reserved = _record(tag, b"\x10", 0xC1)
    listed = _record(tag, b"\x04", 0x41)
    doc = _did(reserved, listed, version=version)
    codes, = doc.displayid.code_lists
    assert (codes.record_index, codes.family, codes.codes) == (1, "cta", [4])
    modes = inventory(doc)
    assert [(mode.record, mode.code) for mode in modes.modes] == [(1, 4)]
    assert any("flags 0xC1" in reason for reason in modes.unresolved)
    validate_draft(doc.raw)
    with pytest.raises(ValueError, match="flags 0xC1"):
        validate_export(doc.raw, doc.raw)

    revised = set_displayid_codes(doc, [16], family="cta")
    assert revised.displayid.raw == _section(reserved, _record(tag, b"\x10", 0x41), version=version)


def test_native_dmt_two_byte_pairs_and_legacy_entries_stay_distinct():
    doc = _did(_UNRELATED, _record(0x23, bytes.fromhex("b3 00 b3 0f 04 00 d1 c0"), 0x29))
    codes = [0x3A, 0x3B, 4, 0x52]
    assert doc.displayid.code_lists[0].codes == codes and doc.displayid.code_lists[0].wide
    assert [t.code for t in doc.displayid.enumerated_timings] == codes
    assert [m.code for m in inventory(doc).modes] == codes
    assert "zero-padded" in _issues(doc)
    assert set_displayid_codes(doc, codes).raw == doc.raw
    narrow = set_displayid_codes(doc, codes, wide=False)
    assert narrow.displayid.raw == _section(_UNRELATED, _record(0x23, bytes(codes), 0x21))
    wide = set_displayid_codes(narrow, codes, wide=True)
    assert wide.displayid.raw == _section(_UNRELATED, _record(0x23, bytes.fromhex("b3 00 b3 0f 31 40 d1 c0"), 0x29))
    made = set_displayid_codes(_did(), [0x52], create=True, wide=True)
    assert made.displayid.raw == _section(_record(0x23, bytes.fromhex("d1 c0"), 8))
    with pytest.raises(ValueError, match="Standard Timing"):
        set_displayid_codes(made, [0x58])
    with pytest.raises(ValueError, match="2.x DMT"):
        set_displayid_codes(_did(version=0x13), [4], create=True, wide=True)


def test_direct_interlace_edit_uses_full_frame_geometry():
    doc = _did(_record(0x22, _TIMING))
    changed = set_displayid_timing(doc, 0, pixel_clock_khz=74250, interlaced=True, v_sync_width=10)
    assert changed.displayid.data_blocks[0].payload == bytes.fromhex(
        "092201 94 7f07 1701 5780 2b00 3704 2c00 0380 0900"
    )
    assert "60.00 Hz field rate (30.00 frames/s)" in format_displayid(changed)["DID Timing 1"]
    assert "progressive" in _issues(changed)
    with pytest.raises(ValueError, match="must be even"):
        set_displayid_timing(changed, 0, v_active=1079)


@pytest.mark.parametrize("kind,tag,original,result", [
    (2, 4, "013a00 8c ef 44 a4 3704 2c 34", "001d00 9c ef 44 a4 3704 2c 39"),
    (6, 0x13, "134482 7f87 3784 17570127 2c0304", "092281 7f87 3784 17570127 2c0389"),
])
def test_compact_interlace_keeps_full_frame_active_lines(kind, tag, original, result):
    doc = _did(_record(tag, bytes.fromhex(original)), version=0x13)
    updated = set_displayid_compact_timing(doc, kind, 0, pixel_clock_khz=74250, interlaced=True, v_sync_width=10)
    assert updated.displayid.data_blocks[0].payload == bytes.fromhex(result)
    mode, = updated.displayid.enumerated_timings
    assert mode.preferred and mode.interlaced and mode.refresh_rate == 60
    with pytest.raises(ValueError, match="must be even"):
        set_displayid_compact_timing(updated, kind, 0, v_active=1079)


def test_nested_cta_recovers_valid_mode_after_bad_vic_with_its_physical_offset():
    doc = _did(_UNRELATED, _record(0x81, bytes.fromhex("42 00 10")))
    valid, = doc.displayid.enumerated_timings
    assert (valid.code, valid.offset, valid.slot, valid.record_index) == (16, 8 + len(_UNRELATED), 1, 1)
    assert any(f"CTA byte {valid.offset}" in w for w in doc.displayid.parse_warnings)
    modes = inventory(doc)
    assert modes.unresolved and [m.code for m in modes.modes] == [16]


def test_reserved_parameter_values_and_timing_flags_stay_visible_and_repairable():
    params = _record(0x21, bytes(8) + b"\x10" + bytes(18) + b"\x36\xff")
    detailed = _record(0x22, _TIMING[:3] + b"\xef" + _TIMING[4:])
    doc = _did(params, detailed)
    assert doc.displayid.raw == _section(params, detailed)
    issues = _issues(doc)
    for field in ("luminance mode", "native color depth", "display technology", "stereo code", "aspect code"):
        assert "reserved " + field in issues
    with pytest.raises(ValueError, match="luminance mode"):
        set_displayid_parameters(doc, feature_bits=24)
    fixed = set_displayid_parameters(doc, feature_bits=8, technology=2, native_color_depth=10)
    assert fixed.displayid.data_blocks[1].payload == doc.displayid.data_blocks[1].payload
    assert "reserved" not in _issues(set_displayid_timing(fixed, 0, stereo=0, aspect_code=4))


def test_multiple_interfaces_and_nonprintable_model_text_are_inspectable():
    identity = _record(0x20, bytes(11) + b"\x04A\x1b[H")
    doc = _did(identity, _record(0x26, b"\x02" + bytes(8)), _record(0x26, b"\x04" + bytes(8)))
    fields = format_displayid(doc)
    assert "\x1b" not in fields["DID Model"] and r"\x1b" in fields["DID Model"]
    assert "rgb 8" in fields["DID Interface"] and "rgb 10" in fields["DID Interface 2"]


@pytest.mark.parametrize("tag,size,label", [
    (0x2C, 79, "AR/VR head-mounted display"), (0x2D, 20, "AR/VR layer"), (0x2E, 6, "Brightness range"),
])
def test_supplemental_metadata_is_preserved_with_bounded_inspection(tag, size, label):
    short = _record(tag, bytes(size - 1))
    doc = _document(_section(version=0x21, product=7, following=1), _section(short, version=0x21, product=0))
    assert inspect_document(doc)["extensions"][1]["records"][0]["name"] == label
    assert f"expected {size} bytes" in _issues(doc)
    assert ("standalone DisplayID" in _issues(doc)) == (tag in (0x2C, 0x2D))
    assert set_displayid_product_type(doc, 2).extension(2).raw == doc.extension(2).raw
    assert "expected" not in _issues(_did(_record(tag, bytes(size)), version=0x21))
    assert "expected" not in _issues(_did(_record(tag, bytes(size - 1), 3), version=0x21))


def test_mixed_generation_product_and_fixed_area_preservation():
    first = _section(version=0x12, product=0)
    empty = _section(bytes(121))
    last = _section(bytes(121), product=0)
    doc = _document(first, empty, last)
    validate_draft(doc.raw)
    made = set_displayid_product_identity(
        doc.with_extension(2), create=True, manufacturer="01-23-45", product_code=0x1234,
    )
    assert made.displayid.product_identity.model_year is None
    assert "year unspecified" in format_displayid(made)["DID Manufacture Date"]
    assert made.extension(1).raw == first and made.extension(3).raw == last
    assert made.extension(2).raw[2] == 121
    with pytest.raises(ValueError, match="first DisplayID"):
        set_displayid_product_identity(doc.with_extension(3), create=True, manufacturer="01-23-45", product_code=1)
    with pytest.raises(ValueError, match="model year"):
        set_displayid_product_identity(made, week=255)
    assert edit_document(made.raw, []).raw == made.raw
    fixed = _section(_record(0x7E, b"ABC" + bytes(115)))
    assert len(fixed) == 128 and fixed[2] == 121
    remove = {"type": "edit_record", "params": {"index": 1, "action": "remove", "position": 0}}
    assert edit_document(_document(fixed).raw, [remove]).extension(1).raw == empty


@pytest.mark.parametrize("tag,flags,data", [
    (0x27, 0, "01 02"), (0x27, 0x40, "02 00 00 42 10"), (0x27, 0x40, "02 00 00 c1 10"),
    (0x7E, 0, "00 01"), (0x7E, 0, "3a 02 92 00"),
])
def test_stereo_and_vendor_boundaries_preserve_inspection(tag, flags, data):
    raw = bytes.fromhex(data)
    bad = _did(_record(tag, raw, flags))
    assert bad.displayid.data_blocks[0].payload == raw and bad.displayid.parse_warnings
    with pytest.raises(ValueError):
        validate_draft(bad.raw)
    for row in (_record(0x27, bytes.fromhex("02 00 00 41 10"), 0x40),
                _record(0x7E, bytes.fromhex("3a 02 92 00 00"))):
        validate_draft(_did(row).raw)


def test_wrong_version_record_does_not_supply_display_parameters():
    doc = _did(_record(1, bytes(12)), _record(0x22, _TIMING))
    assert "another DisplayID version" in _issues(doc)
    assert "omits its display parameters" in _issues(doc)


# DisplayID 2.1a §2.1 and Table 3-1. Separate 1.2 and 2.0 sections can coexist.
_PARAMS = _record(0x21, bytes.fromhex("0000 0000 8007 3804") + bytes(13) + b"\0\x80" * 3 + bytes(2))
_TYPE_I = _record(3, _timing(12375), 1)  # 1080p50 in 10 kHz units.
_TYPE_VII = _record(0x22, _TIMING)  # 1080p60 in 1 kHz units.
_STATIC = _record(9, bytes.fromhex("000000 2f7500 0f aa 2000 18 90 0a00 60"))  # Up to 300 MHz.


def _fixed(*records, version=0x20, product=2):
    return _section(b"".join(records).ljust(121, b"\0"), version=version, product=product)


def _panel(*sections, clock=14850):
    # No base range can independently authorize a new timing.
    return _range_document(support=None, continuous=False, clock=clock, extensions=sections)


def _remove_row(doc, position):
    return edit_document(doc.raw, [{
        "type": "edit_record", "params": {"index": 1, "action": "remove", "position": position},
    }])


@pytest.mark.parametrize("version, foreign", [
    (0x20, _record(0, b"ABC" + bytes(9))),
    (0x20, _record(0x14, b"abc")),
    (0x20, _record(0x1F, b"abc")),
    (0x20, _record(0x7F, b"ABC")),
    (0x20, _record(0x80, b"abc")),
    (0x12, _record(0x2E, bytes(6))),
    (0x12, _record(0x7E, b"ABC")),
])
def test_foreign_or_reserved_tag_is_diagnosed_and_preserved_only_for_draft(version, foreign):
    records = (_PARAMS, _TYPE_VII) if version == 0x20 else (_TYPE_I,)
    clean = _panel(_fixed(*records, version=version))
    mixed = _panel(_fixed(foreign, *records, version=version))
    reason = "reserved DisplayID tag" if foreign[0] == 0x80 else "another DisplayID version"
    assert any(f"0x{foreign[0]:02x}" in w.lower() and reason in w for w in mixed.displayid.parse_warnings)
    assert edit_document(mixed.raw, []).raw == mixed.raw
    review = review_document(clean.raw, mixed.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError):
            check(mixed.raw, mixed.raw)
    repaired = _remove_row(mixed, 0)
    assert repaired.raw == clean.raw
    validate_export(mixed.raw, repaired.raw)


_ID = bytes.fromhex("3412 01000000 18 19 00")
_TILE = bytes.fromhex("00 10 00 00 7f07 3704 0000000000")
_OUI = bytes.fromhex("01 23 45")
_LEGACY = (_record(0, b"ABC" + _ID), _record(1, bytes.fromhex("0000 0000 8007 3804 00 78 4e 77")),
           _record(0x12, _TILE + b"ABC" + _ID[:6]))
_MODERN = (_record(0x20, _OUI + _ID), _PARAMS, _record(0x28, _TILE + _OUI + _ID[:6]))


@pytest.mark.parametrize("version,records", [(0x12, _LEGACY), (0x20, _MODERN)])
@pytest.mark.parametrize("future_first", [False, True])
def test_future_tile_revision_still_occupies_the_section_slot(version, records, future_first):
    identity, params, tile = records
    future = _record(tile[0], tile[3:], 1)
    rows = (future, tile) if future_first else (tile, future)
    original = _panel(_fixed(identity, params, tile, version=version)).raw
    duplicate = _panel(_fixed(identity, params, *rows, version=version)).raw
    validate_draft(duplicate, edited_from=original)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="Duplicate DisplayID tile topology"):
            check(original, duplicate)
    for origin in (None, duplicate):
        with pytest.raises(ValueError, match="Duplicate DisplayID tile topology"):
            validate_draft(duplicate, edited_from=origin)


_RB3_120 = _record(0x2A, bytes.fromhex("03 7f07 3704 77"))
_BAND = bytes.fromhex("10 00 30 77 00 00")


@pytest.mark.parametrize("extra", range(1, 8))
def test_adaptive_sync_rejects_stripping_suffix_from_retained_band(extra):
    extended = _record(0x2B, _BAND + b"\xa5" * extra, extra << 4)
    source = _panel(_fixed(extended, _RB3_120))
    stripped = _panel(_fixed(_record(0x2B, _BAND), _RB3_120))
    validate_draft(stripped.raw)
    narrowed = set_displayid_adaptive_sync(source, 0, min_hz=49)
    assert narrowed.displayid.adaptive_sync[0].extra == b"\xa5" * extra
    for check in (validate_export, validate_candidate):
        check(source.raw, narrowed.raw)
        check(source.raw, _panel(_fixed(_RB3_120)).raw)
        with pytest.raises(ValueError, match="Adaptive-Sync trailing bytes"):
            check(source.raw, stripped.raw)
    # A different six-byte range can still be authored after removing the old one.
    other = _record(0x2B, bytes.fromhex("10 00 31 77 00 00"))
    validate_export(source.raw, _panel(_fixed(other, _RB3_120)).raw)


@pytest.mark.parametrize("byte,mask", [(0, 0x40), (0, 0x80), (4, 0x04), (4, 0x80)])
def test_adaptive_sync_reserved_bit_repair_cannot_discard_suffix(byte, mask):
    dirty = bytearray(_BAND)
    dirty[byte] |= mask
    extended = _record(0x2B, bytes(dirty) + b"\xa5", 0x10)
    repaired = _record(0x2B, _BAND + b"\xa5", 0x10)
    plain = _record(0x2B, _BAND)
    original = _panel(_fixed(extended, _RB3_120)).raw
    clean = _panel(_fixed(repaired, _RB3_120)).raw
    bare = _panel(_fixed(plain, _RB3_120)).raw
    # An inherited bare copy can remain, but cannot stand in for the extended copy.
    mixed = _panel(_fixed(extended, plain, _RB3_120)).raw
    repeated = _panel(_fixed(_record(0x2B, _BAND * 2), _RB3_120)).raw
    for check in (validate_export, validate_candidate):
        check(original, clean)
        check(mixed, bare)
        with pytest.raises(ValueError, match="Reserved DisplayID adaptive sync"):
            check(clean, original)
        with pytest.raises(ValueError, match="Adaptive-Sync trailing bytes"):
            check(original, bare)
        with pytest.raises(ValueError, match="Adaptive-Sync trailing bytes"):
            check(mixed, repeated)


def test_adaptive_sync_mixed_strides_match_by_content_and_count():
    # Inherited blocks can already have the same base descriptor at both strides.
    plain = _record(0x2B, _BAND)
    extended = _record(0x2B, _BAND + b"\xa5", 0x10)
    source = _panel(_fixed(extended, plain, _RB3_120)).raw
    for check in (validate_export, validate_candidate):
        check(source, _panel(_fixed(plain, extended, _RB3_120)).raw)
        check(source, _panel(_fixed(plain, _RB3_120)).raw)
        repeated = _panel(_fixed(_record(0x2B, _BAND * 2), _RB3_120)).raw
        with pytest.raises(ValueError, match="Adaptive-Sync trailing bytes"):
            check(source, repeated)


def test_adaptive_sync_edits_cannot_reuse_one_tail_to_cover_two_stripped_bands():
    other = bytes.fromhex("10 00 31 77 00 00")
    narrowed = bytes.fromhex("10 00 32 77 00 00")
    separate = bytes.fromhex("10 00 33 77 00 00")
    extended = _record(0x2B, _BAND + b"\xa5" + other + b"\xa5", 0x10)
    source = _panel(_fixed(extended, _record(0x2B, separate), _RB3_120)).raw
    revised = _record(0x2B, narrowed + b"\xa5", 0x10)
    # One retained suffix can account for one edited band plus an independent addition.
    validate_export(source, _panel(_fixed(revised, _record(0x2B, _BAND + separate), _RB3_120)).raw)
    with pytest.raises(ValueError, match="Adaptive-Sync trailing bytes"):
        validate_export(source, _panel(_fixed(revised, _record(0x2B, _BAND + other), _RB3_120)).raw)


@pytest.mark.parametrize("check", [validate_export, validate_candidate])
@pytest.mark.parametrize("operation", ["move-section", "move-row", "copy", "copy-again"])
def test_product_identification_must_lead_the_2x_chain(check, operation):
    legacy = _fixed(_LEGACY[0], version=0x12)
    source = _panel(legacy, _fixed(_MODERN[0], _PARAMS, _TYPE_VII), _fixed(product=0))
    if operation == "move-section":
        bad = move_extension(source, 2, 3)
    elif operation == "move-row":
        bad = edit_record(source, 2, "move", position=0, destination=1)
    else:
        if operation == "copy-again":
            source = add_extension(source, copy_from=2)
        bad = add_extension(source, copy_from=2)
    assert bad.extension(1).raw == legacy
    validate_draft(bad.raw)
    check(bad.raw, set_displayid_product_type(bad.with_extension(2), 3).raw)
    check(bad.raw, source.raw)
    with pytest.raises(ValueError, match="product identification"):
        check(source.raw, bad.raw)


@pytest.mark.parametrize("check", [validate_export, validate_candidate])
@pytest.mark.parametrize("dependent,reason", [
    (_record(0x7E, _OUI), "non-VESA vendor"), (_MODERN[2], "tiled DisplayID"),
    (_record(0x28, _MODERN[2][3:], 1), "tiled DisplayID"),
], ids=["vendor", "tile", "future-tile"])
def test_continuation_requires_a_local_2x_product_identification(check, dependent, reason):
    legacy = _fixed(_LEGACY[0], version=0x12)
    source = _panel(legacy, _fixed(_MODERN[0], _PARAMS, _TYPE_VII), _fixed(dependent, product=0))
    absent = edit_record(source, 2, "remove", position=0)
    validate_draft(absent.raw)
    check(absent.raw, edit_record(absent, 3, "remove", position=0).raw)
    with pytest.raises(ValueError, match=reason):
        check(source.raw, absent.raw)


def test_inherited_missing_product_identification_can_be_repaired_offline():
    vendor = _record(0x7E, _OUI)
    source = _panel(_fixed(_PARAMS, _TYPE_VII), _fixed(vendor, vendor, product=0))
    fixed = set_displayid_product_identity(source, create=True, manufacturer="01-23-45", product_code=0x1234)
    assert "non-VESA vendor" in _issues(source) and "non-VESA vendor" not in _issues(fixed)
    validate_export(source.raw, fixed.raw)
    with pytest.raises(ValueError, match="DisplayID product"):
        validate_candidate(source.raw, fixed.raw)


def test_legacy_product_identification_remains_optional_with_separate_2x_sections():
    source = _panel(_fixed(*_LEGACY, _TYPE_I, version=0x12), _fixed(_MODERN[0], _PARAMS, _TYPE_VII))
    removed = _remove_row(source, 0)
    validate_export(source.raw, removed.raw)
    validate_candidate(source.raw, removed.raw)


@pytest.mark.parametrize("version", [0x12, 0x20])
@pytest.mark.parametrize("flags", [1, 0x80], ids=["future-revision", "reserved-bit"])
def test_unknown_cta_collection_header_is_visible_but_cannot_be_authored(version, flags):
    payload = bytes.fromhex("41 10")
    known = _panel(_fixed(_record(0x81, payload), version=version))
    opaque = edit_record(known, 1, "replace", position=0, wire=_record(0x81, payload, flags))
    # DRM still sees the VIC. Suppressing it here could conceal a delivery risk.
    assert opaque.displayid.nested_cta_records[0].payload == b"\x10"
    modes = inventory(opaque)
    vic, = (mode for mode in modes.modes if mode.block == 1 and mode.code == 16)
    assert vic.signal.width == 1920 and drm_mode_signal(opaque, vic) == vic.signal
    assert vic in modes.misplaced and vic not in modes.supported()
    validate_draft(opaque.raw)
    for check in (validate_export, validate_candidate):
        check(opaque.raw, opaque.raw)
        check(opaque.raw, known.raw)
        with pytest.raises(ValueError, match="CTA collection header"):
            check(known.raw, opaque.raw)
    with pytest.raises(ValueError, match="CTA collection header"):
        set_video_mode(opaque.with_cta_collection(1, 0), 0, vic=4)
    with pytest.raises(ValueError, match="CTA collection header"):
        edit_record(opaque, 1, "remove", collection_index=0, position=0)


def test_known_cta_header_inside_unsupported_displayid_section_is_not_editable():
    source = _panel(_fixed(_record(0x81, bytes.fromhex("41 10")), version=0x22))
    with pytest.raises(ValueError, match="Unsupported DisplayID section version"):
        set_video_mode(source.with_cta_collection(1, 0), 0, vic=4)


def test_unknown_cta_collection_only_allows_inherited_bytes_or_repair():
    record = _record(0x81, bytes.fromhex("41 10"), 1)
    source = _panel(_fixed(record))
    sibling = set_displayid_product_type(source, 3)
    assert sibling.extension(1).raw == _fixed(record, product=3)
    validate_candidate(source.raw, sibling.raw)
    changed = edit_record(source, 1, "replace", position=0, wire=_record(0x81, bytes.fromhex("41 04"), 1))
    copied = edit_record(source, 1, "copy", position=0)
    moved = _panel(_fixed(record, version=0x12))
    removed = edit_record(source, 1, "remove", position=0)
    for check in (validate_export, validate_candidate):
        check(source.raw, removed.raw)
    for modified in (changed, copied, moved):
        validate_draft(modified.raw)
        for check in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match="CTA collection header"):
                check(source.raw, modified.raw)


def test_indirect_video_edits_cannot_rewrite_or_remove_a_future_cta_collection():
    # Moving VIC 16 would change the map. Removing it would delete the entire child.
    source = _panel(_cta("42 10 04"), _fixed(_record(0x81, bytes.fromhex("e2 0f 01"), 1)))
    with pytest.raises(ValueError, match="CTA collection header"):
        move_video_mode(source.with_extension(1), 0, 1)
    with pytest.raises(ValueError, match="CTA collection header"):
        remove_video_mode(source.with_extension(1), 16)
    unchanged = remove_video_mode(source.with_extension(1), 4)
    assert unchanged.extension(2).raw == source.extension(2).raw


def test_pasted_vendor_record_cannot_rely_on_the_donor_product_identification():
    vendor = _record(0x7E, _OUI)
    donor = _panel(_fixed(_MODERN[0], _PARAMS, _TYPE_VII, vendor))
    local = _panel(_fixed(_PARAMS, _TYPE_VII))
    pasted = copy_extension(local, donor.raw, 1, index=1)
    assert pasted.extension(1).decoded.product_identity is None
    validate_draft(pasted.raw)
    with pytest.raises(ValueError, match="non-VESA vendor"):
        validate_export(local.raw, pasted.raw)
    repaired = edit_record(pasted, 1, "remove", position=2)
    assert repaired.raw == local.raw
    validate_export(pasted.raw, repaired.raw)


def test_vesa_organization_block_does_not_require_a_product_identification():
    vesa = _record(0x7E, bytes.fromhex("3a 02 92 00 00"))
    source = _panel(_fixed(_MODERN[0], _PARAMS, _TYPE_VII), _fixed(vesa, product=0))
    removed = _remove_row(source, 0)
    validate_export(source.raw, removed.raw)
    validate_candidate(source.raw, removed.raw)


@pytest.mark.parametrize("version, native, other, timing", [
    (0x12, _LEGACY, _MODERN, _TYPE_I), (0x20, _MODERN, _LEGACY, _TYPE_VII),
], ids=["1.2", "2.0"])
@pytest.mark.parametrize("row", [0, 1, 2], ids=["identity", "parameters", "tile"])
@pytest.mark.parametrize("after", [False, True], ids=["foreign-first", "native-first"])
def test_native_summary_survives_foreign_sibling_and_repair(version, native, other, timing, row, after):
    clean = _panel(_fixed(*native, timing, version=version))
    pos = row + int(after)
    mixed = _panel(_fixed(*native[:pos], other[row], *native[pos:], timing, version=version))
    vendor = "ABC" if version == 0x12 else "01-23-45"
    assert mixed.displayid.product_identity.manufacturer == vendor
    assert mixed.displayid.tiled_topology.manufacturer == vendor
    assert mixed.displayid.display_params.gamma == (2.2 if version == 0x12 else 1.0)
    assert "duplicate" not in _issues(mixed).lower()
    repaired = _remove_row(mixed, pos)
    assert repaired.raw == clean.raw
    validate_export(mixed.raw, repaired.raw)


@pytest.mark.parametrize("row", [0, 1, 2], ids=["identity", "parameters", "tile"])
def test_native_duplicate_is_rejected_even_in_a_repair_source(row):
    records = _MODERN if row == 2 else _MODERN[:2]
    clean = _panel(_fixed(*records, _TYPE_VII))
    duplicate = _panel(_fixed(*records, _MODERN[row], _TYPE_VII))
    with pytest.raises(ValueError, match="Duplicate DisplayID"):
        validate_draft(duplicate.raw)
    for before, after in ((clean, duplicate), (duplicate, clean)):
        with pytest.raises(ValueError, match="Duplicate DisplayID"):
            validate_export(before.raw, after.raw)


@pytest.mark.parametrize("version, foreign, valid, clock", [
    (0x20, _TYPE_I, (_PARAMS, _TYPE_VII), 12375),
    (0x12, _TYPE_VII, (_TYPE_I,), 14850),
])
def test_drm_reads_foreign_timing_but_it_cannot_authorize_a_base_dtd(version, foreign, valid, clock):
    doc = _panel(_fixed(foreign, *valid, version=version), clock=7425)
    modes = inventory(doc)
    wrong, sibling = [m for m in modes.modes if m.block == 1]
    assert (wrong.record, sibling.record) == (0, len(valid))
    projected = drm_mode_signal(doc, wrong)
    assert projected is not None and projected.pixel_clock_khz == clock * 10
    assert [m for m in modes.supported() if m.block == 1] == [sibling]
    with pytest.raises(ValueError):
        validate_candidate(doc.raw, _panel(clock=clock).raw)


def test_legacy_range_in_20_continuation_cannot_authorize_a_faster_repair():
    first = _fixed(_PARAMS, _TYPE_VII)
    mixed = _panel(first, _fixed(_STATIC, product=0))
    validate_draft(mixed.raw)
    with pytest.raises(ValueError):
        validate_export(mixed.raw, mixed.raw)
    validate_export(mixed.raw, _panel(first).raw)
    with pytest.raises(ValueError):
        validate_candidate(mixed.raw, _panel(first, clock=29700).raw)


def test_separate_12_and_20_sections_keep_both_timings_and_the_legacy_range():
    sections = (_fixed(_TYPE_I, _STATIC, version=0x12), _fixed(_PARAMS, _TYPE_VII))
    doc = _panel(*sections)
    assert [(m.block, m.signal.pixel_clock_khz) for m in inventory(doc).supported() if m.block] == [
        (1, 123750), (2, 148500),
    ]
    for check in (validate_export, validate_candidate):
        check(doc.raw, _panel(*sections, clock=30000).raw)
        with pytest.raises(ValueError, match="outside DisplayID timing ranges"):
            check(doc.raw, _panel(*sections, clock=30001).raw)


def test_moving_interface_to_correct_section_repairs_file_without_proving_input_depth():
    interface = _record(0x26, b"\x07" + bytes(8))  # 6, 8 and 10 bits per channel.
    mixed = _panel(_fixed(_TYPE_I, interface, version=0x12), _fixed(_PARAMS, _TYPE_VII))
    fixed = _panel(_fixed(_TYPE_I, version=0x12), _fixed(_PARAMS, _TYPE_VII, interface))
    validate_export(mixed.raw, fixed.raw)
    validate_candidate(fixed.raw, fixed.raw)
    with pytest.raises(ValueError):
        validate_candidate(mixed.raw, fixed.raw)


def test_nested_cta_420_only_vic_requires_interface_on_2x_displays():
    nested = _record(0x81, bytes.fromhex("e2 0e 61"))  # VIC 97
    display = _fixed(_PARAMS, _TYPE_VII, nested)
    warning = "without display interface features"
    assert _issues(_panel(display)).count(warning) == 1
    interface = _record(0x26, bytes.fromhex("02 00 00 02 00 00 00 00 00"))
    assert warning not in _issues(_panel(display, _fixed(interface, product=0)))
    assert warning not in _issues(_panel(_fixed(nested, product=1)))
    assert warning not in _issues(_panel(_fixed(nested, version=0x12)))
    reserved = _record(0x81, bytes.fromhex("e2 0e 00"))
    assert warning not in _issues(_panel(_fixed(_PARAMS, _TYPE_VII, reserved)))


@pytest.mark.parametrize("nested", [False, True], ids=["physical", "split"])
def test_physical_cta_420_map_must_link_to_a_timing(nested):
    # The second map bit selects VIC 97 even across the collection boundary.
    def panel(mask):
        child = (_record(0x81, bytes.fromhex("41 61")),) if nested else ()
        video = "41 10" if nested else "42 10 61"
        return _panel(_cta(f"{video} e2 0f {mask:02x}"), _fixed(_PARAMS, _TYPE_VII, *child))

    warning = "without display interface features"
    assert warning in _issues(panel(2))
    assert warning not in _issues(panel(4))  # No third SVD.


def test_vendor_claim_in_an_unknown_collection_cannot_establish_activation_support():
    def panel(flags):
        child = _record(0x81, bytes.fromhex("e5 01 8b 84 90 79"), flags)
        return _panel(_fixed(_PARAMS, _TYPE_VII, child)).raw

    opaque, repaired = panel(1), panel(0)
    validate_candidate(opaque, opaque)
    validate_candidate(repaired, repaired)
    validate_export(opaque, repaired)
    with pytest.raises(ValueError, match="changed vendor-specific"):
        validate_candidate(opaque, repaired)


def test_unsupported_cta_collection_keeps_420_only_vic_visible_without_restricting_native_timings():
    def panel(flags, *records):
        child = _record(0x81, bytes.fromhex("e2 0e 61"), flags)
        return _panel(_fixed(_PARAMS, *records, child))

    opaque = panel(1, _TYPE_VII)
    vic, = (m for m in inventory(opaque).modes if m.code == 97)
    assert drm_mode_signal(opaque, vic) == vic.signal
    assert not cta_420_vics(opaque)
    assert "without display interface features" not in _issues(opaque)

    # Only the supported wrapper restricts native 1080p60 to a set containing just VIC 97.
    timing = _record(0x22, _TIMING, 2)
    interface = _record(0x26, bytes.fromhex("02 00 00 02 00 00 00 00 00"))
    warning = "outside the restricted CTA timing set"
    assert warning not in _issues(panel(1, timing, interface))
    assert warning in _issues(panel(0, timing, interface))


@pytest.mark.parametrize("mapping", ["e2 0f 01", "e1 0f"], ids=["indexed", "all"])
def test_repairing_unsupported_cta_map_cannot_prove_420_support(mapping):
    def panel(flags):
        child = _record(0x81, bytes.fromhex(mapping), flags)
        return _panel(_cta("41 61"), _fixed(_PARAMS, _TYPE_VII, child))

    opaque, repaired = panel(1), panel(0)
    assert drm_420_vics(opaque) == drm_420_vics(repaired) == {97}
    assert not cta_420_vics(opaque)
    assert cta_420_vics(repaired) == {97}
    warning = "without display interface features"
    assert warning not in _issues(opaque)
    assert warning in _issues(repaired)
    validate_candidate(opaque.raw, opaque.raw)
    validate_candidate(repaired.raw, repaired.raw)
    validate_export(opaque.raw, repaired.raw)
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(opaque.raw, repaired.raw)


@pytest.mark.parametrize("mask,linux,verified", [(1, {16}, set()), (2, {97}, {97}), (3, {16, 97}, {97})])
def test_unsupported_cta_video_entry_keeps_its_map_position(mask, linux, verified):
    # The reserved header bit affects VIC 16 only. VIC 97 still owns the second bit.
    first = _record(0x81, bytes.fromhex("41 10"), 0x80)
    second = _record(0x81, bytes.fromhex("41 61"))
    doc = _panel(_cta(f"e2 0f {mask:02x}"), _fixed(_PARAMS, _TYPE_VII, first, second))
    assert drm_420_vics(doc) == linux
    assert cta_420_vics(doc) == verified
    assert ("without display interface features" in _issues(doc)) is bool(verified)


def _continued_420_panel(*timings):
    # A native Type VII timing and its interface can live in separate sections.
    first = _section((_PARAMS + b"".join(timings)).ljust(121, b"\0"), following=1)
    # RGB 8 bpc, 4:2:0 10 bpc, minimum 74.25 MHz.
    interface = _record(0x26, bytes.fromhex("02 00 00 02 01 00 00 00 00"))
    return _panel(first, _fixed(interface, product=0))


@pytest.mark.parametrize("change", [
    pytest.param({"minimum_420_khz": 297000}, id="higher-minimum"),
    # The depth and its dependent threshold must be cleared together.
    pytest.param({"ycbcr420": [], "minimum_420_khz": 0}, id="no-depth"),
])
def test_retained_native_420_timing_requires_compatible_continuation(change):
    original = _continued_420_panel(_record(0x22, _timing(74250), 2))
    mode, = (m for m in inventory(original).supported() if m.block == 1)
    assert mode.ycbcr420 and mode.signal.pixel_clock_khz == 74250
    validate_candidate(original.raw, original.raw)
    changed = edit_document(original.raw, [
        {"type": "set_displayid_interface", "extension": 2, "params": change},
    ])
    assert changed.raw[:256] == original.raw[:256] and changed.raw[256:] != original.raw[256:]
    validate_draft(changed.raw)
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(original.raw, changed.raw)
    review = review_document(original.raw, changed.raw)
    assert review["can_draft"] and not review["can_activate"]
    assert any("4:2:0" in error for error in review["activation_errors"])


def test_native_420_minimum_is_inclusive_and_does_not_limit_rgb_neighbor():
    # In revision 0 bit 7 means preferred. Only the revision 2 timing claims 4:2:0.
    original = _continued_420_panel(_record(0x22, _timing(74250)), _record(0x22, _TIMING, 2))
    changed = set_displayid_interface(original.with_extension(2), minimum_420_khz=148500)
    assert [(m.signal.pixel_clock_khz, m.ycbcr420) for m in inventory(changed).supported() if m.block == 1] == [
        (74250, False), (148500, True),
    ]
    validate_export(original.raw, changed.raw)
    validate_candidate(original.raw, changed.raw)


@pytest.mark.parametrize("fractional", [False, True])
def test_type_x_420_floor_includes_the_fractional_companion(fractional):
    # 1800x1280 RB2 at 60 Hz has totals 1880 x 1317. The 1000/1001
    # companion falls below 148.5 MHz while the nominal mode clears it.
    flags = 0x92 if fractional else 0x82
    timing = _record(0x2A, bytes([flags]) + bytes.fromhex("07 07 ff 04 3b"))
    original = _continued_420_panel(_TYPE_VII, timing)
    changed = set_displayid_interface(original.with_extension(2), minimum_420_khz=148500)
    clocks = [s.pixel_clock_khz for m in inventory(changed).supported() if m.ycbcr420 for s in m.signals()]
    assert clocks == ([148557, 148409] if fractional else [148557])
    result = review_document(original.raw, changed.raw)
    assert result["can_draft"] and result["valid_export"]
    assert result["can_activate"] is (not fractional)
    assert ("below the minimum interface pixel rate" in _issues(changed)) is fractional
    validate_candidate(changed.raw, changed.raw)
    if fractional:
        with pytest.raises(ValueError, match="4:2:0"):
            validate_candidate(original.raw, changed.raw)
    else:
        validate_candidate(original.raw, changed.raw)


@pytest.mark.parametrize("embedded", [False, True], ids=["physical", "embedded"])
@pytest.mark.parametrize("tag", [0x23, 0x22], ids=["type-viii", "type-vii"])
def test_native_420_requires_its_own_restricted_cta_timing(tag, embedded):
    # DisplayID 2.1a Table 4-26 and section 4.5.2. A zero floor does not
    # override a CTA restriction. VIC 16 and VIC 31 both run at 148.5 MHz.
    interface = _record(0x26, bytes.fromhex("02 00 00 02 00 00 00 00 00"))

    def panel(mask, *, explicit=True):
        if tag == 0x23:
            timings = (_TYPE_VII, _record(tag, b"\x10", 0x61 if explicit else 0x41))
        else:
            # The same 1080p60 signal as VIC 16, without an enumerated code.
            timing = _TIMING if explicit else _TIMING[:3] + b"\x04" + _TIMING[4:]
            timings = (_record(tag, timing, 2),)
        cta = f"42 10 1f e2 0f {mask:02x}"
        if embedded:
            return _panel(_fixed(_PARAMS, *timings, interface, _record(0x81, bytes.fromhex(cta))))
        return _panel(_cta(cta), _fixed(_PARAMS, *timings, interface))

    original = panel(3)
    mode, = (m for m in inventory(original).supported() if m.ycbcr420)
    assert mode.signal.pixel_clock_khz == 148500 and mode.signal.hz == 60
    validate_candidate(original.raw, panel(1).raw)  # Only the unrelated VIC 31 loses permission.

    conflict = panel(2)
    validate_draft(conflict.raw)
    validate_export(original.raw, conflict.raw)
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(original.raw, conflict.raw)
    review = review_document(original.raw, conflict.raw)
    assert review["can_draft"] and review["valid_export"] and not review["can_activate"]

    # Keep an inherited contradiction during an unrelated edit, or repair
    # it by dropping the explicit claim without restoring CTA permission.
    validate_candidate(conflict.raw, set_displayid_product_type(conflict, 3).raw)
    validate_candidate(conflict.raw, panel(2, explicit=False).raw)


@pytest.mark.parametrize("clock", [54000, 54054])
def test_native_420_map_covers_vic12_long_front_porch_at_both_clocks(clock):
    # VIC 12 permits 2880x240 with either 262 or 263 lines. At 263 the vertical
    # front porch grows from 4 to 5. Resolve an embedded map over physical SVDs.
    def panel(mask, porch=5):
        payload = ((clock - 1).to_bytes(3, "little") + bytes.fromhex("82 3f0b 2702 4b00 f700 ef00 1600")
                   + bytes([porch - 1, 0, 2, 0]))
        interface = _record(0x26, bytes.fromhex("02 00 00 02 00 00 00 00 00"))
        mapping = _record(0x81, bytes([0xE2, 0x0F, mask]))
        return _panel(_cta("42 0c 10"), _fixed(_PARAMS, _TYPE_VII, _record(0x22, payload, 2), interface, mapping))

    original = panel(3)
    mode, = (m for m in inventory(original).supported() if m.ycbcr420)
    assert (mode.signal.h_total, mode.signal.v_total, mode.signal.sync) == (3432, 263, (76, 248, 5, 3, 0, 0))
    warning = "outside the restricted CTA timing set"
    assert warning not in _issues(original)
    assert warning in _issues(panel(3, porch=4))  # A longer frame alone is insufficient.
    validate_candidate(original.raw, panel(1).raw)
    conflict = panel(2)
    assert warning in _issues(conflict)
    validate_export(original.raw, conflict.raw)
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(original.raw, conflict.raw)


@pytest.mark.parametrize("flags,code,clocks", [
    pytest.param(0x61, 16, (148500, 148352), id="cta-60"),
    pytest.param(0x61, 31, (148500,), id="cta-50"),
    pytest.param(0xA1, 1, (297000, 296703), id="hdmi-30"),
    pytest.param(0xA1, 2, (297000,), id="hdmi-25"),
    pytest.param(0x21, 0x52, (148500,), id="dmt-60"),
])
def test_type_viii_420_floor_uses_the_declared_code_family(flags, code, clocks):
    # Table 4-19 selects the family. CTA's OVT calculator assigns both rates
    # to VIC 16 and VIC 95 (HDMI VIC 1). DMT 52h names just the 60 Hz signal.
    original = _continued_420_panel(_TYPE_VII, _record(0x23, bytes([code]), flags))
    mode, = (m for m in inventory(original).supported() if m.ycbcr420)
    assert tuple(s.pixel_clock_khz for s in _displayid_420_signals(original, mode)) == clocks
    changed = set_displayid_interface(original.with_extension(2), minimum_420_khz=clocks[0])
    validate_candidate(original.raw, original.raw)
    validate_export(original.raw, changed.raw)
    review = review_document(original.raw, changed.raw)
    below = min(clocks) < clocks[0]
    assert review["can_draft"] and review["valid_export"] and review["can_activate"] is (not below)
    assert any("below the minimum interface pixel rate" in w for w in review["new_warnings"]) is below
    if below:
        with pytest.raises(ValueError, match="4:2:0"):
            validate_candidate(original.raw, changed.raw)
        validate_candidate(changed.raw, changed.raw)
    else:
        validate_candidate(original.raw, changed.raw)


def test_type_viii_420_matching_nominal_clock_does_not_prove_the_fractional_rate():
    dmt = _continued_420_panel(_TYPE_VII, _record(0x23, b"\x52", 0x21))
    cta = _continued_420_panel(_TYPE_VII, _record(0x23, b"\x10", 0x61))
    validate_export(dmt.raw, cta.raw)
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(dmt.raw, cta.raw)
    validate_candidate(cta.raw, dmt.raw)
