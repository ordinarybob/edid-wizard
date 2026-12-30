"""Range authority, explicit modes and modes inferred by generic Linux DRM."""

import pytest

from edid_wizard.diagnostics import drm_mode_aliases, drm_mode_projections, drm_mode_signal
from edid_wizard.editor import edit_document, review_document
from edid_wizard.layout import checksum_block, encode_cta, encode_displayid, pack_cta
from edid_wizard.modifier import (
    cap_refresh,
    set_cvt_timings,
    set_display_range_limits,
    set_displayid_range,
    set_vrr_goal,
    set_vrr_range,
)
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import drm_inferred_modes, validate_candidate, validate_draft, validate_export
from tests.test_delivery import _display
from tests.test_displayid_records import _section
from tests.test_signal_limits_checks import VGA

_DUMMY = b"\0\0\0\x10" + bytes(14)
_INTERLACED = bytes.fromhex("01 1d 80 18 71 1c 16 20 58 2c 25 00 48 20 42 00 00 9e")
_GTF = bytes.fromhex("00 1a 58 58 02 80 28")
_CVT = bytes.fromhex("11 00 f0 c0 38 00 3c")  # 1920 pixels, 4:3 and 16:9, standard and reduced blanking.


def _document(*, revision=4, support=1, continuous=True, clock=14850, descriptor=None, extensions=()):
    raw = bytearray(_display(clock, limit=30))
    raw[19], raw[24] = revision, 2 | int(continuous)
    if support is None:
        raw[72:90] = _DUMMY
    else:
        raw[82] = support
        if support in (2, 4):
            raw[83:90] = _GTF if support == 2 else _CVT
    if descriptor:
        raw[54:72] = descriptor
    raw[90:126] = _DUMMY * 2
    raw[126] = len(extensions)
    return parse_edid(checksum_block(raw) + b"".join(extensions))


def _change(doc, offset, data):
    raw = bytearray(doc.base.raw)
    raw[offset:offset + len(data)] = data
    return parse_edid(checksum_block(raw) + doc.raw[128:])


def _deny(original, candidate, reason):
    validate_draft(candidate.raw)
    with pytest.raises(ValueError, match=reason):
        validate_candidate(original.raw, candidate.raw)
    result = review_document(original.raw, candidate.raw)
    assert result["can_draft"] and not result["can_activate"]


def _static(*flags, minimum=24, maximum=144):
    # 10 kHz–300 MHz, 15–170 kHz. Blanking minima 32 pixels and 10 lines.
    body = bytes.fromhex("00 00 00 2f 75 00 0f aa 20 00") + bytes([minimum, maximum, 10, 0])
    return _section(*(encode_displayid(9, 0, body + bytes([flag])) for flag in flags), version=0x13)


@pytest.mark.parametrize("revision,support", [(3, 0), (4, 1)])
def test_frequency_inference_cannot_be_enabled_by_the_override(revision, support):
    original = _document(revision=revision, support=support, continuous=False)
    changed = _change(original, 24, b"\x03")
    _deny(original, changed, "continuous frequency")
    validate_candidate(changed.raw, original.raw)


def test_missing_range_and_separate_maxima_do_not_authorize_a_new_signal():
    original = _document(support=None, continuous=False)
    changed = _change(original, 54, (7425).to_bytes(2, "little"))
    _deny(original, changed, "no original display range")
    _deny(original, _document(continuous=False), "no range")
    validate_candidate(original.raw, _change(original, 23, b"\x77").raw)


@pytest.mark.parametrize("slot", ["base", "cta"])
def test_duplicate_range_cannot_hide_an_expansion_or_authorize_modes(slot):
    original = _document()
    wide = bytes.fromhex("00 00 00 fd 00 01 ff 01 ff ff 01 0a") + b" " * 6
    if slot == "base":
        duplicate = _change(original, 90, wide)
    else:
        cta = pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), [], [wide])
        duplicate = _document(extensions=[cta])
    _deny(original, duplicate, "unambiguous")
    _deny(duplicate, _change(duplicate, 54, (7425).to_bytes(2, "little")), "unambiguous")
    validate_candidate(duplicate.raw, _change(duplicate, 23, b"\x77").raw)
    with pytest.raises(ValueError):
        cap_refresh(duplicate, 100)


@pytest.mark.parametrize("position,byte", [(76, 1), (77, 0), (79, 0), (81, 0), (82, 3)])
def test_reserved_or_unreliable_fields_do_not_authorize_new_signals(position, byte):
    original = _document()
    bad = _change(original, position, bytes([byte]))
    _deny(original, bad, "range")
    _deny(bad, _change(bad, 54, (7425).to_bytes(2, "little")), "range")
    validate_candidate(bad.raw, bad.raw)


def test_range_only_is_discrete_without_feature_bit_and_continuous_with_it():
    discrete = _document(continuous=False)
    _deny(discrete, _document(continuous=False, clock=7425), "discrete")
    validate_candidate(_document().raw, _document(clock=7425).raw)
    _deny(_document(), _document(descriptor=_INTERLACED), "interlaced")


@pytest.mark.parametrize("support", [0, 1, 2, 4])
def test_noncontinuous_sources_cannot_authorize_polarity_or_new_scan_changes(support):
    # E-EDID A2 p. 40 requires bit 0 for formulas. A contradictory descriptor
    # is still inspectable and may retain the display's own listed timings.
    original = _document(support=support, continuous=False)
    validate_candidate(original.raw, original.raw)
    _deny(original, _change(original, 71, bytes([original.raw[71] ^ 2])), "discrete")
    _deny(original, _change(original, 54, (7425).to_bytes(2, "little")), "discrete")
    validate_candidate(original.raw, _change(original, 23, b"\x77").raw)


@pytest.mark.parametrize(("continuous", "support", "vic", "reason"), [
    (False, 1, 4, "discrete"),
    (False, None, 4, "no original display range"),
    (True, 1, 5, "interlaced operation"),
])
def test_new_signal_needs_the_same_support_in_cta_and_displayid(continuous, support, vic, reason):
    def profile(*extensions):
        return _document(continuous=continuous, support=support, extensions=extensions)

    # VIC 4 is 720p60, VIC 5 is 1080i60. All three encodings describe the same wire timing.
    cta = pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), [encode_cta(2, bytes([vic]))], [])
    bitmap = _section(encode_displayid(8, 0, (1 << (vic - 1)).to_bytes(8, "little")), version=0x12)
    type_viii = _section(encode_displayid(0x23, 0x41, bytes([vic])))
    source = profile()
    visible = profile(cta)
    for extension in (cta, bitmap, type_viii):
        changed = profile(extension)
        mode, = (m for m in inventory(changed).supported() if m.block)
        assert (drm_mode_signal(changed, mode) is not None) == (extension == cta)
        validate_export(source.raw, changed.raw)
        _deny(source, changed, reason)
        # Once declared, a signal can move without needing a new range.
        validate_candidate(visible.raw, changed.raw)
        validate_candidate(changed.raw, visible.raw)


def test_invisible_cta_timing_needs_a_nondiscrete_static_displayid_range():
    # Type X 1080p60 RB2 fits the 1.x clock range and both blanking minima.
    wire = encode_cta(7, bytes.fromhex("2a 00 02 7f07 3704 3b"))
    timing = pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), [wire], [])

    def profile(flags, *extra):
        return _document(support=None, continuous=False, extensions=[*extra, _static(flags)])

    validate_export(profile(0x70).raw, profile(0x70, timing).raw)
    _deny(profile(0x70), profile(0x70, timing), "outside DisplayID timing ranges")
    validate_candidate(profile(0x60).raw, profile(0x60, timing).raw)


