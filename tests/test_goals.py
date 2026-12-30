"""Whole-document restrictions with independent decoder and delivery checks."""

from collections import Counter

import pytest

from edid_wizard.layout import (
    checksum_block,
    collections,
    cta_records,
    displayid_records,
    encode_cta,
    encode_displayid,
    pack_cta,
)
from edid_wizard.modifier.base import set_cvt_timings, set_established_timings_iii, set_standard_timings
from edid_wizard.modifier.goals import cap_refresh, limit_color_depth, set_vrr_goal
from edid_wizard.modifier.hdmi import set_freesync_range, set_vrr_range
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import validate_candidate, validate_export
from edid_wizard.video_formats import decode_video_formats, encode_video_formats, resolve_video_reference
from tests.test_signal_limits_checks import edid


def _document(lg, *extensions, modern=False):
    base = bytearray(lg.base.raw)
    base[126] = len(extensions)
    if modern:
        base[19], base[20], base[24] = 4, 0xC5, 0x18
        base[72:126] = (b"\0\0\0\x10" + bytes(14)) * 3
    return parse_edid(checksum_block(base) + b"".join(extensions))


def _cta(*records, dtds=(), flags=0):
    return pack_cta(checksum_block(bytes([2, 3, 4, flags]).ljust(128, b"\0")), records, dtds)


def _did(*records, version=0x20):
    data = b"".join(records)
    payload = bytes([version, len(data), 2, 0]) + data
    return checksum_block((b"\x70" + payload + bytes([-sum(payload) & 255])).ljust(128, b"\0"))


def _confirmed(source, target, cap=None, *, nominal=True):
    before, after = inventory(source), inventory(target)
    assert not before.unresolved and not after.unresolved
    if cap is None:
        expected = [m.signal for m in before.modes]
    elif nominal:
        above = set(before.above(cap, nominal=True))
        expected = [m.signal for m in before.modes if m not in above]
    else:
        expected = [m.signal for m in before.modes if m.signal.ceiling_hz <= cap]
    assert Counter(expected) == Counter(m.signal for m in after.modes)
    validate_export(source.raw, target.raw)
    validate_candidate(source.raw, target.raw)


@pytest.mark.parametrize(("cap", "removed"), [(144, 0), (120, 3), (100, 7), (60, 16)])
def test_refresh_removes_every_higher_mode_and_updates_ranges(lg_g4, cap, removed):
    source = lg_g4.raw
    strict_result = cap_refresh(lg_g4, cap, strict=True)
    _confirmed(lg_g4, strict_result, cap, nominal=False)
    assert len(inventory(strict_result).modes) == 48 - removed
    assert not inventory(strict_result).above(cap, nominal=False)
    assert max(m.signal.hz for m in inventory(strict_result).modes) <= cap
    if cap == 60:
        assert any(m.signal.rate == 60 and m.signal.hz > 60.3 for m in inventory(lg_g4).modes)
        assert not any(m.signal.hz > 60 for m in inventory(strict_result).modes)
    assert len(strict_result.displayid.timings) == (3 if cap >= 144 else 0)
    assert strict_result.base.display_range_limits.max_v_rate_hz == cap
    assert strict_result.cta.hf_vsdb.vrr_max_hz == (cap if cap >= 100 else 0)
    assert strict_result.cta.hf_vsdb.vrr_enabled
    assert strict_result.cta.amd_vsdb.max_refresh_rate_hz == cap
    assert cap_refresh(strict_result, cap, strict=True).raw == strict_result.raw
    assert (strict_result.raw == source) is (removed == 0)
    assert lg_g4.raw == source

    # Default nominal matching preserves standard 60.317/60.004/60.020 Hz DMT modes.
    nom_result = cap_refresh(lg_g4, cap)
    _confirmed(lg_g4, nom_result, cap, nominal=True)
    assert not inventory(nom_result).above(cap)
    if cap == 60:
        assert any(m.signal.rate == 60 and m.signal.hz > 60.3 for m in inventory(nom_result).modes)
    assert cap_refresh(nom_result, cap).raw == nom_result.raw


def test_full_sequence_is_a_restriction_and_keeps_audio_and_hdr(lg_g4):
    result = limit_color_depth(set_vrr_goal(cap_refresh(lg_g4, 100), 48, 100), 8, remove_dolby_vision=True)
    _confirmed(lg_g4, result, 100)
    assert result.cta.audio_data_block == lg_g4.cta.audio_data_block
    assert result.cta.hdr_static == lg_g4.cta.hdr_static
    assert result.cta.hf_vsdb.max_frl_rate == lg_g4.cta.hf_vsdb.max_frl_rate


