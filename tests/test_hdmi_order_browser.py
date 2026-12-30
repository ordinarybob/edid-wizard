"""Complete an HDMI DisplayID draft through the reviewed extension controls."""

import hashlib

import pytest

from tests import browser_workspace
from tests import test_organizer_browser as ui
from tests.persist_lab import PORT
from tests.test_display_drafts import _open
from tests.test_signal_limits_checks import block, cta, displayid, edid

pytestmark = pytest.mark.e2e
browser = ui.browser
display_page = ui.display_page


@pytest.mark.parametrize("scdb", [False, True], ids=["block-map", "scdb-override"])
def test_hdmi_displayid_draft_needs_an_explicit_count_or_map(display_page, scdb):
    rows = "41 10 67 03 0c 00 10 00 00 21"
    if scdb:
        rows += " e7 79 00 00 01 00 00 00"
    original = edid(cta(rows), interface=0x82)
    draft = edid(cta(rows), displayid(), interface=0x82)
    mapped = edid(block(b"\xf0\x02\x70"), cta(rows), displayid(), interface=0x82)
    display_page.devices[PORT] = original
    page = ui.start(display_page, original, live=True)
    ui.view(page, "extensions")
    panel = page.locator("#organizer")
    panel.get_by_label("New extension type", exact=True).select_option("displayid-2")
    panel.get_by_role("button", name="+ Add", exact=True).click()
    review = ui.review(page, direct=True)
    reason = "HDMI DisplayID extension must be counted by HF-EEODB or listed in a block map"
    assert reason in review and hashlib.sha256(draft).hexdigest() in review
    assert ui.current(page) == original
    ui.accept(page, draft=True)
    assert ui.current(page) == draft
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert page.locator("#mod-write-btn").is_disabled() and page.locator("#mod-persist-btn").is_disabled()
    assert reason in page.locator("#mod-write-reason").text_content()

    # The display is still connected, but this draft cannot enter a group trial.
    row = _open(page).filter(has_text=PORT)
    assert reason in row.inner_text() and not row.get_by_role("checkbox").count()
    row.get_by_role("button", name="Open offline", exact=True).click()
    page.locator("#status-text", has_text="Saved copy open offline").wait_for(state="attached")
    assert ui.current(page) == draft
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    download = page.locator("#export-download")
    download.wait_for()
    assert download.is_disabled() and not page.locator("#mod-export-draft").is_checked()
    page.locator("#modal-close").click()

    panel.get_by_text("Extension count and map", exact=True).click()
    assert "revision 3 CTA as the first data extension" in panel.inner_text()
    assert "moves the SCDB out of block 1" in panel.inner_text()
    panel.get_by_role("button", name="Add block map", exact=True).click()
    expected = mapped
    if scdb:
        review = ui.review(page, direct=True)
        assert "HDMI Forum SCDB must be in physical CTA extension 1" in review
        assert hashlib.sha256(mapped).hexdigest() in review
        assert ui.dialog(page).get_by_role("button", name="Keep as offline draft").is_visible()
        ui.dismiss(page)
        assert ui.current(page) == draft
        panel.get_by_role("button", name="Use HDMI extension count override", exact=True).click()
        # The base count stays at one. The CTA now counts itself and DisplayID.
        expected = original[:128] + cta("e2 78 02 " + rows) + displayid()
    ui._check_and_apply(page, draft, expected, direct=True)

    # A checked export cannot rebind an offline copy to the attached display.
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    download.wait_for()
    assert download.is_enabled() and not page.locator("#mod-export-draft").is_checked()
    with page.expect_download() as saved:
        download.click()
    assert saved.value.suggested_filename == "edid-modified.bin"
    assert saved.value.path().read_bytes() == expected
    assert page.locator("#mod-write-btn").is_disabled() and page.locator("#mod-persist-btn").is_disabled()
    refusal = page.evaluate("EDIDWIZ.workspace.delivery().then(() => null, error => error.message)")
    assert "Read this connector" in refusal
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")
