"""TMDS draft consent applies to one edit and never expands the display's capabilities."""

import json

import pytest

from edid_wizard import cli
from edid_wizard.editor import edit_document, review_document
from edid_wizard.modifier import set_hdmi_tmds_clock, set_max_tmds_character_rate
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_export
from tests import browser_workspace
from tests.test_cru_interchange_parity import _cta, _edid, _nested
from tests.test_organizer_browser import accept, current, dialog, review, set_field, start, view

browser = browser_workspace.browser
display_page = browser_workspace.display_page


def _panel(layout="cta", *, legacy=68, forum=120):
    # Independent wire values in units of 5 MHz. Keep the CEC address and SCDC flag intact.
    prefix = "e7 79 00 00" if layout == "scdb" else "67 d8 5d c4"
    rows = f"41 10 67 03 0c 00 10 00 00 {legacy:02x} {prefix} 01 {forum:02x} 80 00"
    return _edid(_nested(rows, use=0) if layout == "nested" else _cta(rows))


def test_explicit_tmds_edits_cover_both_bytes_without_changing_neighbors():
    source = parse_edid(_panel())
    for code in range(256):
        assert set_hdmi_tmds_clock(source, code * 5, allow_unassigned=True).raw == _panel(legacy=code)
        assert set_max_tmds_character_rate(source, code * 5, allow_unassigned=True).raw == _panel(forum=code)


@pytest.mark.parametrize("setter", [set_hdmi_tmds_clock, set_max_tmds_character_rate])
def test_tmds_consent_never_relaxes_byte_precision_or_types(setter):
    source = parse_edid(_panel())
    for value in (-5, 346, 1276, 1280, False, 605.0, "605"):
        with pytest.raises(ValueError, match="TMDS"):
            setter(source, value, allow_unassigned=True)
    for invalid in (None, 1, "true"):
        with pytest.raises(ValueError, match="boolean"):
            setter(source, 0, allow_unassigned=invalid)


@pytest.mark.parametrize(("layout", "legacy", "mhz"), [
    ("cta", True, 345), ("nested", True, 1275),
    ("cta", False, 5), ("nested", False, 340), ("scdb", False, 605), ("scdb", False, 1275),
])
def test_manual_tmds_needs_consent_and_repair_before_checked_use(layout, legacy, mhz):
    source = _panel(layout)
    field = "clock_mhz" if legacy else "rate_mhz"
    params = {field: mhz, "record_index": 1 if legacy else 2}
    operation = "set_hdmi_tmds_clock" if legacy else "set_max_tmds_character_rate"
    step = {"type": operation, "extension": 1, "params": params}
    if layout == "nested":
        step["collection"] = 0
    with pytest.raises(ValueError, match="TMDS"):
        edit_document(source, [step])
    params["allow_unassigned"] = True
    draft = edit_document(source, [step]).raw
    assert draft == (_panel(layout, legacy=mhz // 5) if legacy else _panel(layout, forum=mhz // 5))
    verdict = review_document(source, draft)
    assert verdict["can_draft"] and not verdict["valid_export"] and not verdict["can_activate"]
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="TMDS"):
            check(source, draft)
    del params["allow_unassigned"]
    params[field] = 340 if legacy else 600
    repaired = edit_document(draft, [step]).raw
    assert repaired == source
    assert review_document(source, repaired)["valid_export"]


def test_tmds_opt_in_does_not_authorize_higher_standard_rates():
    source = _panel(legacy=60, forum=100)
    doc = parse_edid(source)
    for proposed in (
        set_hdmi_tmds_clock(doc, 340, allow_unassigned=True),
        set_max_tmds_character_rate(doc, 600, allow_unassigned=True),
    ):
        for check in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match="TMDS.*original"):
                check(source, proposed.raw)


def test_cli_tmds_requires_both_plan_consent_and_draft_output(tmp_path, capsys):
    source, plan, out = tmp_path / "input.bin", tmp_path / "plan.json", tmp_path / "draft.bin"
    source.write_bytes(_panel())
    args = ["modify", str(source), "-o", str(out), "--confirm", "--json"]
    assert cli.main([*args, "--tmds-rate", "1275", "--draft"]) != 0 and not out.exists()
    params = {"rate_mhz": 1275}
    step = {"type": "set_max_tmds_character_rate", "extension": 1, "params": params}
    args.extend(["--plan", str(plan)])
    plan.write_text(json.dumps([step]), encoding="utf-8")
    assert cli.main([*args, "--draft"]) != 0 and not out.exists()
    params["allow_unassigned"] = True
    plan.write_text(json.dumps([step]), encoding="utf-8")
    assert cli.main(args) != 0 and not out.exists()
    capsys.readouterr()
    assert cli.main([*args, "--draft"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["draft"] and not result["valid_export"] and not result["can_activate"]
    assert out.read_bytes() == _panel(forum=255)


@pytest.mark.e2e
@pytest.mark.parametrize(("title", "field", "original"), [
    ("HDMI TMDS clock", "clock_mhz", 340), ("Max TMDS character rate", "rate_mhz", 600),
])
def test_expert_tmds_draft_consent_resets_and_repair_reenables_export(display_page, title, field, original):
    source = _panel()
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()

    def open_tmds():
        menu = page.get_by_label("Edit section…", exact=True).filter(has=page.locator("option", has_text=title))
        menu.select_option(label=title)
        compat = dialog(page).locator("details", has_text="Compatibility / offline draft options")
        compat.locator("summary").click()
        assert dialog(page).locator("[data-field=allow_unassigned] option:checked").text_content() == "Default No"
        return dialog(page).locator(f"[data-field={field}]")

    open_tmds().fill("1275")
    dialog(page).get_by_role("button", name="Review changes").click()
    assert "TMDS" in dialog(page).locator(".ew-error:visible").inner_text()
    assert current(page) == source
    set_field(page, "allow_unassigned", "true")
    assert "TMDS" in review(page)
    accept(page, draft=True)
    assert current(page) == (_panel(legacy=255) if field == "clock_mhz" else _panel(forum=255))
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    download = page.locator("#export-download")
    download.wait_for()
    assert download.is_disabled()
    page.locator("#mod-export-draft").check()
    assert download.is_enabled()
    page.locator("#mod-export-draft").uncheck()
    assert download.is_disabled()
    page.locator("#modal-close").click()

    value = open_tmds()
    assert value.input_value() == "1275"
    value.fill(str(original))
    review(page)
    accept(page)
    assert current(page) == source
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.review.valid_export")
    assert not display_page.bodies("/api/export") and not display_page.bodies("/api/write")
