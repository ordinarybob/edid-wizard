"""Browser-only display copies and the handoff to a separate batch review."""

from __future__ import annotations

import pytest

from tests import browser_workspace
from tests.persist_lab import DISPLAY, PORT
from tests.test_web_workspace import _open_field_dialog, apply_field, compact, read_in_fields

pytestmark = pytest.mark.e2e
browser = browser_workspace.browser
display_page = browser_workspace.display_page
ALT = browser_workspace.ALT


def _source(page, connector, gamma):
    return page.evaluate("""async ([name, gamma]) => {
        const w = EDIDWIZ.workspace;
        await w.loadConnector(name);
        await w.commit(await w.prepare([{type:"set_base_features",params:{gamma}}]));
        return w.snapshot().data.edid_hex;
    }""", [connector, gamma])


def _open(page):
    browser_workspace.open_header_menu_item(page, "#drafts-btn")
    rows = page.locator("#modal-root[open] .workspace-draft")
    rows.first.wait_for()
    return rows


def _choose(page, connector, action):
    row = _open(page).filter(has_text=connector)
    row.get_by_role("button", name=action, exact=True).click()


def _batch(page):
    page.evaluate("""() => {
        window.batchCalls = [];
        EDIDWIZ.batch = {review: items => {
            if (document.querySelector("#modal-root[open]")) throw Error("Dialog still open");
            if (!Object.isFrozen(items) || !items.every(d => Object.isFrozen(d) && Object.isFrozen(d.data)))
                throw Error("Mutable batch");
            batchCalls.push(items.map(d => [d.origin.connector,d.original_hex,d.data.edid_hex,d.revision]));
        }};
    }""")
    a = _source(page, PORT, 2.3)
    b = _source(page, ALT, 2.4)
    rows = _open(page)
    for connector in (PORT, ALT):
        assert page.locator("#drafts-review").is_disabled()
        rows.filter(has_text=connector).get_by_role("checkbox").check()
    assert page.locator("#drafts-review").is_enabled()
    return a, b


def test_display_switch_keeps_committed_edits_separate_even_with_identical_sources(display_page):
    page = display_page.page
    read_in_fields(display_page)
    apply_field(page, "gamma", "2.3")
    first = page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 1
    page.locator("#connector-select").select_option(ALT)
    page.locator("#read-btn").click()
    page.locator("#replace-document").click()
    page.locator("#workspace-source", has_text=ALT).wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    browser_workspace.open_header_menu_item(page, "#history-btn")
    assert page.locator("#history-drawer[open] .mod-empty").count() == 1
    page.keyboard.press("Escape")
    second = _source(page, ALT, 2.4)
    assert first != second
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 2
    _choose(page, PORT, "Read and resume")
    page.locator("#workspace-source", has_text=PORT).wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == first
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert len(display_page.bodies("/api/read/" + PORT)) == 2
    assert display_page.bodies("/api/modify")[-1]["modifications"] == []
    browser_workspace.open_header_menu_item(page, "#history-btn")
    assert page.locator("#history-drawer article").count() == 1
    page.keyboard.press("Escape")
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset").click()
    page.locator("#mod-reset-btn:disabled").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().map(d=>d.data.edid_hex)") == [second]
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("offline", [False, True])
def test_switch_preserves_reset_targets_even_when_edid_bytes_match_original(display_page, offline):
    from tests.test_cru_interchange_parity import _cta, _edid

    page = display_page.page
    original = _edid(_cta("41 04"), _cta("41 1f"))
    page.locator("#mode-toggle-expert").click()
    if offline:
        display_page.upload(original)
    else:
        display_page.devices[PORT] = original
        page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
        display_page.read()
    # Swap the blocks, then put their VICs back without replacing either block.
    # The temporary VIC avoids a duplicate during the edit.
    page.evaluate("""async () => {
        const w = EDIDWIZ.workspace;
        const set = (extension, vic) => ({type:"set_video_mode", extension, params:{index:0, vic}});
        await w.commit(await w.prepare([
            {type:"move_extension", params:{index:1, destination:2}},
            set(1, 16), set(2, 31), set(1, 4),
        ]));
    }""")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == original.hex()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [2, 1]
    assert page.evaluate("EDIDWIZ.workspace.hasEdits()")
    page.locator("#connector-select").select_option(ALT)
    page.locator("#read-btn").click()
    page.locator("#modal-footer").get_by_text("Cancel").click()
    assert not display_page.bodies("/api/read/" + ALT)
    page.locator("#read-btn").click()
    page.locator("#replace-document").click()
    page.locator("#workspace-source", has_text=ALT).wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 0
    row = _open(page)
    assert "Only saved extension restore points differ." in row.inner_text()
    assert not row.get_by_role("checkbox").count()
    row.get_by_text("Open offline" if offline else "Read and resume").click()
    page.wait_for_function("() => EDIDWIZ.workspace.snapshot()?.data.blockOrigins[0] === 2")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [2, 1]
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == original.hex()
    assert page.locator("#mod-write-btn").is_disabled()
    browser_workspace.open_header_menu_item(page, "#history-btn")
    assert page.locator("#history-drawer[open] article").count() == 1
    page.keyboard.press("Escape")
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset").click()
    page.locator("#drafts-btn:disabled").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [1, 2]
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/write-group")


