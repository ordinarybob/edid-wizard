"""CTA-861-I Tables 11–13, 120–122, 186–189 and physical VFDB edits."""

import hashlib
import json
import struct
from fractions import Fraction

import pytest

from edid_wizard._invariants import framing_errors, validate_complete_edid
from edid_wizard.layout import ExtensionSpaceError, cta_records, encode_cta, encode_displayid, pack_cta, pack_displayid
from edid_wizard.modifier._cta_video import check_reference
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.video_formats import (
    calculate_ovt,
    check_video_formats_framing,
    decode_video_formats,
    encode_video_formats,
    resolve_video_reference,
    rid_to_vic,
    set_video_formats,
    supports_video_reference,
    video_format_catalog,
    video_format_signals,
)


def _checked(body):
    assert len(body) <= 127
    return body.ljust(127, b"\0") + bytes([-sum(body) & 255])


def _document(*extensions):
    base = bytearray(127)
    base[:10] = bytes.fromhex("00 ffffffffffff 00 220d")
    base[18:20] = bytes([1, 4])
    base[38:54] = bytes([1] * 16)
    base[126] = len(extensions)
    return parse_edid(_checked(bytes(base)) + b"".join(extensions))


def _cta(*records):
    data = b"".join(records)
    return _checked(bytes([2, 3, 4 + len(data), 0]) + data)


def _embedded(*records):
    data = b"".join(records)
    body = bytes([0x20, len(data) + 3, 2, 0, 0x81, 0, len(data)]) + data
    return _checked(b"\x70" + body + bytes([-sum(body) & 255]))


def _format(rid, *rates):
    return {"rid": rid, "rates": list(rates)}


def _wires(doc):
    return [r.wire for r in cta_records(doc.cta.raw)]


_RATES = (24, 25, 30, 48, 50, 60, 100, 120, 144, 200, 240, 300, 360, 400, 480)
_NTSC = (24, 30, 48, 60, 120, 144, 240, 360, 480)
_VICS = {
    1: (60, 61, 62, 108, 19, 4, 41, 47), 2: (65, 66, 67, 109, 68, 69, 70, 71),
    3: (79, 80, 81, 110, 82, 83, 84, 85), 4: (32, 33, 34, 111, 31, 16, 64, 63),
    5: (72, 73, 74, 112, 75, 76, 77, 78), 6: (86, 87, 88, 113, 89, 90, 91, 92),
    11: (93, 94, 95, 114, 96, 97, 117, 118), 12: (103, 104, 105, 116, 106, 107, 119, 120),
    13: (121, 122, 123, 124, 125, 126, 127, 193), 19: tuple(range(194, 202)),
    20: tuple(range(202, 210)), 21: tuple(range(210, 218)),
}


def test_catalog_and_every_vic_mapping():
    catalog = video_format_catalog()
    assert len(catalog) == 28
    for rid, entry in enumerate(catalog, 1):
        assert entry["rid"] == rid
        expected = _VICS.get(rid, ())
        assert entry["vics"] == {str(hz): vic for hz, vic in zip(_RATES, expected, strict=False)}
        assert entry["rates"] == list(_RATES[len(expected):])
        assert entry["fractional_rates"] == [n for n in entry["rates"] if n in _NTSC]
        for rate in _RATES:
            assert rid_to_vic(rid, rate) == entry["vics"].get(str(rate))
    assert catalog[0]["aspect"] == "16:9" and catalog[1]["aspect"] == "64:27"
    assert catalog[9]["aspect"] == "32:9"


