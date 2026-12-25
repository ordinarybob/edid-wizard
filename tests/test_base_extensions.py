"""E-EDID A2 and VTB-EXT A examples with independent wire expectations."""

import pytest

from edid_wizard.diagnostics import drm_mode_projections, drm_mode_signal, observations
from edid_wizard.editor import inspect_document
from edid_wizard.layout import checksum_block, cta_descriptors, cta_records, vtb_sections
from edid_wizard.modifier.base import (
    set_base_features,
    set_cvt_timings,
    set_display_range_limits,
    set_established_timings,
    set_established_timings_iii,
    set_monitor_name,
    set_standard_timings,
)
from edid_wizard.modifier.dtd import (
    add_resolution_preset,
    move_detailed_timing,
    remove_detailed_timing,
    set_detailed_timing,
)
from edid_wizard.modifier.lists import edit_list
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory, standard_signal
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_delivery import _display

# CTA VIC 5, 1080i60. Vertical values in the DTD are for ONE field.
_INTERLACED = bytes.fromhex("01 1d 80 18 71 1c 16 20 58 2c 25 00 48 20 42 00 00 9e")
_DUMMY = b"\0\0\0\x10" + bytes(14)
_TEXT = b"\0\0\0\xfe\0Test\n" + b" " * 8
_CVT = [(1080, "16:9", 60, [50, 60, 75, 85], True)]


def _base(lg_g4, *extensions):
    raw = bytearray(lg_g4.base.raw)
    raw[19] = 4
    raw[24] &= 0xFE
    raw[72:126] = _DUMMY * 3
    raw[126] = len(extensions)
    return parse_edid(checksum_block(raw) + b"".join(extensions))


def _extension(data):
    return checksum_block(data.ljust(128, b"\0"))


def test_interlaced_edid_uses_field_counts_and_half_line(lg_g4):
    raw = bytearray(_base(lg_g4).raw)
    raw[54:72] = _INTERLACED
    edid = parse_edid(checksum_block(raw))
    t = edid.base.detailed_timings[0]
    assert (t.v_active, t.v_blanking, t.v_front_porch, t.v_sync_width) == (540, 22, 2, 5)
    assert (t.frame_v_active, t.frame_v_blanking, t.frame_v_total) == (1080, 45, 1125)
    assert (t.frame_v_front_porch, t.frame_v_sync_width) == (4, 10)
    assert (t.frame_rate, t.refresh_rate, t.h_rate_khz) == (30, 60, 33.75)
    assert set_detailed_timing(edid, 0, v_active=540).raw == edid.raw


@pytest.mark.parametrize("flags", [0x00, 0x06, 0x08, 0x12, 0x14, 0x3F, 0x7F, 0x9E])
def test_single_clock_change_preserves_all_other_dtd_fields(lg_g4, flags):
    raw = bytearray(_base(lg_g4).raw)
    raw[54:72] = _INTERLACED[:15] + bytes([4, 2, flags])
    original = parse_edid(checksum_block(raw))
    t = original.base.detailed_timings[0]
    assert (t.h_border, t.v_border, t.stereo_mode) == (4, 2, (flags >> 4 & 6) | flags & 1)
    assert (t.v_sync_positive is None) == (t.sync_type != 3)
    assert (t.h_sync_positive is None) == (t.sync_type < 2)
    assert (t.serrated is None) == (t.sync_type == 3)
    assert (t.sync_on_green is None) == (t.sync_type >= 2)
    changed = set_detailed_timing(original, 0, pixel_clock_khz=74260)
    raw[54:56] = b"\x02\x1d"
    assert changed.raw == checksum_block(raw)


@pytest.mark.parametrize("change", [
    {"pixel_clock_khz": 148501}, {"v_sync_width": 0}, {"h_sync_width": 0},
    {"h_front_porch": 1023}, {"v_blanking": 1}, {"v_image_size_mm": 0},
    {"h_active": -1}, {"v_active": True}, {"h_border": 256}, {"serrated": False},
])
def test_dtd_rejects_rounding_or_incompatible_signaling(lg_g4, change):
    with pytest.raises(ValueError):
        set_detailed_timing(_base(lg_g4), 0, **change)


