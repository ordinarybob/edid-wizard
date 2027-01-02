"""Whole-document goals on DisplayPort, embedded CTA and mixed timing sources."""

import re
from collections import Counter

import pytest

from edid_wizard.editor import edit_document, inspect_document, review_document
from edid_wizard.layout import checksum_block, collections, encode_cta, encode_displayid
from edid_wizard.modifier.goals import cap_refresh, limit_color_depth, set_vrr_goal
from edid_wizard.modifier.hdmi import set_hdmi_forum_features, set_vrr_range
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import drm_inferred_modes, validate_candidate, validate_export
from tests import browser_workspace
from tests.test_goals import _cta, _did, _document
from tests.test_wizards_browser import _commit, _launch, _review

browser = browser_workspace.browser
display_page = browser_workspace.display_page


def _dp(lg, *, interface=5, formula=1, continuous=True):
    base = bytearray(lg.base.raw)
    base[19], base[20] = 4, 0xB0 | interface
    base[24] = base[24] & ~1 | int(continuous)
    base[100], base[126] = formula, 0
    return parse_edid(checksum_block(base))


def _amd():
    # Version 3 has a separate extended maximum. The legacy and current
    # maxima here are both 120 Hz. The remaining fields must survive edits.
    return encode_cta(3, bytes.fromhex("1a0000 03 03 30 78 00 0000000000 7800"))


def _mixed(lg, floor=48):
    # Retain the existing 120 Hz scan limit when narrowing variable refresh.
    # The matching RB3 mode has a nominal 120 Hz rate and a slightly faster clock.
    base = bytearray(_dp(lg).raw)
    base[96] = 120
    rb3 = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 77 03 7f07 3704 63"))
    adaptive = encode_displayid(0x2B, 0, bytes([5, 10, floor, 119, 0, 5]))
    dynamic = encode_displayid(0x25, 1, bytes.fromhex("ff0000 ffff0f") + bytes([floor, 120, 0]))
    interface = encode_displayid(0x26, 0, bytes.fromhex("07 06 03 00 00 00 50 00 00"))
    nested = encode_displayid(0x81, 0, _amd() + encode_cta(7, bytes.fromhex("06 05 01 74 60 02")))
    return _document(parse_edid(checksum_block(base)), _cta(encode_cta(2, bytes([16, 63]))),
                     _did(interface, dynamic, adaptive, nested, rb3))


def _fixed(doc):
    return Counter(mode.signal for mode in inventory(doc).modes)


def _confirmed(source, result, goal, *args, **kwargs):
    assert goal(source, *args, **kwargs).raw == result.raw
    assert goal(result, *args, **kwargs).raw == result.raw
    validate_candidate(source.raw, result.raw)


@pytest.mark.parametrize(("cap", "fixed"), [(99, 0), (110, 100), (130, 120), (143, 120), (144, 144)])
def test_hdmi_cap_uses_achievable_vrr_maximum(lg_g4, cap, fixed):
    result = cap_refresh(lg_g4, cap)
    _confirmed(lg_g4, result, cap_refresh, cap)
    assert result.cta.hf_vsdb.vrr_enabled
    assert result.cta.hf_vsdb.vrr_max_hz == fixed
    assert result.cta.amd_vsdb.max_refresh_rate_hz == cap
    assert result.base.display_range_limits.max_v_rate_hz == cap


def test_hdmi_cap_preserves_a_lower_fixed_limit(lg_g4):
    source = set_vrr_range(lg_g4, 40, 100)
    result = cap_refresh(source, 130)
    _confirmed(source, result, cap_refresh, 130)
    assert result.cta.hf_vsdb.vrr_max_hz == 100
    assert max(m.signal.hz for m in inventory(result).supported()) == 120


@pytest.mark.parametrize(("cap", "fixed"), [(120, 119), (110, 0)])
def test_hdmi_cap_does_not_round_up_a_fractional_timing(lg_g4, cap, fixed):
    # Without the CTA video list, the fastest base timing is 119.997589 Hz.
    hdmi = encode_cta(3, bytes.fromhex("030c00 1000 00 44"))
    forum = encode_cta(3, bytes.fromhex("d85dc4 01 78 80 00 00 28 90"))
    source = _document(lg_g4, _cta(hdmi, forum))
    result = cap_refresh(source, cap)
    _confirmed(source, result, cap_refresh, cap)
    assert result.cta.hf_vsdb.vrr_enabled
    assert result.cta.hf_vsdb.vrr_max_hz == fixed