@pytest.mark.parametrize(("rid", "rate", "h_total", "h_front", "v_total", "v_front", "v_back", "clock"), [
    # Tables 186–188 examples A, B and C. Example B's fractional clock is checked separately.
    (17, 50, 7080, 136, 3576, 624, 64, 1265904),
    (8, 120, 2656, 32, 1525, 11, 66, 486048),
    (10, 144, 5280, 96, 1550, 20, 82, 1178496),
    # Annex U worked example and Table 189 extremes, all frame rate groups.
    (25, 24, 15520, 96, 8225, 1666, 71, 3063648),
    (7, 30, 4064, 160, 1100, 6, 6, 134112),
    (7, 60, 4000, 96, 1120, 13, 19, 268800),
    (8, 144, 2640, 16, 1550, 20, 82, 589248),
    (9, 144, 3600, 96, 1545, 16, 81, 800928),
    (1, 144, 1400, 56, 775, 10, 37, 156240),
    (3, 200, 1800, 56, 972, 174, 70, 349920),
    (19, 300, 7808, 64, 6240, 1171, 741, 14616576),
    (28, 360, 20608, 64, 10375, 241, 1486, 76970880),
    (2, 400, 1408, 64, 1110, 212, 170, 625152),
    (28, 480, 20736, 192, 11100, 328, 2124, 110481408),
])
def test_independent_timing_vectors(rid, rate, h_total, h_front, v_total, v_front, v_back, clock):
    result = calculate_ovt(rid, rate)
    assert (result.h_total, result.v_total) == (h_total, v_total)
    assert result.sync == (h_front, 32, v_front, 8, 1, 1)
    assert result.v_back_porch == v_back and result.pixel_clock_khz == clock
    assert result.refresh_hz == rate


def test_every_annex_u_timing():
    # Independent digest of all rows in CTA-861-I Table 189, expanded for
    # anamorphic RIDs, sorted by RID and integer Hz. Serialize the ten numeric
    # columns below as big-endian unsigned integers. MHz is converted to kHz.
    expected = "056396a0f9cf4a57c1f3252ab72c45e11cfa2fd50bea247eef50f782594fb1f0"
    observed = hashlib.sha256()
    total = 0
    for rid in range(1, 29):
        for rate in _RATES:
            if rid in _VICS and rate <= 120:
                with pytest.raises(ValueError, match=r"VIC \d+"):
                    calculate_ovt(rid, rate)
                continue
            t = calculate_ovt(rid, rate)
            assert t.pixel_clock_khz.denominator == 1
            clock = int(t.pixel_clock_khz)
            assert clock * 1000 == t.h_total * t.v_total * rate
            observed.update(struct.pack(
                ">10I", rid, rate, t.width, t.height, t.h_total, t.h_front_porch,
                t.v_total, t.v_front_porch, t.v_back_porch, clock,
            ))
            total += 1
    assert total == 324 and observed.hexdigest() == expected


@pytest.mark.parametrize("rate", _RATES)
def test_rate_index_preference_and_exact_fractional_clocks(rate):
    payload = b"\xc2\xc8\xff\x01"
    ref = 161 + _RATES.index(rate)
    assert supports_video_reference(payload, ref)
    chosen = resolve_video_reference(payload, ref)
    assert chosen.rid == 8 and chosen.rate == rate and chosen.fractional is (rate in _NTSC)
    integer = resolve_video_reference(b"\x82\xc8\xff\x01", ref)
    assert not integer.fractional and integer.refresh_hz == rate
    assert integer.sync == chosen.sync
    if rate in _NTSC:
        assert chosen.pixel_clock_khz == integer.pixel_clock_khz * Fraction(1000, 1001)
        assert chosen.refresh_hz == Fraction(rate * 1000, 1001)
    else:
        assert chosen == integer
        with pytest.raises(ValueError, match="fractional"):
            calculate_ovt(8, rate, fractional=True)
    if rate == 120:
        assert chosen.pixel_clock_khz == Fraction(486048000, 1001)


@pytest.mark.parametrize(("carrier", "flags"), [(_cta, 0x02), (_embedded, 0x42)])
def test_vfdb_inventory_tracks_all_declared_partners_in_the_same_slot(carrier, flags):
    wire = bytes([0xC4, flags, 0xC8, 0xFF, 1])  # RID 8, every rate index.
    modes = inventory(_document(carrier(wire))).modes
    assert tuple(m.signal.rate for m in modes) == _RATES
    for rate, mode in zip(_RATES, modes, strict=True):
        assert mode.slot == 0
        if rate not in _NTSC:
            assert tuple(mode.signals()) == (mode.signal,)
            continue
        integer, alternate = mode.signals()
        assert alternate.hz == alternate.rate == float(Fraction(rate * 1000, 1001))
        expected = Fraction(integer.pixel_clock_khz * 1000, 1001)
        assert alternate.pixel_clock_khz == expected
        assert integer.whole_clock_khz == integer.pixel_clock_khz
        if expected.denominator == 1:
            assert alternate.whole_clock_khz == expected.numerator
        else:
            with pytest.raises(ValueError, match="whole-kHz"):
                _ = alternate.whole_clock_khz
        assert "1000/1001 alternate" in mode.formula_summary()
        assert (alternate.h_total, alternate.v_total) == (integer.h_total, integer.v_total)
        assert alternate.sync == integer.sync


