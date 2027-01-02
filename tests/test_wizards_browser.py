"""Run the shipped wizard scripts in Chromium using signed requests to the Flask test client."""

from __future__ import annotations

import re

import pytest

from tests.browser_workspace import browser, display_page, open_header_menu_item  # noqa: F401

# The shared fixtures are injected by pytest.

pytestmark = pytest.mark.e2e


def _launch(model, task):
    page = model.page
    if page.locator("body.quick-fix-mode").count():
        page.locator("#mode-toggle-expert").click()
    page.evaluate("id => window.launchWizard(id)", task)
    page.locator("#wizard-dialog[open]").wait_for()
    assert page.locator("#wiz-error").is_hidden(), page.locator("#wiz-error").text_content()
    return page


def _review(model):
    page = model.page
    page.locator("#wiz-next").click()
    page.locator("#wiz-review:visible, #wiz-error:visible").first.wait_for()
    assert page.locator("#wiz-error").is_hidden(), page.locator("#wiz-error").text_content()
    assert page.locator("#wiz-progress").evaluate("el => el.value") == 2
    assert page.locator("#wiz-review .diff-byte-dump").count() > 0
    return model.bodies("/api/modify")[-1]["modifications"]


def _commit(model):
    page = model.page
    before = len(model.bodies("/api/modify"))
    digest_loc = page.locator("#wiz-review .workspace-review dt:text-is('SHA-256') + dd code.workspace-digest")
    digest = digest_loc.text_content()
    page.locator("#wiz-next").click()
    page.locator("#wizard-dialog").wait_for(state="hidden")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.review.sha256") in digest
    assert len(model.bodies("/api/modify")) == before
    assert not model.bodies("/api/write") and not model.bodies("/api/persist")


def test_picker_focus_escape_and_true_rate_cap(display_page):  # noqa: F811
    model = display_page
    p = model.page
    p.locator("#mode-toggle-expert").click()
    assert p.locator("#wizards-btn").is_disabled()
    model.read()
    open_header_menu_item(p, "#wizards-btn")
    assert p.locator(".wiz-choice").count() == 11
    p.locator(".wiz-choice").filter(has_text="Limit refresh rate").click()
    assert p.locator("#wiz-title").evaluate("node => node === document.activeElement")
    assert p.locator("#wiz-max-hz").get_attribute("data-tooltip-key") == "refresh_cap"
    p.locator("#wiz-max-hz").fill("60.5")
    p.locator("#wiz-next").click()
    assert p.locator("#wiz-error").is_visible()
    assert not model.bodies("/api/modify")
    p.locator("#wizard-dialog").get_by_role("button", name="60 Hz", exact=True).click()
    assert _review(model) == [{"type": "cap_refresh", "params": {"max_hz": 60}}]
    assert "60.317 Hz" in p.locator("#wiz-review .wiz-summary").inner_text()
    p.keyboard.press("Escape")
    assert p.locator("#wizard-dialog").is_hidden()
    assert not p.evaluate("EDIDWIZ.workspace.snapshot().data.review.changed")
    _launch(model, "cap_refresh")
    p.locator("#wiz-max-hz").fill("100")
    _review(model)
    _commit(model)
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.document.modes.length") == 41


def test_cap_reports_linux_alternate_clock_removal(display_page):  # noqa: F811
    from edid_wizard.layout import pack_cta
    from tests.test_range_limits import _EMPTY_CTA, _LONG_240P, _document

    # Both DTDs run below 60 Hz. Only one has the polarity that gives Linux a faster partner clock.
    neighbor = _LONG_240P[:-1] + b"\x1a"
    ext = pack_cta(_EMPTY_CTA, [], [_LONG_240P, neighbor])
    source = _document(continuous=False, extensions=[ext])
    model = display_page
    model.upload(source.raw)
    p = _launch(model, "cap_refresh")
    p.locator("#wiz-max-hz").fill("60")
    p.locator("#wiz-strict-cap").check()
    _review(model)
    summary = p.locator("#wiz-review .wiz-summary")
    assert "1 timing entry removed" in summary.inner_text()
    summary.locator("summary").click()
    removed = summary.locator("details li")
    assert removed.count() == 1
    assert "Block 1 · DTD" in removed.inner_text() and "2880 × 240p" in removed.inner_text()
    assert "1000/1001 or driver-inferred rate exceeds cap" in removed.inner_text()
    _commit(model)
    modes = p.evaluate("EDIDWIZ.workspace.snapshot().data.document.modes")
    assert [m["signal"]["height"] for m in modes] == [1080, 240]


