"""CRU 1.5.3 detailed timing edge cases and end-to-end programming checks."""

from __future__ import annotations

import hashlib
import json
from fractions import Fraction
from pathlib import Path

import pytest

from edid_wizard import cli
from edid_wizard.editor import edit_document
from edid_wizard.modifier import add_extension, program_timing
from edid_wizard.parser import parse_edid
from edid_wizard.timing import calculate_timing
from tests import browser_workspace

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "vertical-total.json"


@pytest.mark.parametrize("method,rate,step,blank,clock", [
    ("cvt-standard", 376304, 1, 105, 172236),
    ("cvt-standard", 376304, 10, 105, 172240),
    ("cvt-rb-standard", 314709, 1, 66, 118961),
    ("cvt-rb-standard", 420168, 10, 93, 168360),
    ("cvt-rb2-standard", 314709, 1, 66, 107631),
    ("cvt-rb2-standard", 420168, 10, 93, 152320),
    ("gtf-standard", 253936, 1, 64, 106483),
    ("gtf-standard", 327234, 10, 86, 146420),
])
def test_cru_whole_picosecond_line_period(method, rate, step, blank, clock):
    # The estimated period lies less than 1 ps above a blanking boundary.
    # Quantizing the line period before computing the clock affects both passes.
    t = calculate_timing(680, 384, Fraction(rate, 1000), method=method, clock_step_khz=step)
    assert (t.v_blanking, t.pixel_clock_khz) == (blank, clock)


@pytest.mark.parametrize("method", ["cvt-standard", "cvt-rb-standard", "cvt-rb2-standard", "gtf-standard"])
def test_sub_millihertz_request_never_rounds_down_on_second_pass(method):
    rate = Fraction(600001, 10000)
    t = calculate_timing(3840, 2160, rate, method=method)
    required = rate * t.h_total * t.v_total / 1000
    assert t.pixel_clock_khz - 1 < required <= t.pixel_clock_khz


def test_pasted_timing_uses_the_destination_flag_encoding(lg_g4):
    old = lg_g4.raw
    fields = dict(h_border=2, v_border=1, stereo_mode=2)
    args = dict(width=1920, height=1080, refresh_hz=60, method="native-hdtv")
    edited = program_timing(lg_g4, **args, replace_index=0, **fields)
    t = edited.base.detailed_timings[0]
    assert (t.h_border, t.v_border, t.stereo_mode) == (2, 1, 2)
    assert program_timing(edited, **args, replace_index=0).raw == edited.raw
    assert program_timing(edited, **args, replace_index=0, h_border=0, v_border=0, stereo_mode=0).raw == (
        program_timing(lg_g4, **args, replace_index=0, h_border=0, v_border=0, stereo_mode=0).raw
    )
    cta = program_timing(add_extension(lg_g4, "cta"), **args, target="cta", extension_index=3, **fields)
    assert cta.extension(3).decoded.detailed_timings[0].stereo_mode == 2
    did = program_timing(lg_g4, **args, target="displayid", replace_index=0, stereo=1)
    assert did.displayid.timings[0].stereo == 1
    more = program_timing(add_extension(lg_g4, "displayid-2"), **args, target="displayid", extension_index=4, stereo=2)
    assert more.extension(4).decoded.timings[0].stereo == 2
    picture = program_timing(lg_g4, **args, target="displayid", replace_index=0, aspect_code=2)
    assert picture.displayid.timings[0].aspect_code == 2
    retained = program_timing(picture, **args, target="displayid", replace_index=0)
    assert retained.raw == picture.raw
    appended = program_timing(more, **args, target="displayid", extension_index=4, aspect_code=0)
    assert appended.extension(4).decoded.timings[-1].aspect_code == 0
    for extra in (dict(stereo=1), dict(h_border=-1), dict(v_border=256), dict(stereo_mode=8), dict(aspect_code=0)):
        with pytest.raises(ValueError):
            program_timing(lg_g4, **args, replace_index=0, **extra)
    for extra in (dict(stereo_mode=0), dict(h_border=0), dict(v_border=0), dict(stereo=3), dict(aspect_code=9)):
        with pytest.raises(ValueError):
            program_timing(lg_g4, **args, target="displayid", replace_index=0, **extra)
    assert lg_g4.raw == old


