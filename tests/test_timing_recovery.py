"""CRU DetailedResolutionClass::Init rate recovery and manual edits after opening a timing."""

from __future__ import annotations

import hashlib

import pytest

from edid_wizard.editor import inspect_document
from edid_wizard.modifier import add_extension, program_timing, set_detailed_timing, set_displayid_timing
from edid_wizard.parser import parse_edid
from tests import browser_workspace
from tests import test_organizer_browser as expert
from tests import test_wizards_browser as guided
from tests.test_cru_timing_parity import _open_cta_timing
from tests.test_displayid_records import _did, _record, _section, _timing

browser = browser_workspace.browser
display_page = browser_workspace.display_page


def _cta_timing(clock, interlaced=False):
    doc = parse_edid(browser_workspace.display_with_cta_timing())
    return set_detailed_timing(
        doc, 0, target="cta", pixel_clock_khz=clock, interlaced=interlaced,
        v_active=540 if interlaced else 1080, v_blanking=22 if interlaced else 45,
        v_front_porch=2 if interlaced else 4, v_sync_width=5,
    )


@pytest.mark.parametrize("clock,interlaced,expected", [
    (148500, False, 60), (61880, True, 50),  # Whole Hz, including a rounded field clock.
    (59350, False, 23.976), (148360, False, 59.94),  # Fractional video rates.
    (148750, False, 60.1), (148620, False, 60.048),  # Tenths, then truncated millihertz.
    (148510, False, 60.004),  # Exactly one tick above 60 Hz cannot be recovered as 60.
])
def test_recovered_rate_preserves_dtd_bytes_and_measured_rate(clock, interlaced, expected):
    doc = _cta_timing(clock, interlaced)
    row = inspect_document(doc)["extensions"][0]["decoded"]["detailed_timings"][0]
    assert row["edit_refresh_hz"] == expected
    assert row["refresh_rate"] == pytest.approx(clock * (2000 if interlaced else 1000) / (2200 * 1125))
    manual = dict(
        h_total=2200, h_front_porch=88, h_sync_width=44, h_sync_positive=True,
        v_total=1125, v_front_porch=4, v_sync_width=10 if interlaced else 5, v_sync_positive=True,
    )
    result = program_timing(
        doc, 1920, 1080, row["edit_refresh_hz"], target="cta", replace_index=0,
        method="manual", manual=manual, interlaced=interlaced,
    )
    assert result.raw == doc.raw


@pytest.mark.parametrize("version,tag,ticks,expected,other_step", [
    (0x12, 3, 14836, 59.94, 59.943), (0x20, 0x22, 148352, 59.94, 59.94),
    (0x20, 0x22, 148501, 60, 60.004),  # Pasting at 10 kHz steps first rounds the clock to 148510.
    (0x20, 0x22, 148504, 60.001, 60.004),  # 60.001616... truncates instead of rounding up.
])
def test_displayid_rate_recovery_uses_the_record_precision(version, tag, ticks, expected, other_step):
    doc = _did(_record(tag, _timing(ticks)), version=version)
    row = inspect_document(doc)["extensions"][0]["decoded"]["timings"][0]
    assert row["edit_refresh_hz"] == expected
    assert row["other_step_refresh_hz"] == other_step


@pytest.mark.e2e
def test_scan_toggle_recovers_nominal_rate_after_clock_rounding(display_page):
    original = _cta_timing(61880, interlaced=True)
    page, dialog, _ = _open_cta_timing(display_page, original.raw)
    assert dialog.get_by_label("Calculate from").input_value() == "refresh_hz"
    assert dialog.locator("[data-field=refresh_hz]").input_value() == "50"
    expert.set_field(page, "scan", "p")
    dialog.locator("[data-field=scan]:enabled").wait_for()
    expected = set_detailed_timing(
        original, 0, target="cta", interlaced=False, pixel_clock_khz=123750,
        v_active=1080, v_blanking=45, v_front_porch=4, v_sync_width=5,
    )
    assert hashlib.sha256(expected.raw).hexdigest() in expert.review(page)
    assert expert.current(page) == original.raw


