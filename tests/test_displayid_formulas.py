"""Physical compact/formula timing vectors and nonstandard DisplayID record strides."""

import pytest

from edid_wizard.layout import displayid_records
from edid_wizard.modifier.displayid import (
    move_displayid_descriptor,
    move_displayid_timing,
    remove_displayid_descriptor,
    remove_displayid_timing,
    set_displayid_compact_timing,
    set_displayid_formula,
    set_displayid_timing,
)
from tests.test_displayid_records import _TIMING, _UNRELATED, _add, _did, _document, _record, _section, _timing

# Independent 2200x1125 totals, 148.5 MHz. Type II encodes horizontal lengths in eights.
_COUNTS = dict(
    pixel_clock_khz=148500, h_active=1920, h_blank=280, h_front_porch=88, h_sync_width=40,
    v_active=1080, v_blank=45, v_front_porch=4, v_sync_width=5,
    h_sync_positive=True, v_sync_positive=True, preferred=True,
)
_II = bytes.fromhex("01 3a 00 8c ef 44 a4 37 04 2c 34")
_VI = bytes.fromhex("13 44 82 7f 87 37 84 17 57 01 27 2c 03 04")
_VI_SIZE = bytes.fromhex("13 44 c2 7f 87 37 84 17 57 01 27 2c 03 04 98 57 02")
_III = bytes.fromhex("94 ef bb")
_V = bytes.fromhex("b0 00 7f 07 37 04 3b")
_IX = bytes.fromhex("41 7f 07 37 04 3b")
_X = bytes.fromhex("03 7f 07 37 04 3b")


@pytest.mark.parametrize(("kind", "tag", "payload"), [(2, 4, _II), (6, 0x13, _VI)])
def test_compact_timings_preserve_polarity_and_physical_records(kind, tag, payload):
    doc = _did(_UNRELATED, version=0x13)
    edited = set_displayid_compact_timing(doc, kind, 0, create=True, **_COUNTS)
    assert edited.displayid.raw == _section(_UNRELATED, _record(tag, payload), version=0x13)
    t, = edited.displayid.enumerated_timings
    assert t.record_index == 1 and t.slot == 0 and t.preferred and not t.interlaced
    assert (t.h_active, t.h_blank, t.v_active, t.v_blank) == (1920, 280, 1080, 45)
    assert t.sync == (88, 40, 4, 5, 1, 1)
    assert t.refresh_rate == 60 and t.pixel_clock_khz == 148500
    assert set_displayid_compact_timing(edited, kind, 0, **_COUNTS) is edited
    altered = set_displayid_compact_timing(edited, kind, 0, v_sync_positive=False, h_sync_positive=False,
                                           interlaced=True, preferred=False, stereo=2)
    b, = altered.displayid.enumerated_timings
    assert b.stereo == 2 and b.interlaced and not b.preferred
    assert b.refresh_rate == 120 and b.sync == (88, 40, 4, 5, 0, 0)
    assert remove_displayid_descriptor(altered, 1, 0).raw == doc.raw


def test_type2_maximum_counts_and_reserved_bits_survive_a_patch():
    doc = _did(_record(4, bytes.fromhex("01 3a 00 8f ef 44 a4 37 f4 2c 34")), version=0x13)
    result = set_displayid_compact_timing(
        doc, 2, 0, pixel_clock_khz=167772160, h_active=4096, h_blank=1024, h_front_porch=128, h_sync_width=128,
        v_active=4096, v_blank=256, v_front_porch=16, v_sync_width=16,
    )
    assert result.displayid.data_blocks[0].payload == bytes.fromhex("ff ff ff 8f ff ff ff ff ff ff ff")