def test_interlaced_period_edge_uses_wire_fields_only_in_dtd():
    t = calculate_timing(848, 480, 310.559, method="cvt-rb2-standard", interlaced=True, dtd=True)
    assert (t.v_active, t.v_blanking, t.v_front_porch, t.v_sync_width) == (480, 83, 54, 16)
    wire = t.as_dtd()
    assert (wire["v_active"], wire["v_blanking"], wire["v_front_porch"], wire["v_sync_width"]) == (240, 41, 27, 8)
    assert wire["pixel_clock_khz"] == 81130


@pytest.mark.parametrize("method,ht,vt,hf,hs,clock", [
    ("native-pc", 1728, 625, 24, 126, 54000),
    ("native-hdtv", 1728, 625, 24, 126, 54000),
    ("automatic-pc", 1600, 615, 48, 32, 49200),
    ("automatic-hdtv", 1728, 625, 24, 126, 54000),
    ("automatic-crt", 1792, 617, 40, 136, 55290),
    ("exact", 1600, 625, 48, 32, 50000),
    ("exact-reduced", 1600, 625, 48, 32, 50000),
    ("exact-crt", 1920, 625, 40, 136, 60000),
])
def test_576i100_native_geometry_and_profile_fallbacks(method, ht, vt, hf, hs, clock):
    t = calculate_timing(1440, 576, 100, interlaced=True, method=method, dtd=True)
    assert (t.h_total, t.v_total, t.h_front_porch, t.h_sync_width, t.pixel_clock_khz) == (ht, vt, hf, hs, clock)


@pytest.mark.parametrize("digital,front,sync,back,profile", [
    (False, 49, 49, 81, "cvt"),
    (False, 49, 48, 81, "hdtv"),
    (True, 49, 49, 81, "hdtv"),
    (True, 48, 49, 81, "pc"),
    (True, 49, 32, 81, "pc"),
    (True, 49, 33, 80, "pc"),
])
def test_cru_starting_timing_outside_the_native_table(digital, front, sync, back, profile):
    from edid_wizard.editor import preview_timing
    from edid_wizard.layout import checksum_block
    from edid_wizard.modifier import set_detailed_timing
    from tests.test_cru_interchange_parity import _edid

    raw = bytearray(_edid())
    raw[20] = 0x80 if digital else 0
    source = set_detailed_timing(
        parse_edid(checksum_block(raw)), 0, h_active=2560, v_active=1080,
        h_blanking=front + sync + back, h_front_porch=front, h_sync_width=sync,
    )
    t = preview_timing(source.raw, {"type": "cru_starting_timing", "params": {"target": "base"}})
    # CRU 1.5.3 DetailedResolutionClass::CalculateNative. Only AutomaticHDTV lists 2560x1080.
    # The CVT and CVT-RB clocks drop from 230.10 and 181.32 MHz to the lower quarter MHz.
    expected = {
        "cvt": (864, 160, 272, 40, 3, 10, False, True, 230000, 59.975),
        "hdtv": (440, 248, 44, 20, 4, 5, True, True, 198000, 60.0),
        "pc": (160, 48, 32, 31, 3, 10, True, False, 181250, 59.978),
    }
    assert (
        t["h_blanking"], t["h_front_porch"], t["h_sync_width"], t["frame_v_blanking"],
        t["frame_v_front_porch"], t["frame_v_sync_width"], t["h_sync_positive"], t["v_sync_positive"],
        t["pixel_clock_khz"], t["edit_refresh_hz"],
    ) == expected[profile]