def _open_timing_list(page):
    details = page.locator("#wizard-dialog details.wiz-advanced")
    if details.get_attribute("open") is None:
        details.locator("> summary").click()
    return page.locator("#wiz-timing-list")


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "wizard"])
@pytest.mark.parametrize("edit,porch,rate,clock", [
    ("porch", 150, 30, 74320),
    ("units", 148, 30, 74250),
    ("rate", 148, 50, 123750),
    ("qft", 147, 30, 74220),
])
def test_progressive_rate_after_interlaced_edit(display_page, wizard, edit, porch, rate, clock):
    original = _cta_timing(74250)
    if wizard:
        page = expert.start(display_page, original.raw)
        guided._launch(display_page, "custom-resolution")
        _open_timing_list(page).select_option("1")
        page.locator("#wiz-timing-action").select_option("replace-0")
        # Quick fix starts with a blank form. Recreate the same 1080p30 timing.
        page.locator(".wiz-chip").first.click()
        page.locator("#wiz-refresh").fill("30")
        page.locator("#wiz-method").select_option("automatic-hdtv")
        page.locator("#wiz-method").select_option("manual-vtotal" if edit == "qft" else "manual")
        page.locator("#wiz-h-size:visible").wait_for()
    else:
        page, dialog, _ = _open_cta_timing(display_page, original.raw)
        if edit == "qft":
            expert.set_field(page, "method", "manual-vtotal")

    def field(key, guided_key):
        return page.locator("#wiz-" + guided_key) if wizard else dialog.locator(f"[data-field={key}]")

    def set_scan(mode):
        scan = field("scan", "interlaced")
        if wizard:
            scan.click()
            page.locator('#wiz-content[aria-busy="false"]').wait_for()
            assert scan.is_checked() == (mode == "i")
        else:
            scan.select_option(mode)
            dialog.locator("[data-field=scan]:enabled").wait_for()
            assert scan.input_value() == mode

    refresh = field("refresh_hz", "refresh")
    back = field("h_back_porch", "h-size")
    pixel = field("pixel_clock_khz", "pixel-clock")
    assert refresh.input_value() == "30" and back.input_value() == "148"
    set_scan("i")
    assert refresh.input_value() == "60"
    if edit == "units":
        field("v_constraint", "v-shape").select_option("total")
    elif edit == "rate":
        refresh.fill("50")
    else:
        back.fill(str(porch))
    set_scan("p")
    assert refresh.input_value() == str(rate)
    assert pixel.input_value() == str(74250 if edit == "qft" else clock)
    if edit == "units":
        assert field("v_total", "v-size").input_value() == "1125"
        if wizard:
            page.locator("#wiz-next").click()
            page.locator("#wiz-error:visible", has_text="unchanged").wait_for()
        else:
            dialog.get_by_role("button", name="Review changes").click()
            dialog.locator(".ew-error:visible", has_text="unchanged").wait_for()
    else:
        if wizard:
            guided._review(display_page)
            summary = page.locator("#wiz-review").inner_text()
        else:
            summary = expert.review(page)
        expected = set_detailed_timing(
            original, 0, target="cta", h_blanking=88 + 44 + porch, pixel_clock_khz=clock,
        )
        assert hashlib.sha256(expected.raw).hexdigest() in summary
    assert expert.current(page) == original.raw