@pytest.mark.parametrize("carrier", ["Type IX", "Type X", "CTA", "embedded CTA"])
def test_fractional_companion_needs_independent_discrete_support(carrier):
    def profile(flag, *, continuous=False):
        timing = bytes([flag]) + bytes.fromhex("7f07 3704 3b")
        if carrier in ("Type IX", "Type X"):
            ext = _section(encode_displayid(0x24 if carrier == "Type IX" else 0x2A, 0, timing))
        else:
            row = encode_cta(7, b"\x2a\x00" + timing)
            if carrier == "CTA":
                ext = pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), [row], [])
            else:
                ext = _section(encode_displayid(0x81, 0, row))
        return _document(continuous=continuous, extensions=[ext])

    original, both = profile(0x02), profile(0x12)
    validate_export(original.raw, both.raw)
    _deny(original, both, "59.940 Hz.*discrete")
    validate_candidate(both.raw, original.raw)
    validate_candidate(profile(0x02, continuous=True).raw, profile(0x12, continuous=True).raw)


def test_equivalent_dtd_vic_and_displayid_signals_survive_discrete_mode_checks():
    original = _document(continuous=False)
    cta = pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), [encode_cta(2, b"\x10")], [])
    type7 = bytes.fromhex("13 44 02 04 7f 07 17 01 57 80 2b 00 37 04 2c 00 03 80 04 00")
    did = _section(encode_displayid(0x22, 2, type7))
    both = _document(continuous=False, extensions=[cta, did])
    validate_candidate(original.raw, both.raw)
    validate_candidate(both.raw, _document(continuous=False, extensions=[did, cta]).raw)
    # Replacing a separate-sync polarity is a distinct signal even at the same clock.
    _deny(_change(original, 71, b"\x1c"), both, "discrete")
    _deny(_change(original, 69, b"\x01"), both, "discrete")
    _deny(_change(original, 62, b"\x59"), both, "discrete")


def test_formula_change_cannot_advertise_vrr_or_redefine_the_secondary_curve():
    gtf = _document(support=2)
    _deny(gtf, _document(), "formula")
    _deny(gtf, _change(gtf, 85, b"\x5a"), "GTF")
    validate_candidate(gtf.raw, _document(continuous=False).raw)


def test_cvt_width_precision_and_supported_blanking_are_independent():
    original = _document(support=4)
    _deny(original, _change(original, 85, b"\0"), "CVT active width")
    _deny(original, _change(original, 85, b"\xf1"), "CVT active width")
    _deny(original, _change(original, 85, b"\xe0"), "edited CVT active width")
    _deny(original, _change(original, 86, b"\xe0"), "CVT capabilities")
    restricted = _change(original, 87, b"\x28")
    _deny(restricted, original, "CVT capabilities")
    precise = set_display_range_limits(original, max_pixel_clock_mhz=299.75)
    validate_candidate(original.raw, precise.raw)
    _deny(precise, original, "expands")
    _deny(precise, _change(precise, 54, (30000).to_bytes(2, "little")), "299.75 MHz")
    width_2048 = _change(original, 84, b"\x01\x00")
    _deny(width_2048, _change(width_2048, 84, b"\x02\x00"), "CVT active width")


@pytest.mark.parametrize("steps", [40, 63])
def test_cvt_correction_cannot_hide_an_extra_coarse_clock_unit(steps):
    # A 10 MHz increase in the coarse byte is masked by 40 extra correction steps.
    clock = 310 - steps / 4
    original = set_display_range_limits(_document(support=4), max_pixel_clock_mhz=clock)
    assert original.raw[81] == 30 and original.raw[84] == (steps - 40) << 2
    malformed = _change(_change(original, 81, b"\x1f"), 84, bytes([steps << 2]))
    assert malformed.base.display_range_limits.max_pixel_clock_mhz == clock
    validate_export(malformed.raw, original.raw)
    for validate in (validate_export, validate_candidate):
        validate(malformed.raw, malformed.raw)
        with pytest.raises(ValueError, match="CVT clock correction"):
            validate(original.raw, malformed.raw)


def test_continuous_flag_cannot_be_cleared_with_a_formula_still_enabled():
    for revision, support in [(3, 2), (4, 0), (4, 2), (4, 4)]:
        doc = _document(revision=revision, support=support)
        _deny(doc, _change(doc, 24, b"\x02"), "continuous frequency")


@pytest.mark.parametrize("offset,mask,aspect,reason", [
    (87, 0x30, "16:9", "standard CVT blanking"),  # Only reduced blanking is advertised.
    (86, 0x40, "4:3", "CVT aspect ratio"),  # Only 16:9 is advertised.
    (86, 0x50, "15:9", "CVT aspect ratio"),  # FD bit 4 is 5:4, not the fourth F8 aspect.
])
def test_unlisted_f8_timing_needs_original_formula_support(offset, mask, aspect, reason):
    timing = [(612, aspect, 60, [60], False)]
    source = _change(_document(support=4), offset, bytes([mask]))
    proposed = set_cvt_timings(source, timing)
    validate_export(source.raw, proposed.raw)
    _deny(source, proposed, reason)
    # Explicit listings and an independent static DisplayID range remain valid evidence.
    validate_candidate(proposed.raw, _change(proposed, 23, b"\x77").raw)
    independent = _change(_document(support=4, extensions=[_static(0x60)]), offset, bytes([mask]))
    validate_candidate(independent.raw, set_cvt_timings(independent, timing).raw)
    for capabilities in (b"\xc8", b"\x00"):  # Explicit support or no aspect list.
        supported = _change(_document(support=4), 86, capabilities)
        validate_candidate(supported.raw, set_cvt_timings(supported, timing).raw)


@pytest.mark.parametrize("target", ["base", "vtb"])
@pytest.mark.parametrize(("mask", "missing"), [(0x28, "reduced"), (0x30, "standard")])
def test_unlisted_cvt_checks_each_advertised_blanking_type(target, mask, missing):
    sections = [checksum_block(b"\x10\x01".ljust(128, b"\0"))] if target == "vtb" else []
    source = _change(_document(support=4, extensions=sections), 87, bytes([mask]))
    reduced = (612, "16:9", 60, [], True)
    standard = (612, "16:9", 60, [60], False)
    both = (612, "16:9", 60, [60], True)
    unsupported, allowed = (reduced, standard) if missing == "reduced" else (standard, reduced)
    validate_candidate(source.raw, set_cvt_timings(source, [allowed], target=target).raw)
    for code in (unsupported, both):
        proposed = set_cvt_timings(source, [code], target=target)
        validate_export(source.raw, proposed.raw)
        _deny(source, proposed, f"{missing} CVT blanking")
        # The same explicit listing on the original remains valid evidence.
        validate_candidate(proposed.raw, _change(proposed, 23, b"\x77").raw)
    independent = _change(_document(support=4, extensions=[*sections, _static(0x60)]), 87, bytes([mask]))
    validate_candidate(independent.raw, set_cvt_timings(independent, [both], target=target).raw)