@pytest.mark.parametrize("carrier", [_cta, _embedded])
def test_ovt_companion_clock_is_exact_until_json_output(carrier):
    from edid_wizard.editor import inspect_document

    document = _document(carrier(bytes.fromhex("c3 01 08 82")))
    modes = inventory(document).modes
    assert len(modes) == 1 and modes[0].signal.rate == 60
    clock = Fraction(modes[0].signal.pixel_clock_khz * 1000, 1001)
    assert clock.denominator != 1
    result = json.loads(json.dumps(inspect_document(document), allow_nan=False))["modes"]
    assert result[0]["fractional_signal"]["pixel_clock_khz"] == float(clock)
    assert modes[0].fractional_signal.pixel_clock_khz == clock
    assert type(result[0]["signal"]["pixel_clock_khz"]) is int


def test_only_first_descriptor_can_be_referenced():
    payload = bytes.fromhex("01 0882 0984")
    assert supports_video_reference(payload, 166)
    for ref in (160, 161, 168, 175, 176, 254, True, 166.0):
        assert not supports_video_reference(payload, ref)
        with pytest.raises(ValueError, match="reference"):
            resolve_video_reference(payload, ref)


@pytest.mark.parametrize(("wire", "rates"), [
    ("00 08", (30, 60)), ("00 48", (24, 30, 60)), ("00 88", (25, 30, 50, 60)),
    ("00 c8", (24, 25, 30, 50, 60)), ("01 08 40", (144,)),
    ("01 88 3f", (25, 50, 100, 200, 300, 400)), ("01 08 bf", (30, 60, 120, 240, 360, 480)),
    ("02 08 00 01", (48,)), ("02 c8 ff 01", _RATES), ("03 c8 ff 01 00", _RATES),
])
def test_wire_encoding_and_size_defaults(wire, rates):
    payload = bytes.fromhex(wire)
    block = decode_video_formats(payload)
    desc, = block.descriptors
    assert (desc.rid, desc.width, desc.height, desc.aspect) == (8, 2560, 1440, "16:9")
    assert desc.rates == rates
    assert desc.fractional_rates == tuple(rate for rate in rates if rate in _NTSC)
    assert desc.preferred_rates == rates
    assert not block.prefer_fractional and not block.ycbcr420
    doc = set_video_formats(_document(_cta()), [_format(8, *rates)], descriptor_size=len(payload) - 1)
    assert _wires(doc) == [encode_cta(6, payload)]
    assert doc.cta.records[0].decoded == block


def test_mixed_sizes_expand_the_implicit_second_byte():
    doc = set_video_formats(_document(_cta()), [_format(7, 30, 60), _format(8, 48)],
                            ycbcr420=True, prefer_fractional=True)
    wire = bytes.fromhex("c7 c2 078300 080001")
    assert _wires(doc) == [wire]
    block = decode_video_formats(wire[1:])
    assert block.ycbcr420 and block.prefer_fractional
    a, b = block.descriptors
    assert a.preferred_rates == (30_000 / 1001, 60_000 / 1001)
    assert b.preferred_rates == (48_000 / 1001,)
    signals = list(video_format_signals(wire[1:]))
    assert [(slot, t.rate, rid) for slot, t, rid in signals] == [(0, 30, 7), (0, 60, 7), (1, 48, 8)]
    assert [(t.pixel_clock_khz, t.h_total, t.v_total) for _, t, _ in signals[:2]] == [
        (134112, 4064, 1100), (268800, 4000, 1120),
    ]
    assert set_video_formats(doc, [_format(7, 30, 60), _format(8, 48)]).raw == doc.raw
    result = set_video_formats(doc, [_format(7, 30, 60), _format(8, 48)], ycbcr420=False)
    assert _wires(result) == [bytes.fromhex("c7 42 078300 080001")]