def test_type6_variable_geometry_and_optional_image_are_independent_per_slot():
    doc = _did(_record(0x13, _VI + _VI_SIZE), version=0x13)
    assert set_displayid_compact_timing(doc, 6, 1, image_size_mm=600, aspect_ratio=1.78125) is doc
    changed = set_displayid_compact_timing(doc, 6, 0, image_size_mm=600, aspect_ratio=1.78125)
    assert changed.displayid.data_blocks[0].payload == _VI_SIZE * 2
    a, b = changed.displayid.enumerated_timings
    assert (a.offset, b.offset) == (8, 25)
    assert (a.h_image_size_mm, a.v_image_size_mm, a.aspect_ratio) == (1068, 600, 1.78125)
    moved = move_displayid_descriptor(doc, 0, 0, 1)
    assert moved.displayid.data_blocks[0].payload == _VI_SIZE + _VI
    assert remove_displayid_descriptor(moved, 0, 0).displayid.data_blocks[0].payload == _VI
    assert set_displayid_compact_timing(changed, 6, 0, image_size_mm=0).raw == doc.raw
    tall = set_displayid_compact_timing(doc, 6, 1, image_size_mm=65536)
    assert tall.displayid.data_blocks[0].payload[-2:] == b"\xff\xff"
    assert tall.displayid.enumerated_timings[1].v_image_size_mm == 65536


def test_type6_high_nibbles_of_porch_and_blanking_do_not_alias():
    doc = _did(_record(0x13, _VI), version=0x13)
    result = set_displayid_compact_timing(doc, 6, 0, h_blank=4096, h_front_porch=3585,
                                          v_active=16000, h_active=16384, pixel_clock_khz=4194304)
    updated, = result.displayid.enumerated_timings
    assert (updated.h_active, updated.v_active, updated.pixel_clock_khz) == (16384, 16000, 4194304)
    assert updated.h_blank == 4096 and updated.sync == (3585, 40, 4, 5, 1, 1)
    assert result.displayid.data_blocks[0].payload[7:10] == b"\xff\x00\xef"


@pytest.mark.parametrize(("kind", "kwargs"), [
    (2, {"h_sync_width": 44}), (2, {"pixel_clock_khz": 148501}), (2, {"v_front_porch": 17}),
    (2, {"image_size_mm": 0}), (2, {"stereo": 3}), (2, {"h_front_porch": False}), (2, {"h_blank": 16}),
    (6, {"h_active": 16385}), (6, {"h_blank": 4097}), (6, {"h_front_porch": 300}), (6, {"v_blank": 257}),
    (6, {"v_sync_width": 17}), (6, {"pixel_clock_khz": 1 << 23}), (6, {"image_size_mm": 600}),
    (6, {"image_size_mm": 600, "aspect_ratio": 1.78}), (6, {"image_size_mm": 65535, "aspect_ratio": 1.78125}),
    (6, {"h_sync_positive": 1}), (6, {"v_front_porch": 0}), (6, {"image_size_mm": False}),
])
def test_compact_fields_cannot_silently_round_mask_or_truncate(kind, kwargs):
    doc = _did(_record(4, _II), _record(0x13, _VI), version=0x13)
    with pytest.raises(ValueError):
        set_displayid_compact_timing(doc, kind, 0, **kwargs)


