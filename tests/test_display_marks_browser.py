"""Removal marks stay local to the tab until a separate, generation-bound review."""

from __future__ import annotations

from hashlib import sha256

import pytest

from tests import browser_workspace
from tests import test_group_browser as group_ui
from tests.test_direct_transactions import DP, HDMI
from tests.test_display_drafts import _open, _source

pytestmark = pytest.mark.e2e
browser = browser_workspace.browser
display_page = browser_workspace.display_page
group = group_ui.group
live = group_ui.live
OWNER = "card3-DP-4"
ID = "31" * 16


def _mark(group, connector, *, close=True):
    page = group.page
    page.evaluate("EDIDWIZ.statusBar.refresh()")
    page.locator("#status-manage-btn").click()
    page.locator("#guided-recovery-select").select_option(connector)
    page.locator("#guided-mark-btn").click()
    page.locator("#guided-mark-btn", has_text="Undo removal mark").wait_for()
    assert page.evaluate("name => EDIDWIZ.statusBar.isMarked(name)", connector)
    if close:
        page.locator("#installations-dialog-close").click()
        page.locator("#installations-dialog").wait_for(state="hidden")


def _copy_resolution_set(editor):
    btn = editor.locator("#copy-resolution-set")
    if not btn.is_visible():
        editor.locator("details.ew-menu > summary", has_text="Import / Copy / Plan…").click()
    btn.click()


def _unchanged(group, live):
    assert not any(group.bodies(path) for path in (
        "/api/write", "/api/write-group", "/api/persist", "/api/persist-group",
        "/api/confirm", "/api/unpersist", "/api/unpersist-group",
    ))
    assert not live.device.commands and not live.notices


def test_mark_and_undo_retains_edit_and_blocks_conflicting_delivery(group, live):
    page = group.page
    expected = _source(page, DP, 2.3)
    group.status[DP] = group_ui._owner(ID, live.device.original)
    _mark(group, DP)
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert page.locator("#guided-trial-btn").is_disabled() and page.locator("#guided-persist-btn").is_disabled()
    rows = _open(page)
    assert rows.count() == 2 and not rows.get_by_role("checkbox").count()
    assert "Undo the removal mark" in rows.last.inner_text()
    assert page.locator("#drafts-combine").is_disabled()
    rows.get_by_role("button", name="Undo removal mark").click()
    page.locator("#guided-mark-btn", has_text="Mark for removal").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == expected
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 1
    _unchanged(group, live)


@pytest.mark.parametrize("change", ["override", "removal"])
def test_group_review_binds_fresh_slots_and_stops_after_any_mark_or_slot_change(group, live, change):
    page, device = group.page, live.device
    _source(page, DP, 2.3)
    _source(page, HDMI, 2.4)
    # The first draft was saved with an empty slot. A fresh group review must show the later staged bytes.
    device.node(DP).write_bytes(device.previous)
    rows = _open(page)
    for name in (DP, HDMI):
        rows.filter(has_text=name).get_by_role("checkbox").check()
    page.locator("#drafts-review").click()
    page.locator("#start-group-trial").wait_for()
    content = page.locator("#modal-body .trial-card", has_text=DP).inner_text()
    assert sha256(device.previous).hexdigest() in content
    if change == "removal":
        group.status[DP] = group_ui._owner(ID, device.original)
        page.evaluate("EDIDWIZ.statusBar.refresh()")
        assert page.evaluate("([port, id]) => EDIDWIZ.statusBar.mark(port, id, true)", [DP, ID])
        message = "selection or drafts changed"
    else:
        device.node(DP).write_bytes(device.candidate)
        message = "override changed"
    page.locator("#start-group-trial").click()
    page.locator("#warning-text", has_text=message).wait_for(state="attached")
    assert len(group.bodies("/api/write-group")) == int(change == "override")
    assert not device.commands and not live.notices and not device.backup.exists()
    assert not device.node(HDMI).read_bytes()
    assert device.node(DP).read_bytes() == (device.candidate if change == "override" else device.previous)
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 2


def test_cancel_all_clears_only_this_tabs_edits_history_and_marks(group, live):
    page = group.page
    _source(page, DP, 2.3)
    expected = _source(page, HDMI, 2.4)
    group.status[OWNER] = group_ui._owner(ID, live.device.original)
    _mark(group, OWNER)
    page.locator("#mode-toggle-expert").click()
    page.locator('#organizer button[data-area="timings"]').click()
    page.locator('#organizer [data-operation="set_base_features"]').click()
    dlg = page.locator(".ew-dialog[open]")
    dlg.locator('[data-field="gamma"]').fill("2.6")
    assert not page.evaluate("EDIDWIZ.workspace.hasPending()")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == expected
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    browser_workspace.open_header_menu_item(page, "#cancel-all-btn")
    page.locator("#confirm-cancel-all").wait_for()
    page.keyboard.press("Escape")
    page.locator("#modal-root").wait_for(state="hidden")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == expected
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length === 2")
    assert page.evaluate("EDIDWIZ.statusBar.marked().length") == 1
    browser_workspace.open_header_menu_item(page, "#cancel-all-btn")
    page.locator("#confirm-cancel-all").click()
    page.locator("#cancel-all-btn[hidden]").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == live.device.original.hex()
    assert not page.evaluate("EDIDWIZ.workspace.hasEdits() || EDIDWIZ.statusBar.marked().length")
    assert page.locator("#drafts-btn").is_disabled()
    for connector in (HDMI, DP):
        page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", connector)
        browser_workspace.open_header_menu_item(page, "#history-btn")
        page.locator("#history-drawer[open] .mod-empty").wait_for()
        page.keyboard.press("Escape")
    assert group.status[OWNER]["installation_id"] == ID
    _unchanged(group, live)


