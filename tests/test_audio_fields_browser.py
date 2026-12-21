"""Fields audio entries retain only the selected codec's controls at review."""

import pytest

from tests import test_organizer_browser as ui
from tests import test_web_workspace as workspace
from tests.test_video_references import _cta, _doc, _nested

pytestmark = pytest.mark.e2e
browser = workspace.browser
display_page = workspace.display_page


@pytest.mark.parametrize(("extension", "rates", "descriptor"), [
    (12, [44.1, 48, 96, 192], "78 56 60"),  # AC-4
    (15, [32, 44.1, 48, 88.2, 96], "79 1f 78"),  # MPEG-D USAC
])
def test_fields_audio_codec_switch_excludes_stale_flags_and_rates(display_page, extension, rates, descriptor):
    original, page = workspace._open_audio_form(display_page)
    codec = page.locator("#mod-audio-format")
    ext = page.locator("#mod-audio-format-ext")
    flags = page.locator("#mod-audio-flags")
    codec.select_option("10")
    flags.fill("3")
    codec.select_option("15")
    assert flags.input_value() == ""
    ext.select_option("11")
    flags.fill("3")  # Both MPEG-H profiles
    ext.select_option("11")
    assert flags.input_value() == "3"
    for rate in (32, 88.2, 96, 176.4, 192):
        page.locator(f'[data-rate="{rate}"]').check()

    ext.select_option(str(extension))
    assert flags.input_value() == ""
    assert flags.is_disabled() == flags.is_hidden() == (extension == 15)
    assert page.locator("[data-rate]:visible").evaluate_all("els => els.map(el => +el.dataset.rate)") == rates
    params = {
        "format_code": 15, "format_code_extension": extension,
        "channels": None if extension == 12 else 2, "sample_rates_khz": rates,
    }
    workspace._apply_audio_form(display_page, original, params, descriptor)


def test_fields_audio_rate_validation_and_reopen_restore_defaults(display_page):
    original, page = workspace._open_audio_form(display_page)
    codec = page.locator("#mod-audio-format")
    ext = page.locator("#mod-audio-format-ext")
    page.locator('[data-rate="44.1"]').uncheck()
    page.locator('[data-rate="48"]').uncheck()
    page.locator('[data-rate="32"]').check()
    codec.select_option("15")
    ext.select_option("12")
    page.locator("#mod-audio-flags").fill("7")
    page.locator("#mod-audio-add-confirm").click()
    rates = page.get_by_role("group", name="Sample Rates (kHz)", exact=True)
    assert rates.get_attribute("aria-invalid") == "true"
    assert page.locator('[data-rate="44.1"]:focus').count() == 1
    assert not display_page.bodies("/api/modify")

    ext.select_option("14")
    assert page.locator('[data-rate="32"]').is_checked()
    assert not rates.get_attribute("aria-invalid") and not page.locator("#warning-text").text_content()
    ext.select_option("12")
    page.locator("#mod-audio-flags").fill("5")
    page.locator("#mod-audio-add-cancel").click()
    page.locator("#mod-add-audio-btn").click()
    assert codec.input_value() == "1"
    assert page.locator("[data-rate]:enabled:visible").count() == 7
    assert page.locator("#mod-audio-flags").input_value() == ""
    params = {"format_code": 1, "channels": 2, "sample_rates_khz": [44.1, 48], "bit_depths": [16]}
    workspace._apply_audio_form(display_page, original, params, "09 06 01")


@pytest.mark.parametrize("nested", [False, True])
def test_hdmi_audio_stream_edit_cannot_clear_hidden_descriptor_bits(display_page, nested):
    records = "41 10 eb 12 07 01 01 2b 14 05 0f 00 00 10"
    original = _doc(ui.clean(), _nested("41 01", records) if nested else _cta(records)).raw
    page = ui.start(display_page, original)
    ui.view(page, "extensions")
    if nested:
        group = page.locator("#organizer .ew-record").filter(has_text="CTA collection").last
        group.locator("summary").first.click()
    ui.control(page, "set_hdmi_audio").first.click()
    d = ui.dialog(page)
    assert d.locator("[data-field=channels]").input_value() == "12"
    ui.set_field(page, "max_streams", 3)
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error:visible", has_text="Edit raw bytes").wait_for()
    assert not d.locator(".ew-review").is_visible()
    ui.dismiss(page)
    assert ui.current(page) == original
    assert not display_page.bodies("/api/write") and not display_page.errors