def test_vtb_cvt_aspect_uses_the_selected_code_after_detailed_timings():
    vtb = checksum_block((b"\x10\x01\x01\0\0" + _document().raw[54:72]).ljust(128, b"\0"))
    source = _change(_document(support=4, extensions=[vtb]), 86, b"\x40")
    first = (612, "16:9", 60, [60], False)
    second = (648, "4:3", 60, [], True)
    validate_candidate(source.raw, set_cvt_timings(source, [first], target="vtb").raw)
    _deny(source, set_cvt_timings(source, [first, second], target="vtb"), "CVT aspect ratio")
    for mask in (b"\xc0", b"\0"):
        allowed = _change(source, 86, mask)
        validate_candidate(allowed.raw, set_cvt_timings(allowed, [first, second], target="vtb").raw)


def test_cvt_formula_mask_leaves_manual_detailed_timings_alone():
    source = _change(_document(support=4), 87, b"\x30")
    validate_candidate(source.raw, _change(source, 54, (7425).to_bytes(2, "little")).raw)


def test_static_range_without_base_limits_can_support_new_modes_but_dynamic_cannot():
    static = _document(support=None, continuous=False, extensions=[_static(0x60)])
    faster = _change(static, 54, (29700).to_bytes(2, "little"))
    validate_export(static.raw, faster.raw)
    validate_candidate(static.raw, faster.raw)
    dynamic = _section(encode_displayid(0x25, 0, bytes.fromhex("ff0000 ffff0f 18 90 80")))
    original = _document(support=None, continuous=False, extensions=[dynamic])
    _deny(original, _change(original, 54, (7425).to_bytes(2, "little")), "no original display range")


def test_one_displayid_range_must_allow_both_interlace_and_new_timings():
    for flags in ((0x60,), (0xF0,), (0x60, 0xF0)):
        original = _document(extensions=[_static(*flags)])
        _deny(original, _change(original, 54, _INTERLACED), "DisplayID timing ranges")
    allowed = _document(extensions=[_static(0x60, 0xE0)])
    validate_candidate(allowed.raw, _change(allowed, 54, _INTERLACED).raw)
    interlaced = _document(descriptor=_INTERLACED, extensions=[_static(0xE0)])
    _deny(interlaced, set_displayid_range(interlaced, interlaced=False), "DisplayID timing ranges")


def test_displayid_discrete_modes_survive_restrictions_and_obey_actual_rate():
    original = _document(extensions=[_static(0x70)])
    validate_candidate(original.raw, cap_refresh(original, 100).raw)
    _deny(original, _change(original, 54, (7425).to_bytes(2, "little")), "DisplayID timing ranges")
    # D3.2: 800x600@60.317 Hz (DMT 09h) matches nominal 60 Hz; 72.809 Hz (DMT 05h) exceeds 60 Hz.
    strict = _document(extensions=[_static(0x60, maximum=60)])
    validate_candidate(strict.raw, _change(strict, 35, b"\x01").raw)
    _deny(strict, _change(strict, 35, b"\x08"), "DisplayID timing ranges")


@pytest.mark.parametrize("revision,support", [(3, 0), (3, 2), (4, 0), (4, 1), (4, 2), (4, 4)])
def test_strict_refresh_cap_prevents_drm_from_reintroducing_rounded_modes(revision, support):
    doc = _change(_document(revision=revision, support=support), 35, b"\x01")  # 800×600 at 60.3165 Hz.
    result = cap_refresh(doc, 60, strict=True)
    validate_candidate(doc.raw, result.raw)
    assert result.raw[35] == 0 and not result.raw[24] & 1
    assert result.base.display_range_limits.timing_support == int(revision == 4)
    assert [m.signal.hz for m in inventory(result).modes] == [60.0]
    assert not drm_inferred_modes(result, inventory(result))
    assert cap_refresh(result, 60, strict=True).raw == result.raw
    higher = cap_refresh(doc, 100)
    validate_candidate(doc.raw, higher.raw)
    assert higher.raw[24] & 1 and higher.base.display_range_limits.timing_support == support


# At 56.12 MHz and 1184×790 total, this 1024×768 DTD rounds to 60 Hz.
# DRM then suppresses the 65 MHz DMT 10h which has the same rounded rate.
_XGA_60 = bytes.fromhex("ec 15 00 a0 40 00 16 30 30 20 36 00 00 00 00 00 00 1a")


@pytest.mark.parametrize("mhz,khz,hz,reason", [
    (60, 49, 61, "60 MHz pixel clock limit"),
    (70, 48, 61, "outside horizontal range"),
    # D3.2: DMT 10h (60.004 Hz) matches max_v=60 with nominal tolerance; 59 Hz still rejects.
    (70, 49, 59, "outside vertical range"),
    (70, 49, 60, None),
    (70, 49, 61, None),
])
def test_removing_dtd_rechecks_an_unchanged_standard_timing(mhz, khz, hz, reason):
    doc = set_display_range_limits(
        _document(descriptor=VGA, continuous=False), max_pixel_clock_mhz=mhz, max_h_rate_khz=khz, max_v_rate_hz=hz,
    )
    doc = _change(doc, 38, bytes.fromhex("61 40"))
    original = _change(doc, 72, _XGA_60 + doc.raw[72:90])
    exposed = _change(original, 72, _DUMMY)
    assert not any(m.source == "Standard" for m, _ in drm_mode_projections(original, inventory(original)))
    signal, = (s for m, s in drm_mode_projections(exposed, inventory(exposed)) if m.source == "Standard")
    assert (signal.pixel_clock_khz, signal.h_total, signal.v_total) == (65_000, 1344, 806)
    validate_candidate(original.raw, _change(original, 23, b"\x77").raw)
    validate_export(original.raw, exposed.raw)
    if reason:
        # D3.2: 48.363 kHz matches nominal max_h=48; verify genuine >0.5 kHz exceedance (max_h=47) blocks.
        if (mhz, khz, hz) == (70, 48, 61):
            validate_candidate(original.raw, exposed.raw)
            strict_doc = set_display_range_limits(
                _document(descriptor=VGA, continuous=False),
                max_pixel_clock_mhz=mhz, max_h_rate_khz=47, max_v_rate_hz=hz,
            )
            strict_doc = _change(strict_doc, 38, bytes.fromhex("61 40"))
            strict_orig = _change(strict_doc, 72, _XGA_60 + strict_doc.raw[72:90])
            strict_exp = _change(strict_orig, 72, _DUMMY)
            _deny(strict_orig, strict_exp, reason)
        else:
            _deny(original, exposed, reason)
    else:
        validate_candidate(original.raw, exposed.raw)