def test_cancel_all_clears_copies_without_edits_or_history(display_page):
    page = display_page.page
    raw = browser_workspace.display_with_cta_timing()
    page.locator("#mode-toggle-expert").click()
    display_page.upload(raw)
    editor = page.locator("#organizer")
    editor.locator(".ew-nav").wait_for()
    cancel = page.locator("#cancel-all-btn")
    assert cancel.evaluate("el => el.hidden")
    _copy_resolution_set(editor)
    page.locator("#cancel-all-btn:not([hidden])").wait_for(state="attached")
    editor.locator("#clear-resolution-set").click()
    page.locator("#cancel-all-btn[hidden]").wait_for(state="attached")
    editor.locator('[data-area="extensions"]').click()
    editor.locator(".ew-row").filter(
        has=page.locator(".ew-block-link"),
    ).first.get_by_label("More…", exact=True).select_option(label="Copy block")
    page.locator("#cancel-all-btn:not([hidden])").wait_for(state="attached")
    editor.get_by_role("button", name="Clear copy", exact=True).click()
    page.locator("#cancel-all-btn[hidden]").wait_for(state="attached")
    editor.locator('[data-area="timings"]').click()
    editor.locator('select[aria-label="More…"]').first.select_option(label="Copy")
    paste = editor.get_by_role("button", name="Paste", exact=True)
    paste.wait_for()
    browser_workspace.open_header_menu_item(page, "#cancel-all-btn")
    page.locator("#confirm-cancel-all").wait_for()
    page.keyboard.press("Escape")
    assert paste.is_visible()
    browser_workspace.open_header_menu_item(page, "#cancel-all-btn")
    page.locator("#confirm-cancel-all").click()
    page.locator("#cancel-all-btn[hidden]").wait_for(state="attached")
    assert not paste.count() and page.locator("#drafts-btn").is_disabled()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == raw.hex()
    assert not display_page.bodies("/api/write")


def test_cancel_after_reset_clears_history_and_all_organizer_copies(display_page):
    model, page = display_page, display_page.page
    model.devices[browser_workspace.ALT] = browser_workspace.display_with_cta_timing()
    page.locator("#mode-toggle-expert").click()
    page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    _source(page, browser_workspace.ALT, 2.3)
    editor = page.locator("#organizer")
    _copy_resolution_set(editor)
    editor.locator('select[aria-label="More…"]').first.select_option(label="Copy")
    editor.get_by_role("button", name="Paste", exact=True).wait_for()
    editor.locator('[data-area="extensions"]').click()
    editor.locator(".ew-row").filter(
        has=page.locator(".ew-block-link"),
    ).first.get_by_label("More…", exact=True).select_option(label="Copy block")
    editor.get_by_role("button", name="Clear copy", exact=True).wait_for()
    editor.locator('[data-area="timings"]').click()
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset").click()
    page.locator("#mod-reset-btn:disabled").wait_for(state="attached")
    assert page.locator("#drafts-btn").is_disabled()
    browser_workspace.open_header_menu_item(page, "#cancel-all-btn")
    page.locator("#confirm-cancel-all").click()
    page.locator("#cancel-all-btn[hidden]").wait_for(state="attached")
    browser_workspace.open_header_menu_item(page, "#history-btn")
    page.locator("#history-drawer[open] .mod-empty").wait_for()
    page.keyboard.press("Escape")
    editor.locator('[data-area="timings"]').click()
    assert not editor.locator("#paste-resolution-set").count()
    assert not editor.get_by_role("button", name="Paste", exact=True).count()
    editor.locator('[data-area="extensions"]').click()
    assert not editor.get_by_role("button", name="Clear copy", exact=True).count()
    assert not model.bodies("/api/write")


def test_removing_last_entry_hides_history_only_cancel_action(display_page):
    page = display_page.page
    page.locator("#mode-toggle-expert").click()
    _source(page, browser_workspace.ALT, 2.3)
    page.locator('#organizer button[data-area="timings"]').click()
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset").click()
    page.locator("#cancel-all-btn:not([hidden])").wait_for(state="attached")
    browser_workspace.open_header_menu_item(page, "#history-btn")
    page.locator("#history-drawer[open]").get_by_role("button", name="Remove", exact=True).click()
    page.keyboard.press("Escape")
    page.locator("#cancel-all-btn[hidden]").wait_for(state="attached")