@pytest.mark.e2e
def test_reopened_manual_timing_holds_both_back_porches(display_page):
    page, dialog, original = _open_cta_timing(display_page)
    expert.set_field(page, "h_constraint", "total")
    expert.set_field(page, "v_constraint", "blanking")
    expert.dismiss(page)
    expert.control(page, "program_timing").last.click()
    assert dialog.locator("[data-field=h_back_porch]").input_value() == "148"
    assert dialog.locator("[data-field=v_back_porch]").input_value() == "36"
    expert.set_field(page, "width", 1940)
    expected = set_detailed_timing(parse_edid(original), 0, target="cta", h_active=1940, pixel_clock_khz=149850)
    summary = expert.review(page)
    assert "2220 × 1125 total" in summary and hashlib.sha256(expected.raw).hexdigest() in summary
    assert expert.current(page) == original


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "wizard"])
def test_preset_to_manual_uses_the_target_and_previews_the_measured_rate(display_page, wizard):
    original = browser_workspace.display_with_cta_timing()
    if wizard:
        page = expert.start(display_page, original)
        guided._launch(display_page, "custom-resolution")
        _open_timing_list(page).select_option("1")
        page.locator("#wiz-timing-action").select_option("replace-0")
        page.locator(".wiz-chip").first.click()
        page.locator("#wiz-method").select_option("automatic-pc")
        page.locator("#wiz-refresh").fill("59.94")
        page.locator("#wiz-method").select_option("manual")
        page.locator("#wiz-h-size:visible").wait_for()
        assert page.locator("#wiz-refresh").input_value() == "59.94"
        assert page.locator("#wiz-pixel-clock").input_value() == "148360"
        assert page.locator("#wiz-h-shape").input_value() == "back_porch"
        page.locator("#wiz-h-shape").select_option("total")
        page.locator("#wiz-h-size").fill("2240")
        guided._review(display_page)
        summary = page.locator("#wiz-review").inner_text()
        assert "151050 kHz" in summary and "59.94048 Hz" in summary
    else:
        page, dialog, _ = _open_cta_timing(display_page, original)
        expert.set_field(page, "method", "automatic-pc")
        expert.set_field(page, "refresh_hz", 59.94)
        expert.set_field(page, "method", "manual")
        dialog.locator("[data-field=h_back_porch]:visible").wait_for()
        assert dialog.locator("[data-field=refresh_hz]").input_value() == "59.94"
        assert dialog.locator("[data-field=pixel_clock_khz]").input_value() == "148360"
        expert.set_field(page, "h_constraint", "total")
        expert.set_field(page, "h_total", 2240)
        summary = expert.review(page)
        assert "151.050 MHz" in summary and "59.940 Hz" in summary
    assert "59.940 Hz (CRU)" in summary and "59.94048 Hz calculated" in summary
    expected = set_detailed_timing(parse_edid(original), 0, target="cta", h_blanking=320, pixel_clock_khz=151050)
    assert hashlib.sha256(expected.raw).hexdigest() in summary
    assert display_page.bodies("/api/modify")[-1]["modifications"][0]["params"]["refresh_hz"] == 59.94
    assert expert.current(page) == original


@pytest.mark.e2e
@pytest.mark.parametrize("source,value,clock", [
    (None, None, 149850), ("pixel_clock_khz", None, 148500),
    ("h_rate_khz", 67.4, 149630), ("refresh_hz", 72, 179820),
])
def test_total_edit_holds_opening_rate_until_another_source_is_selected(display_page, source, value, clock):
    page, dialog, original = _open_cta_timing(display_page)
    if source:
        dialog.get_by_label("Calculate from").select_option(source)
    if value is not None:
        expert.set_field(page, source, value)
    expert.set_field(page, "h_constraint", "total")
    expert.set_field(page, "h_total", 2220)
    expected = set_detailed_timing(parse_edid(original), 0, target="cta", h_blanking=300, pixel_clock_khz=clock)
    assert hashlib.sha256(expected.raw).hexdigest() in expert.review(page)
    assert expert.current(page) == original


