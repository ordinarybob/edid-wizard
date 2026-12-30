"""Expert VTB drafts keep the user's base slots, byte budget and checked export rules."""

import pytest

from tests import browser_workspace
from tests import test_organizer_browser as expert
from tests.test_cru_interchange_parity import _block, _edid
from tests.test_list_browser import _action, _vtb_with_standard

pytestmark = pytest.mark.e2e
browser = expert.browser
display_page = expert.display_page


def _vtb(pair=b""):
    return _edid(_block(bytes([16, 1, 0, 1, len(pair) // 2]) + bytes.fromhex("7f 14 29") + pair))


def _standard_menu(page):
    return page.get_by_label("Standard list actions", exact=True)


def _draft(page, original, expected, *, direct=False):
    assert "Fill all eight base slots or clear the VTB standard list" in expert.review(page, direct=direct)
    assert expert.current(page) == original
    assert not expert.dialog(page).get_by_role("button", name="Apply changes", exact=True).count()
    expert.accept(page, draft=True)
    assert expert.current(page) == expected
    assert not page.evaluate("EDIDWIZ.workspace.snapshot().data.review.valid_export")
    assert page.locator("#mod-write-btn").is_disabled() and page.locator("#mod-persist-btn").is_disabled()


def test_vtb_draft_add_edit_and_remove_preserve_cvt_and_base(display_page):
    source = _vtb()
    first = _vtb(bytes.fromhex("31 40"))
    second = _vtb(bytes.fromhex("81 c0"))
    page = expert.start(display_page, source)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    assert expert.control(page, "set_standard_timings").is_disabled()
    menu = _standard_menu(page)
    menu.select_option(label="Edit as offline draft…")
    form = expert.dialog(page)
    assert not form.locator("[data-field=allow_partial_base]").count()
    form.get_by_role("button", name="+ Add row", exact=True).click()
    form.get_by_text("117 bytes free · 58 rows available", exact=True).wait_for()
    _draft(page, source, first)
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step == {
        "type": "set_standard_timings", "extension": 1,
        "params": {"target": "vtb", "timings": [[640, "4:3", 60]], "allow_partial_base": True},
    }
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    download = page.locator("#export-download")
    download.wait_for()
    assert download.is_disabled()
    page.locator("#mod-export-draft").check()
    assert download.is_enabled()
    page.locator("#modal-close").click()

    menu.select_option(label="Edit as offline draft…")
    form.locator("[data-field=standard_mode]").select_option(label="1280 × 720 (16:9)")
    _draft(page, first, second)
    menu.select_option(label="Edit as offline draft…")
    form.get_by_role("button", name="Remove row 1", exact=True).click()
    form.get_by_text("119 bytes free · 59 rows available", exact=True).wait_for()
    expert._check_and_apply(page, second, source)
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["params"] == {"target": "vtb", "timings": []}
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.review.valid_export")
    assert not display_page.bodies("/api/export") and not display_page.bodies("/api/write")


def test_vtb_draft_reset_restores_only_standard_rows_then_base_repair(display_page):
    source = _vtb_with_standard(bytes.fromhex("d1 c0"))
    no_rows = _vtb_with_standard(b"")
    page = expert.start(display_page, source)
    select = page.get_by_label("Resolution block", exact=True)
    select.select_option("1")
    menu = _standard_menu(page)
    assert "Edit as offline draft…" not in menu.locator("option").all_text_contents()
    _action(page, "Standard", "Delete all")
    assert expert.current(page) == no_rows
    select.select_option("0")
    _action(page, "Standard", "Delete all")
    partial = _block(no_rows[:38] + bytes([1]) * 16 + no_rows[54:127])
    before = partial + no_rows[128:]
    after = partial + source[128:]
    assert expert.current(page) == before
    select.select_option("1")
    _action(page, "Standard", "Reset as offline draft", accept_change=False)
    menu.select_option(label="Reset as offline draft")
    _draft(page, before, after, direct=True)
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step == {
        "type": "edit_list",
        "params": {"group": "standard", "action": "reset", "block": 1,
                   "source": source.hex(), "allow_partial_base": True},
    }
    menu.select_option(label="Edit as offline draft…")
    assert expert.dialog(page).get_by_role("button", name="+ Add row", exact=True).is_disabled()
    expert.dismiss(page)
    select.select_option("0")
    _action(page, "Standard", "Reset list")
    assert expert.current(page) == source
    select.select_option("1")
    assert expert.control(page, "set_standard_timings").is_enabled()
    assert "Reset as offline draft" not in menu.locator("option").all_text_contents()
    assert not display_page.bodies("/api/write")


def test_vtb_legacy_base_does_not_offer_standard_draft_controls(display_page):
    original = _edid(_block(bytes.fromhex("10 01 00 00 01 81 c0")), rev=2)
    page = expert.start(display_page, original)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    page.locator("#organizer").get_by_text("VTB standard timings require EDID 1.3 or newer.", exact=True).wait_for()
    assert not _standard_menu(page).count() and not expert.control(page, "set_standard_timings").count()
    assert expert.current(page) == original and not display_page.bodies("/api/modify")


def test_vtb_original_partial_list_requires_base_before_restoring_unchanged_rows(display_page):
    page = expert.start(display_page, _vtb(bytes.fromhex("81 c0")))
    page.get_by_label("Resolution block", exact=True).select_option("1")
    reset = _standard_menu(page).locator("option", has_text="Reset list")
    assert reset.is_disabled() and "Fill all eight base slots first" in reset.inner_text()
    assert "Reset as offline draft" not in _standard_menu(page).locator("option").all_text_contents()
    assert not display_page.bodies("/api/modify") and not display_page.bodies("/api/write")