@pytest.mark.parametrize(("kind", "tag", "payload", "options"), [
    (3, 5, _III, dict(preferred=True, interlaced=True, method="cvt-rb")),
    (5, 0x11, _V, dict(preferred=True, alternate_rate=True, stereo=1)),
    (9, 0x24, _IX, dict(method="cvt-rb", stereo=2)),
    (10, 0x2A, _X, dict(method="cvt-rb3")),
])
def test_formula_vectors_and_supported_flag_edits(kind, tag, payload, options):
    version = 0x13 if kind < 9 else 0x21
    doc = _did(_UNRELATED, version=version)
    params = dict(h_active=1920, v_active=1080, refresh_hz=60, **options)
    result = set_displayid_formula(doc, kind, 0, **params, create=True)
    assert result.displayid.data_blocks[1].payload == payload
    assert result.displayid.data_blocks[1].tag == tag
    timing, = result.displayid.enumerated_timings
    for key, value in options.items():
        assert getattr(timing, key) == value
    assert timing.h_active == 1920 and timing.v_active == 1080 and timing.nominal_hz == 60
    if kind == 3:
        assert timing.aspect_code == 4 and timing.interlaced
        assert (timing.h_total, timing.v_total, timing.pixel_clock_khz) == (2080, 1113, 69250)
    assert set_displayid_formula(result, kind, 0, **params) is result
    changed = set_displayid_formula(result, kind, 0, refresh_hz=72)
    assert changed.displayid.enumerated_timings[0].nominal_hz == 72
    assert changed.displayid.data_blocks[1].payload == payload[:-1] + bytes([payload[-1] + 12])
    duplicate = set_displayid_formula(changed, kind, 0, create=True, **params)
    assert duplicate.displayid.data_blocks[1].payload == payload + changed.displayid.data_blocks[1].payload
    moved = move_displayid_descriptor(duplicate, 1, 0, 1)
    assert remove_displayid_descriptor(moved, 1, 0).raw == result.raw


def test_type3_aspect_and_field_rate_are_independent():
    doc = _did(_record(5, _III, 1), version=0x13)
    changed = set_displayid_formula(doc, 3, 0, h_active=1280, aspect_code=2, interlaced=False, preferred=False)
    assert changed.displayid.data_blocks[0].payload == bytes.fromhex("12 9f 3b")
    t, = changed.displayid.enumerated_timings
    assert t.h_active == 1280 and t.v_active == 960 and t.method == "cvt-rb" and not t.interlaced
    with pytest.raises(ValueError, match="does not match"):
        set_displayid_formula(doc, 3, 0, v_active=1080, aspect_code=2)


def test_type10_expands_the_entire_row_and_preserves_unedited_slots():
    from edid_wizard.diagnostics import observations

    doc = _did(_record(0x2A, _X * 2), _UNRELATED, version=0x21)
    seven = set_displayid_formula(doc, 10, 1, h_blank=200, min_vblank_us=705, refresh_hz=320)
    second = bytes.fromhex("13 7f07 3704 3f f5")
    assert seven.displayid.raw == _section(_record(0x2A, _X + b"\x00" + second, 16), _UNRELATED, version=0x21)
    eight = set_displayid_formula(seven, 10, 1, h_blank=144, min_vblank_us=300, early_vsync=True, ycbcr420=True)
    second = bytes.fromhex("9b 7f07 3704 3f 1d 01")
    assert eight.displayid.raw == _section(_record(0x2A, _X + b"\x00\x00" + second, 32), _UNRELATED, version=0x21)
    a, b = eight.displayid.enumerated_timings
    assert (a.nominal_hz, a.h_blank, a.min_vblank_us, a.early_vsync) == (60, 80, 460, False)
    assert (b.nominal_hz, b.h_blank, b.min_vblank_us, b.early_vsync, b.ycbcr420) == (320, 144, 300, True, True)
    assert (a.pixel_clock_khz, a.h_total, a.v_total) == (133367, 2000, 1111)
    assert (b.pixel_clock_khz, b.h_total, b.v_total) == (789550, 2064, 1195)
    note, = (w for w in observations(eight) if "eight-byte Type X" in w)
    assert "320 Hz" in note and "144 pixels" in note
    rb2 = set_displayid_formula(eight, 10, 1, method="cvt-rb2", alternate_rate=True)
    assert rb2.displayid.data_blocks[0].payload[-8:] == bytes.fromhex("92 7f07 3704 3f 01 00")
    assert rb2.displayid.enumerated_timings[1].alternate_rate
    assert set_displayid_formula(rb2, 10, 1, method="cvt-rb2", refresh_hz=320) is rb2


