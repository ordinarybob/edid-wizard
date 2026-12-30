"""CRU scan conversion through both timing dialogs and the full-frame timing API."""

from __future__ import annotations

import pytest

from edid_wizard.modifier import program_timing, set_detailed_timing
from edid_wizard.parser import parse_edid
from tests import browser_workspace
from tests import test_organizer_browser as expert
from tests import test_wizards_browser as guided
from tests.test_delivery import _display

browser = browser_workspace.browser
display_page = browser_workspace.display_page


def _open_timing_list(page):
    details = page.locator("#wizard-dialog details.wiz-advanced")
    if details.get_attribute("open") is None:
        details.locator("> summary").click()
    return page.locator("#wiz-timing-list")


def test_explicit_interlaced_height_is_already_a_full_frame():
    result = program_timing(parse_edid(_display()), 3440, 1440, 60, interlaced=True, replace_index=0)
    timing = result.base.detailed_timings[0]
    assert timing.interlaced and timing.v_active == 720 and timing.frame_v_active == 1440


@pytest.mark.e2e
@pytest.mark.parametrize("block,width,lines,sync,converted", [
    ("base", 3440, 1440, 5, 2880),
    ("cta", 2880, 1440, 5, 2880),   # Inclusive 2:1 threshold.
    ("cta", 2879, 1440, 5, 1440),
    ("base", 1920, 1079, 5, 2158),
    ("cta", 1440, 480, 5, 480),
    ("cta", 1440, 576, 5, 576),
    ("base", 2560, 1080, 5, 1080),  # 4 / 5 / 36 overrides the width rule.
    ("base", 2560, 1080, 6, 2160),
])
def test_legacy_scan_height_and_total_round_trip(display_page, block, width, lines, sync, converted):
    raw = _display() if block == "base" else browser_workspace.display_with_cta_timing()
    original = set_detailed_timing(
        parse_edid(raw), 0, target=block, h_active=width, v_active=lines, v_sync_width=sync,
    ).raw
    page = expert.start(display_page, original)
    if block == "cta":
        page.get_by_label("Resolution block", exact=True).select_option("1")
    expert.control(page, "program_timing").filter(has_text="Edit").first.click()
    dialog = expert.dialog(page)
    expert.set_field(page, "v_constraint", "total")
    notice = dialog.locator('[role="status"]', has_text="full-frame height")

    def value(key):
        return dialog.locator(f"[data-field={key}]").input_value()

    for mode in ("i", "p", "i"):
        expert.set_field(page, "scan", mode)
        dialog.locator("[data-field=scan]:enabled").wait_for()
        assert value("scan") == mode and value("width") == str(width)
        expected = converted if mode == "i" else lines
        blank = 45 if mode == "p" or (lines == 1080 and sync == 5) else 91
        assert value("height") == str(expected)
        assert value("v_total") == str(expected + blank)
        if converted != lines:
            assert f"to {expected} lines" in notice.inner_text()
        else:
            assert not notice.count()
    assert f"{width} × {converted}i" in expert.review(page)
    assert expert.current(page) == original


@pytest.mark.e2e
def test_progressive_scan_explains_retained_height_after_vertical_edit(display_page):
    original = set_detailed_timing(parse_edid(_display()), 0, target="base", v_active=1079, pixel_clock_khz=74190)
    page = expert.start(display_page, original.raw)
    expert.control(page, "program_timing").filter(has_text="Edit").first.click()
    dialog = expert.dialog(page)
    scan = dialog.locator("[data-field=scan]:enabled")
    height = dialog.locator("[data-field=height]")
    expert.set_field(page, "scan", "i")
    scan.wait_for()
    assert height.input_value() == "2158"
    # CRU rebuilds the opposite geometry after an edit, keeping the full active height.
    expert.set_field(page, "v_front_porch", 10)
    expert.set_field(page, "scan", "p")
    scan.wait_for()
    assert scan.input_value() == "p" and height.input_value() == "2158"
    assert dialog.locator("[data-field=v_front_porch]").input_value() == "5"
    assert dialog.locator("[data-field=refresh_hz]").input_value() == "30"
    assert dialog.locator("[data-field=pixel_clock_khz]").input_value() == "145470"
    notice = dialog.locator('[role="status"]', has_text="doubled full-frame height")
    notice.wait_for(state="visible")
    message = notice.inner_text()
    assert "2158 lines" in message and "1079" in message
    assert "1920 × 2158p" in expert.review(page)
    dialog.get_by_role("button", name="Back", exact=True).click()
    height.fill("1079")
    assert notice.is_hidden() and expert.current(page) == original.raw


@pytest.mark.e2e
def test_guided_preset_converts_only_on_a_scan_change(display_page):
    expert.start(display_page, browser_workspace.display_with_cta_timing())
    page = guided._launch(display_page, "custom-resolution")
    _open_timing_list(page).select_option("1")
    page.locator("#wiz-timing-action").select_option("replace-0")
    for key, value in (("width", 3440), ("height", 1440), ("refresh", 60)):
        page.locator("#wiz-" + key).fill(str(value))
    height = page.locator("#wiz-height")
    scan = page.locator("#wiz-interlaced")
    scan.check()
    assert height.input_value() == "2880"
    assert "from 1440 to 2880 lines" in page.locator('#wiz-settings p.wiz-warning[role="status"]').inner_text()
    page.locator("#wiz-refresh").fill("59")
    scan.uncheck()
    assert height.input_value() == "1440" and page.locator("#wiz-refresh").input_value() == "59"
    scan.check()
    step, = guided._review(display_page)
    assert step["params"]["height"] == 2880
    assert "3440 × 2880i" in page.locator(".wiz-summary").inner_text()
    page.locator("#wiz-back").click()
    height.fill("1440")
    step, = guided._review(display_page)
    assert step["params"]["height"] == 1440 and step["params"]["interlaced"]
    assert "3440 × 1440i" in page.locator(".wiz-summary").inner_text()


@pytest.mark.e2e
def test_wide_vesa_scan_preserves_target_after_checking_1080_porches(display_page):
    expert.start(display_page, browser_workspace.display_with_cta_timing())
    page = guided._launch(display_page, "custom-resolution")
    _open_timing_list(page).select_option("1")
    page.locator("#wiz-timing-action").select_option("replace-0")
    page.locator("#wiz-method").select_option("cvt-rb2")
    for key, value in (("width", 2560), ("height", 1080), ("refresh", 59.94)):
        page.locator("#wiz-" + key).fill(str(value))
    page.locator("#wiz-interlaced").click()
    page.locator('#wiz-content[aria-busy="false"]').wait_for()
    assert page.locator("#wiz-refresh").input_value() == "59.94"
    step, = guided._review(display_page)
    assert step["params"]["height"] == 2160 and step["params"]["refresh_hz"] == 59.94


@pytest.mark.e2e
def test_displayid_keeps_wide_frames_and_rejects_odd_interlaced_input(display_page):
    expert.start(display_page, live=True)
    page = guided._launch(display_page, "custom-resolution")
    _open_timing_list(page).select_option("2")
    page.locator("#wiz-timing-action").select_option("replace-0")
    page.locator("#wiz-width").fill("3440")
    height = page.locator("#wiz-height")
    height.fill("1440")
    page.locator("#wiz-refresh").fill("60")
    scan = page.locator("#wiz-interlaced")
    scan.check()
    assert height.input_value() == "1440"
    scan.uncheck()
    height.fill("1079")
    scan.click()
    page.locator("#wiz-error", has_text="even full-frame height").wait_for()
    assert height.input_value() == "1079" and not scan.is_checked()
    assert not display_page.bodies("/api/modify")