@pytest.mark.parametrize("outcome", ["cancel", "replace", "confirm"])
def test_single_mark_review_pins_owner_even_when_recovery_selection_changes(group, live, outcome):
    page = group.page
    group.status[OWNER] = dict(group_ui._owner(ID, live.device.original), installed_method="firmware",
                               effective_hex=None, apply_verified=False)
    group.status[DP] = group_ui._owner("41" * 16, live.device.original)
    _mark(group, OWNER, close=False)
    page.locator("#guided-recovery-select").select_option(DP)
    assert page.locator("#guided-mark-btn").is_disabled()
    page.locator("#installations-dialog-close").click()
    page.locator("#installations-dialog").wait_for(state="hidden")
    _open(page)
    page.locator("#drafts-remove").click()
    page.locator("#modal-title", has_text=OWNER).wait_for()
    page.locator("#modal-body details.guided-tech-details > summary").click()
    assert ID in page.locator("#modal-body").inner_text()
    route = "/api/unpersist"
    if outcome == "cancel":
        page.keyboard.press("Escape")
    else:
        if outcome == "replace":
            group.status[OWNER]["installation_id"] = "42" * 16
            page.evaluate("EDIDWIZ.statusBar.refresh()")
        else:
            def remove(body):
                del group.status[OWNER]
                return {**body, "success": True}

            group.replies[route] = remove
        page.locator("#modal-footer .mod-btn-write").click()
    page.locator("#guided-feedback").wait_for(state="hidden")
    assert page.evaluate("EDIDWIZ.statusBar.marked().length") == int(outcome == "cancel")
    if outcome == "confirm":
        assert group.bodies(route) == [{"connector": OWNER, "installation_id": ID, "confirm": True}]
        assert list(group.status) == [DP]
    else:
        _unchanged(group, live)


def test_removal_marks_reuse_group_preview_and_clear_on_generation_change(group, live):
    page = group.page
    group.status[OWNER] = group_ui._owner(ID, live.device.original)
    group.status[DP] = group_ui._owner("41" * 16, live.device.original)
    _mark(group, OWNER, close=False)
    page.locator(f'#guided-remove-group-list input[value="{DP}"]').check()
    rows = [{"connector": key, "installation_id": group.status[key]["installation_id"]} for key in sorted(group.status)]
    preview = page.locator("#guided-remove-group-command code").text_content()
    assert "unpersist-group" in preview and preview.endswith(" --dry-run")
    assert all("--installation " + row["connector"] + " " + row["installation_id"] in preview for row in rows)
    route = "/api/unpersist-group"
    group.replies[route] = lambda body: {"installations": rows, "review_sha256": "ab" * 32}
    page.locator("#installations-dialog-close").click()
    page.locator("#installations-dialog").wait_for(state="hidden")
    _open(page)
    page.locator("#drafts-remove").click()
    page.locator("#guided-remove-group-confirm").wait_for()
    group.status[DP]["installation_id"] = "51" * 16
    page.evaluate("EDIDWIZ.statusBar.refresh()")
    page.locator("#guided-remove-group-confirm").click()
    page.locator("#guided-feedback").wait_for(state="hidden")
    assert group.bodies(route) == [{"installations": rows, "dry_run": True}]
    assert not page.evaluate("EDIDWIZ.statusBar.marked().length")
    assert not group.bodies("/api/unpersist") and not live.device.commands


def test_marked_removal_and_edited_display_share_one_reviewed_transaction(group, live):
    page, original = group.page, live.device.original
    expected = _source(page, DP, 2.3)
    group.status[OWNER] = dict(group_ui._owner(ID, original), effective_hex=None, apply_verified=False)
    _mark(group, OWNER)
    route = "/api/persist-group"
    digest, new_id = "fa" * 32, "52" * 16
    target = {"connector": DP, "paths": ["/simulated/display.service"]}
    removed = [{"connector": OWNER, "installation_id": ID}]

    def submit(body):
        if body.get("dry_run"):
            return {"displays": [target], "removals": removed, "review_sha256": digest}
        del group.status[OWNER]
        current = group.status[DP] = group_ui._pending_owner(new_id, original, expected)
        installed = dict(target, success=True, installation_id=new_id, backup_path=current["backup_path"])
        return {"displays": [installed], "removals": removed}

    group.replies[route] = submit
    _open(page).filter(has_text=DP).get_by_role("checkbox").check()
    page.locator("#drafts-combine").click()
    confirm = page.locator("#confirm-group-boot")
    confirm.wait_for()
    assert confirm.is_disabled()
    page.locator("#modal-body .trial-card", has_text=OWNER).get_by_role("checkbox").check()
    confirm.click()
    page.locator("#modal-title", has_text="Systemd installation results").wait_for()
    preview, applied = group.bodies(route)
    assert preview["dry_run"] and preview["removals"] == removed
    assert preview["displays"][0]["connector"] == DP and preview["displays"][0]["edid_hex"] == expected
    assert applied == {"displays": preview["displays"], "removals": removed, "review_sha256": digest, "confirm": True}
    assert not page.evaluate("EDIDWIZ.statusBar.marked().length")
    assert not group.bodies("/api/unpersist") and not group.bodies("/api/write-group") and not live.device.commands