@pytest.mark.parametrize("mhz", [60, 70])
def test_skipped_vtb_pair_cannot_authorize_an_inferred_clock_above_the_limit(mhz):
    # A 50 Hz primary keeps the raster eligible for inference. The VTB pair
    # is never read by DRM. Its eight prerequisite base pairs all fit 60 MHz.
    vtb = checksum_block(bytes.fromhex("10 01 00 00 01 61 40").ljust(128, b"\0"))
    doc = _document(descriptor=bytes.fromhex("45 12") + _XGA_60[2:], extensions=[vtb])
    doc = _change(doc, 38, bytes.fromhex("3140 314c 314f 3159 4540 454c 454f 4559"))
    doc = set_display_range_limits(doc, max_pixel_clock_mhz=mhz, max_h_rate_khz=54, max_v_rate_hz=86)
    original = _change(doc, 72, _XGA_60 + doc.raw[72:90])
    exposed = _change(original, 72, _DUMMY)
    before, after = inventory(original), inventory(exposed)
    pair, = (m for m in before.modes if m.source == "VTB standard")
    assert drm_mode_signal(original, pair) is None
    assert pair.signal.pixel_clock_khz == 65_000
    assert drm_inferred_modes(exposed, after) - drm_inferred_modes(original, before) == {pair.signal}
    validate_export(original.raw, exposed.raw)
    if mhz == 60:
        _deny(original, exposed, "60 MHz pixel clock limit")

        # Now start with that same 65 MHz signal already visible by inference.
        # An FA descriptor takes its place without changing the wire or the limit.
        explicit = _change(exposed, 108, bytes.fromhex("00 00 00 fa 00 61 40") + b"\x01\x01" * 5 + b"\n")
        modes = inventory(explicit)
        visible = drm_mode_projections(explicit, modes)
        assert [s for m, s in visible if m.source == "Additional standard"] == [pair.signal]
        assert pair.signal not in drm_inferred_modes(explicit, modes)
        validate_candidate(exposed.raw, explicit.raw)
        validate_candidate(explicit.raw, exposed.raw)
        discrete = _change(explicit, 24, b"\x02")
        assert not drm_inferred_modes(discrete, inventory(discrete))
        validate_candidate(exposed.raw, discrete.raw)
    else:
        validate_candidate(original.raw, exposed.raw)


def test_unlisted_dmt_and_gtf_rounding_and_safe_continuous_control():
    dmt = _document()
    hidden = drm_inferred_modes(dmt, inventory(dmt))
    assert any(s.width == 800 and s.hz == pytest.approx(60.31654) for s in hidden)
    # D3.2: 60.317 Hz matches integer max_v=60 within nominal tolerance; 59 Hz still rejects.
    validate_candidate(dmt.raw, set_display_range_limits(dmt, max_v_rate_hz=60).raw)
    _deny(dmt, set_display_range_limits(dmt, max_v_rate_hz=59), "edited display range")
    gtf = set_display_range_limits(_document(support=0), min_h_rate_khz=59)
    assert any(s.width == 1680 and s.hz == pytest.approx(60.01725) for s in drm_inferred_modes(gtf, inventory(gtf)))
    # Only the 67.5 kHz original 1080p signal and slower modes remain eligible.
    narrow = set_display_range_limits(dmt, min_h_rate_khz=67, max_h_rate_khz=68)
    result = cap_refresh(narrow, 60)
    assert result.raw[24] & 1
    validate_candidate(narrow.raw, result.raw)


@pytest.mark.parametrize(("source", "requested", "supported"), [
    # An explicit RB2 timing also advertises its 59.94 Hz companion.
    (_document(extensions=[_section(encode_displayid(0x2A, 0, bytes.fromhex("12 7f07 3704 3b")))]),
     (60, 120), (59, 120)),
    # DRM resolves this nominal 73 Hz pair to DMT 05h at 72.809 Hz.
    (_change(_document(clock=18562), 38, bytes.fromhex("31 4d")), (73, 120), (72, 120)),
    # The kernel's CVT clock yields 120.016 Hz for this 120 Hz signal.
    (set_display_range_limits(
        _document(extensions=[_section(encode_displayid(0x2A, 0, bytes.fromhex("00 ff09 9f05 77")))]),
        max_pixel_clock_mhz=800, max_h_rate_khz=250), (48, 120), (48, 121)),
    # DRM rounds before checking which DMTs fit. The selected 800x600 is 60.3165 Hz.
    (_document(), (48, 60), (48, 61)),
    # The inferred 1366x768 DMT is nominally 60 Hz but actually 59.790 Hz.
    (_document(), (60, 120), (59, 120)),
    (_document(clock=18562), (73, 120), (72, 120)),
])
def test_exact_dp_goal_accounts_for_every_retained_rate(source, requested, supported):
    doc = _change(source, 20, b"\x85")
    conflict = set_display_range_limits(doc, min_v_rate_hz=requested[0], max_v_rate_hz=requested[1])
    # D3.2: sub-0.5 Hz mismatches match nominal integer bounds; genuine >0.5 Hz bounds still block.
    if requested == (48, 120):
        validate_candidate(doc.raw, conflict.raw)
        strict = set_display_range_limits(doc, min_v_rate_hz=48, max_v_rate_hz=119)
        with pytest.raises(ValueError, match="edited display range"):
            validate_candidate(doc.raw, strict.raw)
    elif requested[0] > supported[0] and requested != (73, 120):
        validate_candidate(doc.raw, conflict.raw)
        strict = set_display_range_limits(doc, min_v_rate_hz=requested[0] + 1, max_v_rate_hz=requested[1])
        with pytest.raises(ValueError, match="edited display range"):
            validate_candidate(doc.raw, strict.raw)
    elif requested[1] < supported[1]:
        validate_candidate(doc.raw, conflict.raw)
        strict = set_display_range_limits(doc, min_v_rate_hz=requested[0], max_v_rate_hz=requested[1] - 1)
        with pytest.raises(ValueError, match="edited display range"):
            validate_candidate(doc.raw, strict.raw)
    else:
        with pytest.raises(ValueError, match="edited display range"):
            validate_candidate(doc.raw, conflict.raw)
    if requested == (60, 120) and not doc.extensions:
        ok = set_vrr_goal(doc, *requested)
        validate_candidate(doc.raw, ok.raw)
        with pytest.raises(ValueError, match="lower minimum|higher maximum"):
            set_vrr_goal(doc, 61, 120)
    else:
        with pytest.raises(ValueError, match="lower minimum|higher maximum"):
            set_vrr_goal(doc, *requested)
    narrowed = set_vrr_goal(doc, *supported)
    assert set_vrr_goal(narrowed, *supported).raw == narrowed.raw
    assert inventory(narrowed).modes == inventory(doc).modes
    validate_candidate(doc.raw, narrowed.raw)


def test_vfdb_companion_is_checked_against_the_static_displayid_minimum():
    cta = pack_cta(_EMPTY_CTA, [bytes.fromhex("c3 01 08 82")], [])

    def profile(low, high=144):
        section = _static(0x60, minimum=low, maximum=high)
        return _document(continuous=False, clock=14864, extensions=[cta, section]).raw

    for check in (validate_candidate, validate_export):
        check(profile(24), profile(59))
        # D3.2: 59.940 Hz matches nominal min_hz=60; raising to 61 Hz rejects 59.940 Hz.
        check(profile(24), profile(60))
        with pytest.raises(ValueError, match="59.940 Hz.*outside DisplayID timing ranges"):
            check(profile(24), profile(61))
        check(profile(60), profile(60, 120))


def test_exact_dp_floor_checks_the_clock_without_rejecting_inherited_cta_rates():
    # CTA VIC 2 is nominally 60 Hz with a 27 MHz clock and 858 x 525 totals (59.940 Hz).
    cta = pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), [encode_cta(2, b"\x02")], [])
    original = _change(_document(extensions=[cta]), 20, b"\x85")
    # D3.2: nominal matching allows min_v=60 for 59.940 Hz; min_v=61 rejects it.
    inherited = set_display_range_limits(original, min_v_rate_hz=60)
    too_high = set_display_range_limits(original, min_v_rate_hz=61)
    for check in (validate_candidate, validate_export):
        check(original.raw, inherited.raw)
        with pytest.raises(ValueError, match="edited display range"):
            check(original.raw, too_high.raw)
        narrowed = set_vrr_goal(inherited, 60, 120)
        check(inherited.raw, narrowed.raw)
        assert narrowed.raw[128:] == original.raw[128:]