def test_changed_display_cannot_acquire_old_binding_and_offline_copy_is_recoverable(display_page):
    page = display_page.page
    edited = _source(page, PORT, 2.3)
    _source(page, ALT, 2.4)
    display_page.devices[PORT] = compact()
    _choose(page, PORT, "Read and resume")
    page.locator("#warning-text", has_text="changed").wait_for(state="attached")
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 2
    _choose(page, PORT, "Open offline")
    page.locator("#status-text", has_text="Saved copy open offline").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == edited
    assert page.evaluate("EDIDWIZ.workspace.snapshot().original_hex") == DISPLAY.hex()
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert page.evaluate("EDIDWIZ.workspace.delivery().then(()=>false,()=>true)")
    assert not display_page.bodies("/api/write")
    assert not display_page.bodies("/api/persist")


def test_batch_review_reads_all_selected_displays_before_handoff(display_page):
    page = display_page.page
    a, b = _batch(page)
    assert page.evaluate("batchCalls.length") == 0
    page.locator("#drafts-review").click()
    page.locator("#status-text", has_text="Selected displays verified").wait_for(state="attached")
    assert page.evaluate("batchCalls.length") == 1
    batch = page.evaluate("batchCalls[0]")
    assert sorted(r[:3] for r in batch) == sorted([[PORT, DISPLAY.hex(), a], [ALT, DISPLAY.hex(), b]])
    assert all(r[3] == page.evaluate("EDIDWIZ.workspace.snapshot().revision") for r in batch)
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert all(len(display_page.bodies("/api/read/" + name)) == 2 for name in (PORT, ALT))
    assert not display_page.bodies("/api/write")


def test_batch_rejects_a_swapped_monitor_without_dropping_either_copy(display_page):
    page = display_page.page
    _batch(page)
    display_page.devices[ALT] = compact()
    page.locator("#drafts-review").click()
    page.locator("#warning-text", has_text="changed").wait_for(state="attached")
    assert page.evaluate("batchCalls.length") == 0
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 2
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not display_page.bodies("/api/write")


def test_discard_and_reload_are_tab_local_and_never_use_web_storage(display_page):
    page = display_page.page
    edited = _source(page, PORT, 2.3)
    _source(page, ALT, 2.4)
    assert edited not in page.evaluate("JSON.stringify([localStorage,sessionStorage])")
    _choose(page, PORT, "Discard")
    page.locator("#modal-footer").get_by_role("button", name="Discard copy").click()
    page.locator("#drafts-btn", has_text="Saved copies (1)").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts()[0].origin.connector") == ALT
    page.reload()
    page.locator("#connector-select:enabled").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 0
    assert page.locator("#drafts-btn").is_disabled()
    assert not display_page.bodies("/api/write")


def test_identical_files_and_a_real_display_keep_independent_edits_and_history(display_page):
    page = display_page.page
    live = _source(page, PORT, 2.3)
    for index, gamma in enumerate((2.4, 2.5), start=1):
        name = page.evaluate("""async ([bytes, gamma]) => {
            const w = EDIDWIZ.workspace;
            await w.loadFile(new File([new Uint8Array(bytes)], "example.bin"));
            await w.commit(await w.prepare([{type:"set_base_features", params:{gamma}}]));
            return w.snapshot().key;
        }""", [list(DISPLAY), gamma])
        assert name == f"file-{index}"
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().map(d => d.data.edid_hex)") == [live]
    rows = _open(page)
    assert rows.count() == 3
    files = rows.filter(has_text="example.bin")
    assert files.get_by_role("checkbox").count() == 0
    assert files.get_by_text("Read and resume").count() == 0
    files.first.get_by_text("Open offline").click()
    page.locator("#status-text", has_text="Saved copy open offline").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().key") == "file-1"
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    browser_workspace.open_header_menu_item(page, "#history-btn")
    assert page.locator("#history-drawer article").count() == 1
    page.keyboard.press("Escape")
    _choose(page, "File 1", "Discard")
    page.locator("#modal-footer").get_by_role("button", name="Discard copy").click()
    page.locator("#drafts-btn", has_text="Saved copies (2)").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    browser_workspace.open_header_menu_item(page, "#history-btn")
    assert page.locator("#history-drawer[open] .mod-empty").count() == 1
    assert not display_page.bodies("/api/write-group")