@pytest.mark.e2e
@pytest.mark.parametrize("driver,edited,restored,clock", [
    ("pixel_clock_khz", 148510, "148500", 148500), ("h_rate_khz", 67.4, "67.5", 149850),
])
def test_reset_restores_signal_but_keeps_frequency_source(display_page, driver, edited, restored, clock):
    page, dialog, original = _open_cta_timing(display_page)
    source = dialog.get_by_label("Calculate from")
    source.select_option(driver)
    expert.set_field(page, driver, edited)
    dialog.get_by_role("button", name="Reset", exact=True).click()
    assert source.input_value() == driver
    assert dialog.locator(f"[data-field={driver}]:visible").input_value() == restored
    expert.set_field(page, "h_constraint", "total")
    expert.set_field(page, "v_constraint", "total")
    expert.set_field(page, "h_total", 2220)
    expert.set_field(page, "v_total", 1140)
    expected = set_detailed_timing(
        parse_edid(original), 0, target="cta", h_blanking=300, v_blanking=60, pixel_clock_khz=clock,
    )
    assert hashlib.sha256(expected.raw).hexdigest() in expert.review(page)
    assert expert.current(page) == original


@pytest.mark.e2e
@pytest.mark.parametrize("driver,clock_mode,clock", [
    ("refresh_hz", "adjust", 297000), ("pixel_clock_khz", "keep", 297010), ("h_rate_khz", "keep", 297010),
])
def test_qft_inherits_manual_frequency_source(display_page, driver, clock_mode, clock):
    page, dialog, original = _open_cta_timing(display_page)
    if driver != "refresh_hz":
        dialog.get_by_label("Calculate from").select_option(driver)
    expert.set_field(page, "method", "manual-vtotal")
    assert dialog.locator("[data-field=adjust_pixel_clock]:visible").input_value() == clock_mode
    expert.set_field(page, "pixel_clock_khz", 297010)
    expected = set_detailed_timing(
        parse_edid(original), 0, target="cta", v_blanking=1170, pixel_clock_khz=clock,
    )
    assert hashlib.sha256(expected.raw).hexdigest() in expert.review(page)
    plan = display_page.bodies("/api/modify")[-1]["modifications"]
    assert plan[0]["params"]["manual"]["adjust_pixel_clock"] is (clock_mode == "adjust")


@pytest.mark.e2e
def test_qft_transition_holds_requested_rate_across_clock_rounding(display_page):
    page, dialog, _ = _open_cta_timing(display_page)
    expert.set_field(page, "refresh_hz", 59.94)
    expert.set_field(page, "method", "manual-vtotal")
    dialog.locator("[data-field=adjust_pixel_clock]:visible").wait_for()
    assert dialog.locator("[data-field=refresh_hz]").input_value() == "59.94"
    assert dialog.locator("[data-field=pixel_clock_khz]").input_value() == "148360"


def _open_fine_clock(display_page, clock=148501):
    original = expert._displayid_bytes(_record(0x22, _timing(clock)))
    page = expert.start(display_page, original)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    expert.control(page, "program_timing").last.click()
    return page, expert.dialog(page), original


@pytest.mark.e2e
@pytest.mark.parametrize("source,rate", [("refresh_hz", "60"), ("h_rate_khz", "67.5")])
def test_driver_change_keeps_edited_tick_until_geometry_changes(display_page, source, rate):
    page, dialog, original = _open_fine_clock(display_page, 148500)
    driver = dialog.get_by_label("Calculate from")
    driver.select_option("pixel_clock_khz")
    expert.set_field(page, "pixel_clock_khz", 148501)
    driver.select_option(source)
    dialog.locator(f"[data-field={source}]:visible").wait_for()
    assert dialog.locator(f"[data-field={source}]").input_value() == rate
    held = set_displayid_timing(parse_edid(original), 0, pixel_clock_khz=148501)
    assert hashlib.sha256(held.raw).hexdigest() in expert.review(page)
    dialog.get_by_role("button", name="Back", exact=True).click()
    expert.set_field(page, "h_constraint", "total")
    expert.set_field(page, "h_total", 2220)
    expected = set_displayid_timing(held, 0, h_blank=300, pixel_clock_khz=149850)
    assert hashlib.sha256(expected.raw).hexdigest() in expert.review(page)
    assert expert.current(page) == original