def test_revision_dependent_features_and_aspect(lg_g4):
    raw = bytearray(_base(lg_g4).raw)
    raw[19:21] = b"\x03\x81"
    raw[24] = 11
    old = parse_edid(checksum_block(raw))
    old_f = old.base.features
    assert old_f.color_type == "RGB"
    assert old_f.video_input.dfp_compatible and old_f.video_input.interface is None
    assert old_f.default_gtf and not old_f.continuous_frequency
    assert old_f.preferred_timing_present and not old_f.preferred_timing_native
    with pytest.raises(ValueError):
        set_base_features(old, model_year=2026)
    with pytest.raises(ValueError):
        set_base_features(old, digital_interface=2)
    raw[19] = 4
    new = set_base_features(parse_edid(checksum_block(raw)), model_year=2026, aspect_ratio=16 / 9)
    f = new.base.features
    assert new.raw[16:18] == bytes([255, 36])
    assert new.raw[21:23] == bytes([79, 0])
    assert f.model_year == 2026 and f.manufacture_year is None and f.manufacture_week is None
    assert f.aspect_ratio == pytest.approx(1.78)
    assert f.video_input.interface == "DVI" and f.video_input.dfp_compatible is None
    assert f.continuous_frequency and not f.default_gtf and f.preferred_timing_native
    assert set_base_features(new, aspect_ratio=9 / 16).raw[21:23] == bytes([0, 79])


def test_range_offsets_and_cvt_clock_precision_are_independent(lg_g4):
    edid = set_display_range_limits(
        _base(lg_g4), create=True, min_v_rate_hz=48, max_v_rate_hz=510,
        min_h_rate_khz=256, max_h_rate_khz=400, timing_support=4,
        formula_data=bytes.fromhex("11 02 40 10 00 00 3c"), max_pixel_clock_mhz=168.5,
    )
    assert edid.raw[72:90] == bytes.fromhex("00 00 00 fd 0e 30 ff 01 91 11 04 11 1a 40 10 00 00 3c")
    r = edid.base.display_range_limits
    assert (r.min_v_rate_hz, r.max_v_rate_hz, r.min_h_rate_khz, r.max_h_rate_khz) == (48, 510, 256, 400)
    assert r.max_pixel_clock_mhz == 168.5
    new = set_display_range_limits(edid, max_v_rate_hz=255, max_pixel_clock_mhz=170)
    assert new.raw[76] == 12 and new.raw[84] == 2 and new.raw[85:127] == edid.raw[85:127]
    with pytest.raises(ValueError):
        set_display_range_limits(new, max_pixel_clock_mhz=170.1)


@pytest.mark.parametrize("tag,func,args", [
    (0xFC, set_monitor_name, ("New",)), (0xFD, set_display_range_limits, ()),
])
def test_duplicate_singletons_refuse_ambiguous_edits(lg_g4, tag, func, args):
    raw = bytearray(_base(lg_g4).raw)
    raw[75] = raw[93] = tag
    with pytest.raises(ValueError, match="Ambiguous"):
        func(parse_edid(checksum_block(raw)), *args)


def test_standard_timing_preserves_holes_and_pre_13_one_to_one(lg_g4):
    raw = bytearray(_base(lg_g4).raw)
    raw[19] = 2
    raw[38:54] = b"\1\1\x01\xc0\1\1\x81\x00" + b"\1\1" * 4
    edid = parse_edid(checksum_block(raw))
    assert [(t.h_active, t.v_active) for t in edid.base.standard_timings] == [(256, 144), (1280, 1280)]
    assert set_standard_timings(edid, [(256, "16:9", 60), (1280, "1:1", 60)]).raw == edid.raw
    with pytest.raises(ValueError, match="sentinel"):
        set_standard_timings(edid, [(256, "1:1", 61)])