def test_cap_shows_distinct_hdmi_and_freesync_limits(display_page):  # noqa: F811
    model = display_page
    model.read()
    p = _launch(model, "cap_refresh")
    assert "HDMI VRR · 40 Hz to 144 Hz" in p.locator("#wiz-settings").inner_text()
    p.locator("#wiz-max-hz").fill("143")
    _review(model)
    summary = p.locator("#wiz-review .wiz-summary")
    assert "3 timing entries removed" in summary.inner_text()
    assert summary.locator("details li").count() == 3
    assert "HDMI VRR · 40 Hz to 120 Hz" in summary.inner_text()
    assert "AMD FreeSync · 40 Hz to 143 Hz" in summary.inner_text()
    inherited = p.locator("#wiz-review .workspace-review details", has_text="Warnings from the original")
    assert not inherited.evaluate("el => el.open")
    inherited.locator("summary").click()
    assert "sRGB flag is clear" in inherited.inner_text()
    _commit(model)


def test_vrr_review_separates_new_driver_advice_from_inherited_warnings(display_page):  # noqa: F811
    from edid_wizard.parser._common import SRGB_CHROMATICITY
    from tests.test_signal_limits_checks import block, edid, limits

    source = bytearray(edid(continuous=True, interface=0x85, span=limits(low=51, high=144)))
    source[25:35] = SRGB_CHROMATICITY
    display_page.upload(block(bytes(source[:127])))
    page = _launch(display_page, "fix-vrr-range")
    page.locator("#wiz-vrr-min").fill("51")
    page.locator("#wiz-vrr-max").fill("61")
    _review(display_page)
    panel = page.locator("#wiz-review")
    added = panel.locator(".workspace-review details", has_text="New warnings")
    inherited = panel.locator(".workspace-review details", has_text="Warnings from the original")
    assert added.evaluate("el => el.open") and not inherited.evaluate("el => el.open")
    assert "Intel i915" in added.inner_text() and panel.text_content().count("Intel i915") == 1
    assert "sRGB flag is clear" not in added.text_content()
    inherited.locator("summary").click()
    assert "sRGB flag is clear" in inherited.inner_text() and "Intel i915" not in inherited.inner_text()
    _commit(display_page)


@pytest.mark.parametrize("feature", ["cinema_vrr", "qms"])
def test_disable_hdmi_feature_without_numeric_range(display_page, feature):  # noqa: F811
    from edid_wizard import modifier as mod
    from tests.test_delivery import _vrr_by_mode

    source = mod.set_vrr_range(_vrr_by_mode(4), 0, 0)
    source = mod.set_hdmi_forum_features(source, **{feature: True})
    model = display_page
    model.upload(source.raw)
    p = _launch(model, "fix-vrr-range")
    label = "CinemaVRR" if feature == "cinema_vrr" else "Quick Media Switching (QMS)"
    assert label in p.locator("#wiz-settings").inner_text()
    assert "HDMI VRR ·" not in p.locator("#wiz-settings").inner_text()
    assert p.locator("#wiz-vrr-action option").count() == 2
    assert p.locator("#wiz-vrr-action").input_value() == "expand"
    assert not p.locator("#wiz-vrr-target-hdmi").is_checked()
    p.locator("#wiz-vrr-action").select_option("off")
    assert p.locator("#wiz-vrr-min").is_hidden() and p.locator("#wiz-vrr-max").is_hidden()
    assert _review(model) == [{"type": "set_vrr_goal", "params": {"min_hz": 0, "max_hz": 0}}]
    summary = p.locator("#wiz-review .wiz-summary").inner_text()
    assert "Variable refresh disabled" in summary
    assert "clears Cinema VRR" in summary and "Negative M VRR" in summary and "QMS" in summary
    assert "M Delta and FVA stay unchanged" in summary
    _commit(model)
    _launch(model, "fix-vrr-range")
    assert p.locator("#wiz-vrr-action option").count() == 1
    assert p.locator("#wiz-vrr-action").input_value() == "expand"
    assert p.locator("#wiz-next").is_visible()
    assert label not in p.locator("#wiz-settings").inner_text()