def test_exact_hdmi_vrr_goal_requires_achievable_maximum(lg_g4):
    # Simulate a display with a stale HDMI ceiling after removing its fastest modes.
    source = set_vrr_range(cap_refresh(lg_g4, 130), 40, 144)
    with pytest.raises(ValueError, match="HDMI VRR maximum of 130 Hz exceeds the achievable 120 Hz"):
        set_vrr_goal(source, 48, 130)
    result = set_vrr_goal(source, 48, 120)
    _confirmed(source, result, set_vrr_goal, 48, 120)
    assert result.cta.hf_vsdb.vrr_max_hz == 120


@pytest.mark.parametrize("low", [40, 48])
def test_explicit_vrr_rejects_unreachable_inherited_maximum(lg_g4, low):
    # Recreate a stale HDMI limit. The AMD and base ranges still allow 143 Hz.
    source = set_vrr_range(cap_refresh(lg_g4, 143), 40, 143)
    assert max(m.signal.hz for m in inventory(source).supported()) == 120
    capped = cap_refresh(source, 143)
    _confirmed(source, capped, cap_refresh, 143)
    assert capped.cta.hf_vsdb.vrr_max_hz == 120
    with pytest.raises(ValueError, match="HDMI VRR maximum of 143 Hz exceeds the achievable 120 Hz"):
        set_vrr_goal(source, low, 143)
    result = set_vrr_goal(source, low, 120)
    _confirmed(source, result, set_vrr_goal, low, 120)
    assert result.cta.hf_vsdb.vrr_max_hz == 120
    assert _fixed(result) == _fixed(source)


def test_nominal_hdmi_maximum_survives_a_cap_and_unchanged_vrr_goal(lg_g4):
    assert 143.98 < max(m.signal.hz for m in inventory(lg_g4).supported()) < 144
    assert lg_g4.cta.hf_vsdb.vrr_max_hz == 144
    assert cap_refresh(lg_g4, 144).raw == lg_g4.raw
    result = set_vrr_goal(lg_g4, 48, 144)
    _confirmed(lg_g4, result, set_vrr_goal, 48, 144)
    assert result.cta.hf_vsdb.vrr_min_hz == 48
    assert result.cta.hf_vsdb.vrr_max_hz == 144
    with pytest.raises(ValueError, match="exceeds"):
        set_vrr_goal(lg_g4, 48, 145)


@pytest.mark.parametrize("low", [48, 50])
def test_explicit_displayid_vrr_requires_support_for_an_inherited_maximum(lg_g4, low):
    # The sole RB3 timing is nominally 100 Hz. The existing range claims 48-120 Hz.
    rb3 = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 63"))
    adaptive = encode_displayid(0x2B, 0, bytes.fromhex("10 00 30 77 00 00"))
    source = _document(lg_g4, _did(rb3, adaptive), modern=True)
    with pytest.raises(ValueError, match="CVT-RB3"):
        set_vrr_goal(source, low, 120)
    result = set_vrr_goal(source, low, 100)
    _confirmed(source, result, set_vrr_goal, low, 100)
    band, = result.displayid.adaptive_sync
    assert (band.min_hz, band.max_hz) == (low, 100)
    assert _fixed(result) == _fixed(source)


def test_hdmi_cap_can_use_negative_mvrr_with_fast_vactive(lg_g4):
    source = set_hdmi_forum_features(lg_g4, fva=True, negative_mvrr=True)
    result = cap_refresh(source, 110)
    _confirmed(source, result, cap_refresh, 110)
    assert max(m.signal.hz for m in inventory(result).supported()) == 100
    assert result.cta.hf_vsdb.vrr_max_hz == 110