def test_established_iii_advertises_both_85_hz_widescreen_modes():
    # E-EDID A2 Table 3.36 assigns bit 3 of bytes 8 and 9 to separate DMTs.
    edid = set_established_timings_iii(_base(parse_edid(_display())), [0x31, 0x3C])
    assert edid.raw[72:90] == bytes.fromhex("00 00 00 f7 00 0a 00 00 08 08") + bytes(8)
    assert edid.base.established_timings_iii == [0x31, 0x3C]
    assert not edid.base.cvt_timings
    modes = inventory(edid)
    modes.require_complete()
    assert [
        (m.slot, m.code, m.signal.width, m.signal.height, m.signal.rate, m.signal.pixel_clock_khz)
        for m in modes.supported() if m.source == "Established III"
    ] == [(20, 0x31, 1440, 900, 85, 157000), (28, 0x3C, 1680, 1050, 85, 214750)]


def test_established_iii_additional_standards_and_cvt_slots(lg_g4):
    raw = bytearray(_base(lg_g4).raw)
    raw[37] = 0xB5
    edid = set_established_timings(parse_edid(checksum_block(raw)), [])
    assert edid.raw[35:38] == b"\0\0\x35"
    edid = set_established_timings_iii(edid, [1, 21, 22, 74])
    assert edid.raw[72:90] == bytes.fromhex("00 00 00 f7 00 0a 81 80 00 00 00 10") + bytes(6)
    assert edid.base.established_timings_iii == [1, 21, 22, 74]
    edid = set_standard_timings(edid, [(1280, "16:9", 60)], target="additional")
    assert edid.raw[90:108] == bytes.fromhex("00 00 00 fa 00 81 c0") + b"\1\1" * 5 + b"\n"
    assert edid.base.additional_standard_timings[0].v_active == 720
    edid = set_cvt_timings(edid, _CVT)
    assert edid.raw[108:126] == bytes.fromhex("00 00 00 f8 00 01 1b 24 3f") + bytes(9)
    assert edid.base.cvt_timings[0].h_active == 1920
    with pytest.raises(ValueError, match="room"):
        set_monitor_name(edid, "Name", create=True)
    cleared = set_established_timings_iii(edid, [])
    assert cleared.raw[72:90] == _DUMMY and cleared.raw[90:126] == edid.raw[90:126]


def test_vtb_single_cvt_preserves_bytes_and_capacity_across_list_resets(lg_g4):
    def free(doc):
        return inspect_document(doc)["extensions"][0]["free"]

    panel = _base(lg_g4, _extension(bytes.fromhex("10 01 00 01 00 7f 14 29")))
    source = set_standard_timings(panel, [(1280 + 8 * i, "16:9", 60) for i in range(8)])
    assert free(source) == 119

    standard = set_standard_timings(source, [(1920, "16:9", 60)], target="vtb")
    assert standard.extension(1).raw[:10] == bytes.fromhex("10 01 00 01 01 7f 14 29 d1 c0")
    assert free(standard) == 117
    both = move_detailed_timing(standard, 0, 0, destination_target="vtb", copy=True)
    assert both.extension(1).raw[23:28] == bytes.fromhex("7f 14 29 d1 c0")
    assert free(both) == 99

    reset = edit_list(both, "detailed", "reset", block=1, source=source.raw)
    assert reset.raw == standard.raw and free(reset) == 117
    restored = edit_list(reset, "standard", "reset", block=1, source=source.raw)
    assert restored.raw == source.raw and free(restored) == 119


def test_vtb_sections_move_copy_and_edit_do_not_reencode_neighbor_lists(lg_g4):
    edid = _base(lg_g4, _extension(b"\x10\1"))
    edid = set_standard_timings(edid, [])
    with pytest.raises(ValueError, match="eight"):
        set_standard_timings(edid, [(1920, "16:9", 60)], target="vtb")
    edid = set_standard_timings(edid, [(1280 + 8 * i, "16:9", 60) for i in range(8)])
    edid = set_standard_timings(edid, [(1920, "16:9", 60)], target="vtb")
    edid = set_cvt_timings(edid, _CVT, target="vtb")
    assert edid.extension(1).raw[:10] == bytes.fromhex("10 01 00 01 01 1b 24 3f d1 c0")
    edid = add_resolution_preset(edid, 1920, 1080, 60, method="automatic-hdtv", interlaced=True, target="vtb")
    assert edid.extension(1).decoded.detailed_timings[0].refresh_rate == 60
    before = vtb_sections(edid.extension(1).raw)
    assert before[0][0][:12] == _INTERLACED[:12]
    copied = move_detailed_timing(edid, 0, 0, destination_target="vtb", copy=True)
    assert copied.base.raw == edid.base.raw
    assert copied.extension(1).raw[2:5] == b"\x02\x01\x01"
    moved = move_detailed_timing(copied, 0, 1, target="vtb")
    moved = set_detailed_timing(moved, 1, target="vtb", pixel_clock_khz=148500)
    assert moved.extension(1).raw[23:25] == bytes.fromhex("02 3a")
    removed = remove_detailed_timing(moved, 1, target="vtb")
    assert vtb_sections(removed.extension(1).raw) == before
    with pytest.raises(ValueError, match="122"):
        set_cvt_timings(edid, _CVT * 35, target="vtb")