@pytest.mark.parametrize(("descriptor", "minimum", "horizontal", "vertical", "front", "clock"), [
    ("027f0737043b", 460, 2000, 1111, 17, 133320),
    ("027f0737043b0000", 460, 2000, 1111, 17, 133320),
    ("027f0737043b0001", 300, 2000, 1100, 6, 132000),
    ("127f0737043b0001", 300, 2000, 1100, 6, 132000),
    ("025505ff023a0000", 460, 1446, 790, 8, 67398),
    ("025505ff023a0001", 300, 1446, 783, 1, 66800),
    ("027f07ab03c70001", 300, 2000, 1000, 46, 400000),
])
def test_type10_rb2_vertical_minimum(descriptor, minimum, horizontal, vertical, front, clock):
    # CVT 2.1 §4.2. At 1080p60 the two bases need 31 and 20 lines.
    raw = bytes.fromhex(descriptor)
    doc = _did(_record(0x2A, raw, (len(raw) - 6) << 4), version=0x20)
    t, = doc.displayid.enumerated_timings
    assert (t.method, t.min_vblank_us, t.nominal_hz) == ("cvt-rb2", minimum, raw[5] + 1)
    assert t.alternate_rate == bool(raw[0] & 16)
    assert (t.h_total, t.v_total, t.pixel_clock_khz) == (horizontal, vertical, clock)
    assert t.sync == (8, 32, front, 8, 1, 0)
    assert set_displayid_formula(doc, 10, 0, min_vblank_us=minimum) is doc


def test_type10_widening_reports_only_affected_siblings_and_tracks_moves():
    from edid_wizard.diagnostics import compare_observations, observations

    # DisplayID 2.1a Table 4-23 distinguishes byte 6[4:0] from the vertical field in [7:5].
    rate = bytes.fromhex("02 7f07 3704 3f 01")
    delta = bytes.fromhex("13 7f07 3704 3b 18")
    both = bytes.fromhex("03 7f07 3704 3f 06")
    vertical = bytes.fromhex("13 7f07 3704 3b e0")
    seven = _did(_record(0x2A, rate + delta + both + vertical, 0x10), version=0x21)
    assert not any("eight-byte Type X" in w for w in observations(seven))

    eight = set_displayid_formula(seven, 10, 3, min_vblank_us=440)
    payload = rate + b"\0" + delta + b"\0" + both + b"\0" + vertical + b"\1"
    assert eight.displayid.raw == _section(_record(0x2A, payload, 0x20), version=0x21)
    a, b, c, d = eight.displayid.enumerated_timings
    assert (a.nominal_hz, b.h_blank, c.nominal_hz, c.h_blank) == (320, 152, 576, 88)
    assert (d.h_blank, d.min_vblank_us) == (160, 440)
    warnings, existing = compare_observations(seven, eight)
    notes = [w for w in warnings if "eight-byte Type X" in w]
    assert len(notes) == 3 and existing.isdisjoint(notes)
    assert "320 Hz" in notes[0] and "152 pixels" in notes[1]
    assert "576 Hz" in notes[2] and "88 pixels" in notes[2]

    moved = move_displayid_descriptor(eight, 0, 2, 0)
    warnings, existing = compare_observations(eight, moved)
    notes = [w for w in warnings if "eight-byte Type X" in w]
    assert len(notes) == 3 and existing.issuperset(notes)
    assert "576 Hz" in notes[0] and "88 pixels" in notes[0]


def test_type10_rb2_promotes_row_and_keeps_minimum_across_edits():
    src = _did(_record(0x2A, _X), _UNRELATED, version=0x20)
    doc = set_displayid_formula(
        src, 10, 1, create=True, method="cvt-rb2", h_active=1920,
        v_active=1080, refresh_hz=60, min_vblank_us=300,
    )
    first = _X + bytes(2)
    assert doc.displayid.raw == _section(
        _record(0x2A, first + bytes.fromhex("027f0737043b0001"), 0x20), _UNRELATED, version=0x20,
    )
    changed = set_displayid_formula(doc, 10, 1, refresh_hz=144, alternate_rate=True)
    assert changed.displayid.data_blocks[0].payload == first + bytes.fromhex("127f0737048f0001")
    t = changed.displayid.enumerated_timings[1]
    assert (t.nominal_hz, t.min_vblank_us, t.alternate_rate) == (144, 300, True)
    reset = set_displayid_formula(changed, 10, 1, min_vblank_us=460)
    assert reset.displayid.data_blocks[0].payload == first + bytes.fromhex("127f0737048f0000")
    assert set_displayid_formula(reset, 10, 1, min_vblank_us=300).raw == changed.raw