@pytest.mark.parametrize("bad", [
    b"", b"\0", b"\x01\x08", b"\x02\x08\0", b"\x03\x08\x83\0", b"\0" + b"\x08" * 31,
])
def test_malformed_vfdb_framing_refused(bad):
    with pytest.raises(ValueError):
        check_video_formats_framing(bad)
    with pytest.raises(ValueError):
        decode_video_formats(bad)
    if len(bad) <= 31:
        doc = _document(_cta(encode_cta(6, bad)))
        with pytest.raises(ValueError):
            validate_complete_edid(doc.raw)
        assert doc.cta.parse_warnings


@pytest.mark.parametrize("quirk", [
    b"\0\0", b"\x00\x1d", b"\x00\x3f", b"\x04\x08", b"\x08\x08", b"\x10\x08", b"\x20\x08",
    b"\x01\x08\0", b"\x01\x08\x80", b"\x01\x08\x3f", b"\x02\x08\x83\x80",
    b"\x02\x08\x83\x02", b"\x03\x08\x83\0\x01", b"\0\x04", b"\x01\x0b\x84",
])
def test_semantic_vfdb_quirks_pass_framing_but_fail_semantic_decode(quirk):
    # D3.3: factory reserved bits / VIC overlap must not block import, backup, or unrelated edits.
    check_video_formats_framing(quirk)
    with pytest.raises(ValueError):
        decode_video_formats(quirk)
    doc = _document(_cta(encode_cta(6, quirk)))
    validate_complete_edid(doc.raw)
    assert doc.cta.parse_warnings


def test_space_limit_errors_include_used_limit_overage_and_advice():
    with pytest.raises(ValueError, match=r"need 33 bytes, limit 31 bytes \(2 bytes over\)"):
        encode_video_formats(None, [_format(8, 30, 60)] * 16, descriptor_size=2)
    cta_raw = _cta()
    with pytest.raises(ExtensionSpaceError, match=r"need 124 bytes, limit 123 bytes \(1 bytes over\)"):
        pack_cta(cta_raw, [encode_cta(2, b"\x10" * 31) for _ in range(3)] + [encode_cta(2, b"\x10" * 27)], [])
    did_raw = _checked(b"\x70\x20\x00\x02\x00" + b"\x00" * 121 + b"\xde")
    with pytest.raises(ExtensionSpaceError, match=r"need 124 bytes, limit 121 bytes \(3 bytes over\)"):
        pack_displayid(did_raw, [b"\x7f\x00\x1c" + b"\x00" * 28] * 4)
    with pytest.raises(ExtensionSpaceError, match=r"need 119 bytes, limit 118 bytes \(1 bytes over\)"):
        encode_displayid(0x7F, 0, b"\x00" * 119)


def test_framing_errors_use_plain_names_repair_hints_and_no_modulo_math():
    bad_base = bytearray(_document().raw)
    bad_base[127] ^= 1
    errors = framing_errors(bytes(bad_base))
    assert any("edid-wizard repair" in e and "--repair-checksums" in e and "mod 256" not in e for e in errors)

    bad_map = bytearray(128)
    bad_map[0] = 0xF0
    bad_map[1] = 0x70  # Claims DisplayID at extension 2, but extension 2 is CTA-861.
    map_block = bytes(bad_map[:127]) + bytes([-sum(bad_map[:127]) & 255])
    cta_block = _cta()
    unresolved = bytes(127) + b"\x00"
    doc = _document(map_block, cta_block, unresolved)
    errors = framing_errors(doc.raw)
    assert any("extension 2 (map lists DisplayID, found CTA-861)" in e for e in errors)
    assert any("Extension 3 (Unresolved extension)" in e and "resolve-defaults" in e for e in errors)

    # Multi-error validate_complete_edid uses newlines rather than pipe-joined walls of text.
    with pytest.raises(ValueError) as exc_info:
        validate_complete_edid(doc.raw)
    assert " | " not in str(exc_info.value) and "\n" in str(exc_info.value)