def test_pending_values_do_not_change_a_draft_or_get_discarded_by_cancel(display_page):
    page = display_page.page
    read_in_fields(display_page)
    apply_field(page, "gamma", "2.30")
    edited = page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    dlg, field_selector = _open_field_dialog(page, "gamma")
    dlg.locator(field_selector).first.fill("2.40")
    assert not page.evaluate("EDIDWIZ.workspace.hasPending()")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == edited
    dlg.get_by_role("button", name="Cancel", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == edited
    dlg, field_selector = _open_field_dialog(page, "gamma")
    assert dlg.locator(field_selector).first.get_attribute("placeholder") in ("Current 2.3", "Current 2.30")
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    page.locator("#connector-select").select_option(ALT)
    page.locator("#read-btn").click()
    page.locator("#modal-footer").get_by_text("Cancel").click()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == edited
    assert not display_page.bodies("/api/read/" + ALT)
    page.locator("#read-btn").click()
    page.locator("#replace-document").click()
    page.locator("#workspace-source", has_text=ALT).wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts()[0].data.edid_hex") == edited
    display_page.read(PORT)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == edited
    assert not page.evaluate("EDIDWIZ.workspace.hasPending()")
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")


def test_batch_does_not_outlive_a_pending_read_or_use_the_next_document(display_page):
    page = display_page.page
    _batch(page)
    display_page.delay.add("/api/read/" + ALT)
    with page.expect_request("**/api/read/" + ALT):
        page.locator("#drafts-review").click()
    page.evaluate("""async bytes => {
        await EDIDWIZ.workspace.loadFile(new File([new Uint8Array(bytes)], "new.bin"));
    }""", list(compact()))
    with page.expect_response("**/api/read/" + ALT):
        display_page.release()
    page.locator("#drafts-btn:enabled").wait_for(state="attached")
    assert page.evaluate("batchCalls.length") == 0
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == compact().hex()
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not display_page.bodies("/api/write-group")


def test_no_duplicate_connector_selection_or_group_without_a_handler(display_page):
    page = display_page.page
    _source(page, PORT, 2.3)
    display_page.devices[PORT] = compact()
    page.evaluate("() => { window.__refreshDone = EDIDWIZ.workspace.refreshConnectors(true); }")
    page.locator("#modal-title", has_text="Display EDID changed").wait_for()
    page.locator("#modal-footer").get_by_role("button", name="Keep current copy", exact=True).click()
    page.locator("#modal-root").wait_for(state="hidden")
    page.evaluate("() => window.__refreshDone")
    _source(page, PORT, 2.5)
    _source(page, ALT, 2.4)
    page.evaluate("EDIDWIZ.batch = {review: () => {}}")
    rows = _open(page)
    assert rows.count() == 3
    for control in rows.get_by_role("checkbox").all():
        control.check()
    assert page.locator("#drafts-review").is_disabled()
    assert "one copy per connector" in page.locator("#modal-root[open]").inner_text()
    rows.filter(has_text=PORT).first.get_by_role("checkbox").uncheck()
    assert page.locator("#drafts-review").is_enabled()
    page.keyboard.press("Escape")
    page.evaluate("delete EDIDWIZ.batch")
    rows = _open(page)
    assert all(control.is_disabled() for control in rows.get_by_role("checkbox").all())
    assert page.locator("#drafts-review").is_disabled()
    assert not display_page.bodies("/api/write-group")


def test_trial_state_and_a_missing_connector_never_hide_offline_edits(display_page):
    page = display_page.page
    first = _source(page, PORT, 2.3)
    _source(page, ALT, 2.4)
    del display_page.devices[PORT]
    page.evaluate("EDIDWIZ.workspace.refreshConnectors()")
    display_page.failures["/api/trials"] = (503, {"error": "Unavailable trial history"})
    with page.expect_response("**/api/trials"):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.locator("#trial-status-btn", has_text="Recheck trials").wait_for(state="attached")
    rows = _open(page)
    missing = rows.filter(has_text=PORT)
    assert "Connector unavailable" in missing.inner_text()
    assert not missing.get_by_role("button", name="Read and resume").count()
    assert rows.filter(has_text=ALT).get_by_role("checkbox").is_disabled()
    assert page.locator("#drafts-review").is_disabled()
    missing.get_by_text("Open offline").click()
    page.locator("#status-text", has_text="Saved copy open offline").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == first
    assert "offline" in page.locator("#guided-source").inner_text()
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not display_page.bodies("/api/write-group")