@pytest.mark.parametrize("interface", [0, 5])
def test_clear_only_continuous_flag_to_disable_linux_range(lg_g4, interface):
    source = _dp(lg_g4, interface=interface)
    assert inspect_document(source)["drm_vrr_range"] == {"min_hz": 24, "max_hz": 144}
    assert drm_inferred_modes(source, inventory(source))
    result = set_vrr_goal(source, 0, 0)
    _confirmed(source, result, set_vrr_goal, 0, 0)
    assert [i for i, (a, b) in enumerate(zip(source.raw, result.raw, strict=True)) if a != b] == [24, 127]
    assert source.raw[24] ^ result.raw[24] == 1
    assert source.base.display_range_limits == result.base.display_range_limits
    assert inspect_document(result)["drm_vrr_range"] is None
    assert _fixed(result) == _fixed(source)
    assert not drm_inferred_modes(result, inventory(result))
    review = review_document(source.raw, result.raw)
    assert any("Linux infers" in text for text in review["new_warnings"])
    with pytest.raises(ValueError, match="No enabled"):
        set_vrr_goal(result, 48, 120)


def test_range_only_displayport_narrows_without_external_adaptive_blocks(lg_g4):
    source = _dp(lg_g4)
    result = set_vrr_goal(source, 50, 120)
    _confirmed(source, result, set_vrr_goal, 50, 120)
    assert [i for i, (a, b) in enumerate(zip(source.raw, result.raw, strict=True)) if a != b] == [95, 96, 127]
    assert inspect_document(result)["drm_vrr_range"] == {"min_hz": 50, "max_hz": 120}
    assert _fixed(result) == _fixed(source)
    assert drm_inferred_modes(result, inventory(result)) <= drm_inferred_modes(source, inventory(source))
    for low, high in ((49, 120), (50, 121), (60, 60)):
        with pytest.raises(ValueError):
            set_vrr_goal(result, low, high)


@pytest.mark.parametrize(("maximum", "warn"), [(61, True), (62, False), (65, False)])
def test_displayport_range_review_distinguishes_i915_policy(maximum, warn):
    from tests.test_signal_limits_checks import edid, limits

    def source(cap, interface=0x85):
        return edid(continuous=True, interface=interface, span=limits(low=51, high=cap))

    raw = source(144)
    result = set_vrr_goal(parse_edid(raw), 51, maximum)
    assert result.raw == source(maximum)
    review = review_document(raw, result.raw)
    assert review["can_activate"] and review["valid_export"]
    found = [s for s in review["new_warnings"] if "Intel i915" in s]
    assert bool(found) is warn
    if warn:
        assert "spans 10 Hz" in found[0] and "more than 10 Hz" in found[0] and "amdgpu" in found[0]
    for unchanged, candidate in ((result.raw, result.raw), (source(144, 0x82), source(maximum, 0x82))):
        assert not any("i915" in s for s in review_document(unchanged, candidate)["warnings"])


@pytest.mark.parametrize(("cap", "narrow"), [(60, True), (61, False)])
def test_amdgpu_range_advice_is_for_changed_freesync_only(cap, narrow):
    from tests.test_signal_limits_checks import HDMI, cta, edid

    original = edid(cta(HDMI + " " + _amd().hex()), interface=0x82)
    changed = set_vrr_goal(parse_edid(original), 50, cap)
    review = review_document(original, changed.raw)
    assert review["valid_export"] and review["can_activate"]
    found = [s for s in review["new_warnings"] if "amdgpu" in s]
    assert bool(found) is narrow and not any("i915" in s for s in found)
    if found:
        assert "FreeSync over HDMI" in found[0]
    assert not any("amdgpu" in s for s in review_document(changed.raw, changed.raw)["warnings"])


def test_linux_range_must_cover_each_retained_fixed_mode(lg_g4):
    source = _mixed(lg_g4)
    with pytest.raises(ValueError, match="Cap the refresh rate first"):
        set_vrr_goal(source, 50, 100)
    with pytest.raises(ValueError, match="lower minimum"):
        set_vrr_goal(source, 61, 120)
    limited = cap_refresh(source, 100, strict=True)
    _confirmed(source, limited, cap_refresh, 100, strict=True)
    assert not inventory(limited).above(100, nominal=False)
    assert not limited.displayid.adaptive_sync  # Strict cap removes the +350 ppm 100 Hz RB3 timing.
    nom_limited = cap_refresh(source, 100)
    assert [(r.min_hz, r.max_hz) for r in nom_limited.displayid.adaptive_sync] == [(48, 100)]
    assert all(s.ceiling_hz <= 100 for s in drm_inferred_modes(limited, inventory(limited)))
    restricted = set_vrr_goal(limited, 50, 100)
    _confirmed(limited, restricted, set_vrr_goal, 50, 100)
    assert inspect_document(restricted)["drm_vrr_range"] == {"min_hz": 50, "max_hz": 100}
    assert _fixed(restricted) == _fixed(limited)