def test_type10_plan_distinguishes_a_displayid_descriptor_from_its_nested_cta_copy():
    from edid_wizard.editor import OperationError, edit_document

    # The eighth byte selects 300 µs blanking in DisplayID. CTA only permits six or seven bytes.
    timing = bytes.fromhex("02 7f07 3704 3b 00 01")
    collection = _record(0x81, bytes.fromhex("ea 2a 20") + timing)
    source = _did(_record(0x2A, timing, 0x20), collection).raw
    native = {"type": "set_displayid_formula", "extension": 1,
              "params": {"timing_type": 10, "record_index": 0, "index": 0, "refresh_hz": 120}}
    changed = bytes.fromhex("02 7f07 3704 77 00 01")
    assert edit_document(source, [native]).raw == source[:128] + _section(_record(0x2A, changed, 0x20), collection)

    nested = {"type": "set_cta_type10", "extension": 1, "collection": 1,
              "params": {"record_index": 0, "index": 0, "refresh_hz": 120}}
    with pytest.raises(OperationError, match="Unsupported revision or flags in CTA timing block") as failure:
        edit_document(source, [native, nested])
    assert failure.value.index == 2
    with pytest.raises(OperationError, match="not a CTA collection"):
        edit_document(source, [dict(nested, collection=0)])


@pytest.mark.parametrize(("method", "extra", "last"), [
    (0, 0, 1), (1, 0, 1), (10, 0, 1), (2, 4, 1), (2, 32, 1), (2, 0, 2),
])
def test_type10_rb2_keeps_invalid_slots_distinct(method, extra, last):
    from edid_wizard.signals import displayid_signals

    good = bytes.fromhex("027f0737043b0001")
    bad = bytes([method]) + good[1:6] + bytes([extra, last])
    with pytest.raises(ValueError, match="blanking fields|descriptor flags"):
        tuple(displayid_signals(0x2A, 0x20, bad))
    doc = _did(_record(0x2A, bad + good, 0x20), version=0x20)
    t, = doc.displayid.enumerated_timings
    assert (t.slot, t.pixel_clock_khz) == (1, 132000)
    assert doc.displayid.data_blocks[0].payload == bad + good


@pytest.mark.parametrize("kwargs", [
    {"min_vblank_us": 320}, {"min_vblank_us": 495}, {"min_vblank_us": 300.0},
    {"h_blank": 88}, {"early_vsync": True},
])
def test_type10_rb2_rejects_unsupported_blanking_fields(kwargs):
    doc = _did(_record(0x2A, bytes.fromhex("027f0737043b")), version=0x20)
    with pytest.raises(ValueError):
        set_displayid_formula(doc, 10, 0, **kwargs)
    # Switching formula ignores leftover kwargs from the previous formula (D2.27).
    switched = set_displayid_formula(doc, 10, 0, method="cvt", min_vblank_us=300)
    assert switched.displayid.enumerated_timings[0].method == "cvt"


@pytest.mark.parametrize("horizontal", [80, 88, 136, 144, 152, 160, 168, 200])
@pytest.mark.parametrize("interval", [300, 440, 460, 705])
def test_type10_rb3_negative_horizontal_deltas_and_both_vertical_time_bases(horizontal, interval):
    doc = _did(_record(0x2A, _X), version=0x21)
    edited = set_displayid_formula(doc, 10, 0, h_blank=horizontal, min_vblank_us=interval)
    t, = edited.displayid.enumerated_timings
    assert t.h_blank == horizontal and t.min_vblank_us == interval
    assert t.h_total == t.h_active + horizontal
    assert set_displayid_formula(edited, 10, 0, h_blank=horizontal, min_vblank_us=interval) is edited