def test_hdr_edits_only_selected_values_and_never_guesses_brightness(display_page):  # noqa: F811
    model = display_page
    model.read()
    p = _launch(model, "fix-hdr")
    p.locator("#wiz-next").click()
    assert "No HDR fields" in p.locator("#wiz-error").inner_text()
    assert not model.bodies("/api/modify")
    p.locator("#wiz-hdr-eotf_hlg").uncheck()
    assert _review(model) == [
        {"type": "set_hdr_static", "extension": 2, "params": {"record_index": 7, "eotf_hlg": False}}
    ]
    p.locator("#wiz-back").click()
    assert not p.locator("#wiz-hdr-eotf_hlg").is_checked()
    p.locator("#wiz-hdr-min_luminance").fill("0")
    p.locator("#wiz-next").click()
    assert "greater than 0" in p.locator("#wiz-error").inner_text()
    p.locator("#wiz-cancel").click()
    _launch(model, "cap_refresh")
    p.locator("#wiz-max-hz").fill("100")
    _review(model)
    _commit(model)
    _launch(model, "fix-hdr")
    for key, value in (("max_luminance", "800"), ("max_frame_avg_luminance", "400"), ("min_luminance", "0.005")):
        field = p.locator("#wiz-hdr-" + key)
        expected_tip = (
            "hdr_max_avg_lum"
            if key == "max_frame_avg_luminance"
            else "hdr_" + key.replace("_luminance", "_lum")
        )
        assert field.get_attribute("data-tooltip-key") == expected_tip
        field.fill(value)
    (operation,) = _review(model)
    assert operation["params"]["min_luminance_cd_m2"] == 0.005
    assert "0.004429" in p.locator("#wiz-review .wiz-summary").inner_text()
    p.locator("#wiz-back").click()
    assert p.locator("#wiz-hdr-max_frame_avg_luminance").input_value() == "400"
    _review(model)
    _commit(model)


@pytest.mark.parametrize(("original", "changes", "expected"), [
    ("e5 06 05 01 80 01", {"max_luminance_cd_m2": 50, "min_luminance_cd_m2": 0.51}, "e6 06 05 01 01 01 ff"),
    ("e5 06 05 01 80 81", {"eotf_hlg": True}, "e5 06 0d 01 80 81"),
], ids=["same-encoded-peak", "inherited-higher-average"])
def test_hdr_quick_fix_preserves_untouched_frame_average(display_page, original, changes, expected):  # noqa: F811
    from tests.test_base_extensions import _declaration_source
    from tests.test_cta_records import _cta

    source = _declaration_source(_cta("41 10 " + original))
    display_page.upload(source)
    page = _launch(display_page, "fix-hdr")
    if "eotf_hlg" in changes:
        page.locator("#wiz-hdr-eotf_hlg").check()
    else:
        page.locator("#wiz-hdr-max_luminance").fill("50")
        page.locator("#wiz-hdr-min_luminance").fill("0.51")
    assert _review(display_page) == [
        {"type": "set_hdr_static", "extension": 1, "params": {"record_index": 1, **changes}},
    ]
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == source.hex()
    _commit(display_page)
    result = _declaration_source(_cta("41 10 " + expected))
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == result.hex()


