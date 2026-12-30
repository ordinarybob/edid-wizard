"""Legacy EDID declarations and their distinct Linux DRM interpretations."""

import pytest

from edid_wizard.diagnostics import drm_mode_aliases, drm_mode_issues, drm_mode_signal, observations
from edid_wizard.editor import review_document
from edid_wizard.layout import checksum_block, encode_cta, encode_displayid, pack_cta
from edid_wizard.modes import DMT_MODES, DMT_STANDARD_CODES
from edid_wizard.modifier import cap_refresh, set_display_range_limits, set_established_timings
from edid_wizard.signals import inventory
from edid_wizard.validation import drm_inferred_modes, validate_candidate, validate_draft, validate_export
from tests.test_displayid_records import _section
from tests.test_displayinfo import _PROJECTOR
from tests.test_displayinfo import _change as _edit_di
from tests.test_range_limits import _DUMMY, _INTERLACED, _change, _document
from tests.test_signal_limits_checks import VGA, clock, cta, reject_both

_P720 = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 80 68 21 00 00 1e")
_MAC_DTD = bytes.fromhex("10 27 80 30 41 66 2d 30 30 80 33 00 80 68 21 00 00 1e")


def _display(*extensions, clock=110, descriptor=_P720, continuous=True):
    doc = _document(descriptor=descriptor, extensions=extensions, continuous=continuous)
    return set_display_range_limits(doc, max_pixel_clock_mhz=clock, max_v_rate_hz=80)


def _mac(doc):
    return set_established_timings(doc, ["1152x870@75"])


def _hdmi(mhz):
    hdmi = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00") + bytes([mhz // 5]))
    return pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), [hdmi], [])


def _displayid(mhz):
    body = bytes(3) + (mhz * 100 - 1).to_bytes(3, "little") + bytes.fromhex("0f aa 20 00 18 50 0a 00 60")
    return _section(encode_displayid(9, 0, body), version=0x13)


@pytest.mark.parametrize("source,reason", [
    (_display(clock=100), "100 MHz"),
    (_display(_hdmi(105)), "HDMI link budget"),
    (_display(_edit_di(_PROJECTOR, 10, b"\x64")), "DI-EXT per-link"),
    (_display(_displayid(100)), "DisplayID timing ranges"),
])
def test_new_mac_bit_also_checks_the_linux_108_mhz_mode(source, reason):
    changed = _mac(source)
    validate_draft(changed.raw)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=f"1152×864p.*{reason}"):
            check(source.raw, changed.raw)
    review = review_document(source.raw, changed.raw)
    assert review["can_draft"] and not review["can_activate"] and not review["valid_export"]


@pytest.mark.parametrize("before,after", [
    (_display(), _display(clock=100)),
    (_display(_hdmi(110)), _display(_hdmi(100))),
    (_display(_displayid(110)), _display(_displayid(100))),
])
def test_retained_mac_bit_cannot_hide_a_new_clock_conflict(before, after):
    validate_candidate(before.raw, _mac(before).raw)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="1152×864p"):
            check(_mac(before).raw, _mac(after).raw)
        # A monitor's inherited discrepancy can survive an unrelated gamma edit.
        original = _mac(after)
        check(original.raw, _change(original, 23, b"\x77").raw)


def test_mac_and_dmt_are_distinct_discrete_timing_claims():
    explicit_mac = _display(descriptor=_MAC_DTD, continuous=False)
    with pytest.raises(ValueError, match="1152×864p.*discrete"):
        validate_candidate(explicit_mac.raw, _mac(explicit_mac).raw)
    established_mac = _mac(_display(continuous=False))
    with pytest.raises(ValueError, match="1152×864p.*discrete"):
        validate_candidate(established_mac.raw, _change(established_mac, 38, b"\x71\x4f").raw)


def test_only_the_established_bit_maps_to_dmt_in_linux():
    source = _display()
    changed = _mac(source)
    validate_candidate(source.raw, changed.raw)
    mode, = (m.signal for m in inventory(changed).modes if m.source == "Established")
    assert (mode.width, mode.height, mode.pixel_clock_khz) == (1152, 870, 100000)
    assert mode.hz == pytest.approx(75.06155)
    # Generic DRM already saw the alias, so range inference cannot add it again.
    assert not any(s.width == 1152 for s in drm_inferred_modes(changed, inventory(changed)))
    detailed = _display(descriptor=_MAC_DTD)
    extra, = (s for s in drm_inferred_modes(detailed, inventory(detailed)) if s.width == 1152)
    assert (extra.height, extra.pixel_clock_khz, extra.hz) == (864, 108000, 75)