@pytest.mark.parametrize(("kind", "params"), [
    (3, {"h_active": 1921}), (3, {"h_active": 2056}), (3, {"refresh_hz": 129}), (3, {"aspect_code": 8}),
    (3, {"stereo": 0}), (3, {"method": "cvt-rb2"}), (5, {"method": "cvt"}), (5, {"interlaced": False}),
    (9, {"preferred": True}), (9, {"refresh_hz": 257}), (9, {"stereo": 3}), (9, {"method": "cvt-rb3"}),
    (10, {"preferred": False}), (10, {"interlaced": True}),
    (10, {"min_vblank_us": 450}), (10, {"h_blank": 199}), (10, {"alternate_rate": True}),
    (10, {"min_vblank_us": 740}), (10, {"refresh_hz": 1025}), (10, {"refresh_hz": 0}), (10, {"ycbcr420": 1}),
])
def test_formula_constraints(kind, params):
    tag, payload = {3: (5, _III), 5: (0x11, _V), 9: (0x24, _IX), 10: (0x2A, _X)}[kind]
    doc = _did(_record(tag, payload), version=0x13 if kind < 9 else 0x21)
    with pytest.raises(ValueError):
        set_displayid_formula(doc, kind, 0, **params)


def test_duplicate_rows_and_sections_need_unambiguous_targets():
    original = _section(_record(0x24, _IX), following=1)
    second = _section(_record(0x24, _IX), _UNRELATED, _record(0x24, _IX), product=0)
    doc = _document(original, second).with_extension(2)
    with pytest.raises(ValueError, match="Ambiguous"):
        set_displayid_formula(doc, 9, 0, refresh_hz=72)
    with pytest.raises(ValueError, match="not tag"):
        set_displayid_formula(doc, 9, 0, record_index=1, refresh_hz=72)
    changed = set_displayid_formula(doc, 9, 0, record_index=2, refresh_hz=72)
    assert changed.raw[:256] == doc.raw[:256]
    assert changed.raw[256:] == _section(_record(0x24, _IX), _UNRELATED,
                                        _record(0x24, _IX[:-1] + b"\x47"), product=0)
    with pytest.raises(ValueError, match="version"):
        set_displayid_compact_timing(doc, 2, 0, create=True, **_COUNTS)
    with pytest.raises(ValueError, match="version"):
        set_displayid_formula(doc, 5, 0, create=True, h_active=1920, v_active=1080, refresh_hz=60)
    with pytest.raises(ValueError, match="revision"):
        set_displayid_formula(_did(_record(0x24, _IX, 0xF1)), 9, 0, refresh_hz=60)
    with pytest.raises(ValueError):
        remove_displayid_descriptor(doc, 1, 0)


def test_type7_moves_and_removals_carry_stride_and_unknown_bytes():
    left = _record(0x22, _TIMING + b"\x55" + _timing(148501) + b"\xaa", 0x1A)
    right = _record(0x22, _timing(148502) + b"\x56\x99", 0x22)
    doc = _did(left, _UNRELATED, right)
    assert set_displayid_timing(doc, 2, pixel_clock_khz=148502) is doc
    changed = set_displayid_timing(doc, 2, pixel_clock_khz=200001)
    assert changed.displayid.timings[2].extra == b"\x56\x99"
    assert changed.displayid.timings[2].pixel_clock_khz == 200001
    moved = move_displayid_timing(doc, 2, 0)
    assert [t.extra for t in moved.displayid.timings] == [b"\x56\x99", b"\x55", b"\xaa"]
    assert [t.dsc_passthrough for t in moved.displayid.timings] == [False, True, True]
    assert _UNRELATED in [r.wire for r in displayid_records(moved.displayid.raw)]
    removed = remove_displayid_timing(doc, 0)
    assert removed.displayid.raw == _section(_record(0x22, _timing(148501) + b"\xaa", 0x1A), _UNRELATED, right)
    inserted = _add(doc, 148504, index=1)
    assert [t.extra for t in inserted.displayid.timings] == [b"\x55", b"", b"\xaa", b"\x56\x99"]
    assert [t.pixel_clock_khz for t in inserted.displayid.timings] == [148500, 148504, 148501, 148502]