def test_depth_keeps_explicit_removal_for_unknown_dolby_vision_at_twelve_bpc(display_page):  # noqa: F811
    from tests.test_cru_interchange_parity import _edid
    from tests.test_video_references import _cta

    def document(vision):
        # Surround the video profile with a TV timing, static HDR and a separate Dolby audio record.
        return _edid(_cta("41 10 " + vision + " e3 06 05 01 e6 11 46d000 00 00"))

    model = display_page
    model.upload(document("eb 01 46d000 20 0a 10 00 00 00 00"))
    page = _launch(model, "limit-color-depth")
    depth = page.locator("#wiz-max-bpc")
    remove = page.locator("#wiz-remove-dolby")
    note = page.locator("#wiz-remove-dolby-note")
    assert "Required below 12 bpc" in note.inner_text()
    depth.select_option("8")
    remove.check()
    depth.select_option("12")
    assert not remove.is_checked()
    page.locator("#wiz-cancel").click()
    page.locator("#wizard-dialog").wait_for(state="hidden")

    original = document("eb 01 46d000 60 0a 10 00 00 00 00")
    model.upload(original)
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=original.hex())
    _launch(model, "limit-color-depth")
    assert "Required at every depth" in note.inner_text()
    depth.select_option("12")
    assert not remove.is_checked()
    page.locator("#wiz-next").click()
    page.locator("#wiz-error", has_text="Dolby Vision").wait_for()
    assert not model.bodies("/api/modify")
    assert page.locator("#wiz-review").is_hidden()

    depth.select_option("8")
    remove.check()
    depth.select_option("12")
    assert remove.is_checked()
    with page.expect_response("**/api/modify") as response:
        (operation,) = _review(model)
    assert operation == {"type": "limit_color_depth", "params": {"max_bpc": 12, "remove_dolby_vision": True}}
    assert "Dolby Vision removed" in page.locator("#wiz-review .wiz-summary").inner_text()
    reviewed = response.value.json()
    assert reviewed["review"]["valid_export"] and reviewed["edid_hex"] == document("").hex()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == original.hex()
    _commit(model)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == reviewed["edid_hex"]


def test_depth_requires_dolby_consent_and_vrr_can_be_disabled(display_page):  # noqa: F811
    model = display_page
    model.read()
    p = _launch(model, "limit-color-depth")
    assert "CTA block 2 YCbCr 4:2:2" in p.locator("#wiz-settings").inner_text()
    depth = p.locator("#wiz-max-bpc")
    assert "advertised input depth" in depth.get_attribute("title")
    depth.select_option("8")
    p.locator("#wiz-next").click()
    p.locator("#wiz-error").wait_for()
    assert "Dolby" in p.locator("#wiz-error").inner_text()
    p.locator("#wiz-remove-dolby").check()
    (operation,) = _review(model)
    assert operation == {"type": "limit_color_depth", "params": {"max_bpc": 8, "remove_dolby_vision": True}}
    assert "CTA block 2 YCbCr 4:2:2" not in p.locator("#wiz-review .wiz-summary").inner_text()
    _commit(model)
    _launch(model, "fix-vrr-range")
    assert "AMD FreeSync" in p.locator("#wiz-settings").inner_text()
    for name, value in (("min", "48"), ("max", "120")):
        field = p.locator("#wiz-vrr-" + name)
        assert field.get_attribute("data-tooltip-key") == "vrr_goal_" + name
        field.fill(value)
    assert _review(model) == [{"type": "set_vrr_goal", "params": {"min_hz": 48, "max_hz": 120}}]
    p.locator("#wiz-back").click()
    p.locator("#wiz-vrr-action").select_option("off")
    assert _review(model) == [{"type": "set_vrr_goal", "params": {"min_hz": 0, "max_hz": 0}}]
    _commit(model)
    _launch(model, "fix-vrr-range")
    assert p.locator("#wiz-vrr-action option").count() == 1
    assert p.locator("#wiz-vrr-action").input_value() == "expand"
    assert p.locator("#wiz-next").is_visible()
    assert "No variable refresh range is currently enabled" in p.locator("#wiz-settings").inner_text()


def test_saved_displayid_vrr_checks_even_an_unchanged_maximum(display_page, lg_g4):  # noqa: F811
    from edid_wizard.layout import encode_displayid
    from tests.test_goals import _did, _document

    rb3 = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 63"))
    adaptive = encode_displayid(0x2B, 0, bytes.fromhex("10 00 30 77 00 00"))
    source = _document(lg_g4, _did(rb3, adaptive), modern=True)
    model = display_page
    model.upload(source.raw)
    p = _launch(model, "fix-vrr-range")
    assert "even if the saved maximum" in p.locator("#wiz-settings").inner_text()
    p.locator("#wiz-vrr-min").fill("50")
    p.locator("#wiz-vrr-max").fill("120")
    p.locator("#wiz-next").click()
    p.locator("#wiz-error", has_text="CVT-RB3").wait_for()
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == source.raw.hex()
    p.locator("#wiz-vrr-max").fill("100")
    _review(model)
    assert "50 Hz to 100 Hz" in p.locator("#wiz-review .wiz-summary").inner_text()
    _commit(model)