@pytest.mark.e2e
def test_guided_preset_needs_a_destination_before_manual(display_page):
    original = browser_workspace.display_with_cta_timing()
    page = expert.start(display_page, original)
    guided._launch(display_page, "custom-resolution")
    method = page.locator("#wiz-method")
    timing_list = _open_timing_list(page)
    action = page.locator("#wiz-timing-action")
    error = page.locator("#wiz-error")
    # Default Automatic placement allows converting to manual without opening Advanced.
    method.select_option("automatic-hdtv")
    for field, value in (("width", 1280), ("height", 720), ("refresh", 60)):
        page.locator("#wiz-" + field).fill(str(value))
    timing_list.select_option("0")
    assert action.input_value() == ""
    method.select_option("manual")
    assert "Select append, insert or replace" in error.inner_text()
    assert method.input_value() == "automatic-hdtv"
    assert not display_page.bodies("/api/modify")

    timing_list.select_option("1")
    action.select_option("replace-0")
    method.select_option("manual")
    page.locator("#wiz-h-size:visible").wait_for()
    assert page.locator("#wiz-h-size").input_value() == "220"

    # The previous 720p porches must not reappear under a new 1080p preset.
    timing_list.select_option("0")
    assert action.input_value() == ""
    method.select_option("automatic-hdtv")
    page.locator(".wiz-chip").first.click()
    page.locator("#wiz-refresh").fill("59.94")
    method.select_option("manual")
    assert "Select append, insert or replace" in error.inner_text()
    assert method.input_value() == "automatic-hdtv"
    assert page.locator("#wiz-h-size").is_hidden()
    timing_list.select_option("1")
    action.select_option("replace-0")
    method.select_option("manual")
    page.locator("#wiz-h-size:visible").wait_for()
    assert page.locator("#wiz-refresh").input_value() == "59.94"
    step, = guided._review(display_page)
    manual = step["params"]["manual"]
    assert (manual["h_back_porch"], manual["v_back_porch"], manual["pixel_clock_khz"]) == (148, 36, 148360)
    assert expert.current(page) == original


@pytest.mark.e2e
def test_expert_destination_list_preserves_manual_clock_tick(display_page):
    original = expert._displayid_bytes(_record(0x22, _timing(148500)))
    page = expert.start(display_page, original)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    expert.control(page, "program_timing").first.click()
    for name, value in (("width", 1920), ("height", 1080), ("refresh_hz", 60)):
        expert.set_field(page, name, value)
    expert.set_field(page, "method", "manual")
    source = expert.dialog(page).get_by_label("Calculate from")
    source.select_option("pixel_clock_khz")
    expert.set_field(page, "pixel_clock_khz", 148501)
    source.select_option("refresh_hz")
    expert.dialog(page).locator("[data-field=refresh_hz]:visible").wait_for()
    expert.set_field(page, "list_target", "new")
    expert.review(page)
    params = display_page.bodies("/api/modify")[-1]["modifications"][0]["params"]
    assert params["create"] and params["manual"]["pixel_clock_khz"] == 148501
    assert expert.current(page) == original