@pytest.mark.parametrize("digital,hblank,vtotal,clock,rate", [
    (False, 672, 1245, 193500, 59.962),
    (True, 160, 1235, 154000, 59.950),
])
def test_cru_starting_timing_floors_clock_above_quarter_mhz_midpoint(digital, hblank, vtotal, clock, rate):
    from edid_wizard.editor import preview_timing
    from edid_wizard.layout import checksum_block
    from tests.test_cru_interchange_parity import _edid

    # DMT 45h, 1920x1200. The same wide sync selects CVT on analog and CVT-RB
    # via AutomaticHDTV on digital. Both 60 Hz clocks (193.63 and 154.13 MHz)
    # would round up to the next quarter MHz without CalculateNative's floor.
    raw = bytearray(_edid())
    raw[20] = 0x80 if digital else 0x08
    raw[54:72] = bytes.fromhex("7d 4b 80 a0 72 b0 2d 40 88 c8 36 00 80 68 21 00 00 1c")
    t = preview_timing(checksum_block(raw), {"type": "cru_starting_timing", "params": {"target": "base"}})
    assert (t["h_blanking"], t["frame_v_total"], t["pixel_clock_khz"], t["edit_refresh_hz"]) == (
        hblank, vtotal, clock, rate,
    )


@pytest.mark.parametrize("target", ["base", "cta", "vtb", "displayid"])
@pytest.mark.parametrize("method", ["exact", "exact-reduced"])
def test_exact_replacement_inherits_both_polarities_unless_overridden(lg_g4, method, target):
    extra = target in ("cta", "vtb")
    index = {"cta": 3, "vtb": 4}.get(target)
    destination = {"target": target, "extension_index": index}
    original = lg_g4
    if extra:
        original = program_timing(add_extension(lg_g4, target), 1920, 1080, 60, **destination)

    def rewrite(edid, **options):
        return program_timing(edid, 1920, 1080, 60, method=method, replace_index=0, **destination, **options)

    negative = rewrite(original, polarity=(False, False))
    assert rewrite(negative).raw == negative.raw
    changed = rewrite(negative, polarity=(False, True))
    if extra:
        assert [e.raw for e in changed.extensions if e.index != index] == [
            e.raw for e in original.extensions if e.index != index
        ]
        assert changed.base.raw == original.base.raw
        source = changed.extension(index).decoded.detailed_timings
    else:
        source = changed.base.detailed_timings if target == "base" else changed.displayid.timings
    assert (source[0].h_sync_positive, source[0].v_sync_positive) == (False, True)
    assert rewrite(changed).raw == changed.raw


@pytest.mark.parametrize("step", [1, 10])
@pytest.mark.parametrize("interlaced", [False, True])
def test_qft_adjusts_clock_after_solving_the_same_vertical_total(step, interlaced):
    manual = json.loads(EXAMPLE.read_text(encoding="utf-8"))[0]["params"]["manual"]
    manual.pop("adjust_pixel_clock")
    manual.update(pixel_clock_khz=148620, v_sync_width=10 if interlaced else 5)
    options = dict(method="manual-vtotal", interlaced=interlaced, clock_step_khz=step)
    fixed = calculate_timing(1920, 1080, 59.94, manual=manual, **options)
    adjusted = calculate_timing(1920, 1080, 59.94, manual={**manual, "adjust_pixel_clock": True}, **options)
    assert fixed.pixel_clock_khz == 148620
    assert adjusted.v_total == fixed.v_total == (2253 if interlaced else 1127)
    target = Fraction(5994, 100) * adjusted.h_total * adjusted.v_total / (2000 if interlaced else 1000)
    assert adjusted.pixel_clock_khz - step < target <= adjusted.pixel_clock_khz <= fixed.pixel_clock_khz


@pytest.mark.parametrize("value", [1, "false", None])
def test_qft_adjustment_is_a_strict_boolean_only_for_the_vertical_total_calculator(value):
    manual = json.loads(EXAMPLE.read_text(encoding="utf-8"))[0]["params"]["manual"]
    with pytest.raises(ValueError, match="adjust_pixel_clock"):
        calculate_timing(1920, 1080, 60, method="manual-vtotal", manual={**manual, "adjust_pixel_clock": value})
    with pytest.raises(ValueError, match="adjust_pixel_clock"):
        calculate_timing(1920, 1080, method="manual", manual={**manual, "v_total": 2250})