def test_embedded_amd_displayid_and_base_ranges_agree_after_each_goal(lg_g4):
    source = _mixed(lg_g4)
    step = {"type": "set_vrr_goal", "params": {"min_hz": 50, "max_hz": 120}}
    narrowed = edit_document(source.raw, [step])
    _confirmed(source, narrowed, set_vrr_goal, 50, 120)
    assert inspect_document(narrowed)["drm_vrr_range"] == {"min_hz": 50, "max_hz": 120}
    did = narrowed.displayid
    assert [(x.min_hz, x.max_hz) for x in did.timing_ranges + did.adaptive_sync] == [(50, 120), (50, 120)]
    amd, hdr = did.nested_cta_records
    assert amd.payload[4:7] == bytes([3, 50, 120]) and amd.payload[13] == 120
    assert hdr.payload == source.displayid.nested_cta_records[1].payload
    muted = set_vrr_goal(narrowed, 0, 0)
    _confirmed(narrowed, muted, set_vrr_goal, 0, 0)
    assert not muted.raw[24] & 1 and muted.base.display_range_limits == narrowed.base.display_range_limits
    assert not muted.displayid.timing_ranges and not muted.displayid.adaptive_sync
    assert muted.displayid.nested_cta_records[0].payload[4] == 2
    assert muted.displayid.nested_cta_records[1].payload == hdr.payload
    assert source.extension(1).raw == narrowed.extension(1).raw == muted.extension(1).raw
    capped = limit_color_depth(muted, 8)
    _confirmed(muted, capped, limit_color_depth, 8)
    assert capped.base.features.video_input.bit_depth == 8
    assert capped.displayid.interface_features.rgb == (6, 8)
    assert capped.displayid.interface_features.ycbcr444 == capped.displayid.interface_features.ycbcr422 == (8,)
    assert [[r.wire for r in g] for g in collections(capped)] == [[r.wire for r in g] for g in collections(muted)]
    assert _fixed(capped) == _fixed(muted) == _fixed(narrowed) == _fixed(source)


@pytest.mark.parametrize("settings", [{"interface": 1}, {"interface": 2}, {"formula": 0}, {"continuous": False}])
def test_other_scan_ranges_do_not_imply_displayport_vrr(lg_g4, settings):
    source = _dp(lg_g4, **settings)
    assert inspect_document(source)["drm_vrr_range"] is None
    assert set_vrr_goal(source, 0, 0).raw == source.raw
    with pytest.raises(ValueError, match="No enabled"):
        set_vrr_goal(source, 48, 120)


def test_unspecified_input_with_hdmi_vsdb_retains_scan_limits(lg_g4):
    hdmi = encode_cta(3, bytes.fromhex("030c00 1000 00 44"))
    source = _document(_dp(lg_g4, interface=0), _cta(hdmi, _amd()))
    assert inspect_document(source)["drm_vrr_range"] is None
    for args in ((50, 120), (0, 0)):
        result = set_vrr_goal(source, *args)
        _confirmed(source, result, set_vrr_goal, *args)
        assert source.base.raw == result.base.raw
        assert _fixed(result) == _fixed(source)