def test_vtb_requires_unambiguous_physical_selector(lg_g4):
    section = _extension(b"\x10\x01")
    edid = _base(lg_g4, section, section)
    with pytest.raises(ValueError, match="physical"):
        set_cvt_timings(edid, _CVT, target="vtb")
    result = set_cvt_timings(edid, _CVT, target="vtb", extension_index=2)
    assert result.extension(1).raw == section
    assert result.extension(2).raw[2:8] == bytes.fromhex("00 01 00 1b 24 3f")


def test_move_and_remove_relink_native_and_preferred_references(lg_g4):
    db = bytes.fromhex("e3 0d 81 82 e2 08 82")
    edid = _base(lg_g4, _extension(bytes([2, 3, 4 + len(db), 2]) + db + _INTERLACED + _TEXT))
    moved = move_detailed_timing(edid, 0, 0, target="cta", destination_target="base")
    assert moved.base.raw[54:72] == _INTERLACED
    assert moved.base.raw[72:90] == edid.base.raw[54:72]
    assert moved.cta.raw[3:11] == bytes.fromhex("02 e3 0d 82 81 e2 08 81")
    assert cta_descriptors(moved.cta.raw) == (_TEXT,)
    copied = move_detailed_timing(moved, 0, 1, copy=True)
    assert copied.cta.raw[3:11] == bytes.fromhex("03 e3 0d 83 81 e2 08 81")
    removed = remove_detailed_timing(copied, 0)
    assert removed.cta.raw[3] == 2
    assert [r.wire for r in cta_records(removed.cta.raw)] == [bytes.fromhex("e2 0d 82")]
    assert cta_descriptors(removed.cta.raw) == (_TEXT,)


def _declaration_source(*extensions, revision=4, slot=_DUMMY):
    base = bytearray(_display())
    base[16:21] = bytes((10, 31, 1, revision, 0x81))
    base[90:108] = b"\0\0\0\xfc\0Source\n" + b" " * 6
    base[108:126] = slot
    base[126] = len(extensions)
    return checksum_block(base) + b"".join(extensions)


def _mutate(source, offset, data):
    base = bytearray(source[:128])
    base[offset:offset + len(data)] = data
    return checksum_block(base) + source[128:]


@pytest.mark.parametrize(("offset", "bad", "match"), [
    (8, b"\x80\x00", "manufacturer"),
    (8, b"\x7f\xff", "manufacturer"),
    (16, b"\x37", "week"),
    (16, b"\xff\x0f", "year"),
    (20, b"\x86", "interface"),
    (23, b"\xff", "gamma"),
    (38, b"\0\0", "standard timing"),
    (82, b"\3", "range formula"),
    (83, b"\0", "six spaces"),
    (107, b"\0", "padding"),
    (110, b"\1", "header"),
    (111, b"\xf6", "Reserved descriptor"),
    (113, b"\1", "dummy"),
])
def test_bad_base_bytes_are_inspectable_and_repairable_but_not_new_declarations(offset, bad, match):
    good = _declaration_source()
    malformed = _mutate(good, offset, bad)
    assert parse_edid(malformed).raw == malformed
    assert any(match in warning for warning in observations(parse_edid(malformed)))
    validate_draft(malformed)
    validate_export(malformed, good)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=match):
            validate(good, malformed)