def test_promote_existing_cta_timing_when_last_base_timing_is_removed(lg_g4):
    low = lg_g4.raw[54:72]
    doc = _document(lg_g4, _cta(encode_cta(7, bytes([13, 129, 130])), dtds=[low], flags=2))
    base = bytearray(doc.base.raw)
    base[54:72] = base[72:90]
    base[72:90] = b"\0\0\0\x10" + bytes(14)
    source = parse_edid(checksum_block(base) + doc.raw[128:])
    result = cap_refresh(source, 100)
    _confirmed(source, result, 100)
    assert result.base.raw[54:72] == low
    assert not result.cta.detailed_timings
    assert result.cta.native_dtds == 1 and result.cta.video_preferences == [129]


@pytest.mark.parametrize("triple", ["c1 18 68", "0c 28 68"])
def test_refresh_preserves_untouched_vtb_preference(lg_g4, triple):
    def vtb(codes):
        return checksum_block((bytes((16, 1, 0, len(codes) // 3, 0)) + codes).ljust(128, b"\0"))

    original = bytes.fromhex(triple)
    source = _document(lg_g4, vtb(bytes.fromhex("7f 14 62") + original), modern=True)
    result = cap_refresh(source, 60)
    assert result.extension(1).raw == vtb(original)
    _confirmed(source, result, 60)


def test_base_vtb_and_cvt_lists_preserve_remaining_order(lg_g4):
    vtb = checksum_block(b"\x10\x01".ljust(128, b"\0"))
    d = _document(lg_g4, vtb, modern=True)
    d = set_standard_timings(d, [(1280 + 8 * i, "16:9", 75 if i == 6 else 60) for i in range(8)])
    d = set_standard_timings(d, [(1600, "16:9", 75), (1920, "16:9", 60)], target="vtb")
    d = set_standard_timings(d, [(1600, "16:9", 85), (1280, "16:9", 60)], target="additional")
    d = set_established_timings_iii(d, [1, 21, 22, 74])
    for target in ("base", "vtb"):
        d = set_cvt_timings(d, [(1080, "16:9", 75, [50, 60, 75], True)], target=target)
    result = cap_refresh(d, 60)
    _confirmed(d, result, 60)
    assert len(result.base.standard_timings) == 8
    assert result.base.standard_timings[-1].h_active == 1920
    assert not result.extension(1).decoded.standard_timings
    for section in (result.base, result.extension(1).decoded):
        (code,) = section.cvt_timings
        assert code.preferred_rate == 60 and set(code.rates) == {50, 60} and code.reduced_blanking
    assert len(result.base.additional_standard_timings) == 1


def test_nested_vfdb_splits_shared_rate_factors_and_keeps_preferences(lg_g4):
    encoded = encode_video_formats(None, [{"rid": 8, "rates": [50, 60, 100, 120]}], prefer_fractional=True)
    nested = encode_cta(6, encoded)
    d = _document(lg_g4, _did(encode_displayid(0x81, 0, nested)))
    result = cap_refresh(d, 100)
    _confirmed(d, result, 100)
    block = decode_video_formats(result.displayid.nested_cta_records[0].payload)
    assert [x.rid for x in block.descriptors] == [8, 8] and block.prefer_fractional
    assert [set(x.rates) for x in block.descriptors] == [{50, 100}, {60}]


@pytest.mark.parametrize("nested", [False, True])
def test_refresh_split_preserves_surviving_vfd_links_and_each_block_preference(nested):
    first = bytes.fromhex("c3 c1 88 86")  # RID 8 at 50/60/100/120, fractional preference, Y420.
    second = bytes.fromhex("c3 01 89 86")  # Independent integer preference.
    native = bytes.fromhex("e7 08 a6 01 a7 14 b8 0b")  # A7 is part of the width, not a second reference.
    links = [bytes.fromhex("41 10"), bytes.fromhex("e5 0d a6 10 a5 a8"), native]
    if nested:
        blocks = _cta(*links), _did(encode_displayid(0x81, 0, first + second))
    else:
        blocks = _cta(first), _did(encode_displayid(0x81, 0, second + b"".join(links)))
    source = parse_edid(edid(*blocks))
    result = cap_refresh(source, 100)
    _confirmed(source, result, 100)
    rows = [r.wire for group in collections(result) for r in group]
    formats = [bytes.fromhex("c5 c1 88 82 88 04"), bytes.fromhex("c5 01 89 06 09 82")]
    kept = [links[0], bytes.fromhex("e4 0d a6 10 a5"), native]
    assert rows == (kept + formats if nested else formats + kept)
    target = resolve_video_reference(first[1:], 166)
    assert target.fractional and resolve_video_reference(formats[0][1:], 166) == target
    assert cap_refresh(result, 100).raw == result.raw


def test_refresh_split_refuses_conflicting_vfd_links_and_keeps_a_single_100_hz_link():
    first = bytes.fromhex("c3 41 88 86")
    native = bytes.fromhex("e2 08 a7")
    source = parse_edid(edid(_cta(first, bytes.fromhex("e2 0d a6"), native)))
    with pytest.raises(ValueError, match="60 Hz and 100 Hz.*Edit the video preference or native resolution"):
        cap_refresh(source, 100)
    source = parse_edid(edid(_cta(first, native)))
    result = cap_refresh(source, 100)
    _confirmed(source, result, 100)
    assert [r.wire for r in cta_records(result.cta.raw)] == [bytes.fromhex("c5 41 88 06 08 82"), native]


def test_nested_regular_and_420_only_and_positional_references(lg_g4):
    regular = encode_cta(2, bytes([63, 144]))
    only = encode_cta(7, bytes([14, 118, 97]))
    cap = encode_cta(7, bytes([15, 2]))
    refs = encode_cta(7, bytes([13, 63, 16, 118, 97]))
    source = _document(lg_g4, _did(encode_displayid(0x81, 0, regular + only + cap + refs)))
    result = cap_refresh(source, 100)
    _confirmed(source, result, 100)
    assert [r.payload for group in collections(result) for r in group] == [
        bytes([144]),
        bytes([14, 97]),
        bytes([15, 1]),
        bytes([13, 16, 97]),
    ]


def test_displayid_bitmap_and_formula_lists(lg_g4):
    bits = ((1 << 15) | (1 << 62)).to_bytes(8, "little")
    did = _did(encode_displayid(8, 0, bits), encode_displayid(6, 0x40, bytes([63, 16])), version=0x12)
    d = _document(lg_g4, did)
    result = cap_refresh(d, 100)
    _confirmed(d, result, 100)
    first, second = displayid_records(result.displayid.raw)
    assert first.payload == (1 << 15).to_bytes(8, "little") and second.payload == bytes([16])


@pytest.mark.parametrize(("cap", "first"), [(60, 2), (61, 1)])
def test_cta_displayid_short_references_follow_surviving_slots(lg_g4, cap, first):
    # The second and third slots both advertise 60 Hz. RB3 runs at
    # 60.021 Hz after the 350 ppm adjustment. RB2 is exactly 60 Hz.
    items = bytes.fromhex("03 7f07 3704 77 03 7f07 3704 3b 02 7f07 3704 3b")
    cta = _cta(
        encode_cta(7, b"\x2a\x00" + items),
        encode_cta(7, bytes([0x23, 1, 72, 73])),
        encode_cta(7, bytes([13, 145, 146, 147, 254])),
    )
    d = _document(lg_g4, cta)
    result = cap_refresh(d, cap, strict=True)
    _confirmed(d, result, cap, nominal=False)
    assert result.cta.video_preferences == ([145] if cap == 60 else [145, 146])
    assert cta_records(result.cta.raw)[0].payload == b"\x2a\0" + items[6 * first:]
    if cap == 60:
        nom = cap_refresh(d, cap)
        _confirmed(d, nom, cap, nominal=True)
        assert nom.cta.video_preferences == [145, 146]


@pytest.mark.parametrize("maximum", [8, 10, 12, 16])
def test_deep_color_explicit_dolby_choice_and_dsc_component_flags(lg_g4, maximum):
    if maximum < 12:
        with pytest.raises(ValueError, match="Remove Dolby Vision from this EDID"):
            limit_color_depth(lg_g4, maximum)
    result = limit_color_depth(lg_g4, maximum, remove_dolby_vision=maximum < 12)
    _confirmed(lg_g4, result)
    hdmi, hf = result.cta.hdmi_vsdb, result.cta.hf_vsdb
    assert hdmi.dc_30bit == hdmi.dc_y444 == hf.dc_420_30bit == hf.dsc_10bpc == (maximum >= 10)
    assert hdmi.dc_36bit == hf.dc_420_36bit == hf.dsc_12bpc == (maximum >= 12)
    assert result.cta.ycbcr422 == (maximum >= 12)
    assert bool(result.cta.dolby_vision_vsdb) == (maximum >= 12)
    assert hf.dsc_1p2 == lg_g4.cta.hf_vsdb.dsc_1p2
    assert result.base.raw == lg_g4.base.raw
    assert limit_color_depth(result, maximum).raw == result.raw


def test_displayid_input_and_native_depth_are_independent(lg_g4):
    params = encode_displayid(1, 0, bytes(11) + b"\xbb")
    interface = encode_displayid(0x0F, 0, bytes.fromhex("31 11 3f 3f 1f 00 00 00 00 00"))
    d = _document(lg_g4, _did(params, interface, version=0x12), modern=True)
    result = limit_color_depth(d, 8)
    _confirmed(d, result)
    assert result.base.features.video_input.bit_depth == 8
    assert result.base.raw[24] & 24 == 8
    assert result.displayid.display_params.color_depth == 8
    assert result.displayid.display_params.native_color_depth == 12
    assert result.displayid.interface_features.rgb == (6, 8)
    assert result.displayid.interface_features.ycbcr422 == (8,)


def test_displayid_v2_and_vesa_input_depth_preserve_panel_bits(lg_g4):
    interface = encode_displayid(0x26, 0, bytes.fromhex("3f 3f 1f 1f 02 00 00 00 00"))
    vesa = bytearray(31)
    vesa[0], vesa[20] = 2, 0xBD
    d = _document(lg_g4, _did(interface, encode_displayid(0x81, 0, encode_cta(7, bytes(vesa)))))
    result = limit_color_depth(d, 10)
    _confirmed(d, result)
    assert result.displayid.interface_features.ycbcr420 == (8, 10)
    assert result.displayid.nested_cta_records[0].payload[20] == 0x9D


def test_unknown_vendor_and_empty_input_maps_fail_without_partial_changes(lg_g4):
    d = _document(lg_g4, _cta(encode_cta(3, b"\x01\x02\x03\x04")))
    with pytest.raises(ValueError, match="unknown vendor"):
        limit_color_depth(d, 8, remove_dolby_vision=True)
    d = _document(lg_g4, _did(encode_displayid(0x26, 0, bytes([8]) + bytes(8))))
    with pytest.raises(ValueError, match="No advertised DisplayID"):
        limit_color_depth(d, 8)


def test_vrr_does_not_remove_fixed_modes_or_conflate_continuous_frequency(lg_g4):
    source = lg_g4.raw
    result = set_vrr_goal(lg_g4, 48, 120)
    _confirmed(lg_g4, result)
    assert result.base.display_range_limits == lg_g4.base.display_range_limits
    assert result.cta.hf_vsdb.vrr_min_hz == result.cta.amd_vsdb.min_refresh_rate_hz == 48
    assert result.cta.hf_vsdb.vrr_max_hz == result.cta.amd_vsdb.max_refresh_rate_hz == 120
    muted = set_vrr_goal(result, 0, 0)
    _confirmed(lg_g4, muted)
    assert not muted.cta.hf_vsdb.vrr_enabled and not muted.cta.amd_vsdb.freesync_supported
    assert muted.cta.hf_vsdb.allm == result.cta.hf_vsdb.allm
    assert set_vrr_goal(muted, 0, 0).raw == muted.raw
    with pytest.raises(ValueError, match="No enabled"):
        set_vrr_goal(muted, 48, 100)
    with pytest.raises(ValueError, match="below"):
        set_vrr_goal(result, 40, 120)
    assert lg_g4.raw == source


def test_mode_dependent_hdmi_maximum_and_muted_amd(lg_g4):
    d = set_freesync_range(set_vrr_range(lg_g4, 40, 0), 40, 144, enabled=False)
    result = set_vrr_goal(d, 48, 120)
    _confirmed(d, result)
    assert result.cta.amd_vsdb == d.cta.amd_vsdb
    assert result.cta.hf_vsdb.vrr_max_hz == 120
    with pytest.raises(ValueError, match="exceeds"):
        set_vrr_goal(d, 48, 144)
    with pytest.raises(ValueError, match="Cap the refresh"):
        set_vrr_goal(d, 48, 60)
    capped = cap_refresh(d, 60)
    assert capped.cta.hf_vsdb.vrr_max_hz == 0
    assert set_vrr_goal(capped, 40, 60).raw == capped.raw


def test_displayid_adaptive_goals_need_a_surviving_nominal_rb3_rate(lg_g4):
    rb3 = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 77 03 7f07 3704 63 03 7f07 3704 4f"))
    adaptive = encode_displayid(0x2B, 0, bytes.fromhex("10 00 00 77 00 00"))
    source = _document(lg_g4, _did(rb3, adaptive), modern=True)
    for cap, remaining in ((120, 100), (110, 100), (100, 80), (80, None)):
        capped = cap_refresh(source, cap, strict=True)
        _confirmed(source, capped, cap, nominal=False)
        intervals = [(r.min_hz, r.max_hz) for r in capped.displayid.adaptive_sync]
        assert intervals == ([(0, remaining)] if remaining else [])
        assert cap_refresh(capped, cap, strict=True).raw == capped.raw
    nom_100 = cap_refresh(source, 100)
    _confirmed(source, nom_100, 100, nominal=True)
    assert [(r.min_hz, r.max_hz) for r in nom_100.displayid.adaptive_sync] == [(0, 100)]
    restricted = set_vrr_goal(source, 48, 100)
    _confirmed(source, restricted)
    band, = restricted.displayid.adaptive_sync
    assert (band.min_hz, band.max_hz) == (48, 100)
    with pytest.raises(ValueError, match="CVT-RB3"):
        set_vrr_goal(source, 48, 110)
    with pytest.raises(ValueError, match="positive"):
        set_vrr_goal(source, 0, 100)
    assert not set_vrr_goal(source, 0, 0).displayid.adaptive_sync


def test_displayid_dynamic_and_adaptive_every_slot_with_extensions(lg_g4):
    dynamic = encode_displayid(0x25, 1, bytes.fromhex("ff0000 ffff0f 30 42 81"))
    adaptive = encode_displayid(0x2B, 0x10, bytes.fromhex("05 0a 30 41 01 05 aa 04 00 24 2b 01 06 bb"))
    rb3 = encode_displayid(0x2A, 0x10, bytes.fromhex("03 7f07 3704 17 01"))  # 280 Hz nominal
    d = _document(lg_g4, _did(dynamic, adaptive, rb3), modern=True)
    result = set_vrr_goal(d, 50, 280)
    _confirmed(d, result)
    assert [(r.min_hz, r.max_hz) for r in result.displayid.adaptive_sync] == [(50, 280), (50, 280)]
    assert result.displayid.timing_ranges[0].max_hz == 280
    a, b, timing = displayid_records(result.displayid.raw)
    assert timing.wire == rb3
    assert a.payload[8] == 0x81 and b.payload[6::7] == b"\xaa\xbb"
    with pytest.raises(ValueError, match="Adaptive-Sync"):
        set_vrr_goal(d, 50, 310)
    muted = set_vrr_goal(result, 0, 0)
    _confirmed(d, muted)
    assert not muted.displayid.timing_ranges and not muted.displayid.adaptive_sync


@pytest.mark.parametrize(
    ("fn", "args"),
    [
        (cap_refresh, (True,)),
        (cap_refresh, ("60",)),
        (cap_refresh, (0,)),
        (cap_refresh, (1,)),
        (limit_color_depth, (9,)),
        (limit_color_depth, (8.0,)),
        (set_vrr_goal, (False, 0)),
        (set_vrr_goal, (40, 0)),
        (set_vrr_goal, (120, 40)),
        (set_vrr_goal, (30, 120)),
    ],
)
def test_bad_or_unsafe_goals_are_not_coerced(lg_g4, fn, args):
    with pytest.raises(ValueError):
        fn(lg_g4, *args)


def test_incomplete_mode_inventory_and_corrupt_input_refused(lg_g4):
    invalid = _document(lg_g4, checksum_block(bytes([0x69]).ljust(128, b"\0")))
    with pytest.raises(ValueError, match="Cannot verify"):
        cap_refresh(invalid, 100)
    d = parse_edid(lg_g4.raw)
    d.raw = d.raw[:-1] + bytes([d.raw[-1] ^ 1])
    with pytest.raises(ValueError, match="checksum"):
        set_vrr_goal(d, 0, 0)