@pytest.mark.parametrize("hz,flags", [(75, "0000"), (76, "0080"), (86, "0080"), (87, "1080")])
def test_caps_bound_both_mac_rates_and_count_interlaced_fields(hz, flags):
    source = set_established_timings(_document(descriptor=_P720), ["1152x870@75", "1024x768@87i"])
    interlace, = (m.signal for m in inventory(source).modes if m.signal.interlaced)
    assert (interlace.pixel_clock_khz, interlace.h_total, interlace.v_total) == (44900, 1264, 817)
    assert interlace.hz == pytest.approx(86.95753)
    changed = cap_refresh(source, hz, strict=True)
    assert changed.raw[36:38] == bytes.fromhex(flags)
    validate_candidate(source.raw, changed.raw)
    assert not inventory(changed).above(hz, nominal=False)
    assert all(s.ceiling_hz <= hz for s in drm_inferred_modes(changed, inventory(changed)))
    assert cap_refresh(changed, hz, strict=True).raw == changed.raw


def test_standard_pairs_match_assigned_dmt_modes_and_linux_exceptions():
    for code, pair in DMT_STANDARD_CODES.items():
        source = _change(_document(descriptor=_P720), 38, pair)
        mode, = (m for m in inventory(source).modes if m.source == "Standard")
        declared = mode.signal
        dmt = DMT_MODES[code]
        assert (declared.width, declared.height, declared.pixel_clock_khz) == (
            dmt.width, dmt.height, dmt.pixel_clock_khz,
        )
        predicted = drm_mode_signal(source, mode)
        if code == 0x05:
            assert (predicted.pixel_clock_khz, predicted.h_total, predicted.v_total) == (29548, 816, 503)
            assert predicted.sync == (24, 64, 3, 4, 0, 1)
        elif code == 0x52:
            assert declared.sync == (88, 44, 4, 5, 1, 1)
            assert predicted.sync == (88, 44, 4, 5, 0, 0)
        else:
            assert predicted == declared


@pytest.mark.parametrize("pair,mhz", [("a9c0", 110), ("e1c0", 170)])
def test_assigned_rb_modes_fit_without_cvt_rb_flag(pair, mhz):
    source = _display(clock=mhz)
    candidate = _change(source, 38, bytes.fromhex(pair))
    validate_candidate(source.raw, candidate.raw)
    assert not list(drm_mode_aliases(candidate, inventory(candidate)))


def test_suppressed_standard_does_not_expose_an_over_budget_hdmi_mode():
    # The monitor already advertises a 148.5 MHz DTD on a 145 MHz link.
    # The earlier +H/+V DTD suppresses DRM's -H/-V version of D1 C0.
    source = _document(continuous=False, extensions=[_hdmi(145)])
    duplicate = _change(source, 38, bytes.fromhex("d1c0"))
    modes = inventory(duplicate)
    standard, = (m for m in modes.modes if m.source == "Standard")
    assert standard.signal.pixel_clock_khz == 148_500
    assert not list(drm_mode_aliases(duplicate, modes))
    validate_candidate(source.raw, duplicate.raw)


def test_discrete_dtd_suppresses_standard_until_dtd_removed():
    # D1 C0 can repeat an earlier positive-sync 1080p DTD. Removing the DTD
    # exposes a negative-sync timing even if D1 C0 itself was left untouched.
    original = _document(continuous=False)
    source = _change(original, 54, _P720 + original.raw[54:90])
    retained = _change(source, 38, bytes.fromhex("d1c0"))
    validate_candidate(source.raw, retained.raw)
    assert not list(drm_mode_aliases(retained, inventory(retained)))
    exposed = _change(retained, 72, _DUMMY)
    with pytest.raises(ValueError, match="1920×1080p.*discrete"):
        validate_candidate(retained.raw, exposed.raw)
    result = review_document(retained.raw, exposed.raw)
    assert any("+H/+V" in text and "-H/-V" in text for text in result["new_warnings"])
    assert not result["can_activate"]