@pytest.mark.e2e
def test_guided_driver_change_uses_the_same_tick_and_rate(display_page):
    original = expert._displayid_bytes(_record(0x22, _timing(148500)))
    page = expert.start(display_page, original)
    guided._launch(display_page, "custom-resolution")
    _open_timing_list(page).select_option("1")
    page.locator("#wiz-timing-action").select_option("replace-0")
    page.locator(".wiz-chip").first.click()
    page.locator("#wiz-method").select_option("automatic-pc")
    page.locator("#wiz-method").select_option("manual")
    page.locator("#wiz-rate-source").select_option("pixel_clock_khz")
    page.locator("#wiz-pixel-clock").fill("148501")
    page.locator("#wiz-rate-source").select_option("refresh_hz")
    page.locator("#wiz-refresh:visible").wait_for()
    assert page.locator("#wiz-refresh").input_value() == "60"
    page.locator("#wiz-timing-action").select_option("append")
    page.locator("#wiz-timing-action").select_option("replace-0")
    step, = guided._review(display_page)
    assert step["params"]["manual"]["pixel_clock_khz"] == 148501
    assert "60.0004 Hz" in page.locator("#wiz-review .wiz-summary").inner_text()
    page.locator("#wiz-back").click()
    page.locator("#wiz-h-shape").select_option("total")
    page.locator("#wiz-h-size").fill("2220")
    step, = guided._review(display_page)
    assert step["params"]["refresh_hz"] == 60
    assert "149850 kHz" in page.locator("#wiz-review .wiz-summary").inner_text()
    assert expert.current(page) == original


@pytest.mark.e2e
@pytest.mark.parametrize("driver,clock", [("default", 149850), ("clock", 148501), ("paste", 149850)])
def test_unmatched_type_vii_clock_recalculates_only_after_geometry_edit(display_page, driver, clock):
    page, dialog, original = _open_fine_clock(display_page)
    source = dialog.get_by_label("Calculate from")
    assert source.input_value() == "refresh_hz"
    assert dialog.locator("[data-field=refresh_hz]").input_value() == "60"
    assert dialog.locator("[data-field=pixel_clock_khz]").input_value() == "148501"
    dialog.get_by_role("button", name="Review changes").click()
    dialog.locator(".ew-error:visible", has_text="unchanged").wait_for()
    if driver == "clock":
        source.select_option("pixel_clock_khz")
    elif driver == "paste":
        dialog.get_by_role("button", name="Copy timing", exact=True).click()
        dialog.get_by_role("button", name="Paste timing", exact=True).click()
        assert source.input_value() == "refresh_hz"
        dialog.get_by_role("button", name="Review changes").click()
        dialog.locator(".ew-error:visible", has_text="unchanged").wait_for()
    expert.set_field(page, "h_constraint", "total")
    expert.set_field(page, "h_total", 2220)
    expected = set_displayid_timing(parse_edid(original), 0, h_blank=300, pixel_clock_khz=clock)
    assert hashlib.sha256(expected.raw).hexdigest() in expert.review(page)
    assert expert.current(page) == original


@pytest.mark.e2e
@pytest.mark.parametrize("driver,lines,clock", [
    ("refresh_hz", 1125, 149850), ("pixel_clock_khz", 1125, 148500), ("h_rate_khz", 1140, 149850),
])
def test_dialog_paste_keeps_the_destination_driver(display_page, driver, lines, clock):
    page, dialog, original = _open_fine_clock(display_page)
    source = dialog.get_by_label("Calculate from")
    source.select_option("pixel_clock_khz")
    expert.set_field(page, "pixel_clock_khz", 148500)
    dialog.get_by_role("button", name="Copy timing", exact=True).click()
    dialog.get_by_role("status").filter(has_text="148.500 MHz").wait_for()
    dialog.get_by_role("button", name="Reset", exact=True).click()
    assert source.input_value() == "pixel_clock_khz"
    source.select_option(driver)
    expert.set_field(page, "h_constraint", "total")
    dialog.get_by_role("button", name="Paste timing", exact=True).click()
    assert source.input_value() == driver
    pasted = set_displayid_timing(parse_edid(original), 0, pixel_clock_khz=148500)
    assert hashlib.sha256(pasted.raw).hexdigest() in expert.review(page)
    dialog.get_by_role("button", name="Back", exact=True).click()
    expert.set_field(page, "h_total", 2220)
    if lines != 1125:
        expert.set_field(page, "v_constraint", "total")
        expert.set_field(page, "v_total", lines)
    expected = set_displayid_timing(pasted, 0, h_blank=300, v_blank=lines - 1080, pixel_clock_khz=clock)
    assert hashlib.sha256(expected.raw).hexdigest() in expert.review(page)
    assert expert.current(page) == original