def test_preexisting_quirks_do_not_license_different_reserved_values():
    invalid = _mutate(_declaration_source(), 16, b"\x38")
    original = parse_edid(invalid)
    changed = set_base_features(original, gamma=2.22).raw
    assert changed[16] == invalid[16]
    for validate in (validate_export, validate_candidate):
        validate(invalid, changed)
        with pytest.raises(ValueError, match="week"):
            validate(invalid, _mutate(changed, 16, b"\x39"))


@pytest.mark.parametrize(("slot", "offset", "value", "match"), [
    ("000000fb00010250547800000000000a2020", 10, 1, "white point"),
    ("000000fa008180010101010101010101010a", 17, 0, "standard timing"),
    ("000000f90003010002000300040005000600", 5, 2, "color management"),
    ("000000f80001011428", 5, 2, "CVT descriptor"),
    ("000000f80001011428", 6, 0, "CVT size"),
    ("000000f7000a80", 11, 1, "Established Timings III"),
    ("000000f7000a80", 12, 1, "Established Timings III"),
])
def test_descriptor_fixed_fields_survive_edits_and_reject_bad_replacements(slot, offset, value, match):
    good = _declaration_source(slot=bytes.fromhex(slot).ljust(18, b"\0"))
    bad = _mutate(good, 108 + offset, bytes([value]))
    assert set_monitor_name(parse_edid(good), "Name").raw[108:126] == good[108:126]
    for validate in (validate_export, validate_candidate):
        validate(good, good)
        with pytest.raises(ValueError, match=match):
            validate(good, bad)
    validate_export(bad, good)


@pytest.mark.parametrize(("position", "value"), [(0, 1), (3, 1), (4, 0xA0), (4, 1), (5, 1), (6, 0)])
def test_reserved_cvt_range_data_cannot_bypass_the_typed_editor(position, value):
    formula = bytearray.fromhex("11 00 f0 c0 38 00 3c")
    formula[position] = value
    with pytest.raises(ValueError, match="CVT"):
        set_display_range_limits(parse_edid(_declaration_source()), timing_support=4, formula_data=bytes(formula))


@pytest.mark.parametrize("second", [bytes(3), bytes.fromhex("7f 14 21")])
def test_f8_needs_a_first_code_even_when_another_slot_is_used(second):
    slot = bytes.fromhex("00 00 00 f8 00 01 7f 18 28") + second + bytes(6)
    good = _declaration_source(slot=slot)
    missing = _mutate(good, 114, bytes(3))
    parsed = parse_edid(missing)
    assert parsed.raw == missing
    assert [t.v_active for t in parsed.base.cvt_timings] == ([768] if any(second) else [])
    assert any("Missing first CVT timing" in warning for warning in observations(parsed))
    validate_draft(missing)
    validate_export(missing, good)
    for validate in (validate_export, validate_candidate):
        validate(good, good)
        with pytest.raises(ValueError, match="Missing first CVT timing"):
            validate(good, missing)


@pytest.mark.parametrize(("revision", "formula"), [
    (3, "02 00 1a 58 58 02 80 28"),  # Secondary GTF.
    (4, "04 11 00 f0 c0 38 00 3c"),  # CVT with reduced blanking.
])
def test_vtb_standard_codes_use_assigned_dmt_or_default_gtf(revision, formula):
    extension = _extension(bytes.fromhex("10 01 00 00 03 81 00 71 40 8b c0"))
    source = _declaration_source(extension, revision=revision)
    source = _mutate(source, 38, bytes.fromhex("3140 4540 6140 614f 714f 8140 8180 9500"))
    doc = parse_edid(_mutate(source, 82, bytes.fromhex(formula)))
    entries = [m for m in inventory(doc).modes if m.source == "VTB standard"]
    dmt, gtf, wide = (m.signal for m in entries)
    assert (dmt.pixel_clock_khz, dmt.h_total, dmt.v_total) == (83500, 1680, 831)
    assert (gtf.pixel_clock_khz, gtf.h_total, gtf.v_total) == (81624, 1520, 895)
    assert (wide.width, wide.height) == (1360, 765)
    assert all(drm_mode_signal(doc, m) is None for m in entries)