def test_depth_review_shows_each_input_map_and_vesa_interface_only(display_page, lg_g4):  # noqa: F811
    from edid_wizard.layout import encode_cta, encode_displayid
    from tests.test_goals import _did, _document

    interface = encode_displayid(0x26, 0, bytes.fromhex("0e 0e 07 07 02 00 00 00 00"))
    vesa = bytearray(31)
    vesa[0], vesa[20] = 2, 0xBD  # 12-bit input, 14-bit display.
    source = _document(lg_g4, _did(interface, encode_displayid(0x81, 0, encode_cta(7, bytes(vesa)))), modern=True)
    model = display_page
    model.upload(source.raw)
    p = _launch(model, "limit-color-depth")
    settings = p.locator("#wiz-settings").inner_text()
    assert "VESA display device input · 12 bpc" in settings
    assert "Base YCbCr 4:2:2" in settings
    p.locator("#wiz-max-bpc").select_option("10")
    _review(model)
    summary = p.locator("#wiz-review .wiz-summary").inner_text()
    assert "VESA display device input · 10 bpc" in summary
    assert "Base YCbCr 4:2:2" not in summary
    for name in ("RGB", "YCbCr 4:4:4", "YCbCr 4:2:2", "YCbCr 4:2:0"):
        assert f"DisplayID {name} · 8, 10, 12 bpc" in settings
        assert f"DisplayID {name} · 8, 10 bpc" in summary
    _commit(model)


def test_depth_summary_identifies_preserved_di_ext_components_before_refusal(display_page):  # noqa: F811
    from tests.test_displayinfo import _TV, _change, _edid

    source = _edid(_change(_TV, 35, bytes([10])))
    model = display_page
    model.upload(source)
    p = _launch(model, "limit-color-depth")
    settings = p.locator("#wiz-settings").inner_text()
    assert "4:2:2 flags" not in settings
    assert "DI-EXT 1 B/G/R · 8/8/8 bpc" in settings
    assert "DI-EXT 1 Cb/Y/Cr or Pb/Y/Pr · 10/8/8 bpc" in settings
    p.locator("#wiz-max-bpc").select_option("8")
    p.locator("#wiz-next").click()
    p.locator("#wiz-error", has_text=re.compile(r"DI-EXT 1\b.*advertises 10 bits")).wait_for()
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == source.hex()


@pytest.mark.parametrize(("version", "editable"), [(0x21, True), (0x22, False)])
def test_custom_resolution_only_offers_supported_displayid_sections(display_page, version, editable):  # noqa: F811
    from tests.test_cru_interchange_parity import _cta, _edid
    from tests.test_displayid_records import _section

    block = _section(bytes.fromhex("81 00 03 e2 0e 61"), version=version)
    original = _edid(block, _cta("41 10"))
    display_page.upload(original)
    page = _launch(display_page, "custom-resolution")
    labels = page.locator("#wiz-timing-list option").all_text_contents()
    assert any("Base EDID" in label for label in labels)
    assert any("block 1" in label for label in labels) is editable
    assert any("block 2" in label for label in labels)
    page.locator("#wiz-cancel").click()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == original.hex()
    assert not display_page.bodies("/api/modify") and not display_page.bodies("/api/write")