@pytest.mark.parametrize("item", [
    {}, 7, {"rid": 8}, {"rid": 8, "rates": 60}, {"rid": 8, "rates": [60], "extra": False},
    _format(0, 30), _format(63, 30), _format(True, 60), _format(8), _format(8, True),
    _format(8, 59.94), _format(8, 0), _format(8, 29), _format(8, 30, 30), _format(4, 60),
])
def test_malformed_typed_inputs(item):
    with pytest.raises(ValueError):
        set_video_formats(_document(_cta()), [item])


@pytest.mark.parametrize("kwargs", [
    {"descriptor_size": 0}, {"descriptor_size": 5}, {"descriptor_size": False},
    {"descriptor_size": 1}, {"descriptor_size": 2}, {"ycbcr420": 1}, {"prefer_fractional": "yes"},
])
def test_inconsistent_size_or_bad_flags(kwargs):
    with pytest.raises(ValueError):
        set_video_formats(_document(_cta()), [_format(8, 48)], **kwargs)


def test_only_explicit_rates_are_added():
    doc = _document(_cta())
    with pytest.raises(ValueError, match="separate descriptors"):
        set_video_formats(doc, [_format(8, 25, 60)])
    result = set_video_formats(doc, [_format(8, 25), _format(8, 60)])
    assert _wires(result) == [bytes.fromhex("c5 01 8801 0882")]
    assert [s.rate for _, s, _ in video_format_signals(result.cta.records[0].payload)] == [25, 60]


@pytest.mark.parametrize(("size", "count"), [(1, 30), (2, 15), (3, 10), (4, 7)])
def test_descriptor_capacity(size, count):
    doc = _document(_cta())
    items = [_format(8, 30, 60)] * count
    result = set_video_formats(doc, items, descriptor_size=size)
    assert len(result.cta.records[0].payload) == 1 + size * count
    with pytest.raises(ValueError):
        set_video_formats(doc, [*items, items[0]], descriptor_size=size)


def test_wire_preservation_and_explicit_physical_row_selection():
    # First entry uses FR24 and a noncontributing factor with no base.
    wire = bytes.fromhex("c3 01 4802")
    other = bytes.fromhex("c2 00 09")
    unrelated = bytes.fromhex("41 10")
    doc = _document(_cta(unrelated, wire, other), _cta(other))
    with pytest.raises(ValueError, match="Ambiguous"):
        set_video_formats(doc, [_format(8, 24)])
    with pytest.raises(ValueError, match="record_index"):
        set_video_formats(doc, [_format(8, 24)], record_index=0)
    same = set_video_formats(doc, [_format(8, 24)], record_index=1)
    assert same.raw == doc.raw
    result = set_video_formats(doc, [_format(8, 24)], record_index=1, prefer_fractional=True)
    assert _wires(result) == [unrelated, bytes.fromhex("c3 41 4802"), other]
    assert result.raw[256:] == doc.raw[256:]
    removed = set_video_formats(doc.with_extension(2), [])
    assert not _wires(removed)
    assert removed.raw[:256] == doc.raw[:256]


def test_first_rate_removal_relinks_ordinary_and_nested_preferences():
    video = bytes.fromhex("41 10")
    vfdb = bytes.fromhex("c2 00 07")
    # Video preference list for 30 Hz, VIC 16, 60 Hz. Native resolution references 30 Hz.
    prefs = bytes([0xE4, 13, 163, 16, 166])
    native = bytes([0xE2, 8, 163])
    doc = _document(_cta(video, vfdb, prefs), _embedded(native))
    assert check_reference(doc, 163) == 163 and check_reference(doc, 166) == 166
    with pytest.raises(ValueError):
        check_reference(doc, 168)
    result = set_video_formats(doc, [_format(7, 60)])
    assert _wires(result) == [video, bytes.fromhex("c3 01 0782"), bytes([0xE3, 13, 16, 166])]
    assert not result.displayid.nested_cta_records
    assert check_reference(result, 166) == 166
    with pytest.raises(ValueError):
        check_reference(result, 163)