@pytest.mark.e2e
@pytest.mark.parametrize("source,destination", [(2, 3), (3, 2)])
@pytest.mark.parametrize("resize", [False, True], ids=["same-grid", "resize"])
def test_paste_here_keeps_destination_stereo_and_updates_aspect_only_on_resize(
    display_page, source, destination, resize,
):
    def section(block, khz, stereo, aspect):
        timing = bytearray(_timing(khz // 10 if block == 2 else khz))
        timing[3] = (stereo << 5) | aspect
        if block == 2:
            return _section(_record(3, timing), _record(0x10, b"\x02\x00\x00"), version=0x12, product=0)
        return _section(_record(0x22, timing, flags=2), _record(0x27, b"\x02\x00\x00"))

    # Keep the source 4:3, destination 5:4 and inferred 16:9 aspects distinguishable.
    prefix = add_extension(add_extension(expert.clean(), "displayid-1"), "displayid-2").raw[:256]
    blocks = {
        source: section(source, 148510 if source == 2 else 148501, stereo=1, aspect=2),
        destination: section(destination, 148500, stereo=2, aspect=1),
    }
    original = prefix + blocks[2] + blocks[3]
    if resize:
        original = set_displayid_timing(
            parse_edid(original).with_extension(destination), 0, pixel_clock_khz=108000,
            h_active=1280, h_blank=408, h_front_porch=48, h_sync_width=112,
            v_active=1024, v_blank=42, v_front_porch=1, v_sync_width=3,
        ).raw
    blocks[destination] = section(destination, 148510, stereo=2, aspect=4 if resize else 1)
    expected = prefix + blocks[2] + blocks[3]

    page = expert.start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    menu = page.locator('#organizer select[aria-label="More…"]').first
    selector.select_option(str(source))
    menu.select_option(label="Copy")
    selector.select_option(str(destination))
    menu.select_option(label="Paste here")
    expert._check_and_apply(page, original, expected)


@pytest.mark.e2e
def test_cross_precision_paste_uses_the_rounded_clocks_rate(display_page):
    page, dialog, original = _open_fine_clock(display_page)
    dialog.get_by_role("button", name="Copy timing", exact=True).click()
    dialog.get_by_role("status").filter(has_text="148.501 MHz").wait_for()
    expert.dismiss(page)
    page.get_by_label("Resolution block", exact=True).select_option("0")
    expert.control(page, "program_timing").filter(has_text="Edit").first.click()
    dialog.get_by_role("button", name="Paste timing", exact=True).click()
    assert dialog.locator("[data-field=pixel_clock_khz]").input_value() == "148510"
    assert dialog.locator("[data-field=refresh_hz]").input_value() == "60.004"
    expert.set_field(page, "h_constraint", "total")
    expert.set_field(page, "h_total", 2220)
    assert "149.860 MHz" in expert.review(page)
    assert expert.current(page) == original


@pytest.mark.e2e
def test_scan_change_uses_truncated_rate_and_return_restores_the_original_tick(display_page):
    page, dialog, original = _open_fine_clock(display_page)
    expert.set_field(page, "scan", "i")
    dialog.locator("[data-field=scan]:enabled").wait_for()
    expected = set_displayid_timing(
        parse_edid(original), 0, interlaced=True, v_sync_width=10, pixel_clock_khz=74250,
    )
    assert hashlib.sha256(expected.raw).hexdigest() in expert.review(page)
    dialog.get_by_role("button", name="Back", exact=True).click()
    expert.set_field(page, "scan", "p")
    dialog.get_by_role("button", name="Review changes").click()
    dialog.locator(".ew-error:visible", has_text="unchanged").wait_for()
    assert expert.current(page) == original