def test_cta_vic_does_not_override_standard_or_change_polarity():
    cta = pack_cta(checksum_block(b"\x02\x03\x04".ljust(128, b"\0")), [encode_cta(2, b"\x10")], [])
    doc = _change(_document(descriptor=_P720, extensions=[cta]), 38, bytes.fromhex("d1c0"))
    modes = inventory(doc)
    mode, = (m for m in modes.modes if m.block == 1)
    assert drm_mode_signal(doc, mode).sync[-2:] == (1, 1)
    (_, alias), = drm_mode_aliases(doc, modes)
    assert alias.sync[-2:] == (0, 0)
    source = _document(clock=18562)  # A 75 Hz DTD also permits inference of 60 Hz.
    inferred, = (s for s in drm_inferred_modes(source, inventory(source)) if s.width == 1920)
    assert inferred == alias


def test_additional_standard_and_mac_warnings_are_separate_from_driver_omissions():
    descriptor = bytes.fromhex("00 00 00 fa 00 d1 c0") + b"\1" * 10 + b"\n"
    doc = _change(_mac(_document(descriptor=_P720)), 90, descriptor)
    moved = _change(_change(doc, 90, _DUMMY), 108, descriptor)
    assert drm_mode_issues(doc, inventory(doc)) == ([], [])
    review = review_document(doc.raw, moved.raw)
    assert any("1152×870" in s and "1152×864" in s and "108 MHz" in s for s in review["existing_warnings"])
    assert any("additional standard" in s and "-H/-V" in s for s in review["existing_warnings"])
    assert not review["new_warnings"]


def test_driver_selects_dmt_by_rounded_field_rate_including_interlace():
    source = _document(descriptor=_P720)
    changed = _change(source, 38, bytes.fromhex("31 4d 61 5b"))
    signals = [s for _, s in drm_mode_aliases(changed, inventory(changed))]
    assert [(s.pixel_clock_khz, s.interlaced) for s in signals] == [(31500, False), (44900, True)]
    with pytest.raises(ValueError, match="does not advertise interlaced operation"):
        validate_candidate(source.raw, changed.raw)
    # The 31 4D formula yields 29.975 MHz, but DRM picks 31.5 MHz DMT 05h.
    vga = bytes.fromhex("d6 09 80 a0 20 e0 2d 10 10 60 a2 00 80 68 21 00 00 18")
    source = _document(descriptor=vga, extensions=[_hdmi(30)])
    for check in (validate_candidate, validate_export):
        with pytest.raises(ValueError, match="640×480p 72.809 Hz.*HDMI"):
            check(source.raw, _change(source, 38, bytes.fromhex("31 4d")).raw)


@pytest.mark.parametrize("hz,remaining", [(72, ""), (73, "314c314d"), (86, "314c314d"), (87, "314c314d615b")])
def test_caps_cover_retained_standard_interpretations(hz, remaining):
    doc = _change(_document(descriptor=_P720, continuous=False), 38, bytes.fromhex("314c314d615b"))
    changed = cap_refresh(doc, hz)
    assert changed.raw[38:54] == bytes.fromhex(remaining).ljust(16, b"\1")
    validate_candidate(doc.raw, changed.raw)
    modes = inventory(changed)
    assert not modes.above(hz)
    assert all(signal.ceiling_hz <= hz for _, signal in drm_mode_aliases(changed, modes))


def test_early_revision_dmt_selection_distinguishes_an_omission_from_aliases():
    doc = _change(_document(descriptor=_P720, revision=1, support=None), 38, bytes.fromhex("31 4c 31 4d 61 5b"))
    modes = inventory(doc)
    signals = [drm_mode_signal(doc, m) for m in modes.modes if m.source == "Standard"]
    assert [s.pixel_clock_khz if s else None for s in signals] == [None, 31500, 44900]
    errors, warnings = drm_mode_issues(doc, modes)
    assert not errors and len(warnings) == 1 and "without a DMT match" in warnings[0]