def test_replacing_or_removing_first_rid_cannot_retarget_other_formats():
    first = bytes.fromhex("c2 00 07")
    second = bytes.fromhex("c2 00 08")
    prefs = bytes([0xE2, 13, 166])
    doc = _document(_cta(first, prefs), _cta(second))
    changed = set_video_formats(doc, [_format(9, 30, 60)])
    assert _wires(changed) == [bytes.fromhex("c2 00 09")]
    removed = set_video_formats(doc, [])
    assert not _wires(removed)
    assert removed.raw[256:] == doc.raw[256:]
    later = set_video_formats(doc.with_extension(2), [_format(10, 144)])
    assert later.raw[:256] == doc.raw[:256]
    assert check_reference(later, 166) == 166


def test_nested_first_vfdb_wins_and_inventory_keeps_physical_locations():
    first = bytes.fromhex("c3 01 0840")  # RID 8, 144 Hz
    second = bytes.fromhex("c2 00 07")   # RID 7, 30 and 60 Hz
    prefs = bytes([0xE2, 13, 169])
    doc = _document(_embedded(first), _cta(second, prefs))
    assert check_reference(doc, 169) == 169
    with pytest.raises(ValueError):
        check_reference(doc, 166)
    found = inventory(doc)
    assert not found.unresolved
    assert [(m.block, m.record, m.slot, m.code, m.signal.rate) for m in found.modes] == [
        (1, 0, 0, 8, 144), (2, 0, 0, 7, 30), (2, 0, 0, 7, 60),
    ]
    result = set_video_formats(doc, [])
    assert _wires(result) == [prefs]
    assert result.raw[:256] == doc.raw[:256]


def test_registry_roundtrip_and_inspection():
    from edid_wizard.editor import edit_document, editor_catalog

    doc = _document(_cta())
    op = {"type": "set_video_formats", "params": {"formats": [_format(8, 144)]}}
    edited = edit_document(doc.raw, [op])
    assert _wires(edited) == [bytes.fromhex("c3 01 0840")]
    assert editor_catalog()["video_formats"] == video_format_catalog()
    assert edit_document(edited.raw, [op]).raw == edited.raw


@pytest.mark.parametrize("embedded", [False, True], ids=["physical", "embedded"])
def test_vfdb_420_applies_to_each_descriptor_in_its_own_block(embedded):
    from edid_wizard.validation import hdmi_vrr_signals, link_limits, validate_candidate
    from tests.test_cta_records import _synthetic
    from tests.test_displayid_records import _record, _section

    # CTA-861.7 §7.5.17.4. The VFDB grants 4:2:0 to all of its VFDs.
    # A separate RGB-only DisplayID interface does not clear that CTA permission.
    hdmi = bytes.fromhex("67 03 0c 00 10 00 00 44")
    forum = bytes.fromhex("6a d8 5d c4 01 64 80 00 00 30 90")  # 500 Mcsc, VRR 48–144.
    interface = _record(0x26, b"\x02" + bytes(8))

    def panel(flags):
        vfdb = encode_cta(6, bytes([flags, 8, 64, 9, 64]))
        rgb = bytes.fromhex("c3 01 07 40")
        if embedded:
            return _synthetic(_cta(hdmi, forum), _section(interface, _record(0x81, vfdb + rgb)))
        return _synthetic(_cta(hdmi, forum, vfdb, rgb), _section(interface))

    source, changed = panel(0x81), panel(0x01)
    modes = inventory(source)
    assert [(m.code, m.signal.pixel_clock_khz, m.ycbcr420) for m in modes.supported()
            if m.source.endswith("Video format")] == [
        (8, 589248, True), (9, 800928, True), (7, 683568, False),
    ]
    # Only RID 9 has an HDMI 4:2:0 path. RID 8 is below 590 MHz, and
    # the independent RID 7 descriptor did not grant the encoding.
    def at_144(doc):
        signals = hdmi_vrr_signals(doc, inventory(doc), link_limits(doc))
        return [s.pixel_clock_khz for s in signals if s.hz == 144]

    assert at_144(source) == [800928]
    assert not at_144(changed)
    validate_candidate(source.raw, source.raw)
    with pytest.raises(ValueError, match="HDMI VRR maximum"):
        validate_candidate(source.raw, changed.raw)