def test_boe_descriptor_order_and_independent_refresh_limits():
    from tests.test_signal_limits_checks import edid, limits

    # Only the three 2Bh descriptors and base rate endpoints are from the
    # NE180QA1-MM1 report. The Type X timings, 25h and headers are synthetic.
    bands = bytes.fromhex("2b 00 12 27 00 30 ef 00 00 27 00 30 77 00 00 27 00 30 3b 00 00")
    timing = encode_displayid(0x2A, 0, b"".join(
        bytes.fromhex("03 7f07 3704") + bytes([hz - 1]) for hz in (240, 120, 100, 60)
    ))
    dynamic = encode_displayid(0x25, 1, bytes.fromhex("ff0000 ffff0f 30 78 80"))

    def profile(rows):
        return edid(_did(timing, rows, dynamic), interface=0x85, continuous=True, span=limits(low=48, high=120))

    raw = profile(bands)
    source = parse_edid(raw)
    result = cap_refresh(source, 110)
    _confirmed(source, result, cap_refresh, 110)
    validate_export(raw, result.raw)
    parsed = parse_edid(result.raw)
    base = parsed.base.display_range_limits
    assert (base.min_v_rate_hz, base.max_v_rate_hz) == (48, 110)
    assert [(r.slot, r.min_hz, r.max_hz) for r in parsed.displayid.adaptive_sync] == [
        (0, 48, 100), (1, 48, 100), (2, 48, 60),
    ]
    assert bytes.fromhex("2b 00 12 27 00 30 63 00 00 27 00 30 63 00 00 27 00 30 3b 00 00") in result.raw
    assert dynamic[:-2] + bytes.fromhex("6e 80") in result.raw
    assert _fixed(parsed) == Counter(m.signal for m in inventory(source).modes if m.signal.ceiling_hz <= 110)
    with pytest.raises(ValueError, match="Adaptive-Sync limits of 48–60 Hz"):
        set_vrr_goal(source, 50, 120)
    unmatched = profile(bands[:6] + bytes([109]) + bands[7:])
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="110 Hz.*CVT-RB3"):
            validate(raw, unmatched)
    assert source.raw == raw


@pytest.mark.e2e
@pytest.mark.parametrize("adaptive", [True, False])
def test_displayid_only_wizard_still_explains_receiver_state(display_page, lg_g4, adaptive):  # noqa: F811
    timing = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 77"))
    band = (encode_displayid(0x2B, 0, bytes.fromhex("05 0a 30 77 00 05")) if adaptive
            else encode_displayid(0x25, 1, bytes.fromhex("ff0000 ffff0f 30 78 80")))
    source = _document(_dp(lg_g4, continuous=False), _did(timing if adaptive else b"", band))
    assert inspect_document(source)["drm_vrr_range"] is None
    display_page.upload(source.raw)
    page = _launch(display_page, "fix-vrr-range")
    settings = page.locator("#wiz-settings").inner_text()
    assert ("DisplayID Adaptive-Sync" in settings) is adaptive
    assert ("dynamic video" in settings) is not adaptive
    assert ("listed CVT-RB3 timing" in settings) is adaptive
    assert "On DisplayPort connections, the driver checks the receiver separately" in settings
    assert "cannot confirm that variable refresh is active on the link" in settings
    assert "base EDID range must cover" not in settings


@pytest.mark.e2e
def test_displayport_wizard_reviews_firmware_range_and_inference(display_page, lg_g4):  # noqa: F811
    model = display_page
    source = _mixed(lg_g4, floor=0)
    model.upload(source.raw)
    page = _launch(model, "fix-vrr-range")
    settings = page.locator("#wiz-settings").inner_text()
    assert "DisplayPort VRR range (Base EDID)" in settings and "HDMI VRR" not in settings
    assert "when DisplayID lists a wider range" in settings
    assert "On DisplayPort connections, the driver checks the receiver separately" in settings
    assert "dynamic video · 0 Hz to 120 Hz" in settings
    assert "minimum code 0, maximum 120 Hz" in settings and "CVT-RB3" in settings
    assert "DisplayID" in page.evaluate("window.TOOLTIPS.min_hz.label")
    assert "CVT-RB3" in page.evaluate("window.TOOLTIPS.max_hz.description")
    low = page.locator("#wiz-vrr-min")
    assert not low.get_attribute("data-limit-key")
    low.fill("50")
    high = page.locator("#wiz-vrr-max")
    high.fill("100")
    page.locator("#wiz-next").click()
    page.locator("#wiz-error", has_text="Cap the refresh").wait_for()
    high.fill("120")
    assert _review(model) == [{"type": "set_vrr_goal", "params": {"min_hz": 50, "max_hz": 120}}]
    assert "50 Hz to 120 Hz" in page.locator("#wiz-review").inner_text()
    _commit(model)
    _launch(model, "fix-vrr-range")
    page.locator("#wiz-vrr-action").select_option("off")
    assert _review(model) == [{"type": "set_vrr_goal", "params": {"min_hz": 0, "max_hz": 0}}]
    assert "Linux infers" in page.locator("#wiz-review").inner_text()
    _commit(model)
    _launch(model, "fix-vrr-range")
    assert "No variable refresh range is currently enabled" in page.locator("#wiz-settings").inner_text()
    assert page.locator("#wiz-vrr-action option").evaluate_all("opts => opts.map(o => o.value)") == ["expand"]
    assert page.locator("#wiz-next").is_visible()