def test_large_secondary_gtf_factor_checks_the_linux_clock_before_export_and_activation():
    # A2 Table 3.27. The secondary curve starts at 126 kHz. M' = 4500, so its
    # million-fold product differs when calculated in the driver's 32-bit field.
    wide = _change(_document(descriptor=_P720, support=2), 81, bytes.fromhex("28 02 00 3f 63 28 23 80 78"))
    # Expanding the raster also makes 1024×768i at 35.5 kHz eligible for
    # inference. Keep that separate refusal and isolate the clock limit below.
    added = _change(wide, 38, bytes.fromhex("d1 28"))
    inferred = drm_inferred_modes(added, inventory(added)) - drm_inferred_modes(wide, inventory(wide))
    assert {(s.width, s.height) for s in inferred if s.interlaced} == {(1024, 768)}
    # Export checks the declared pair and its Linux projection. Live activation
    # also checks any extra modes that the driver can infer from the new raster.
    with pytest.raises(ValueError, match="400 MHz pixel clock limit"):
        validate_export(wide.raw, added.raw)
    with pytest.raises(ValueError, match="does not advertise interlaced operation"):
        validate_candidate(wide.raw, added.raw)
    source = set_display_range_limits(wide, min_h_rate_khz=40)
    candidate = _change(source, 38, bytes.fromhex("d1 28"))  # 1920×1200 @ 100 Hz
    (mode, projected), = drm_mode_aliases(candidate, inventory(candidate))
    assert mode.source == "Standard" and mode.signal.pixel_clock_khz == 302980
    assert projected.pixel_clock_khz == 522589
    assert any("302.98 MHz" in text and "522.589 MHz" in text for text in observations(candidate))
    validate_draft(candidate.raw)
    enough = _change(source, 81, bytes([53]))  # 530 MHz
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="400 MHz pixel clock limit"):
            check(source.raw, candidate.raw)
        check(enough.raw, _change(enough, 38, bytes.fromhex("d1 28")).raw)


def test_unusable_fallback_formula_remains_inspectable_but_cannot_activate():
    doc = _change(_document(descriptor=_P720, support=2), 83, bytes(7))
    candidate = _change(doc, 38, bytes.fromhex("31 4c"))
    assert any("secondary GTF breakpoint" in text for text in observations(candidate))
    with pytest.raises(ValueError, match="secondary GTF breakpoint"):
        validate_candidate(doc.raw, candidate.raw)


@pytest.mark.parametrize("panel,khz,ht,vt,sync,reason", [
    # EPIE780 replaces the clock with 1088 ticks. VSC139C substitutes 60 Hz
    # reduced CVT with a 22509 ns line estimate, regardless of the input rate.
    ("16 09 80 e7", 10880, 1650, 750, (110, 40, 5, 5, 1, 1), "outside vertical range"),
    ("5a 63 9c 13", 63974, 1440, 741, (48, 32, 3, 5, 1, 0), "60 MHz pixel clock limit"),
], ids=["EPIE780", "VSC139C"])
def test_panel_dtd_clock_substitution_checks_export_and_activation(panel, khz, ht, vt, sync, reason):
    # Both the VGA source and the declared 37.12 MHz 720p timing fit. The low
    # horizontal floor isolates the EPI vertical violation at 8.792 Hz.
    ordinary = set_display_range_limits(_display(clock=60, descriptor=VGA), min_h_rate_khz=6)
    proposal = _change(ordinary, 54, clock(37120, _P720))
    for check in (validate_export, validate_candidate):
        check(ordinary.raw, proposal.raw)
    source, candidate = (_change(doc, 8, bytes.fromhex(panel)) for doc in (ordinary, proposal))
    mode, = inventory(candidate).modes
    assert mode.signal.pixel_clock_khz == 37120
    projected = drm_mode_signal(candidate, mode)
    assert (projected.pixel_clock_khz, projected.h_total, projected.v_total, projected.sync) == (khz, ht, vt, sync)
    assert projected.hz == pytest.approx(khz * 1000 / (ht * vt))
    validate_draft(candidate.raw)
    reject_both(source.raw, candidate.raw, f"1280×720p.*{reason}")


@pytest.mark.parametrize("flags", [0x18, 0x1A, 0x1C])
def test_sam021d_retains_positive_dtd_sync_after_polarity_edits(flags):
    source = _change(_display(), 8, bytes.fromhex("4c 2d 1d 02"))
    original, = inventory(source).modes
    assert drm_mode_signal(source, original) == original.signal
    candidate = _change(source, 71, bytes([flags]))
    edited, = inventory(candidate).modes
    assert edited.signal.sync[-1] == flags
    projected = drm_mode_signal(candidate, edited)
    assert projected.sync == (110, 40, 5, 5, 1, 1)
    assert projected.pixel_clock_khz == 74250 and projected.hz == 60
    validate_candidate(source.raw, candidate.raw)