@pytest.mark.parametrize(("kind", "method"), [
    (9, "cvt"), (9, "cvt-rb"), (10, "cvt"), (10, "cvt-rb"), (10, "cvt-rb3"),
])
def test_formula_width_that_would_be_rounded_is_rejected(kind, method):
    source = _did(version=0x21)
    values = dict(create=True, h_active=1921, v_active=1080, refresh_hz=60)
    with pytest.raises(ValueError, match="multiples of 8"):
        set_displayid_formula(source, kind, 0, method=method, **values)
    exact = set_displayid_formula(source, kind, 0, method="cvt-rb2", **values)
    assert exact.displayid.enumerated_timings[0].h_active == 1921
    with pytest.raises(ValueError, match="multiples of 8"):
        set_displayid_formula(exact, kind, 0, method=method)


@pytest.mark.parametrize(("tag", "data", "height", "clock", "second_height", "second_clock"), [
    (0x11, "10007f07b90363", 1001, 200200, 1001, 200000),
    (0x24, "107f07b90363", 1013, 265500, 1013, 265250),
    (0x24, "117f07b90363", 1001, 208000, 1000, 207750),
    (0x24, "127f07b90363", 1000, 200000, 1000, 199800),
    (0x2A, "127f07b90363", 1000, 200000, 1000, 199800),
])
def test_two_formula_rates_share_one_editable_slot(tag, data, height, clock, second_height, second_clock):
    from edid_wizard.signals import inventory

    doc = _did(_record(tag, bytes.fromhex(data)), version=0x12 if tag == 0x11 else 0x20)
    assert len(doc.displayid.enumerated_timings) == 1
    mode, = (m for m in inventory(doc).modes if m.block == 1)
    first, second = mode.signals()
    assert (first.v_total, first.pixel_clock_khz) == (height, clock)
    assert (second.v_total, second.pixel_clock_khz) == (second_height, second_clock)
    assert first.nominal_hz == 100 and second.nominal_hz == 100000 / 1001


@pytest.mark.parametrize(("tag", "flags", "width"), [
    (0x24, 0x08, 1920), (0x24, 0x82, 1920),
    (0x24, 0, 1921), (0x24, 1, 1921), (0x2A, 0, 1921), (0x2A, 1, 1921),
])
def test_bad_formula_option_or_width_cannot_silently_change_the_timing(tag, flags, width):
    from edid_wizard.signals import inventory

    bad = bytes([flags]) + (width - 1).to_bytes(2, "little") + bytes.fromhex("37043b")
    data = bad + bytes.fromhex("027f0737043b")
    doc = _did(_record(tag, data), version=0x20)
    assert doc.displayid.data_blocks[0].payload == data
    good, = doc.displayid.enumerated_timings
    assert (good.slot, good.h_active) == (1, 1920)
    with pytest.raises(ValueError, match="Reserved DisplayID Type IX|multiples of 8"):
        inventory(doc).require_complete()


def test_type10_bad_rb3_width_keeps_bytes_and_next_slot():
    bad = bytes.fromhex("03 8007 3704 3b")  # 1921 active pixels
    record = _record(0x2A, bad + _X)
    doc = _did(record, version=0x21)
    assert doc.displayid.data_blocks[0].payload == bad + _X
    assert any("multiples of 8" in w for w in doc.displayid.parse_warnings)
    good, = doc.displayid.enumerated_timings
    assert (good.slot, good.h_active, good.pixel_clock_khz) == (1, 1920, 133367)