def test_qft_cli_preview_and_export(lg_g4_raw, tmp_path, capsys):
    target = tmp_path / "timing.bin"
    args = ["modify", str(ROOT / "fixtures" / "lg-g4-oled.bin"), "--plan", str(EXAMPLE), "-o", str(target), "--json"]
    assert cli.main([*args, "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not target.exists()
    assert cli.main([*args, "--confirm"]) == 0
    saved = json.loads(capsys.readouterr().out)
    raw = target.read_bytes()
    assert saved["sha256"] == preview["sha256"] == hashlib.sha256(raw).hexdigest()
    assert raw[:384] == lg_g4_raw[:384]
    t = parse_edid(raw).displayid.timings[-1]
    assert (t.h_blank, t.v_blank, t.pixel_clock_khz, t.refresh_rate) == (280, 1170, 297000, 60)


browser = browser_workspace.browser
display_page = browser_workspace.display_page


@pytest.mark.parametrize("revision,flags", [(2, 2), (3, 2), (4, 0), (4, 2)])
def test_cru_clear_base_timings_is_an_explicit_offline_edit(revision, flags):
    from edid_wizard.modifier import edit_list
    from tests.test_preferred_timing import _DUMMY, _draft_only, _source

    original = _source(revision, flags)
    with pytest.raises(ValueError, match="preferred timing"):
        edit_list(original, "detailed", "clear")
    cleared = edit_list(original, "detailed", "clear", allow_empty_base=True)
    _draft_only(original, cleared, "preferred detailed timing")
    assert cleared.raw[:54] == original.raw[:54] and cleared.raw[54:72] == _DUMMY
    assert cleared.raw[72:127] == original.raw[72:127] and cleared.raw[128:] == original.raw[128:]
    assert edit_list(cleared, "detailed", "reset", source=original.raw).raw == original.raw


def test_cru_removing_a_misplaced_last_timing_is_distinct_from_an_inherited_omission():
    from edid_wizard.editor import review_document
    from edid_wizard.modifier import edit_list
    from tests.test_preferred_timing import _draft_only, _source
    from tests.test_range_limits import _DUMMY, _change

    source = _source(4, 2)
    displaced = _change(source, 54, _DUMMY + source.raw[54:72])
    empty = edit_list(displaced, "detailed", "clear", allow_empty_base=True)
    assert empty.raw == _change(displaced, 72, _DUMMY).raw
    _draft_only(displaced, empty, "preferred detailed timing")
    # A display that already had no timing can still keep its own VIC and adjust gamma.
    gamma = _change(empty, 23, b"\x77")
    review = review_document(empty.raw, gamma.raw)
    assert review["valid_export"] and review["can_activate"]
    assert any("preferred detailed timing" in item for item in review["existing_warnings"])


def test_cru_clear_base_timings_relinks_only_surviving_cta_targets():
    from edid_wizard.editor import review_document
    from edid_wizard.modifier import edit_list
    from tests.test_cru_interchange_parity import _DTD, _DUMMY, _NAME, _SERIAL, _block, _edid
    from tests.test_cta_records import _cta

    # Two base DTDs precede the CTA DTD. Only the third preference and its native status survive.
    cta = _cta("e4 0d 81 82 83", flags=3, tail=_DTD)
    raw = _edid(cta, descriptors=_DTD + _NAME + _SERIAL)
    plan = [{"type": "edit_list", "params": {"group": "detailed", "action": "clear", "allow_empty_base": True}}]
    cleared = edit_document(raw, plan)
    base = _block(raw[:54] + _DUMMY * 2 + raw[90:127])
    assert cleared.raw == base + _cta("e2 0d 81", flags=1, tail=_DTD)
    review = review_document(raw, cleared.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    for group, action, block, flag in [
        ("detailed", "clear", 1, True), ("standard", "clear", 0, True),
        ("detailed", "keep-first", 0, True), ("detailed", "clear", 0, 1),
    ]:
        with pytest.raises(ValueError, match="allow_empty_base"):
            edit_list(parse_edid(raw), group, action, block=block, allow_empty_base=flag)


@pytest.mark.e2e
@pytest.mark.parametrize("single", [True, False])
def test_cru_delete_all_base_timings_requires_review_and_restores_the_list(display_page, single):
    from tests import test_organizer_browser as expert
    from tests.test_cru_interchange_parity import _DTD, _DUMMY, _NAME, _SERIAL, _block, _edid
    from tests.test_cta_records import _cta

    descriptors = _NAME + _SERIAL + _DUMMY if single else _DTD + _NAME + _SERIAL
    original = _edid(_cta("41 10"), descriptors=descriptors)
    page = expert.start(display_page, original)
    menu = page.get_by_label("Detailed resolutions list actions", exact=True)
    action = "Delete all as offline draft"
    menu.select_option(label=action)
    assert "removes the required preferred timing" in expert.review(page, direct=True)
    expert.dismiss(page)
    assert expert.current(page) == original
    if single:
        page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Remove as offline draft")
    else:
        menu.select_option(label=action)
    expert.review(page, direct=True)
    expert.accept(page, draft=True)
    count = 1 if single else 2
    expected = _block(original[:54] + _DUMMY * count + original[54 + 18 * count:127]) + original[128:]
    assert expert.current(page) == expected
    assert action not in menu.locator("option").all_text_contents()
    menu.select_option(label="Reset list")
    expert.review(page, direct=True)
    expert.accept(page)
    assert expert.current(page) == original
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")


@pytest.mark.e2e
def test_switching_manual_rate_sources_alone_does_not_change_the_signal(display_page):
    from tests import test_organizer_browser as expert

    page = expert.start(display_page)
    # Both of these fractions round up at six decimal places. A higher
    # horizontal rate adds a clock tick. A higher QFT target removes a line.
    expert.control(page, "program_timing").nth(2).click()
    page.get_by_label("Calculate from").select_option("h_rate_khz")
    dialog = expert.dialog(page)
    dialog.get_by_role("button", name="Review changes").click()
    dialog.locator(".ew-error:visible, .ew-review:visible").first.wait_for()
    assert "unchanged" in dialog.locator(".ew-error").inner_text()
    expert.dismiss(page)
    expert.select_did(page)
    expert.control(page, "program_timing").nth(1).click()
    expert.set_field(page, "method", "manual-vtotal")
    dialog.get_by_role("button", name="Review changes").click()
    dialog.locator(".ew-error:visible, .ew-review:visible").first.wait_for()
    assert "unchanged" in dialog.locator(".ew-error").inner_text()


def _open_cta_timing(model, original=None):
    from tests import test_organizer_browser as expert

    original = original or browser_workspace.display_with_cta_timing()
    page = expert.start(model, original)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    expert.control(page, "program_timing").last.click()
    return page, expert.dialog(page), original


@pytest.mark.e2e
@pytest.mark.parametrize(("clock_mode", "encoded"), [("keep", "297010"), ("adjust", "297000")])
def test_manual_rate_drivers_and_qft_carry_the_edited_signal(display_page, clock_mode, encoded):
    from tests import test_organizer_browser as expert

    page, dialog, original = _open_cta_timing(display_page)
    driver = dialog.get_by_label("Calculate from")

    def value(key):
        control = dialog.locator(f"[data-field={key}]:visible")
        control.wait_for()
        return control.input_value()

    # 2200 x 1125 at 72 Hz is 178.2 MHz. Neither inverse should
    # reintroduce the original 148.5 MHz clock.
    driver.select_option("refresh_hz")
    expert.set_field(page, "refresh_hz", 72)
    driver.select_option("pixel_clock_khz")
    assert value("pixel_clock_khz") == "178200"
    driver.select_option("h_rate_khz")
    assert value("h_rate_khz") == "81"
    expert.set_field(page, "h_rate_khz", 67.5)
    driver.select_option("refresh_hz")
    assert value("refresh_hz") == "60"

    expert.set_field(page, "method", "manual-vtotal")
    expert.set_field(page, "pixel_clock_khz", 297010)
    expert.set_field(page, "adjust_pixel_clock", clock_mode)
    expert.set_field(page, "method", "manual")
    assert value("v_back_porch") == "1161"
    expert.set_field(page, "v_constraint", "total")
    assert value("v_total") == "2250"
    assert driver.input_value() == ("refresh_hz" if clock_mode == "adjust" else "pixel_clock_khz")
    driver.select_option("pixel_clock_khz")
    assert value("pixel_clock_khz") == encoded
    assert "2200 × 2250 total" in expert.review(page)
    assert expert.current(page) == original


def _open_timing_list(page):
    details = page.locator("#wizard-dialog details.wiz-advanced")
    if details.get_attribute("open") is None:
        details.locator("> summary").click()
    return page.locator("#wiz-timing-list")


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "wizard"])
def test_switch_from_preset_keeps_calculated_geometry_and_clock(display_page, wizard):
    from tests import test_organizer_browser as expert
    from tests import test_wizards_browser as guided

    if wizard:
        original = browser_workspace.display_with_cta_timing()
        page = expert.start(display_page, original)
        guided._launch(display_page, "custom-resolution")
        _open_timing_list(page).select_option("1")
        page.locator("#wiz-timing-action").select_option("replace-0")
        for name, value in (("width", 1280), ("height", 720), ("refresh", 60)):
            page.locator("#wiz-" + name).fill(str(value))
        method = page.locator("#wiz-method")
        method.select_option("automatic-hdtv")
        method.select_option("manual")
        page.locator("#wiz-h-size:visible").wait_for()
        assert page.locator("#wiz-h-shape").input_value() == "back_porch"
        assert page.locator("#wiz-h-size").input_value() == "220"
        page.locator("#wiz-h-shape").select_option("total")
        assert page.locator("#wiz-h-size").input_value() == "1650"
        page.locator("#wiz-h-shape").select_option("back_porch")
        assert page.locator("#wiz-h-size").input_value() == "220"
        page.locator("#wiz-refresh").fill("72")
        page.locator("#wiz-rate-source").select_option("pixel_clock_khz")
        page.locator("#wiz-pixel-clock:visible").wait_for()
        assert page.locator("#wiz-pixel-clock").input_value() == "89100"
        (step,) = guided._review(display_page)
        assert step["params"]["manual"]["h_back_porch"] == 220
    else:
        page, dialog, original = _open_cta_timing(display_page)
        expert.set_field(page, "method", "automatic-hdtv")
        for name, value in (("width", 1280), ("height", 720), ("refresh_hz", 60)):
            expert.set_field(page, name, value)
        expert.set_field(page, "method", "manual")
        dialog.get_by_label("Calculate from").select_option("pixel_clock_khz")
        dialog.locator("[data-field=pixel_clock_khz]:visible").wait_for()
        assert dialog.locator("[data-field=pixel_clock_khz]").input_value() == "74250"
        assert "1650 × 750 total" in expert.review(page)
    assert expert.current(page) == original
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")


@pytest.mark.e2e
def test_invalid_or_late_calculation_cannot_discard_the_edited_rate(display_page):
    from tests import test_organizer_browser as expert

    page, dialog, original = _open_cta_timing(display_page)
    driver = dialog.get_by_label("Calculate from")
    driver.select_option("pixel_clock_khz")
    pixel = dialog.locator("[data-field=pixel_clock_khz]")
    error = dialog.locator(".ew-error:visible")
    for value, reason in (("bad", "whole number"), ("148501", "multiple of 10")):
        pixel.fill(value)
        driver.select_option("h_rate_khz")
        error.wait_for()
        assert reason in error.inner_text()
        assert driver.input_value() == "pixel_clock_khz" and pixel.input_value() == value

    pixel.fill("178200")
    display_page.delay.add("/api/timing-preview")
    with page.expect_request("**/api/timing-preview"):
        driver.select_option("refresh_hz")
    assert dialog.get_by_role("button", name="Review changes").is_disabled()
    pixel.fill("148510")
    display_page.release()
    error.wait_for()
    assert "changed" in error.inner_text()
    assert driver.input_value() == "pixel_clock_khz" and pixel.input_value() == "148510"
    assert expert.current(page) == original


@pytest.mark.e2e
def test_interlace_switch_preserves_a_repeatable_1080_signal_and_borders(display_page):
    from edid_wizard.modifier import set_detailed_timing
    from tests import test_organizer_browser as expert

    doc = parse_edid(browser_workspace.display_with_cta_timing())
    original = set_detailed_timing(doc, 0, target="cta", h_border=3, v_border=2)
    page, dialog, _ = _open_cta_timing(display_page, original.raw)
    expert.set_field(page, "v_constraint", "back_porch")
    for mode, clock, sync, back in (("i", 74250, 10, 31), ("p", 148500, 5, 36), ("i", 74250, 10, 31)):
        expert.set_field(page, "scan", mode)
        dialog.locator("[data-field=scan]:enabled").wait_for()
        for key, value in (("scan", mode), ("pixel_clock_khz", clock), ("v_sync_width", sync), ("v_back_porch", back)):
            assert dialog.locator(f"[data-field={key}]").input_value() == str(value)

    expected = set_detailed_timing(
        original, 0, target="cta", interlaced=True, pixel_clock_khz=74250,
        v_active=540, v_blanking=22, v_front_porch=2, v_sync_width=5,
    )
    assert expected.cta.raw[19:21] == bytes([3, 2])
    assert hashlib.sha256(expected.raw).hexdigest() in expert.review(page)
    assert expert.current(page) == original.raw


@pytest.mark.e2e
def test_scan_change_honors_explicit_clock_and_new_porch_edits(display_page):
    from tests import test_organizer_browser as expert

    page, dialog, original = _open_cta_timing(display_page)
    dialog.get_by_label("Calculate from").select_option("pixel_clock_khz")
    for name, value in (("pixel_clock_khz", 148890), ("h_front_porch", 92), ("v_front_porch", 6),
                        ("v_sync_width", 4), ("v_constraint", "back_porch"), ("v_back_porch", 38)):
        expert.set_field(page, name, value)
    for mode, front, sync, back in (("i", 12, 8, 77), ("p", 7, 4, 38)):
        if mode == "p":
            expert.set_field(page, "v_front_porch", 14)
        expert.set_field(page, "scan", mode)
        dialog.locator("[data-field=scan]:enabled").wait_for()
        for key, value in (("pixel_clock_khz", 148890), ("h_front_porch", 92), ("v_front_porch", front),
                           ("v_sync_width", sync), ("v_back_porch", back)):
            assert dialog.locator(f"[data-field={key}]").input_value() == str(value)
    assert expert.current(page) == original


@pytest.mark.e2e
def test_impossible_scan_change_keeps_the_previous_form(display_page):
    from tests import test_organizer_browser as expert

    page, dialog, original = _open_cta_timing(display_page)
    expert.set_field(page, "v_constraint", "total")
    expert.set_field(page, "height", 1081)
    for scan, height, total in (("i", 2162, 2251), ("p", 1081, 1125)):
        expert.set_field(page, "scan", scan)
        dialog.locator("[data-field=scan]:enabled").wait_for()
        assert dialog.locator("[data-field=height]").input_value() == str(height)
        assert dialog.locator("[data-field=v_total]").input_value() == str(total)
    dialog.get_by_role("button", name="Reset", exact=True).click()
    display_page.failures["/api/timing-preview"] = (400, {"error": "Timing refused"})
    expert.set_field(page, "scan", "i")
    dialog.locator(".ew-error:visible", has_text="Timing refused").wait_for()
    for key, value in (("scan", "p"), ("v_sync_width", 5), ("pixel_clock_khz", 148500)):
        assert dialog.locator(f"[data-field={key}]").input_value() == str(value)
    assert expert.current(page) == original


@pytest.mark.e2e
def test_guided_manual_scan_converts_a_low_frame_rate_and_back(display_page):
    from tests import test_organizer_browser as expert
    from tests import test_wizards_browser as guided

    expert.start(display_page, browser_workspace.display_with_cta_timing())
    page = guided._launch(display_page, "custom-resolution")
    _open_timing_list(page).select_option("1")
    page.locator("#wiz-timing-action").select_option("replace-0")
    page.locator(".wiz-chip").first.click()
    page.locator("#wiz-method").select_option("automatic-hdtv")
    page.locator("#wiz-method").select_option("manual")
    page.locator("#wiz-v-size:visible").wait_for()
    page.locator("#wiz-v-shape").select_option("total")
    page.locator("#wiz-refresh").fill("30")
    for fields, sync in (("60", "10"), ("30", "5")):
        page.locator("#wiz-interlaced").click()
        page.locator('#wiz-content[aria-busy="false"]').wait_for()
        assert page.locator("#wiz-refresh").input_value() == fields
        assert page.locator("#wiz-v-sync").input_value() == sync
        assert page.locator("#wiz-v-size").input_value() == "1125"
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")


@pytest.mark.e2e
def test_exact_editor_default_and_explicit_sync_pair(display_page):
    from tests import test_organizer_browser as expert

    page = expert.start(display_page)
    expert.control(page, "program_timing").nth(1).click()
    expert.set_field(page, "method", "exact")
    dialog = expert.dialog(page)
    polarity = dialog.locator('select[aria-label="Sync polarity"]:visible')
    assert polarity.input_value() == ""
    expert.review(page)
    expert.accept(page)
    saved = parse_edid(expert.current(page)).base.detailed_timings[0]
    assert (saved.h_sync_positive, saved.v_sync_positive) == (True, True)
    expert.control(page, "program_timing").nth(1).click()
    expert.set_field(page, "method", "exact-reduced")
    polarity.select_option("--")
    expert.review(page)
    expert.accept(page)
    saved = parse_edid(expert.current(page)).base.detailed_timings[0]
    assert (saved.h_sync_positive, saved.v_sync_positive) == (False, False)


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "wizard"])
def test_qft_browser_review_and_export_match_example(display_page, lg_g4_raw, wizard):
    from tests import test_organizer_browser as expert
    from tests import test_wizards_browser as guided

    page = expert.start(display_page)
    if wizard:
        guided._launch(display_page, "custom-resolution")
        _open_timing_list(page).select_option("2")
        page.locator("#wiz-timing-action").select_option("append")
        page.locator("#wiz-method").select_option("manual-vtotal")
        page.locator(".wiz-chip").first.click()
        assert page.locator("#wiz-h-shape").input_value() == "back_porch"
        for key, value in (("h-front", 88), ("h-sync", 44), ("h-size", 148), ("v-front", 4),
                           ("v-sync", 5), ("pixel-clock", 297010)):
            page.locator("#wiz-" + key).fill(str(value))
        for axis in ("h", "v"):
            page.locator(f"#wiz-{axis}-sign").select_option("+")
        assert page.locator("#wiz-clock-mode").input_value() == "adjust"
        guided._review(display_page)
        assert "297000 kHz" in page.locator(".wiz-summary").inner_text()
        before_modify = len(display_page.bodies("/api/modify"))
        digests = page.locator("#wiz-review .workspace-digest").all_text_contents()
        page.locator("#wiz-next").click()
        page.locator("#wizard-dialog").wait_for(state="hidden")
        assert page.evaluate("EDIDWIZ.workspace.snapshot().data.review.sha256") in digests
        assert len(display_page.bodies("/api/modify")) == before_modify
        assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")
    else:
        expert.select_did(page)
        expert.control(page, "program_timing").first.click()
        expert.set_field(page, "method", "manual-vtotal")
        for key, value in (("width", 1920), ("height", 1080), ("refresh_hz", 60), ("pixel_clock_khz", 297010),
                           ("h_front_porch", 88), ("h_sync_width", 44), ("h_back_porch", 148), ("h_sync_positive", "+"),
                           ("v_front_porch", 4), ("v_sync_width", 5), ("v_sync_positive", "+")):
            expert.set_field(page, key, value)
        assert "60.000 Hz" in expert.review(page)
        expert.dialog(page).get_by_role("button", name="Back", exact=True).click()
        expert.set_field(page, "adjust_pixel_clock", "keep")
        assert "60.002 Hz" in expert.review(page)
        expert.dialog(page).get_by_role("button", name="Back", exact=True).click()
        expert.set_field(page, "adjust_pixel_clock", "adjust")
        assert "60.000 Hz" in expert.review(page)
        expert.accept(page)
    expected = edit_document(lg_g4_raw, json.loads(EXAMPLE.read_text(encoding="utf-8"))).raw
    assert expert.current(page) == expected
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    with page.expect_download() as download:
        page.locator("#export-download").click()
    assert download.value.path().read_bytes() == expected
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")