def test_sam021d_forced_sync_enables_a_cta_partner_below_the_scan_floor():
    # VIC 4 requires +H/+V. Only the SAM override turns this -H/-V DTD
    # into a match when the first CTA extension enables alternate clocks.
    def document(*extensions):
        return set_display_range_limits(_display(*extensions, descriptor=_P720[:-1] + b"\x18"), min_v_rate_hz=60)

    original, added = document(), document(cta())
    for check in (validate_export, validate_candidate):
        check(original.raw, added.raw)
    source, candidate = (_change(doc, 8, bytes.fromhex("4c 2d 1d 02")) for doc in (original, added))
    aliases = drm_mode_aliases(candidate, inventory(candidate), scan_limits=candidate.base.display_range_limits)
    assert [s.pixel_clock_khz for _, s in aliases] == [74250, 74176]
    # D3.2: 59.940 Hz matches nominal min_v=60; raising min_v to 61 still rejects it.
    validate_candidate(source.raw, candidate.raw)
    strict_src = set_display_range_limits(source, min_v_rate_hz=61)
    strict_cand = set_display_range_limits(candidate, min_v_rate_hz=61)
    reject_both(strict_src.raw, strict_cand.raw, r"1280×720p 59\.940 Hz outside vertical range")


def test_vsc139c_forced_cvt_uses_raw_field_height_and_progressive_sync():
    ordinary = _document(descriptor=_INTERLACED)
    source = _change(ordinary, 8, bytes.fromhex("5a 63 9c 13"))
    mode, = inventory(source).modes
    assert mode.signal.height == 1080 and mode.signal.interlaced
    # A 540-line field gives a 30012 ns line estimate and an unlisted aspect
    # ratio, hence 10 V-sync lines and a minimum 19 lines of vertical blanking.
    projected = drm_mode_signal(source, mode)
    assert (projected.width, projected.height, projected.interlaced) == (1920, 540, False)
    assert (projected.pixel_clock_khz, projected.h_total, projected.v_total) == (69305, 2080, 559)
    assert projected.sync == (48, 32, 3, 10, 1, 0)
    assert projected.hz == pytest.approx(69_305_000 / (2080 * 559))
    assert not drm_mode_issues(ordinary, inventory(ordinary))[0]
    errors, _ = drm_mode_issues(source, inventory(source))
    assert any("field height" in message for message in errors)
    from edid_wizard.validation import validate_candidate_report

    validate_export(source.raw, source.raw)
    # D3.10: untouched factory interlaced quirk emits advisory; introducing it blocks activation.
    rep = validate_candidate_report(source.raw, source.raw)
    assert rep.ok and any(i.code == "existing_drm_mode_issue" and "field height" in i.message for i in rep.warnings)
    with pytest.raises(ValueError, match="field height"):
        validate_candidate(ordinary.raw, source.raw)


def _secondary_gtf_floor(minimum, slope):
    source = _document(descriptor=_P720, support=2)
    curve = bytes.fromhex("00 11 50") + slope.to_bytes(2, "little") + bytes.fromhex("80 28")
    return _change(source, 79, bytes([minimum, 46, 30, 2]) + curve)


@pytest.mark.parametrize("minimum", [36, 37, 42])
@pytest.mark.parametrize("slope", [600, 1200])
def test_linux_gtf_inference_matches_the_horizontal_floor_and_porch_controls(minimum, slope):
    # Both 1024×576 candidates round to 36 kHz. DRM prunes the M=1200 mode
    # even at that floor because its horizontal sync starts 16 pixels early.
    source = _secondary_gtf_floor(minimum, slope)
    candidate = _change(source, 71, b"\x18")  # Polarity only. Both DTDs scan at 45 kHz.
    extra = drm_inferred_modes(candidate, inventory(candidate))
    modes = {(s.pixel_clock_khz, s.h_total, s.v_total, s.sync) for s in extra if (s.width, s.height) == (1024, 576)}
    ordinary = (46970, 1312, 597, (40, 104, 1, 3, 0, 1))
    assert modes == ({ordinary} if slope == 600 and minimum == 36 else set())
    assert any((s.width, s.height, s.pixel_clock_khz) == (640, 480, 36000) for s in extra)
    validate_export(source.raw, candidate.raw)
    validate_candidate(source.raw, candidate.raw)


@pytest.mark.parametrize("minimum", [36, 42])
def test_explicit_gtf_pair_still_requires_usable_blanking(minimum):
    source = _secondary_gtf_floor(minimum, 1200)
    candidate = _change(source, 38, bytes.fromhex("61 c0"))  # Explicit 1024×576p60.
    reject_both(source.raw, candidate.raw, "Standard timing at byte 38 .*GTF does not produce usable blanking")