def test_manual_displayid_target_and_full_list_refusal(display_page):  # noqa: F811
    model = display_page
    model.read()
    p = _launch(model, "custom-resolution")
    p.locator("#wiz-settings details.wiz-advanced > summary").click()
    p.locator("#wiz-timing-list").select_option("1")
    assert p.locator('#wiz-timing-action option[value="append"]').is_disabled()
    assert "full (0 free slots)" in p.locator("#wiz-settings").inner_text()
    p.locator(".wiz-chip").first.click()
    assert p.locator("#wiz-width").get_attribute("data-tooltip-key") == "dtd_h_active"
    assert p.locator("#wiz-height").get_attribute("data-tooltip-key") == "dtd_v_active"
    assert p.locator("#wiz-refresh").get_attribute("min") != ""
    p.locator("#wiz-interlaced").check()
    assert p.locator("#wiz-height").is_visible()
    p.locator("#wiz-interlaced").uncheck()
    p.locator("#wiz-next").click()
    p.locator("#wiz-error").wait_for()
    assert "select append, insert or replace" in p.locator("#wiz-error").inner_text().lower()
    p.locator("#wiz-timing-list").select_option("2")
    assert p.locator("#wiz-width").get_attribute("min") != ""
    assert p.locator("#wiz-height").get_attribute("min") != ""
    p.locator("#wiz-timing-action").select_option("replace-0")
    p.locator("#wiz-method").select_option("manual")
    p.locator("#wiz-rate-source").select_option("pixel_clock_khz")
    assert p.locator("#wiz-refresh").is_hidden()
    p.locator("#wiz-pixel-clock").fill("148500")
    for axis, porch, sync, total in [("h", 88, 44, 2200), ("v", 4, 5, 1125)]:
        assert p.locator(f"#wiz-{axis}-shape").input_value() == "back_porch"
        p.locator(f"#wiz-{axis}-shape").select_option("total")
        for key, number in [("front", porch), ("sync", sync), ("size", total)]:
            p.locator(f"#wiz-{axis}-{key}").fill(str(number))
        p.locator(f"#wiz-{axis}-sign").select_option("+")
    (step,) = _review(model)
    assert step["type"] == "program_timing"
    params = step["params"]
    assert params["target"] == "displayid" and params["extension_index"] == 3
    assert params["replace_index"] == 0 and "refresh_hz" not in params
    assert params["manual"]["v_total"] == 1125 and params["manual"]["h_sync_positive"] is True
    assert "148500 kHz" in p.locator("#wiz-review .wiz-summary").inner_text()
    # Stage 3 D3.15 uses nominal +/-0.5 Hz VRR rounding, so slots 1 and 2 (~143.97/143.98 Hz)
    # still satisfy the inherited 144 Hz ceiling when slot 0 is replaced.
    assert p.locator("#wiz-draft").count() == 0
    assert p.locator("#wiz-next").is_enabled()
    p.locator("#wiz-back").click()
    assert not p.evaluate("EDIDWIZ.workspace.snapshot().data.review.changed")
    p.locator("#wiz-timing-action").select_option("replace-1")
    (revised,) = _review(model)
    assert revised == {**step, "params": {**params, "replace_index": 1}}
    assert p.locator("#wiz-draft").count() == 0
    assert p.locator("#wiz-next").is_enabled()
    _commit(model)
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.review.valid_export")


def test_late_response_cannot_reopen_or_commit_cancelled_session(display_page):  # noqa: F811
    model = display_page
    model.read()
    p = _launch(model, "cap_refresh")
    p.locator("#wiz-max-hz").fill("120")
    model.delay.add("/api/modify")
    with p.expect_request("**/api/modify"):
        p.locator("#wiz-next").click()
    assert p.locator("#wiz-next").is_disabled()
    p.keyboard.press("Escape")
    if p.locator("#modal-root[open]").count():
        p.get_by_role("button", name="Discard", exact=True).click()
    p.locator("#wizard-dialog").wait_for(state="hidden")
    _launch(model, "fix-hdr")
    with p.expect_response("**/api/modify"):
        model.release()
    assert p.locator("#wiz-title").inner_text() == "HDR & colorimetry"
    assert p.locator("#wiz-review").is_hidden()
    assert not p.evaluate("EDIDWIZ.workspace.snapshot().data.review.changed")
    assert len(model.bodies("/api/modify")) == 1


def test_narrow_screen_and_stale_review(display_page):  # noqa: F811
    model = display_page
    model.read()
    model.page.set_viewport_size({"width": 360, "height": 640})
    p = _launch(model, "cap_refresh")
    p.locator("#wiz-max-hz").fill("120")
    _review(model)
    assert p.locator("#wiz-content").evaluate("node => node.scrollWidth <= node.clientWidth")
    p.evaluate("EDIDWIZ.workspace.selectConnector('card1-DP-1')")
    p.locator("#wiz-error").wait_for()
    assert p.locator("#wiz-next").is_disabled()
    assert not p.evaluate("EDIDWIZ.workspace.snapshot().data.review.changed")