@pytest.mark.parametrize("extension", ["CTA", "VTB"])
@pytest.mark.parametrize("has_base_range", [False, True])
def test_non_base_fd_cannot_authorize_a_refresh_goal(lg_g4, extension, has_base_range):
    base = _dp(lg_g4)
    fd = base.raw[90:108]
    if not has_base_range:
        base = parse_edid(checksum_block(base.raw[:90] + b"\x00\x00\x00\x10" + bytes(14) + base.raw[108:]))
    if extension == "CTA":
        extra = _cta(_amd(), dtds=[fd])
        reason = "unambiguous display range"
    else:
        extra = checksum_block((bytes.fromhex("10 01 01 00 00") + fd).ljust(128, b"\0"))
        reason = "no pixel clock"
    source = _document(base, extra)
    assert inspect_document(source)["drm_vrr_range"] is None
    with pytest.raises(ValueError, match=reason):
        set_vrr_goal(source, 0, 0)
    with pytest.raises(ValueError, match=reason):
        set_vrr_goal(source, 48, 120)
    with pytest.raises(ValueError, match=reason):
        cap_refresh(source, 120)


def test_six_bpc_requires_a_compatible_digital_interface(lg_g4):
    dp = _dp(lg_g4)
    dfp = bytearray(lg_g4.base.raw)
    dfp[20] |= 1
    dfp[126] = 0
    hdmi = encode_cta(3, bytes.fromhex("030c00 1000 00 44"))
    for doc in (
        parse_edid(checksum_block(dfp)),
        _dp(lg_g4, interface=1),
        _dp(lg_g4, interface=2),
        _dp(lg_g4, interface=3),
        _document(dp, _cta(hdmi)),
        _document(dp, _did(encode_displayid(0x81, 0, hdmi))),
        _document(dp, _did(encode_displayid(0x0F, 0, bytes.fromhex("71 11 03 00 00 00 00 00 00 00")), version=0x12)),
    ):
        original = doc.raw
        message = inspect_document(doc)["six_bpc_restriction"]
        assert "8 bits" in message
        with pytest.raises(ValueError, match=re.escape(message)):
            limit_color_depth(doc, 6)
        assert doc.raw == original
        _confirmed(doc, limit_color_depth(doc, 8), limit_color_depth, 8)
    assert inspect_document(dp)["six_bpc_restriction"] is None
    result = limit_color_depth(dp, 6)
    _confirmed(dp, result, limit_color_depth, 6)
    assert result.base.features.video_input.bit_depth == 6
    assert _fixed(result) == _fixed(dp)


def test_unspecified_depth_cannot_certify_six_bits(lg_g4):
    data = bytearray(_dp(lg_g4).raw)
    data[20] &= 0x8F
    source = parse_edid(checksum_block(data))
    with pytest.raises(ValueError, match="explicit digital input depth"):
        limit_color_depth(source, 6)
    did = _did(encode_displayid(0x26, 0, bytes([3]) + bytes(8)))
    result = limit_color_depth(_document(source, did), 6)
    assert result.displayid.interface_features.rgb == (6,)


@pytest.mark.e2e
@pytest.mark.parametrize("interface, choices", [(2, 0), (5, 1)])
def test_six_bpc_option_tracks_declared_interface(display_page, lg_g4, interface, choices):  # noqa: F811
    display_page.upload(_dp(lg_g4, interface=interface).raw)
    page = _launch(display_page, "limit-color-depth")
    assert page.locator('#wiz-max-bpc option[value="6"]').count() == choices