@pytest.mark.parametrize(("target", "offset"), [("base", 38), ("additional", 113), ("vtb", 133)])
def test_standard_pair_checks_the_assigned_dmt_against_the_clock_limit(target, offset):
    source = _declaration_source(_extension(b"\x10\x01"))
    source = _mutate(source, 38, bytes.fromhex("3140 314c 314f 3159 4540 454c 454f 4559"))
    source = _mutate(source, 54, _INTERLACED)
    source = _mutate(source, 81, bytes.fromhex("08 04 11 00 f0 e0 38 00 3c"))
    changed = set_standard_timings(parse_edid(source), [(1280, "16:10", 60)], target=target)
    assert changed.raw[offset:offset + 2] == b"\x81\x00"
    validate_draft(changed.raw)
    for validate in (validate_export, validate_candidate):
        validate(source, source)
        with pytest.raises(ValueError, match="80 MHz pixel clock"):
            validate(source, changed.raw)


def test_f8_size_zero_is_valid_only_in_vtb_or_an_unused_triple():
    timing = [(514, "16:9", 60, [60], False)]
    doc = parse_edid(_declaration_source(_extension(b"\x10\1")))
    with pytest.raises(ValueError, match="Reserved CVT size"):
        set_cvt_timings(doc, timing)
    assert set_cvt_timings(doc, timing, target="vtb").extension(1).raw[5:8] == b"\0\x14\x28"


@pytest.mark.parametrize(("target", "label"), [("base", "Standard"), ("additional", "Additional standard")])
@pytest.mark.parametrize(("revision", "blanking", "projected"), [(3, None, 71000), (4, 0x38, 71000), (4, 0x28, 83500)])
def test_assigned_standard_pair_and_linux_projection_are_distinct(target, label, revision, blanking, projected):
    raw = _declaration_source(revision=revision)
    if blanking is not None:
        raw = _mutate(raw, 82, bytes.fromhex("04 11 00 f0 e0 38 00 3c"))
        raw = _mutate(raw, 87, bytes([blanking]))
    if target == "additional":
        raw = _mutate(raw, 38, bytes.fromhex("3140 4540 6140 614f 714f 8140 8180 9500"))
    doc = set_standard_timings(parse_edid(raw), [(1280, "16:10", 60)], target=target)
    decoded = inventory(doc)
    entry, = (m for m in decoded.modes if m.source == label)
    assert (entry.signal.pixel_clock_khz, entry.signal.h_total) == (83500, 1680)
    linux, = (s for m, s in drm_mode_projections(doc, decoded) if m == entry)
    assert linux.pixel_clock_khz == projected
    validate_candidate(doc.raw, _mutate(doc.raw, 23, b"\x77"))


def test_pre_13_square_aspect_does_not_select_a_widescreen_dmt():
    timing = standard_signal(b"\x81\x00", 2)
    assert (timing.width, timing.height) == (1280, 1280)


def test_type_x_advice_does_not_suggest_a_linux_reduced_blank_substitution():
    # CTA Type X lists normal CVT at 1280×800 60 Hz, the DMT 1Ch signal.
    source = _declaration_source(_extension(bytes.fromhex("02 03 0d 00 e8 2a 00 00 ff 04 1f 03 3b")))
    raw = _mutate(source, 82, bytes.fromhex("04 11 00 f0 e0 28 00 3c"))
    note = "Standard Timing ID 81 00"
    assert any(note in w for w in observations(parse_edid(raw)))
    assert not any(note in w for w in observations(parse_edid(_mutate(raw, 87, b"\x38"))))


def test_map_rules_apply_to_13_and_respect_hdmi_override_and_14():
    cta = _extension(b"\2\3\4")
    original = _declaration_source(revision=3)
    missing = _declaration_source(cta, cta, revision=3)
    repaired = _declaration_source(_extension(b"\xf0\2\2"), cta, cta, revision=3)
    override = _mutate(_declaration_source(_extension(b"\2\3\7\0\xe2\x78\2"), cta, revision=3), 126, b"\1")
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="block map"):
            validate(original, missing)
        validate(missing, repaired)
        validate(original, override)
        validate(_declaration_source(), _declaration_source(cta, cta))
        validate(missing, _mutate(missing, 23, b"\x78"))