def test_static_displayid_floor_checks_actual_hz_only_when_tightened():
    # Apply nominal matching to a static 1.x range. VIC 2 delivers 59.94 Hz at 27 MHz.
    cta = pack_cta(_EMPTY_CTA, [encode_cta(2, b"\x02")], [])

    def profile(low, high=144):
        section = _static(0x60, minimum=low, maximum=high)
        return _document(continuous=False, extensions=[cta, section]).raw

    for check in (validate_candidate, validate_export):
        check(profile(24), profile(59))
        check(profile(24), profile(60))
        with pytest.raises(ValueError, match="outside DisplayID timing ranges"):
            check(profile(24), profile(61))
        check(profile(60), profile(60, 120))


def test_inferred_modes_count_toward_link_and_mode_dependent_vrr_budgets():
    def hdmi(clock, vrr=None):
        records = [encode_cta(3, bytes.fromhex("03 0c 00 10 00 00") + bytes([clock // 5]))]
        if vrr is not None:
            records.append(encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 00 00 28") + bytes([vrr])))
        cta = pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), records, [])
        return _document(support=4 if vrr is not None else 1, extensions=[cta])

    # The only explicitly listed timing is 148.5 MHz at 60 Hz.
    _deny(hdmi(300), hdmi(150), "HDMI link budget")
    fixed, by_mode = hdmi(300, 100), hdmi(300, 0)
    # Inferred faster modes can exceed a limit, but cannot prove panel support.
    with pytest.raises(ValueError, match="mode-dependent HDMI VRR"):
        set_vrr_goal(by_mode, 48, 60)
    validate_export(fixed.raw, by_mode.raw)
    _deny(fixed, by_mode, "HDMI VRR")
    _deny(by_mode, fixed, "HDMI VRR")
    with pytest.raises(ValueError, match="HDMI VRR"):
        validate_export(by_mode.raw, fixed.raw)

    # For the same 2200 × 1125 totals, 247.50 MHz explicitly supplies 100 Hz.
    clock = (24750).to_bytes(2, "little")
    listed, limited = (_change(doc, 54, clock) for doc in (by_mode, fixed))
    # Use the explicit encoding when the requested ceiling can be represented.
    assert set_vrr_goal(listed, 40, 100).raw == limited.raw
    validate_export(listed.raw, limited.raw)
    validate_candidate(listed.raw, limited.raw)


def _cvt_vrr(maximum, payload, *, clock, vics=()):
    legacy = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44"))
    forum = encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 60 00 28") + bytes([maximum]))
    video = [encode_cta(2, bytes(vics))] if vics else []
    cta = pack_cta(_EMPTY_CTA, [*video, legacy, forum], [])
    section = _section(encode_displayid(0x2A, 0, payload))
    return set_display_range_limits(
        _document(clock=clock, extensions=[cta, section], continuous=False),
        max_pixel_clock_mhz=800, max_h_rate_khz=250,
    )


def test_linux_cvt_alias_constrains_mode_dependent_vrr_without_proving_support():
    # The DTD supplies exactly 120 Hz. Linux clocks the first 2560x1440
    # formula at 120.016 Hz, which matches nominal 120 Hz under D3.2.
    fixed = _cvt_vrr(120, bytes.fromhex("00 ff09 9f05 77 01 ff09 9f05 77"), clock=29700)
    by_mode = set_vrr_range(fixed, 40, 0)
    validate_export(fixed.raw, by_mode.raw)
    validate_candidate(fixed.raw, by_mode.raw)
    validate_candidate(by_mode.raw, set_vrr_range(by_mode, 48, 0).raw)
    validate_candidate(by_mode.raw, fixed.raw)
    validate_candidate(fixed.raw, set_vrr_range(cap_refresh(fixed, 120), 40, 0).raw)

    # Without that DTD the Linux clock alone cannot justify an explicit 120 Hz.
    slower = _change(by_mode, 54, (14850).to_bytes(2, "little"))
    _deny(slower, set_vrr_range(slower, 40, 120), "HDMI VRR")


@pytest.mark.parametrize("blanking,maximum,clock,expected", [
    (0, 100, 14850, (0, 0)),     # Ordinary CVT crosses the old fixed limit.
    (1, 100, 14850, (40, 0)),    # Reduced blanking stays below 100 Hz.
    (0, 101, 14850, (40, 0)),    # The same Linux projection fits a higher limit.
    (0, 100, 24750, (40, 100)),  # A retained 100 Hz DTD supports the fixed field.
])
def test_refresh_cap_checks_linux_alias_before_switching_to_mode_dependent_vrr(blanking, maximum, clock, expected):
    # Removing VIC 63 loses 120 Hz. Ordinary 2560x1440 CVT is 99.974 Hz
    # on the wire but 100.012 Hz in Linux, with no range inference enabled.
    source = _cvt_vrr(maximum, bytes([blanking]) + bytes.fromhex("ff09 9f05 63"), clock=clock, vics=(63,))
    capped = cap_refresh(source, 110)
    hf = capped.cta.hf_vsdb
    assert (hf.vrr_min_hz, hf.vrr_max_hz) == expected
    assert capped.displayid.raw == source.displayid.raw
    assert cap_refresh(capped, 110).raw == capped.raw
    validate_export(source.raw, capped.raw)
    validate_candidate(source.raw, capped.raw)


def test_cvt_clock_cannot_be_rounded_up_to_disable_inference():
    source = set_display_range_limits(_document(support=4), max_pixel_clock_mhz=149.75)
    with pytest.raises(ValueError, match="understating"):
        cap_refresh(source, 60, strict=True)


@pytest.mark.parametrize("tag", [0x24, 0x2A])
def test_displayid_cvt_cap_keeps_only_safe_linux_projections(tag):
    ordinary = bytes.fromhex("00 ff09 9f05 77")
    reduced = bytes.fromhex("01 ff09 9f05 77")
    rb2 = bytes.fromhex("02 ff09 9f05 77")
    section = _section(encode_displayid(tag, 0, ordinary + reduced + rb2))
    doc = set_display_range_limits(
        _document(extensions=[section], continuous=False), max_pixel_clock_mhz=800, max_h_rate_khz=250,
    )
    modes = inventory(doc)
    assert not modes.above(120)
    _, full, rb, skipped = modes.modes
    assert full.signal.pixel_clock_khz == 661250
    assert drm_mode_signal(doc, full).hz == pytest.approx(661598000 / (3568 * 1545))
    assert drm_mode_signal(doc, rb).hz < 120
    assert drm_mode_signal(doc, skipped) is None
    capped = cap_refresh(doc, 120, strict=True)
    assert capped.displayid.data_blocks[0].payload == reduced + rb2
    assert cap_refresh(capped, 120, strict=True).raw == capped.raw
    validate_candidate(doc.raw, capped.raw)
    validate_export(doc.raw, capped.raw)


def test_cvt_cap_distinguishes_ignored_reduced_bit_and_extended_type_x():
    # 1088x612 standard CVT at 60 Hz is 53 MHz on the wire and 53.119 MHz in DRM.
    section = _section(encode_displayid(0x2A, 0x10, bytes.fromhex("00 ff09 9f05 77 00")))
    doc = set_cvt_timings(_document(extensions=[section], continuous=False), [(612, "16:9", 60, [50, 60], True)])
    _, rb, full, slower, extended = inventory(doc).modes
    assert drm_mode_signal(doc, rb) is drm_mode_signal(doc, extended) is None
    assert drm_mode_signal(doc, full).hz == pytest.approx(53119000 / (1392 * 636))
    assert drm_mode_signal(doc, slower).hz < 50
    capped = cap_refresh(doc, 60, strict=True)
    code, = capped.base.cvt_timings
    assert code.rates == [50] and code.reduced_blanking and code.preferred_rate == 60
    assert cap_refresh(doc, 120, strict=True).displayid.raw == section
    validate_candidate(doc.raw, capped.raw)


@pytest.mark.parametrize("width,height,vsync,total", [
    (800, 480, 10, 499), (1280, 768, 10, 790), (1200, 720, 7, 741),
    (808, 505, 10, 524), (800, 500, 6, 515),
])
def test_linux_cvt_sync_uses_unsimplified_vertical_divisor(width, height, vsync, total):
    data = b"\x01" + (width - 1).to_bytes(2, "little") + (height - 1).to_bytes(2, "little") + b"\x3b"
    doc = _document(extensions=[_section(encode_displayid(0x24, 0, data))])
    mode = inventory(doc).modes[-1]
    alias = drm_mode_signal(doc, mode)
    assert mode.signal.sync[3] in (6, 7)
    assert (alias.sync[3], alias.v_total) == (vsync, total)


def test_narrow_type_ix_cvt_edit_needs_a_nonzero_linux_sync_pulse():
    # At 2160 lines and 120 Hz, both widths have 32 blanking pixels.
    # The 112-pixel total still has an 8-pixel CVT pulse, but DRM rounds it to zero.
    section = _section(encode_displayid(0x24, 0, bytes.fromhex("00 5f00 6f08 77")))
    source = set_display_range_limits(_document(extensions=[section]), max_h_rate_khz=290)

    def resize(width):
        return edit_document(source.raw, [{
            "type": "set_displayid_formula", "extension": 1,
            "params": {"timing_type": 9, "index": 0, "h_active": width},
        }])

    wider = resize(88)
    assert drm_mode_signal(wider, inventory(wider).modes[-1]).sync[1] == 8
    validate_export(source.raw, wider.raw)
    narrow = resize(80)
    signal = inventory(narrow).modes[-1].signal
    assert (signal.h_total, signal.sync[1]) == (112, 8)
    review = review_document(source.raw, narrow.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    assert any("CVT does not produce usable blanking" in error for error in review["errors"])


@pytest.mark.parametrize("rb,hz,clock", [(0, 56, 160200), (1, 69, 160086)])
def test_formula_authority_checks_linux_clock_even_when_vesa_clock_fits(rb, hz, clock):
    data = bytes([rb]) + bytes.fromhex("7f07 3704") + bytes([hz - 1])
    source = set_display_range_limits(_document(), max_pixel_clock_mhz=160)
    doc = set_display_range_limits(_document(extensions=[_section(encode_displayid(0x24, 0, data))]),
                                   max_pixel_clock_mhz=160)
    (mode, alias), = drm_mode_aliases(doc, inventory(doc))
    assert (mode.signal.pixel_clock_khz, alias.pixel_clock_khz) == (160000, clock)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="160 MHz"):
            check(source.raw, doc.raw)


@pytest.mark.parametrize("only_420", [False, True])
def test_repeated_vic_clock_rounds_before_doubling(only_420):
    vics = bytes([1, 2, 3, 6, 7, 8, 9, 12, 13, 14, 15])
    record = encode_cta(7, b"\x0e" + vics) if only_420 else encode_cta(2, vics)
    cta = pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), [record], [])
    doc = _document(extensions=[cta], continuous=False)
    aliases = {m.code: s for m, s in drm_mode_aliases(doc, inventory(doc))}
    assert set(aliases) == {6, 7, 8, 9, 12, 13}
    assert aliases[6].hz == aliases[7].hz == pytest.approx(13514000 * 2 / (858 * 525))
    for limit, kept in ((60, [1, 2, 3, 14, 15]), (61, list(vics))):
        capped = cap_refresh(doc, limit, strict=True)
        assert [m.code for m in inventory(capped).modes if m.block] == kept
        validate_candidate(doc.raw, capped.raw)
        assert cap_refresh(capped, limit, strict=True).raw == capped.raw


_LONG_240P = bytes.fromhex("18 15 40 28 b2 f0 17 00 4c f8 53 00 00 00 00 00 00 18")
_EMPTY_CTA = checksum_block(b"\x02\x03\x04".ljust(128, b"\0"))


@pytest.mark.parametrize(("descriptor", "khz", "aliases"), [
    (VGA, 25170, {(25175, 525), (25200, 525)}),
    (VGA, 25180, {(25200, 525)}),
    (_LONG_240P, 54050, {(54054, 263), (54000, 262)}),
    (_LONG_240P, 54060, set()),
], ids=["minus-five", "plus-five", "240p-minus-four", "240p-plus-six"])
def test_linux_cta_dtd_clock_tolerance_includes_five_khz_but_not_six(descriptor, khz, aliases):
    # drm_edid.c:fixup_detailed_cea_mode_clock accepts either clock within 5 kHz.
    # VIC 1 straddles 25175 exactly. The closest 10 kHz DTD steps around VIC 12's
    # 54054 are 4 kHz below and 6 kHz above. Only the former gains a short-porch partner.
    dtd = (khz // 10).to_bytes(2, "little") + descriptor[2:]
    doc = _document(continuous=False, descriptor=dtd, extensions=[_EMPTY_CTA])
    modes = inventory(doc)
    assert [mode.signal.pixel_clock_khz for mode in modes.modes] == [khz]
    assert {(s.pixel_clock_khz, s.v_total) for _, s in drm_mode_aliases(doc, modes)} == aliases


@pytest.mark.parametrize("clock,partner", [(54000, 54054), (54050, 54000)])
@pytest.mark.parametrize("location", ["base", "cta", "nested"])
def test_240p_dtd_uses_linux_short_porch_partner(location, clock, partner):
    # VIC 12/13 + one porch line is below 60 Hz. DRM duplicates the table entry
    # with its original shorter porch when it adds the other clock.
    dtd = (clock // 10).to_bytes(2, "little") + _LONG_240P[2:]
    ext = _EMPTY_CTA
    if location == "nested":
        ext = _section(encode_displayid(0x81, 0, encode_cta(2, b"\x10")))
    elif location == "cta":
        ext = pack_cta(ext, [], [dtd])
    doc = _document(continuous=False, extensions=[ext])
    if location != "cta":
        doc = _change(doc, 72, dtd + doc.raw[72:90])
    modes = inventory(doc)
    assert not modes.above(60)
    (mode, alias), = [(m, s) for m, s in drm_mode_aliases(doc, modes) if s.hz > 60]
    assert (mode.signal.v_total, mode.signal.sync[2]) == (263, 5)
    assert (alias.v_total, alias.sync[2], alias.pixel_clock_khz) == (262, 4, partner)
    assert alias.hz == pytest.approx(partner * 1000 / (3432 * 262))
    capped = cap_refresh(doc, 60, strict=True)
    assert {m.signal.height for m in inventory(capped).modes} == {1080}
    validate_candidate(doc.raw, capped.raw)
    assert cap_refresh(capped, 60, strict=True).raw == capped.raw
    assert inventory(cap_refresh(doc, 61)).modes == modes.modes


def test_cap_filters_cta_timing_descriptors_and_preserves_other_slots():
    # First slots exceed 65 Hz. Keep 848x480, both 1280x720x60 blanking
    # choices and 640x480, including the CVT preference and all padding.
    f7 = bytes.fromhex("00 00 00 f7 00 0a 18").ljust(18, b"\0")
    f8 = bytes.fromhex("00 00 00 f8 00 01 7f 10 62 67 14 6b").ljust(18, b"\0")
    fa = bytes.fromhex("00 00 00 fa 00 45 59 31 40").ljust(17, b"\1") + b"\n"
    text = b"\0\0\0\xfe\0Panel\n".ljust(18, b" ")
    timing = _display(12375)[54:72]
    refs = encode_cta(7, bytes([13, 130, 129]))
    ext = pack_cta(_EMPTY_CTA, [refs], [timing, f7, text, f8, fa], flags=0x82)
    source = _document(continuous=False, extensions=[ext])
    capped = cap_refresh(source, 65)
    expected = [
        timing, f7[:6] + b"\x08" + bytes(11), text,
        f8[:6] + bytes.fromhex("67 14 29") + bytes(9),
        fa[:5] + b"\x31\x40" + b"\x01" * 10 + b"\n",
    ]
    assert capped.extension(1).raw == pack_cta(_EMPTY_CTA, [refs], expected, flags=0x82)
    assert cap_refresh(capped, 65).raw == capped.raw
    validate_export(source.raw, capped.raw)
    validate_candidate(source.raw, capped.raw)


def test_empty_cta_descriptors_do_not_count_as_dtd_references_or_native_timings():
    fast, slow = (_display(clock)[54:72] for clock in (24750, 12375))
    f7 = bytes.fromhex("00 00 00 f7 00 0a 10").ljust(18, b"\0")
    f8 = bytes.fromhex("00 00 00 f8 00 01 7f 10 62").ljust(18, b"\0")
    fa = bytes.fromhex("00 00 00 fa 00 31 59").ljust(17, b"\1") + b"\n"
    refs = encode_cta(7, bytes([13, 131, 130, 129]))
    ext = pack_cta(_EMPTY_CTA, [refs], [fast, slow, f7, f8, fa], flags=0x83)
    source = _document(continuous=False, extensions=[ext])
    capped = cap_refresh(source, 60)
    remapped = encode_cta(7, bytes([13, 130, 129]))
    assert capped.extension(1).raw == pack_cta(_EMPTY_CTA, [remapped], [slow], flags=0x82)
    validate_candidate(source.raw, capped.raw)


@pytest.mark.parametrize("row", ["00 00 00 f7 00 0b 10", "00 00 00 f8 00 02 7f 10 62"])
def test_cap_does_not_rewrite_unknown_cta_descriptor_versions(row):
    ext = pack_cta(_EMPTY_CTA, [], [bytes.fromhex(row).ljust(18, b"\0")])
    source = _document(continuous=False, extensions=[ext])
    with pytest.raises(ValueError, match="CTA extension 1, descriptor 0"):
        cap_refresh(source, 60)


def test_dtd_filter_retains_same_clock_neighbor_with_distinct_polarity():
    neighbor = _LONG_240P[:-1] + b"\x1a"
    ext = pack_cta(_EMPTY_CTA, [], [_LONG_240P, neighbor])
    doc = _document(continuous=False, extensions=[ext])
    capped = cap_refresh(doc, 60, strict=True)
    assert capped.extension(1).raw == pack_cta(_EMPTY_CTA, [], [neighbor])
    validate_candidate(doc.raw, capped.raw)


def test_240p_clock_fixup_without_cta_and_new_partner_on_discrete_display():
    base = _document(continuous=False, descriptor=_LONG_240P)
    assert not list(drm_mode_aliases(base, inventory(base)))
    snapped = _change(base, 54, (5405).to_bytes(2, "little"))
    (_, alias), = drm_mode_aliases(snapped, inventory(snapped))
    assert (alias.pixel_clock_khz, alias.v_total) == (54054, 263)
    assert inventory(cap_refresh(snapped, 60)).modes[0].signal.hz < 60
    candidate = _document(continuous=False, descriptor=_LONG_240P, extensions=[_EMPTY_CTA])
    with pytest.raises(ValueError, match="2880×240p.*discrete"):
        validate_candidate(base.raw, candidate.raw)


@pytest.mark.parametrize("dtd", [
    _LONG_240P[:-1] + b"\x1a",  # different H polarity
    _LONG_240P[:10] + b"\x43" + _LONG_240P[11:],  # different V front porch
    _LONG_240P[:-1] + b"\x38",  # omitted stereo descriptor
    b"\x19\x15" + _LONG_240P[2:],  # outside the 5 kHz clock tolerance
    bytes.fromhex("46 05 d0 8a 20 f0 17 00 13 3e 53 00 00 00 00 00 00 18"),  # VIC 8 needs DBLCLK
    bytes.fromhex("8c 0a a0 14 51 f0 17 00 26 7c 53 00 00 00 00 00 00 18"),  # doubled samples
])
def test_dtd_does_not_acquire_an_unmatched_alternate_clock(dtd):
    doc = _document(continuous=False, descriptor=dtd, extensions=[_EMPTY_CTA])
    assert not list(drm_mode_aliases(doc, inventory(doc)))


def test_legacy_lg_range_still_allows_1440p100_and_repeated_caps(lg_g4):
    result = edit_document(lg_g4.raw, [{
        "type": "program_timing", "extension": 3,
        "params": {"target": "displayid", "width": 2560, "height": 1440, "refresh_hz": 100, "method": "cvt-rb2"},
    }])
    validate_candidate(lg_g4.raw, result.raw)
    capped = cap_refresh(result, 100)
    validate_candidate(lg_g4.raw, capped.raw)
    assert not inventory(capped).above(100)
    assert cap_refresh(capped, 100).raw == capped.raw


def test_nominal_matching_and_inventory_above_d3_2_d3_13():
    # D3.2 / D3.13: 144.001 Hz and 60.317 Hz stay within integer 144 Hz / 60 Hz caps.
    from edid_wizard.signals import Inventory, Mode, Signal
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    inv = Inventory(modes=[
        Mode(0, "DTD", 0, 0, Signal(2560, 1440, 144.001, False, 580_000, 2640, 1525)),
        Mode(0, "Established", 0, 0, Signal(800, 600, 60.317, False, 40_000, 1056, 628)),
        Mode(0, "DTD", 1, 0, Signal(1024, 768, 72.809, False, 75_000, 1328, 806)),
    ])
    assert [m.signal.hz for m in inv.above(144, nominal=True)] == []
    assert [m.signal.hz for m in inv.above(60, nominal=True)] == [144.001, 72.809]
    assert [m.signal.hz for m in inv.above(72, nominal=True)] == [144.001, 72.809]

    # D3.14: DisplayID 2.x-only (0x25) and discrete EDID 1.4 are trial_confirmable.
    dynamic = _section(encode_displayid(0x25, 0, bytes.fromhex("ff0000 ffff0f 18 90 80")))
    did2_orig = _document(support=None, continuous=False, extensions=[dynamic])
    did2_cand = _change(did2_orig, 54, (7425).to_bytes(2, "little"))
    exp_rep = validate_export_report(did2_orig.raw, did2_cand.raw)
    assert exp_rep.ok and any(i.code == "displayid_2x_only_range_addition" for i in exp_rep.warnings)
    act_rep = validate_candidate_report(did2_orig.raw, did2_cand.raw)
    assert not act_rep.ok and act_rep.ok_for_supervised_trial
    assert any(i.code == "displayid_2x_only_range_addition" for i in act_rep.trial_confirmable)
    validate_candidate(did2_orig.raw, did2_cand.raw, allow_trial_overrides=True)

    discrete_orig = _document(continuous=False)
    discrete_cand = _document(continuous=False, clock=7425)
    disc_rep = validate_candidate_report(discrete_orig.raw, discrete_cand.raw)
    assert not disc_rep.ok and disc_rep.ok_for_supervised_trial
    assert any(i.code == "discrete_edid14_addition" for i in disc_rep.trial_confirmable)
    validate_candidate(discrete_orig.raw, discrete_cand.raw, allow_trial_overrides=True)


def test_saturated_2550_mhz_clock_and_duplicate_cta_location_d3_18_d3_29():
    from edid_wizard.validation import checked_display_range, validate_candidate_report

    # D3.29: duplicate 0xFD in CTA names the CTA extension instead of claiming "in the base EDID".
    dup_fd = bytes.fromhex("00 00 00 fd 00 18 90 0f aa ff 00 0a") + b" " * 6
    cta = pack_cta(_EMPTY_CTA, [], [dup_fd])
    doc = _document(extensions=[cta])
    with pytest.raises(ValueError, match="CTA extension 1") as exc_info:
        checked_display_range(doc)
    assert "in the base EDID" not in str(exc_info.value)

    # D3.18: byte 9 == 0xFF (2550 MHz) extends to demonstrated 2970 MHz mode (DisplayID Type VII).
    did_2970 = _section(encode_displayid(
        0x22, 0, bytes.fromhex("cf 51 2d 04 ff 1d 27 05 27 82 af 00 df 10 b3 00 0f 80 13 00"),
    ))
    sat = set_display_range_limits(
        _document(extensions=[did_2970]), max_pixel_clock_mhz=2550, max_h_rate_khz=350,
    )
    assert sat.raw[81] == 0xFF
    did_2700 = _section(encode_displayid(
        0x22, 0,
        bytes.fromhex("cf 51 2d 04 ff 1d 27 05 27 82 af 00 df 10 b3 00 0f 80 13 00")
        + bytes.fromhex("df 32 29 04 ff 1d 27 05 27 82 af 00 df 10 b3 00 0f 80 13 00"),
    ))
    added_2700 = parse_edid(sat.base.raw + did_2700)
    rep = validate_candidate_report(sat.raw, added_2700.raw)
    assert not any(i.code == "timing_outside_declared_range" for i in rep.blocking)


def test_d3_12_continuous_displayid1_and_vic16_5994_dtd_on_discrete():
    # Continuous DisplayID 1.x range authorizes in-range timing on discrete EDID 1.4.
    discrete_did1 = _document(continuous=False, extensions=[_static(0x60)])
    validate_candidate(discrete_did1.raw, _document(continuous=False, clock=7425, extensions=[_static(0x60)]).raw)

    # Discrete TV with VIC 16 (148.500 MHz) allows adding 59.94 Hz DTD (148.350 MHz).
    cta = pack_cta(_EMPTY_CTA, [encode_cta(2, b"\x10")], [])
    base_vic16 = _document(continuous=False, extensions=[cta])
    dtd_5994 = bytes.fromhex("f3 39 80 18 71 38 2d 40 58 2c 45 00 28 96 21 00 00 1e")
    cand_5994 = _change(base_vic16, 72, dtd_5994)
    validate_candidate(base_vic16.raw, cand_5994.raw)


def test_d3_10_untouched_extended_type_vii_diff_and_d3_17_serial_and_13_to_14():
    from edid_wizard.validation import validate_candidate_report

    # Untouched 1024x768i DTD (outside DRM's interlace quirk list) does not block an unrelated gamma edit.
    bad_i = bytearray(_INTERLACED)
    bad_i[2] = 0x00  # 1024 active low
    bad_i[3] = 0x40  # 320 blank low
    bad_i[4] = 0x41  # 1024 active high | 320 blank high
    bad_i[5] = 0x80  # 384 field active low (768 interlaced)
    bad_i[6] = 0x20  # 32 field blank low
    bad_i[7] = 0x10  # 384 field active high | 32 field blank high
    bad_i[10] = 0x25  # v_fp=2, v_sw=5
    orig_bad_i = _change(_document(continuous=False), 90, bytes(bad_i))
    gamma_edit = _change(orig_bad_i, 23, b"\x7a")
    rep = validate_candidate_report(orig_bad_i.raw, gamma_edit.raw)
    assert rep.ok and any(i.code == "existing_drm_mode_issue" for i in rep.warnings)

    # D3.17: serial edit and EDID 1.3 -> 1.4 upgrade are trial_confirmable opt-ins.
    orig = _document(revision=3, support=0)
    # Give orig a valid EDID 1.3 manufacture week/year (week 1, 2020 -> byte 17 = 30).
    orig = _change(orig, 16, b"\x01\x1e")
    sn_edit = _change(orig, 12, b"\x01\x02\x03\x04")
    sn_rep = validate_candidate_report(orig.raw, sn_edit.raw)
    assert not sn_rep.ok and sn_rep.ok_for_supervised_trial
    assert any(i.code == "display_serial_changed" for i in sn_rep.trial_confirmable)
    validate_candidate(orig.raw, sn_edit.raw, allow_trial_overrides=True)

    upgraded = _change(orig, 19, b"\x04")
    up_rep = validate_candidate_report(orig.raw, upgraded.raw)
    assert not up_rep.ok and up_rep.ok_for_supervised_trial
    assert any(i.code == "edid_revision_upgraded" for i in up_rep.trial_confirmable)
    validate_candidate(orig.raw, upgraded.raw, allow_trial_overrides=True)


def test_d3_16_d3_20_nested_cta_type_vii_and_edid13_monitor_name_warning():
    from edid_wizard.validation import validate_export_report

    # Nested DisplayID 0x81 CTA Type VII 1920x1080p60 (fits DTD) passes export & candidate.
    type7_1080p = bytes.fromhex("13 44 02 04 7f 07 17 01 57 80 2b 00 37 04 2c 00 03 80 04 00")
    cta_row = encode_cta(7, b"\x22\x02" + type7_1080p)
    nested = _section(encode_displayid(0x81, 0, cta_row))
    orig = _document(continuous=False)
    cand = _document(continuous=False, extensions=[nested])
    rep = validate_export_report(orig.raw, cand.raw)
    assert not any(i.code == "cta_type_vii_dtd_preference" for i in rep.blocking)
    assert not any(i.code == "cta_type_vii_dtd_preference" for i in rep.warnings)

    # EDID 1.3 without 0xFC monitor name descriptor warns instead of hard-blocking.
    edid13 = _document(revision=3, support=0)
    edid13_named = _change(edid13, 90, b"\x00\x00\x00\xfc\x00Display\n     ")
    no_name_rep = validate_export_report(edid13_named.raw, edid13.raw)
    assert no_name_rep.ok and any(i.code == "edid13_missing_monitor_name" for i in no_name_rep.warnings)