def test_registered_displayid_operations_reuse_the_physical_slot_contract():
    from edid_wizard.editor import edit_document

    def op(name, **params):
        return {"type": name, "extension": 1, "params": params}

    result = edit_document(_did(version=0x21).raw, [
        op("set_displayid_interface", create=True, rgb=[8, 10], ycbcr420=[10], minimum_420_khz=297000),
        op("set_displayid_range", create=True, min_clock_khz=256, max_clock_khz=1048576, min_hz=48, max_hz=322,
           seamless=True),
        op("set_displayid_adaptive_sync", create=True, index=0, min_hz=48, max_hz=322),
        op("set_displayid_formula", timing_type=10, index=0, create=True, h_active=1920, v_active=1080, refresh_hz=60),
        op("set_displayid_formula", timing_type=10, index=1, create=True, h_active=1920, v_active=1080, refresh_hz=72),
        op("move_displayid_descriptor", record_index=3, index=1, to_index=0),
        op("remove_displayid_descriptor", record_index=3, index=1),
    ])
    assert result.displayid.interfaces[0].rgb == (8, 10)
    assert result.displayid.timing_ranges[0].max_hz == result.displayid.adaptive_sync[0].max_hz == 322
    assert result.displayid.enumerated_timings[0].nominal_hz == 72
    assert len(result.displayid.enumerated_timings) == 1
    compact = edit_document(_did(version=0x13).raw, [
        op("set_displayid_compact_timing", timing_type=2, index=0, create=True, **_COUNTS),
    ])
    assert compact.displayid.data_blocks[0].payload == _II


def test_duplicate_preserves_nonstandard_width_and_revision_at_each_endpoint():
    head = _record(0x22, _TIMING + b"\x55" + _timing(148501) + b"\xaa", 0x1A)
    tail = _record(0x22, _timing(148502) + _timing(148503), 1)
    doc = _document(_section(head, following=1), _section(_UNRELATED, tail, product=0))
    duplicate = move_displayid_timing(doc, 1, 0, copy=True)
    assert duplicate.displayid.raw == _section(_record(
        0x22, _timing(148501) + b"\xaa" + _TIMING + b"\x55" + _timing(148501) + b"\xaa", 0x1A,
    ), following=1)
    copied = move_displayid_timing(doc, 1, 1, copy=True, destination_extension_index=2)
    assert copied.raw[:256] == doc.raw[:256]
    assert copied.raw[256:] == _section(
        _UNRELATED, _record(0x22, _timing(148502), 1),
        _record(0x22, _timing(148501) + b"\xaa", 0x1A), _record(0x22, _timing(148503), 1),
        product=0,
    )
    transferred = move_displayid_timing(doc, 1, 1, destination_extension_index=2)
    assert transferred.raw[256:] == copied.raw[256:]
    assert transferred.displayid.raw == _section(_record(0x22, _TIMING + b"\x55", 0x1A), following=1)


def test_displayid_copy_refuses_invalid_destination_without_changing_the_source():
    first = _section(_record(0x22, _TIMING), following=1)
    last = _section(_record(0x22, _TIMING * 5), product=0)
    doc = _document(first, last)
    original = doc.raw
    for kwargs in ({"copy": 1}, {"destination_extension_index": 3}, {"destination_extension_index": True},
                   {"destination_extension_index": 2, "copy": True}):
        with pytest.raises(ValueError):
            move_displayid_timing(doc, 0, 0, **kwargs)
        assert doc.raw == original
    mismatch = _document(first, _section(version=0x13, product=0))
    with pytest.raises(ValueError, match="incompatible"):
        move_displayid_timing(mismatch, 0, 0, copy=True, destination_extension_index=2)
