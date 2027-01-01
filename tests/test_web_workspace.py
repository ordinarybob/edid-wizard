"""Real browser behavior on authenticated, in-memory endpoints with isolated display state."""

from __future__ import annotations

import hashlib
import json

import pytest

from tests import browser_workspace
from tests.persist_lab import DISPLAY, PORT
from tests.test_base_extensions import _declaration_source
from tests.test_cta_records import _cta
from tests.test_editor import op

pytestmark = pytest.mark.e2e

browser = browser_workspace.browser
display_page = browser_workspace.display_page
ALT = browser_workspace.ALT


def expert(screen):
    screen.page.locator("#mode-toggle-expert").click()


def _open_menu_item(page, menu_id, item_id):
    item = page.locator(item_id)
    if not item.is_visible():
        page.locator(f"{menu_id} > summary").click()
    item.click()


def _open_cta(page):
    page.locator('#organizer button[data-area="extensions"]').click()
    cta = page.locator("#organizer .ew-block-link", has_text="CTA").first
    if cta.count():
        cta.click()


def _open_did(page):
    page.locator('#organizer button[data-area="extensions"]').click()
    did = page.locator("#organizer .ew-block-link", has_text="DisplayID").first
    if did.count():
        did.click()


def _open_forum_dialog(page):
    _open_cta(page)
    page.locator("#organizer .ew-record").filter(has_text="HDMI Forum").first.get_by_role(
        "button", name="Edit", exact=True
    ).click()
    return page.locator(".ew-dialog[open]")


def show_fields(screen):
    page = screen["page"] if isinstance(screen, dict) else screen.page
    page.locator('#organizer button[data-area="timings"]').click()
    block_select = page.get_by_label("Resolution block", exact=True)
    if block_select.is_visible() and block_select.input_value() != "0":
        block_select.select_option("0")


def read_in_fields(screen):
    expert(screen)
    screen.read()
    screen.page.locator("#organizer .ew-nav").wait_for()
    show_fields(screen)


def _open_field_dialog(page, name):
    if name == "gamma":
        show_fields({"page": page})
        page.locator('#organizer [data-operation="set_base_features"]').click()
        return page.locator(".ew-dialog[open]"), '[data-field="gamma"]'
    if name == "model-code":
        show_fields({"page": page})
        page.locator('#organizer [data-prop="identity"] select').select_option(label="Model code")
        return page.locator(".ew-dialog[open]"), '[data-field="model_code"]'
    if name == "std-timing-0-refresh":
        show_fields({"page": page})
        page.locator('#organizer [data-operation="set_standard_timings"]').first.click()
        return page.locator(".ew-dialog[open]"), '.ew-data-row [data-field="refresh_rate"]'
    if name == "displayid-0-pixel_clock_khz":
        _open_did(page)
        page.locator("#organizer .ew-heading").get_by_role("button", name="Resolutions", exact=True).click()
        page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Edit wire fields")
        return page.locator(".ew-dialog[open]"), '[data-field="pixel_clock_khz"]'
    if name in ("hdr-max-lum", "hdr-min-lum"):
        _open_cta(page)
        page.locator('#organizer [data-operation="set_hdr_static"]').first.click()
        field = "max_luminance_cd_m2" if name == "hdr-max-lum" else "min_luminance_cd_m2"
        return page.locator(".ew-dialog[open]"), f'[data-field="{field}"]'
    raise ValueError(f"Unsupported field helper name: {name}")


def test_first_read_and_field_ownership(display_page):
    screen = display_page
    page = screen.page
    assert "#token" not in page.url
    assert page.locator("body.quick-fix-mode").count() == 1
    read_in_fields(screen)
    assert "Model 33485" in page.locator('#organizer [data-prop="identity"]').inner_text()
    assert page.evaluate("""() => [...document.querySelectorAll("[data-tooltip-key]")].every(node => {
        const info = window.TOOLTIPS[node.dataset.tooltipKey];
        return info && info.label.length && info.description.length;
    })""")
    assert page.locator("[data-limit-key]").count() == 0
    assert page.locator("#hex-viewer [data-offset]").count() == len(DISPLAY)
    page.locator('#document-fields tr[data-start="10"]').focus()
    assert page.locator("#hex-viewer .byte-focus").count() == 2
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")

    # Load the actual declarations, including DSC, before offering newer link rates.
    dlg = _open_forum_dialog(page)
    assert dlg.locator('[data-field="dsc_max_slices"]').input_value() == "3"
    assert dlg.locator('[data-field="dsc_max_chunk_kb"]').input_value() == "6"
    for field_name, code in (("max_frl_rate", "9"), ("dsc_frl_rate", "8")):
        rates = dlg.locator(f'[data-field="{field_name}"]')
        assert rates.input_value() == "5"
        assert rates.locator("option").all_text_contents()[-3:] == [
            "64 Gbit/s · FRL 7", "80 Gbit/s · FRL 8", "96 Gbit/s · FRL 9",
        ]
        rates.select_option(code)
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.get_by_role("button", name="Keep as offline draft", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    assert screen.bodies("/api/modify")[-1]["modifications"] == [
        {"type": "set_hdmi_forum_features", "extension": 2, "params": {
            "record_index": 4, "max_frl_rate": 9, "dsc_frl_rate": 8,
        }},
    ]
    dlg = _open_forum_dialog(page)
    assert dlg.locator('[data-field="max_frl_rate"]').input_value() == "9"
    assert dlg.locator('[data-field="dsc_frl_rate"]').input_value() == "8"
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    assert page.locator("#mod-write-btn").is_enabled()
    assert "Experimental" in page.locator("#mod-actions-reason").inner_text()
    assert not screen.bodies("/api/write")


def apply_field(page, name, value):
    dlg, selector = _open_field_dialog(page, name)
    dlg.locator(selector).first.fill(value)
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.get_by_role("button", name="Apply changes", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")


def compact(gamma=255):
    block = bytearray(DISPLAY[:128])
    block[126], block[23] = 0, gamma
    for start in (54, 72, 90, 108):
        if block[start:start + 4] == b"\x00\x00\x00\xfd":
            block[start:start + 18] = b"\x00\x00\x00\x10" + bytes(14)
    block[127] = -sum(block[:127]) & 255
    return bytes(block)


def test_single_review_commits_exact_bytes_without_resubmitting_or_rebasing(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    dlg, sel = _open_field_dialog(page, "model-code")
    dlg.locator(sel).fill("1000")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-review:visible").wait_for()
    assert "1000" in dlg.inner_text()
    assert "[object Object]" not in dlg.inner_text()
    assert "raw_payload" not in dlg.inner_text()
    dlg.get_by_role("button", name="Apply changes", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    assert len(screen.bodies("/api/modify")) == 1
    assert screen.bodies("/api/modify")[0]["modifications"] == [
        {"type": "set_model_code", "params": {"model_code": 1000}},
    ]
    assert "Model 1000" in page.locator('#organizer [data-prop="identity"]').inner_text()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().original_hex") == DISPLAY.hex()
    assert page.locator("#mod-write-btn").is_disabled()
    assert page.locator("#hex-viewer .diff-byte-diff").count() == 3
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset").click()
    page.locator("#mod-reset-btn:disabled").wait_for(state="attached")
    assert "Model 33485" in page.locator('#organizer [data-prop="identity"]').inner_text()
    assert not screen.bodies("/api/write")


def test_review_shows_each_blocker_once_across_pending_and_overall_diffs(display_page, lg_g4):
    from tests.test_cta_auxiliary import _edid

    screen, page = display_page, display_page.page
    screen.devices[PORT] = _edid(lg_g4).raw
    page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    read_in_fields(screen)
    apply_field(page, "gamma", "2.30")
    before = page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    review = page.evaluate("""async () => {
        const w = EDIDWIZ.workspace;
        const edit = await w.prepare([{type:"set_room_configuration",extension:1,params:{speaker_mask:1}}]);
        w.showPreview(edit);
        return edit.data.review;
    }""")
    issue = review["errors"][0]
    assert "requires 2 channels" in issue and issue in review["new_warnings"]
    panel = page.locator("#modal-body")
    panel.get_by_text("Compare all changes with the original").click()
    assert panel.locator(".workspace-review").count() == 1
    assert panel.get_by_text(issue, exact=True).is_visible()
    assert panel.text_content().count(issue) == 1
    page.locator("#modal-footer").get_by_text("Cancel").click()
    page.locator("#modal-root").wait_for(state="hidden")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == before
    assert not screen.bodies("/api/write")


def test_stale_prepared_result_and_same_selector_reselection_cannot_deliver(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    page.evaluate("""async () => {
        const w = EDIDWIZ.workspace;
        window.savedReview = await w.prepare([{type:"set_base_features",params:{gamma:2.3}}]);
    }""")
    apply_field(page, "gamma", "2.4")
    assert page.evaluate("() => EDIDWIZ.workspace.commit(savedReview).then(() => false, () => true)")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") != DISPLAY.hex()
    assert page.locator("#mod-write-btn").is_enabled()
    for connector in (ALT, PORT):
        page.locator("#connector-select").select_option(connector)
        assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
        assert page.locator("#mod-write-btn").is_disabled()
        assert page.locator("#mod-persist-btn").is_disabled()
        assert page.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") == PORT
    page.locator("#connector-select").select_option(ALT)
    page.locator("#read-btn").click()
    page.locator("#modal-footer").get_by_text("Cancel").click()
    assert not screen.bodies("/api/read/" + ALT)
    page.locator("#read-btn").click()
    page.locator("#replace-document").click()
    page.locator("#workspace-source", has_text=ALT).wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") == ALT
    screen.failures["/api/read/" + PORT] = (400, {"error": "Disconnected"})
    page.locator("#connector-select").select_option(PORT)
    page.locator("#read-btn").click()
    page.locator("#warning-text", has_text="Disconnected").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot()") is None
    assert page.locator("#organizer").is_hidden()
    assert not page.locator("#hex-viewer [data-offset]").count()
    assert not screen.bodies("/api/write")


@pytest.mark.parametrize("status", [200, 400])
def test_old_response_cannot_replace_later_successful_upload(display_page, status):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    screen.delay.add("/api/modify")
    if status == 400:
        screen.failures["/api/modify"] = (400, {
            "error": "Previous edit rejected.", "committed": False, "applied_before_error": ["set_model_code"],
        })
    dlg, sel = _open_field_dialog(page, "model-code")
    dlg.locator(sel).fill("123")
    with page.expect_request("**/api/modify"):
        dlg.get_by_role("button", name="Review changes", exact=True).click()
    page.evaluate("""async data => {
        const file = new File([new Uint8Array(data)], "compact.bin");
        await EDIDWIZ.workspace.loadFile(file);
    }""", list(compact()))
    assert len(screen.held) == 1
    message = page.locator("#status-text").text_content()
    with page.expect_response("**/api/modify") as response:
        screen.release()
    assert response.value.status == status
    response.value.finished()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == compact().hex()
    assert page.locator("#status-text").text_content() == message
    assert not page.locator("#warning-text").text_content()
    assert page.locator("#modal-root").is_hidden()
    assert "No declared limits" in page.locator('#organizer [data-prop="range"]').inner_text()
    assert page.locator("#hex-viewer [data-offset]").count() == 128
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")


@pytest.mark.parametrize(("action", "path"), [
    ("preparePlan", "/api/modify"), ("prepareDefaults", "/api/import"),
    ("prepare", "/api/diff"), ("exportFile", "/api/export"),
])
def test_rejected_file_review_expires_on_source_change(display_page, action, path):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    if path == "/api/diff":
        apply_field(page, "gamma", "2.3")  # Request the comparison against the original.
    screen.delay.add(path)
    screen.failures[path] = (400, {"error": "Previous file rejected."})
    with page.expect_request("**" + path):
        page.evaluate("""action => {
            const w = EDIDWIZ.workspace;
            const review = action === "preparePlan" || action === "prepareDefaults"
                ? w[action](new File(["{}"], "invalid.json")) : w[action]();
            window.lateReview = review.then(() => "accepted", error => error.name);
        }""", action)
        if action == "exportFile":
            page.locator("#export-download").click()
    page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", ALT)
    screen.release()
    assert page.evaluate("window.lateReview") == "StaleReview"
    assert page.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") == ALT
    assert not screen.bodies("/api/write")


def test_changed_fields_while_waiting_do_not_open_a_stale_review(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    screen.delay.add("/api/modify")
    dlg, sel = _open_field_dialog(page, "model-code")
    dlg.locator(sel).fill("123")
    with page.expect_request("**/api/modify"):
        dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(sel).fill("234")
    with page.expect_response("**/api/modify"):
        screen.release()
    assert dlg.locator(".ew-review").is_hidden()
    assert dlg.locator(sel).input_value() == "234"
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()


def test_invalid_pending_field_aborts_export_and_preserves_other_edits(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    dlg, sel = _open_field_dialog(page, "hdr-min-lum")
    dlg.locator(sel).fill("0.1")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-error:visible").wait_for()
    assert not screen.bodies("/api/modify")
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    apply_field(page, "model-code", "123")
    assert screen.bodies("/api/modify")[-1]["modifications"] == [
        {"type": "set_model_code", "params": {"model_code": 123}},
    ]
    assert "Model 123" in page.locator('#organizer [data-prop="identity"]').inner_text()


def test_fields_require_record_selection_only_for_repeats_in_the_same_cta(display_page):
    screen, page = display_page, display_page.page
    unique = "83 01 00 00 e3 05 aa 00 e3 06 05 01 e2 00 ce 65 03 0c 00 10 00 67 d8 5d c4 01 78 80 60"
    # Include a malformed colorimetry record and both HDMI Forum representations.
    repeats = "83 07 00 00 e2 05 01 e3 06 09 01 e2 00 00 65 03 0c 00 20 00 e7 79 00 00 01 78 80 60"
    screen.devices[PORT] = _declaration_source(_cta(unique + " " + repeats))
    screen.devices[ALT] = _declaration_source(_cta(unique), _cta(unique))
    page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    read_in_fields(screen)
    assert page.locator('#organizer [data-prop="identity"] button').first.is_enabled()
    _open_cta(page)
    assert page.locator("#organizer .ew-record").filter(has_text="Speaker allocation").count() == 2
    assert page.locator("#organizer .ew-record").filter(has_text="HDMI").count() >= 2
    assert not page.evaluate("EDIDWIZ.workspace.hasPending()")

    screen.read(ALT)
    _open_cta(page)
    spk = page.locator("#organizer .ew-record").filter(has_text="Speaker allocation").first
    spk.get_by_role("button", name="Edit", exact=True).click()
    dlg = page.locator(".ew-dialog[open]")
    dlg.locator('[data-field="lfe"]').check()
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-review:visible").wait_for()
    assert screen.bodies("/api/modify")[-1]["modifications"] == [
        {"type": "set_speaker_allocation", "extension": 1, "params": {"record_index": 0, "lfe": True}},
    ]


def test_row_removal_preserves_pending_fields_and_uses_exact_record(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    apply_field(page, "model-code", "123")
    _open_cta(page)
    audio = page.locator("#organizer .ew-record").filter(has_text="Audio formats").first
    audio.locator("summary").first.click()
    page.locator('#organizer [data-operation="remove_audio_format"]').first.click()
    dlg = page.locator(".ew-dialog[open]")
    dlg.locator(".ew-review:visible").wait_for()
    steps = screen.bodies("/api/modify")[-1]["modifications"]
    assert steps == [{
        "type": "remove_audio_format", "params": {"index": 0, "record_index": 1}, "extension": 2,
    }]
    dlg.get_by_role("button", name="Apply changes", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    show_fields(screen)
    assert "Model 123" in page.locator('#organizer [data-prop="identity"]').inner_text()


def test_history_revalidates_without_replacing_reset_source_or_trusting_storage(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    apply_field(page, "gamma", "2.3")
    restored_hex = page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    apply_field(page, "gamma", "2.4")
    _open_menu_item(page, "#header-more-menu", "#history-btn")
    page.locator("#history-drawer[open]").wait_for()
    assert page.locator("#history-drawer-close").evaluate("el => document.activeElement === el")
    page.keyboard.press("Escape")
    page.locator("#history-drawer").wait_for(state="hidden")
    _open_menu_item(page, "#header-more-menu", "#history-btn")
    page.locator("#history-drawer").get_by_text("Review and restore").last.click()
    page.locator("#diff-apply-btn").click()
    page.locator("#history-drawer").wait_for(state="hidden")
    # The drawer closes before the review opens. Wait for the reviewed copy to be committed.
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=restored_hex)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().original_hex") == DISPLAY.hex()
    assert DISPLAY.hex()[:36] not in page.evaluate("JSON.stringify(localStorage)")
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset").click()
    page.locator("#mod-reset-btn:disabled").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()


@pytest.mark.parametrize("replacement", ["invalid", "overlap", "connector", "failed-read"])
def test_failed_offline_replacement_keeps_reset_profile_history(display_page, replacement):
    from tests.test_cru_model_file import _offline_profile

    _, candidate, wire, _ = _offline_profile()
    page = display_page.page
    expert(display_page)
    picker = page.locator("#file-input")
    picker.set_input_files({"name": "panel.json", "mimeType": "application/json", "buffer": wire})
    page.locator("#model-profile-source").wait_for()
    show_fields(display_page)
    apply_field(page, "gamma", "2.3")
    edited = page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset", exact=True).click()
    page.locator("#mod-reset-btn:disabled").wait_for(state="attached")
    previous = page.evaluate("EDIDWIZ.workspace.snapshot()")

    if replacement != "invalid":
        display_page.delay.add("/api/parse")
        with page.expect_request("**/api/parse"):
            picker.set_input_files({
                "name": "pending.bin", "mimeType": "application/octet-stream",
                "buffer": b"invalid" if replacement == "overlap" else DISPLAY,
            })
        assert page.evaluate("EDIDWIZ.workspace.snapshot()") is None
        assert len(display_page.held) == 1
        display_page.delay.remove("/api/parse")

    if replacement == "connector":
        page.locator("#connector-select").select_option(ALT)
        reason = "selected connector changed"
    elif replacement == "failed-read":
        display_page.failures["/api/read/" + PORT] = (400, {"error": "Disconnected"})
        page.locator("#read-btn").click()
        reason = "Disconnected"
    else:
        picker.set_input_files({"name": "invalid.json", "mimeType": "application/json", "buffer": b"{}"})
        reason = "model profile"
    page.locator("#warning-text", has_text=reason).wait_for()
    if replacement != "invalid":
        with page.expect_response("**/api/parse") as response:
            display_page.release()
        response.value.finished()
        assert reason.casefold() in page.locator("#warning-text").text_content().casefold()

    restored = page.evaluate("EDIDWIZ.workspace.snapshot()")
    assert restored["key"] == previous["key"] and restored["origin"] == previous["origin"]
    assert restored["data"]["edid_hex"] == candidate.hex()
    assert "panel.json" in page.locator("#workspace-source").inner_text()
    assert page.locator("#model-profile-source").is_visible()
    if page.locator("#modal-root[open]").count():
        page.keyboard.press("Escape")
        page.locator("#modal-root").wait_for(state="hidden")
    _open_menu_item(page, "#header-more-menu", "#history-btn")
    page.locator("#history-drawer[open]").get_by_text("Review and restore").click()
    page.locator("#diff-apply-btn").click()
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=edited)
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not display_page.bodies("/api/write")


def test_standard_timing_highlights_follow_physical_slots_across_holes(display_page):
    screen, page = display_page, display_page.page
    block = bytearray(compact())
    block[19] = 2
    block[38:54] = bytes.fromhex("0101 01c0 0101 8100 0101 0101 0101 0101")
    block[127] = -sum(block[:127]) & 255
    expert(screen)
    screen.upload(bytes(block))
    show_fields(screen)
    summary = page.locator("#document-fields").get_by_text("Standard timings (2)", exact=True)
    summary.click()
    for number, start in enumerate((40, 44), 1):
        item = summary.locator("..").get_by_text(f"Item {number}", exact=True)
        item.click()
        row = item.locator("..").locator("tr", has_text="H active")
        assert row.get_attribute("title") == f"Byte offsets {start}–{start + 1}"
        row.focus()
        assert page.locator("#hex-viewer .byte-focus").evaluate_all(
            "bytes => bytes.map(b => Number(b.dataset.offset))"
        ) == [start, start + 1]


def test_standard_timing_sentinel_does_not_eat_256_by_60(display_page):
    screen, page = display_page, display_page.page
    block = bytearray(DISPLAY)
    block[50:52] = b"\x01\xc0"
    block[127] = -sum(block[:127]) & 255
    expert(screen)
    screen.upload(bytes(block))
    show_fields(screen)
    page.locator('#organizer [data-operation="set_standard_timings"]').first.click()
    rows = page.locator(".ew-dialog[open] .ew-data-row")
    assert rows.count() == 7
    assert rows.nth(6).locator('[data-field="h_active"]').input_value() == "256"
    rows.first.locator('[data-field="refresh_rate"]').fill("61")
    dlg = page.locator(".ew-dialog[open]")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.get_by_role("button", name="Keep as offline draft", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex.slice(100,104)") == "01c0"


def check_timing_hints(screen):
    limits = screen.client.get("/api/hw-limits").get_json()
    assert limits and isinstance(limits, dict)


def test_cta_and_displayid_timing_edits_keep_target_and_type(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    _open_did(page)
    page.locator("#organizer .ew-heading").get_by_role("button", name="Resolutions", exact=True).click()
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Edit wire fields")
    dlg = page.locator(".ew-dialog[open]")
    clock = dlg.locator('[data-field="pixel_clock_khz"]')
    assert clock.input_value() == "1332750"
    clock.fill("1332751")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-error:visible").wait_for()
    clock.fill("1332750")
    dlg.locator('[data-field="h_sync_positive"]').select_option("false")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-review:visible").wait_for()
    steps = screen.bodies("/api/modify")[-1]["modifications"]
    assert steps == [{"type": "set_displayid_timing", "extension": 3, "params": {
        "index": 0, "h_sync_positive": False,
    }}]
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    _open_cta(page)
    video = page.locator("#organizer .ew-record").filter(has_text="TV resolutions").first
    video.locator("summary").first.click()
    page.locator('#organizer [data-operation="add_video_mode"]').first.click()
    vdlg = page.locator(".ew-dialog[open]")
    vdlg.locator('[data-field="vic"] option[value="219"]').wait_for(state="attached")
    vdlg.locator('[data-field="vic"]').select_option("219")
    assert vdlg.locator('[data-field="native"]').is_disabled()
    vdlg.locator('[data-field="vic"]').select_option("16")
    assert vdlg.locator('[data-field="native"]').is_enabled()
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    assert not page.evaluate("EDIDWIZ.workspace.hasPending()")

    # The same clock in Type VII supports single-kHz edits. CVT permits quarter-MHz range limits.
    from edid_wizard import modifier as mod
    from edid_wizard.layout import EDID_HEADER, checksum_block
    from edid_wizard.parser import parse_edid

    base = bytearray(128)
    base[:10] = EDID_HEADER + bytes.fromhex("22 0d")
    base[18:21] = bytes([1, 4, 128])
    base[38:54] = bytes([1] * 16)
    doc = mod.add_extension(parse_edid(checksum_block(base)), "displayid-2")
    doc = mod.add_displayid_timing(
        doc, pixel_clock_khz=1332750, h_active=3840, h_blank=160, h_front_porch=8, h_sync_width=32,
        v_active=2160, v_blank=154, v_front_porch=3, v_sync_width=5,
    )
    doc = mod.set_display_range_limits(
        doc, create=True, min_v_rate_hz=24, max_v_rate_hz=144, min_h_rate_khz=15, max_h_rate_khz=510,
        max_pixel_clock_mhz=1340.25, timing_support=4, formula_data=bytes.fromhex("11 02 40 10 00 00 3c"),
    )
    screen.devices[ALT] = doc.raw
    page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    screen.read(ALT)
    apply_field(page, "displayid-0-pixel_clock_khz", "1332751")
    _open_did(page)
    page.locator("#organizer .ew-heading").get_by_role("button", name="Resolutions", exact=True).click()
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Edit wire fields")
    assert page.locator('.ew-dialog[open] [data-field="pixel_clock_khz"]').input_value() == "1332751"


def _download_original(screen, raw):
    page = screen.page
    before = page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    requests = [p for p, _ in screen.requests if p.startswith(("/api/read/", "/api/export", "/api/write"))]
    _open_menu_item(page, "#header-file-menu", "#save-original-btn")
    page.locator("#download-original").wait_for()
    assert hashlib.sha256(raw).hexdigest() in page.locator("#modal-body").inner_text()
    assert "excludes all browser edits" in page.locator("#modal-body").inner_text()
    with page.expect_download() as download:
        page.locator("#download-original").click()
    assert download.value.suggested_filename == "edid-original.bin"
    assert download.value.path().read_bytes() == raw
    assert before == page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    assert requests == [p for p, _ in screen.requests if p.startswith(("/api/read/", "/api/export", "/api/write"))]
    return download.value


def test_original_download_url_expires_without_affecting_saved_file(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    page.clock.install()
    download = _download_original(screen, DISPLAY)
    assert download.url.startswith("blob:" + browser_workspace.ORIGIN + "/")
    assert not page.locator('a[download][href^="blob:"]').count()

    # Probe the browser's blob store from a blank same-origin document served entirely in memory.
    probe = page.context.new_page()
    try:
        probe.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<!doctype html>"))
        probe.goto(browser_workspace.ORIGIN + "/blob-reader")
        read_blob = """async url => {
            try {return (await (await fetch(url)).arrayBuffer()).byteLength;}
            catch (error) {if (error.name === "TypeError") return null; throw error;}
        }"""
        assert probe.evaluate(read_blob, download.url) == len(DISPLAY)
        page.clock.fast_forward(31_000)
        assert probe.evaluate(read_blob, download.url) is None
    finally:
        probe.close()
    assert download.path().read_bytes() == DISPLAY
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert not screen.bodies("/api/export") and not screen.bodies("/api/write")


def _compare_file(page, data):
    _open_menu_item(page, "#header-file-menu", "#review-file-btn")
    page.locator("#review-file-input").wait_for()
    assert page.locator("#compare-file-btn").is_disabled()
    page.locator("#review-file-input").set_input_files({
        "name": "test-candidate.bin", "mimeType": "application/octet-stream", "buffer": data,
    })
    page.locator("#compare-file-btn").click()


def test_complete_file_review_keeps_display_draft_and_original(display_page, lg_g4):
    from edid_wizard import modifier

    screen, page = display_page, display_page.page
    candidate = modifier.set_base_features(lg_g4, gamma=2.3).raw
    screen.read()
    initial = page.evaluate("EDIDWIZ.workspace.snapshot().origin")
    _compare_file(page, DISPLAY)
    page.locator("#modal-body", has_text="No pending changes").wait_for()
    assert not page.locator("#diff-apply-btn").count()
    page.locator("#modal-close").click()

    _compare_file(page, candidate)
    page.locator("#diff-apply-btn").wait_for()
    assert PORT in page.locator("#modal-title").inner_text()
    details = page.locator("#modal-body").inner_text()
    assert "test-candidate.bin" in details and initial["original_sha256"] in details
    assert hashlib.sha256(candidate).hexdigest() in details and "changed byte" in details
    page.get_by_role("button", name="Cancel", exact=True).click()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert not page.evaluate("EDIDWIZ.workspace.hasEdits()")

    _compare_file(page, candidate)
    page.locator("#diff-apply-btn").click()
    page.locator("#drafts-btn", has_text="Saved copies (1)").wait_for(state="attached")
    packet = page.evaluate("EDIDWIZ.workspace.delivery()")
    assert packet["origin"] == initial and packet["original_hex"] == DISPLAY.hex()
    assert packet["edid_hex"] == candidate.hex() and packet["review_token"]
    _download_original(screen, DISPLAY)
    _open_menu_item(page, "#header-file-menu", "#review-file-btn")
    page.locator("#warning-text", has_text="Save your edits").wait_for()
    assert len(screen.bodies("/api/import")) == 3
    page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", ALT)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", PORT)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == candidate.hex()
    expert(screen)
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_role("button", name="Reset", exact=True).click()
    page.locator("#drafts-btn", has_text="Saved copies (0)").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert not screen.bodies("/api/write") and not screen.bodies("/api/persist")


def test_complete_file_draft_keeps_only_matching_extension_origins(display_page, lg_g4):
    from edid_wizard import modifier

    screen, page = display_page, display_page.page
    read_in_fields(screen)
    candidate = modifier.set_max_frl_rate(lg_g4, 6).raw
    _compare_file(page, candidate)
    page.locator("#diff-apply-btn", has_text="Keep as offline draft").click()
    page.locator("#drafts-btn", has_text="Saved copies (1)").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [None, None, 3]
    assert page.locator("#mod-write-btn").is_enabled()
    assert "Experimental" in page.locator("#mod-actions-reason").inner_text()
    _open_menu_item(page, "#header-file-menu", "#mod-export-btn")
    page.locator("#export-download").wait_for()
    assert page.locator("#export-download").is_disabled()
    page.locator("#mod-export-draft").check()
    with page.expect_download() as export:
        page.locator("#export-download").click()
    assert export.value.path().read_bytes() == candidate
    assert not screen.bodies("/api/write") and not screen.bodies("/api/persist")


@pytest.mark.parametrize("current", [None, compact()])
def test_complete_file_refuses_a_lost_or_changed_display(display_page, current):
    screen, page = display_page, display_page.page
    screen.upload()
    assert page.locator("#review-file-btn").is_hidden()
    screen.read()
    screen.devices[PORT] = current
    _compare_file(page, DISPLAY)
    page.locator("#warning-text", has_text="read the display again").wait_for()
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert page.locator("#review-file-btn").is_hidden()
    if page.locator("#modal-root[open]").count():
        page.keyboard.press("Escape")
        page.locator("#modal-root").wait_for(state="hidden")
    _download_original(screen, DISPLAY)
    assert not screen.bodies("/api/write")


def test_complete_file_cannot_discard_pending_edits_or_follow_a_new_source(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    screen.delay.add("/api/import")
    with page.expect_request("**/api/import"):
        _compare_file(page, compact())
    page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", ALT)
    with page.expect_response("**/api/import"):
        screen.release()
    assert page.locator("#modal-root").is_hidden()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") == ALT
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    apply_field(page, "gamma", "2.4")
    _open_menu_item(page, "#header-file-menu", "#review-file-btn")
    page.locator("#warning-text", has_text="Save your edits").wait_for()
    assert not page.locator("#review-file-input").count()
    assert not screen.bodies("/api/write")


def test_save_original_excludes_pending_and_applied_edits(display_page):
    screen, page = display_page, display_page.page
    assert page.locator("#save-original-btn").is_hidden()
    read_in_fields(screen)
    apply_field(page, "gamma", "2.30")
    dlg, sel = _open_field_dialog(page, "gamma")
    dlg.locator(sel).fill("2.40")
    if page.locator("#workspace-tooltip").is_visible():
        page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") != DISPLAY.hex()
    screen.devices[PORT] = None
    _download_original(screen, DISPLAY)


def test_save_original_preserves_a_damaged_read_without_export_approval(display_page):
    screen, page = display_page, display_page.page
    damaged = DISPLAY[:-1] + bytes([DISPLAY[-1] ^ 1])
    screen.devices[PORT] = damaged
    page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    screen.read()
    assert not page.evaluate("EDIDWIZ.workspace.snapshot().data.review.can_draft")
    _download_original(screen, damaged)
    assert not page.evaluate("EDIDWIZ.workspace.snapshot().data.review.can_activate")
    assert not screen.bodies("/api/write")


def test_save_original_cancel_and_offline_file(display_page):
    screen, page = display_page, display_page.page
    screen.upload()
    events = []
    page.on("download", events.append)
    _open_menu_item(page, "#header-file-menu", "#save-original-btn")
    page.get_by_role("button", name="Cancel", exact=True).click()
    _download_original(screen, DISPLAY)
    assert len(events) == 1


def test_default_dat_export_cancel_and_source_change_leave_no_stale_extension_choices(display_page):
    from tests.test_cru_interchange_parity import _edid

    screen, page = display_page, display_page.page
    original = _edid(_cta("e2 78 02"), _cta("41 04"), count=1)
    screen.devices[PORT] = original
    screen.devices[ALT] = compact()
    page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    read_in_fields(screen)
    assert "HF-EEODB) changes the count from 1 to 2" in page.locator("#document-fields").inner_text()

    def select_default():
        _open_menu_item(page, "#header-file-menu", "#mod-export-btn")
        page.locator("#mod-export-format").select_option("dat")
        page.locator("details.export-cru-details > summary").click()
        assert not page.locator("#mod-export-default-1").count()
        box = page.locator("#mod-export-default-2")
        assert not box.is_checked()
        box.check()

    select_default()
    page.locator("#modal-footer").get_by_text("Cancel").click()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == original.hex()
    assert not screen.bodies("/api/export")
    select_default()
    page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", ALT)
    page.locator("#export-download").click()
    page.locator("#modal-root").wait_for(state="hidden")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == compact().hex()
    assert not screen.bodies("/api/export") and not screen.bodies("/api/write")


def test_save_original_cannot_follow_a_different_source(display_page):
    screen, page = display_page, display_page.page
    screen.read()
    events = []
    page.on("download", events.append)
    _open_menu_item(page, "#header-file-menu", "#save-original-btn")
    page.locator("#download-original").wait_for()
    screen.devices[ALT] = compact()
    page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", ALT)
    page.locator("#download-original").click()
    page.locator("#modal-root").wait_for(state="hidden")
    assert page.locator("#workspace-source").inner_text() == ALT
    _download_original(screen, screen.devices[ALT])
    assert len(events) == 1


def test_default_dat_export_previews_blank_and_omitted_blocks_without_changing_editor(display_page):
    _check_default_export_preview(display_page, "dat")


@pytest.mark.parametrize("encoding", ["txt", "csv"])
def test_default_text_export_previews_blank_and_omitted_blocks_without_changing_editor(display_page, encoding):
    _check_default_export_preview(display_page, encoding)


def _check_default_export_preview(display_page, encoding):
    from tests.test_cru_interchange_parity import _edid
    from tests.test_organizer_browser import _check_and_apply, control, current, set_field, start, view
    from tests.test_web_delivery import _default_export_bytes

    original = _edid(_cta("41 10"), _cta("41 04"), _cta("41 01"))
    edited = _edid(_cta("41 10"), _cta("41 13"), _cta("41 01"))
    page = start(display_page, original)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").nth(1).click()
    page.locator("#organizer summary", has_text="resolutions").last.click()
    control(page, "set_video_mode").first.click()
    set_field(page, "vic", 19)
    _check_and_apply(page, original, edited)

    _open_menu_item(page, "#header-file-menu", "#mod-export-btn")
    fmt = page.locator("#mod-export-format")
    fmt.wait_for()
    privacy = page.locator("#modal-body").get_by_text("It may contain a serial number")
    assert privacy.is_visible()
    page.locator("details.export-cru-details > summary").click()
    panel = page.locator("#mod-export-defaults")
    assert panel.is_hidden()
    fmt.select_option(encoding)
    assert panel.is_visible() and panel.locator("input").count() == 2
    first = panel.locator("#mod-export-default-1")
    last = panel.locator("#mod-export-default-3")
    assert not first.is_checked() and not last.is_checked()
    first.check()
    fmt.select_option("csv" if encoding != "csv" else "txt")
    assert panel.is_visible() and not first.is_checked()
    first.check()
    for absent in ("bin", "hex"):
        fmt.select_option(absent)
        assert panel.is_hidden()
    fmt.select_option("inf")
    assert panel.is_visible()
    first.check()
    assert "Block 1 will be omitted." in panel.get_by_role("status").inner_text()
    assert "128 zero bytes" not in panel.get_by_role("status").inner_text()
    fmt.select_option(encoding)
    assert not first.is_checked()
    last.check()
    page.locator("#mod-export-draft").check()
    assert panel.is_hidden() and privacy.is_visible()
    page.locator("#mod-export-draft").uncheck()
    assert not last.is_checked()
    first.check()
    last.check()
    status = panel.get_by_role("status").inner_text()
    assert "Block 1 will be blank." in status and "Block 3 will be omitted." in status
    assert "128 zero bytes" in status and f"partial {encoding.upper()} file" in status
    assert "Resolve defaults" in status and privacy.is_visible()
    assert "Windows driver" in status and "may rewrite" in status and "complete EDID" in status
    digest = page.locator("#modal-body .workspace-digest")
    edited_hash = hashlib.sha256(edited).hexdigest()
    assert f"{len(edited)} bytes" in digest.all_text_contents()
    assert edited_hash in digest.all_text_contents()
    assert not display_page.bodies("/api/export")
    with page.expect_download() as download:
        page.locator("#export-download").click()
    assert download.value.suggested_filename == f"edid-cru-defaults.{encoding}"
    partial = edited[:128] + bytes(128) + edited[256:384]
    saved = download.value.path().read_bytes()
    assert saved == _default_export_bytes(partial, encoding)
    assert hashlib.sha256(saved).hexdigest() not in digest.all_text_contents()
    sent, = display_page.bodies("/api/export")
    assert sent["default_extensions"] == [1, 3] and sent["format"] == encoding and sent["draft"] is False
    assert sent["original_hex"] == original.hex() and sent["edid_hex"] == edited.hex() and sent["review_token"]

    _open_menu_item(page, "#header-file-menu", "#mod-export-btn")
    fmt.select_option(encoding)
    assert f"{len(edited)} bytes" in digest.all_text_contents()
    assert edited_hash in digest.all_text_contents()
    with page.expect_download() as complete:
        page.locator("#export-download").click()
    assert complete.value.suggested_filename == f"edid-modified.{encoding}"
    assert complete.value.path().read_bytes() == _default_export_bytes(edited, encoding)
    assert "default_extensions" not in display_page.bodies("/api/export")[-1]
    assert current(page) == edited and not display_page.bodies("/api/write")


def test_export_requires_review_of_pending_edits_and_an_exact_download(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    apply_field(page, "model-code", "1234")
    _open_menu_item(page, "#header-file-menu", "#mod-export-btn")
    selector = page.locator("#mod-export-format")
    selector.wait_for()
    assert selector.locator("option").evaluate_all("opts => opts.map(o => o.value)") == [
        "bin", "dat", "txt", "csv", "inf", "hex",
    ]
    selector.select_option("dat")
    assert not page.locator("#mod-export-defaults").count()  # Model code changed the identity.
    selector.select_option("bin")
    assert not screen.bodies("/api/export")
    with page.expect_download() as download:
        page.locator("#export-download").click()
    saved = download.value.path().read_bytes()
    assert download.value.suggested_filename == "edid-modified.bin"
    assert int.from_bytes(saved[10:12], "little") == 1234
    assert saved.hex() == screen.bodies("/api/export")[0]["edid_hex"]
    assert screen.bodies("/api/export")[0]["review_token"]
    assert screen.bodies("/api/export")[0]["draft"] is False
    assert not screen.bodies("/api/write")


def test_explicit_draft_only_and_no_write_when_exceeding_source(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    dlg = _open_forum_dialog(page)
    dlg.locator('[data-field="dsc_max_chunk_kb"]').fill("32")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.get_by_role("button", name="Keep as offline draft", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    _open_menu_item(page, "#header-file-menu", "#mod-export-btn")
    page.locator("#export-download").wait_for()
    assert page.locator("#export-download").is_disabled()
    page.locator("#mod-export-draft").check()
    page.locator("#mod-export-format").select_option("dat")
    assert not page.locator("#mod-export-defaults").count()
    page.locator("#mod-export-format").select_option("bin")
    assert page.locator("#modal-body").get_by_text("It may contain a serial number").is_visible()
    assert page.locator("#export-download").is_enabled()
    with page.expect_download() as download:
        page.locator("#export-download").click()
    assert screen.bodies("/api/export")[0]["draft"] is True
    assert download.value.suggested_filename == "edid-draft.bin"
    assert download.value.path().read_bytes().hex() == screen.bodies("/api/export")[0]["edid_hex"]
    assert page.locator("#mod-write-btn").is_enabled()
    assert "Experimental" in page.locator("#mod-actions-reason").inner_text()
    assert not screen.bodies("/api/write")


def review_trial(screen):
    page = screen.page
    read_in_fields(screen)
    apply_field(page, "gamma", "2.30")
    page.locator("#mod-write-btn").click()
    page.locator("#trial-timeout").wait_for()


@pytest.mark.parametrize(("decision", "outcome"), [("keep", "kept"), ("undo", "restored")])
def test_live_trial_only_writes_on_explicit_start_and_decides_by_id(display_page, decision, outcome):
    screen, page = display_page, display_page.page
    review_trial(screen)
    warning = page.locator("#modal-body .workspace-message").first.inner_text()
    assert "one mode scan" in warning and "without another scan" in warning
    review = page.locator("#modal-body .workspace-review")
    edited = bytes.fromhex(page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex"))
    assert hashlib.sha256(edited).hexdigest() in review.locator(".workspace-digest").all_text_contents()
    inherited = review.locator("details", has_text="Warnings from the original")
    assert not inherited.evaluate("el => el.open")
    inherited.locator("summary").click()
    assert "horizontal rates span" in inherited.inner_text()
    assert not screen.bodies("/api/write")
    page.locator("#trial-timeout").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Escape")
    page.locator("#modal-root").wait_for(state="hidden")
    assert not screen.bodies("/api/write")
    page.locator("#mod-write-btn").click()
    page.locator("#trial-timeout").fill("18")
    page.locator("#start-display-trial").click()
    page.locator("#trial-dialog[open]").wait_for()
    writes = screen.bodies("/api/write")
    assert len(writes) == 1
    assert writes[0]["connector"] == writes[0]["origin"]["connector"] == PORT
    assert writes[0]["timeout_seconds"] == 18 and writes[0]["confirm"] is True
    assert writes[0]["review_token"] and writes[0]["edid_hex"][46:48] == "82"
    assert writes[0]["original_hex"] == DISPLAY.hex()
    page.keyboard.press("Escape")
    page.locator("#trial-dialog").wait_for(state="hidden")
    assert not screen.bodies("/api/trial")
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    page.locator("#trial-status-btn").click()
    page.locator("#trial-dialog [data-decision=" + decision + "]").click()
    result = page.locator("#trial-dialog [role=status]", has_text=outcome)
    result.wait_for()
    expected = "Linux reported the requested EDID" if decision == "keep" else "Check the picture"
    assert expected in result.inner_text()
    assert screen.bodies("/api/trial") == [{"trial_id": "sandbox-trial", "decision": decision}]
    assert page.locator("#trial-dialog [data-decision=keep]").is_hidden()
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")


def test_f8_undo_uses_only_the_current_pending_trial_after_closing_the_dialog(display_page):
    screen, page = display_page, display_page.page
    review_trial(screen)
    assert "F8" in page.locator("#modal-body").inner_text()
    page.keyboard.press("F8")
    assert not screen.bodies("/api/write") and not screen.bodies("/api/trial")
    page.locator("#start-display-trial").click()
    panel = page.locator("#trial-dialog[open]")
    panel.locator('[data-decision=undo][aria-keyshortcuts="F8"]').wait_for()
    assert "F8" in panel.locator("[role=status]").inner_text()
    page.keyboard.press("Shift+F8")
    page.evaluate('document.dispatchEvent(new KeyboardEvent("keydown", {key: "F8"}))')
    assert not screen.bodies("/api/trial")
    page.keyboard.press("Escape")
    panel.wait_for(state="hidden")
    page.keyboard.press("F8")
    panel.locator("[role=status]", has_text="restored").wait_for()
    assert not panel.locator("[aria-keyshortcuts=F8]").count()
    page.keyboard.press("F8")
    assert screen.bodies("/api/trial") == [{"trial_id": "sandbox-trial", "decision": "undo", "shortcut": "F8"}]
    assert not screen.bodies("/api/trial/recovery")


def test_f8_never_guesses_between_trials_or_changes_kept_history(display_page):
    screen, page = display_page, display_page.page
    review_trial(screen)
    page.locator("#start-display-trial").click()
    panel = page.locator("#trial-dialog[open]")
    pending = panel.locator("[data-decision=undo]:enabled")
    pending.wait_for()
    first = screen.trials[0]
    other = dict(first, connector=ALT, trial_id="other-trial")
    screen.trials.append(other)
    page.reload()
    pending.nth(1).wait_for()
    assert not panel.locator("[aria-keyshortcuts=F8]").count()
    page.keyboard.press("F8")
    assert not screen.bodies("/api/trial")
    first.update(state="kept", pending_confirmation=False, seconds_remaining=0)
    other.update(apply_verified=False)
    panel.locator('[data-decision=undo][aria-keyshortcuts="F8"]').wait_for()
    page.keyboard.press("F8")
    panel.locator("[role=status]", has_text="restored").wait_for()
    page.keyboard.press("F8")
    assert screen.bodies("/api/trial") == [{"trial_id": "other-trial", "decision": "undo", "shortcut": "F8"}]
    assert first["state"] == "kept" and not screen.bodies("/api/trial/recovery")


def test_reload_recovers_pending_trial_and_waits_for_actual_outcome(display_page):
    screen, page = display_page, display_page.page
    review_trial(screen)
    page.locator("#start-display-trial").click()
    page.locator("#trial-dialog[open]").wait_for()
    screen.trials[0]["apply_verified"] = False
    page.reload()
    page.locator("#trial-dialog[open]").wait_for()
    assert page.locator("#trial-dialog [data-decision=keep]").is_disabled()
    assert page.locator("#trial-dialog [data-decision=undo]").is_enabled()
    screen.trials[0].update(state="reverted", pending_confirmation=False, seconds_remaining=0)
    page.locator("#trial-dialog [role=status]", has_text="restored").wait_for()
    assert len(screen.bodies("/api/write")) == 1
    assert not screen.bodies("/api/trial")


def _reported_failure(screen, path, control, surface):
    page = screen.page
    if surface == "dialog":
        page.locator(control).click()
        page.get_by_role("alertdialog").wait_for()
        assert not page.locator("#diff-apply-btn").count()
        text = page.locator("#modal-body").text_content()
        page.keyboard.press("Escape")
        page.locator("#modal-root").wait_for(state="hidden")
        return text

    screen.delay.add(path)
    with page.expect_request("**" + path):
        page.locator(control).click()
    _open_menu_item(page, "#header-more-menu", "#settings-btn")
    page.locator("#modal-root[open] #modal-title", has_text="Display settings").wait_for()
    with page.expect_response("**" + path):
        screen.release()
    warning = page.locator("#warning-text")
    page.locator("#warning-text", has_text=screen.failures[path][1]["error"]).wait_for(state="attached")
    assert page.locator("#modal-title").inner_text() == "Display settings"
    if surface == "save":
        page.locator("#modal-root").get_by_label("Highlight bytes").uncheck()
        page.locator("#modal-footer").get_by_text("Save").click()
        page.locator("#status-text", has_text="Display settings saved.").wait_for()
        assert not page.evaluate("JSON.parse(localStorage.getItem('edid-wizard-display-prefs')).highlight")
    else:
        page.keyboard.press("Escape")
    page.locator("#modal-root").wait_for(state="hidden")
    warning.wait_for()
    text = warning.text_content()
    assert warning.get_attribute("title") == text
    return text


@pytest.mark.parametrize("surface", ["dialog", "cancel", "save"])
@pytest.mark.parametrize("rollback", [False, True], ids=["permission", "rollback"])
def test_trial_failure_is_reported_once_no_fallback_execution(display_page, surface, rollback):
    screen, page = display_page, display_page.page
    review_trial(screen)
    before = page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    if rollback:
        screen.failures["/api/write"] = 500, {
            "error": "Activation could not be reversed.", "rollback_failed": True,
            "backup_path": "/simulated/backup.bin",
        }
    else:
        screen.failures["/api/write"] = 403, {
            "error": "Permission denied", "needs_sudo": True, "command": "untrusted command",
        }
    text = _reported_failure(screen, "/api/write", "#start-display-trial", surface)
    if rollback:
        assert "Activation could not be reversed." in text
        assert "Check the reported display state before attempting another change." in text
        assert "Recovery backup: /simulated/backup.bin" in text
    else:
        assert "Permission denied" in text and "Administrator access is needed" in text
        assert "untrusted command" not in text
        assert "Export a reviewed file first," in text and "preview command with sudo" in text
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == before
    assert screen.devices[PORT] == DISPLAY and not screen.trials
    assert len(screen.bodies("/api/write")) == 1
    assert not screen.bodies("/api/persist")
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    if surface == "save":
        page.locator("#connector-select").select_option(ALT)
        warning = page.locator("#warning-text")
        assert "selected connector changed" in warning.text_content() and text not in warning.text_content()
        assert page.locator("#status-text").text_content() == ""
        _open_menu_item(page, "#header-more-menu", "#record-btn")
        assert warning.text_content() == "" and warning.get_attribute("title") == ""
        assert "Recording actions" in page.locator("#status-text").text_content()
        _open_menu_item(page, "#header-more-menu", "#record-btn")


def test_trial_result_is_bound_to_its_initiating_document(display_page):
    screen, page = display_page, display_page.page
    review_trial(screen)
    screen.delay.add("/api/write")
    with page.expect_request("**/api/write"):
        page.locator("#start-display-trial").click()
    page.evaluate("async name => { await EDIDWIZ.workspace.loadConnector(name); }", ALT)
    with page.expect_response("**/api/write"):
        screen.release()
    page.locator("#trial-dialog[open]").wait_for()
    assert page.locator("#trial-dialog h3").inner_text() == PORT
    assert page.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") == ALT
    page.locator("#trial-dialog [data-decision=undo]").click()
    page.locator("#trial-dialog [role=status]", has_text="restored").wait_for()
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert len(screen.bodies("/api/write")) == 1


def _download_recording(page):
    with page.expect_download() as download:
        _open_menu_item(page, "#header-more-menu", "#record-download-btn")
    assert download.value.suggested_filename == "edid-actions.json"
    return download.value.path().read_text(encoding="utf-8")


def test_recorder_retains_only_failure_kind_and_time(display_page):
    screen, page = display_page, display_page.page

    def browser_errors():
        # Deliver browser notifications without leaving the test with an uncaught rejection.
        page.evaluate("""edid => {
            const error = new Error("private-message-" + edid);
            const reason = {edid_hex: edid, backup_path: "/simulated/private.bin", token: "private-token"};
            window.dispatchEvent(new ErrorEvent("error", {
                message: error.message, filename: "private-filename.js", error,
            }));
            const promise = Promise.reject(reason);
            promise.catch(() => {});
            window.dispatchEvent(new PromiseRejectionEvent("unhandledrejection", {promise, reason}));
        }""", DISPLAY.hex())

    browser_errors()
    _open_menu_item(page, "#header-more-menu", "#record-btn")
    screen.read()
    browser_errors()
    _open_menu_item(page, "#header-more-menu", "#record-btn")
    browser_errors()
    raw = _download_recording(page)
    log = json.loads(raw)
    events = log["events"]
    assert log["version"] == 1 and log["dropped"] == 0
    assert (events[0]["kind"], events[-1]["kind"]) == ("start", "stop")
    assert any(row.get("route") == "read" for row in events)
    failures = [row for row in events if row["kind"] in ("error", "promise_error")]
    assert [row["kind"] for row in failures] == ["error", "promise_error"]
    assert all(set(row) == {"elapsed_ms", "kind"} and row["elapsed_ms"] >= 0 for row in failures)
    storage = page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    for private in ("private-", "/simulated/", "edid_hex", "backup_path", DISPLAY.hex()[:40], PORT):
        assert private not in raw
    assert "private-" not in storage and "promise_error" not in storage
    assert not screen.bodies("/api/_trace")


def test_local_recorder_is_bounded_opt_in_and_does_not_collect_content(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    _open_menu_item(page, "#header-more-menu", "#record-btn")
    assert page.locator("#record-btn").get_attribute("aria-pressed") == "true"
    page.evaluate("""() => {
        const field = document.querySelector("#connector-select");
        for (let i = 0; i < 650; i++) field.dispatchEvent(new Event("change", {bubbles:true}));
    }""")
    dlg, sel = _open_field_dialog(page, "model-code")
    dlg.locator(sel).fill("64493")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    _open_menu_item(page, "#header-more-menu", "#record-btn")
    text = _download_recording(page)
    log = json.loads(text)
    assert len(log["events"]) == 500 and log["dropped"] >= 150
    assert log["events"][-1]["kind"] == "stop"
    assert any(event.get("route") == "modify" for event in log["events"])
    for secret in ("64493", DISPLAY.hex()[:40], PORT, "token", "edid_hex"):
        assert secret not in text
    assert not screen.bodies("/api/_trace")
    assert DISPLAY.hex()[:40] not in page.evaluate("JSON.stringify(localStorage)")


def test_keyboard_disclosure_tooltip_and_display_settings(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    summary = page.locator('#organizer details[data-sec="descriptors"] > summary')
    summary.focus()
    page.keyboard.press("Space")
    assert summary.evaluate("el => el.parentElement.open")
    page.keyboard.press("Enter")
    assert not summary.evaluate("el => el.parentElement.open")
    dlg, sel = _open_field_dialog(page, "model-code")
    control = dlg.locator(sel)
    control.scroll_into_view_if_needed()
    control.blur()
    control.focus()
    tip = page.locator("#workspace-tooltip")
    tip.wait_for()
    assert "workspace-tooltip" in control.get_attribute("aria-describedby")
    page.keyboard.press("Escape")
    tip.wait_for(state="hidden")
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    _open_menu_item(page, "#header-more-menu", "#settings-btn")
    page.locator("#modal-root").get_by_label("Highlight bytes").uncheck()
    page.locator("#modal-root").get_by_label("Initially collapse").check()
    page.locator("#modal-footer").get_by_text("Save").click()
    page.locator("#modal-root").wait_for(state="hidden")
    page.locator("#status-text", has_text="Display settings saved.").wait_for(state="attached")
    page.locator('#document-fields tr[data-start="10"]').focus()
    assert page.locator("#hex-viewer .byte-focus").count() == 0
    saved = json.loads(page.evaluate("localStorage.getItem('edid-wizard-display-prefs')"))
    assert saved["collapse"] is True and saved["highlight"] is False


def test_rejected_api_paths_and_missing_csrf_make_no_request(display_page):
    screen, page = display_page, display_page.page
    before = len(screen.requests)
    page.evaluate("""() => document.querySelector('meta[name="csrf-token"]').remove()""")
    for target in ("/api/write", "/api/parse?token=abc", "/static/app.js", "https://invalid.invalid/api/modify"):
        assert page.evaluate("""url => EDIDWIZ.workspace.request(url, {method: "POST", body: "{}"})
            .then(() => false, () => true)""", target)
    assert len(screen.requests) == before


def test_dynamic_cta_and_base_controls_keep_distinct_targets_and_accessible_labels(display_page):
    screen, page = display_page, display_page.page
    expert(screen)
    screen.upload(browser_workspace.display_with_cta_timing())
    show_fields(screen)
    assert page.locator('#organizer [data-operation="program_timing"]').count() >= 1
    _open_cta(page)
    page.locator("#organizer .ew-heading").get_by_role("button", name="Resolutions", exact=True).click()
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Edit wire fields")
    dlg = page.locator(".ew-dialog[open]")
    dlg.locator('[data-field="pixel_clock_khz"]').fill("297000")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-review:visible").wait_for()
    assert screen.bodies("/api/modify")[-1]["modifications"] == [{
        "type": "set_detailed_timing", "params": {"index": 0, "target": "cta", "pixel_clock_khz": 297000},
        "extension": 1,
    }]


@pytest.mark.parametrize("surface", ["dialog", "cancel", "save"])
def test_transactional_edit_failure_announces_discarded_operations_and_keeps_inputs(display_page, surface):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    dlg = _open_forum_dialog(page)
    dlg.locator('[data-field="max_frl_rate"]').select_option("6")
    dlg.locator('[data-field="vrr_min_hz"]').fill("42")
    screen.failures["/api/modify"] = (400, {
        "error": "Operation 2: out of range. No changes were committed.",
        "committed": False, "applied_before_error": ["set_vrr_range"],
    })
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    err = dlg.locator(".ew-error:visible")
    err.wait_for()
    text = err.inner_text()
    assert "Operation 2: out of range. No changes were committed." in text
    assert dlg.locator('[data-field="max_frl_rate"]').input_value() == "6"
    assert dlg.locator('[data-field="vrr_min_hz"]').input_value() == "42"
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert len(screen.bodies("/api/modify")) == 1
    assert not screen.bodies("/api/write")


@pytest.mark.parametrize("depth", [0, 2, 7])
def test_digital_depth_field_distinguishes_undefined_and_reserved_codes(display_page, depth):
    screen, page = display_page, display_page.page
    block = bytearray(compact(gamma=120))
    block[19:21] = bytes([4, 0x81 | depth << 4])
    block[127] = -sum(block[:127]) & 255
    expert(screen)
    screen.upload(bytes(block))
    show_fields(screen)
    page.locator('#organizer [data-operation="set_base_features"]').click()
    field = page.locator('.ew-dialog[open] [data-field="digital_bit_depth"]')
    assert field.locator('option[value="7"]').is_disabled()
    assert not screen.bodies("/api/modify")


def test_standard_fields_do_not_drop_unreadable_pairs(display_page):
    screen, page = display_page, display_page.page
    raw = bytearray(compact(gamma=120))
    raw[38:42] = bytes.fromhex("00 12 81 c0")
    raw[127] = -sum(raw[:127]) & 255
    expert(screen)
    screen.upload(bytes(raw))
    show_fields(screen)
    assert "Repair byte 38" in page.locator("#organizer").inner_text()
    assert page.locator('#organizer [data-operation="set_base_features"]').is_enabled()
    assert not screen.bodies("/api/modify")


def test_early_gamma_requires_a_number_in_fields(display_page):
    screen, page = display_page, display_page.page
    block = bytearray(compact(gamma=80))
    block[19:21] = b"\x02\x80"
    block[127] = -sum(block[:127]) & 255
    expert(screen)
    screen.upload(bytes(block))
    dlg, sel = _open_field_dialog(page, "gamma")
    gamma = dlg.locator(sel)
    assert gamma.get_attribute("placeholder") == "Current 1.8"
    gamma.fill("")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-error:visible").wait_for()
    assert not screen.bodies("/api/modify")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == block.hex()


def test_native_picker_and_preview_controls_work_from_keyboard(display_page):
    screen, page = display_page, display_page.page
    expert(screen)
    page.locator("#header-file-menu > summary").click()
    page.locator("#file-label").focus()
    with page.expect_file_chooser() as choice:
        page.keyboard.press("Space")
    choice.value.set_files({"name": "offline.bin", "mimeType": "application/octet-stream", "buffer": compact()})
    page.locator("#workspace-source", has_text="Offline file").wait_for(state="attached")
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    show_fields(screen)
    base = page.locator("#document-fields summary", has_text="Base block")
    base.focus()
    page.keyboard.press("Enter")
    assert base.evaluate("el => !el.parentElement.open")
    page.keyboard.press("Space")
    assert base.evaluate("el => el.parentElement.open")
    apply_field(page, "gamma", "2.34")
    assert screen.bodies("/api/modify")[0]["modifications"][0]["params"] == {"gamma": 2.34}
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") != compact().hex()
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset", exact=True).click()
    page.locator("#mod-reset-btn:disabled").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == compact().hex()


@pytest.mark.parametrize("separate", [False, True], ids=["joint", "separate"])
def test_hdr_minimum_uses_encoded_peak_for_joint_and_separate_edits(display_page, separate):
    screen, page = display_page, display_page.page
    original = _declaration_source(_cta("41 10 e3 06 05 01"))
    expert(screen)
    screen.upload(original)
    if separate:
        apply_field(page, "hdr-max-lum", "50")
        before = _declaration_source(_cta("41 10 e4 06 05 01 01"))
    else:
        before = original

    dlg, min_sel = _open_field_dialog(page, "hdr-min-lum")
    if not separate:
        dlg.locator('[data-field="max_luminance_cd_m2"]').fill("50")
    # Peak code 1 is about 51.095 cd/m². Its 1% limit lies between these two inputs.
    dlg.locator(min_sel).fill("0.511")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-error:visible").wait_for()
    assert len(screen.bodies("/api/modify")) == (1 if separate else 0)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == before.hex()

    dlg.locator(min_sel).fill("0.51")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.get_by_role("button", name="Apply changes", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    params = {"record_index": 1, "min_luminance_cd_m2": 0.51}
    if not separate:
        params["max_luminance_cd_m2"] = 50
    assert screen.bodies("/api/modify")[-1]["modifications"] == [
        {"type": "set_hdr_static", "extension": 1, "params": params},
    ]
    expected = _declaration_source(_cta("41 10 e6 06 05 01 01 00 ff"))
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == expected.hex()
    assert not screen.bodies("/api/write") and not screen.bodies("/api/persist")


def test_hidden_disclosures_and_luminance_boundaries(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    _open_cta(page)
    video = page.locator("#organizer .ew-record").filter(has_text="TV resolutions").first
    summary = video.locator("summary").first
    summary.click()
    assert page.locator('#organizer [data-operation="add_video_mode"]').first.is_visible()
    page.locator('#organizer [data-operation="set_hdr_static"]').first.click()
    dlg = page.locator(".ew-dialog[open]")
    dlg.locator('[data-field="max_luminance_cd_m2"]').fill("500")
    dlg.locator('[data-field="max_frame_avg_luminance_cd_m2"]').fill("180")
    for value in ("0", "6"):
        dlg.locator('[data-field="min_luminance_cd_m2"]').fill(value)
        dlg.get_by_role("button", name="Review changes", exact=True).click()
        dlg.locator(".ew-error:visible").wait_for()
        assert not screen.bodies("/api/modify")
    dlg.locator('[data-field="min_luminance_cd_m2"]').fill("0.002")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    # The shipped display has one byte free and needs three more for luminance.
    dlg.locator(".ew-error:visible", has_text="Not enough space").wait_for()
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert not screen.bodies("/api/write")
    assert screen.bodies("/api/modify")[0]["modifications"][0]["params"] == {
        "record_index": 7,
        "max_luminance_cd_m2": 500, "max_frame_avg_luminance_cd_m2": 180, "min_luminance_cd_m2": 0.002,
    }
    dlg, sel = _open_field_dialog(page, "gamma")
    dlg.locator(sel).fill("2.3")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-review:visible").wait_for()
    details = dlg.locator(".diff-byte-dump summary").first
    details.focus()
    page.keyboard.press("Enter")
    assert dlg.locator(".diff-byte-dump pre").first.is_visible()
    assert "→" in dlg.locator(".diff-byte-dump pre").first.inner_text()
    assert not dlg.locator(".diff-byte-dump [style]").count()
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()


def test_history_is_bounded_scoped_and_native_modal_makes_other_regions_inert(display_page):
    screen, page = display_page, display_page.page
    read_in_fields(screen)
    page.evaluate("""async () => {
        const w = EDIDWIZ.workspace;
        for (let i = 1; i <= 11; i++) {
            await w.commit(await w.prepare([{type:"set_model_code", params:{model_code:i}}]));
        }
    }""")
    _open_menu_item(page, "#header-more-menu", "#history-btn")
    page.locator("#history-drawer[open]").wait_for()
    assert page.locator("#history-drawer article").count() == 10
    assert "Updated model code" in page.locator("#history-drawer article h3").first.inner_text()
    assert page.locator("#history-drawer").evaluate('el => el.matches(":modal")')
    page.evaluate("document.getElementById('mod-preview-btn').focus()")
    assert page.evaluate("document.activeElement.closest('#history-drawer') !== null")
    page.locator("#history-drawer article").first.get_by_text("Remove", exact=True).click()
    assert page.locator("#history-drawer article").count() == 9
    page.keyboard.press("Escape")
    page.locator("#history-drawer").wait_for(state="hidden")
    page.evaluate("async name => { await EDIDWIZ.workspace.loadConnector(name); }", ALT)
    _open_menu_item(page, "#header-more-menu", "#history-btn")
    page.locator("#history-drawer[open]").wait_for()
    assert not page.locator("#history-drawer article").count()
    page.reload()
    screen.read()
    _open_menu_item(page, "#header-more-menu", "#history-btn")
    assert page.locator("#history-drawer[open] .mod-empty").count() == 1


def _open_audio_form(screen):
    original = browser_workspace.display_with_cta_timing()
    page = screen.page
    expert(screen)
    screen.upload(original)
    _open_cta(page)
    browser_workspace.select_option_matching(page.get_by_label("CTA controls…", exact=True), "Add audio format")
    page.locator(".ew-dialog[open]").wait_for()
    return original, page


def _apply_audio_form(screen, original, params, descriptor, *, remove_timing=False):
    """Check both the reviewed operations and every applied byte, including the displaced DTD."""
    page = screen.page
    plan = [{"type": "add_audio_format", "extension": 1, "params": params}]
    expected = bytearray(original)
    if remove_timing:
        timings = ["640x480@60", "800x600@60", "1024x768@60"]
        plan.insert(0, {"type": "set_established_timings", "params": {"timings": timings}})
        expected[35] &= 0x7F
        expected[127] = -sum(expected[:127]) & 255
    assert original[128:132] == bytes.fromhex("02 03 04 00")
    expected[136:255] = original[132:251]
    expected[130:136] = bytes.fromhex("08 40 23 " + descriptor)
    expected[255] = -sum(expected[128:255]) & 255
    dlg = page.locator(".ew-dialog[open]")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-review:visible").wait_for()
    assert [row["modifications"] for row in screen.bodies("/api/modify")] == [plan]
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == original.hex()
    dlg.get_by_role("button", name="Apply changes", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == expected.hex()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().original_hex") == original.hex()
    assert not any(path.startswith(("/api/write", "/api/persist", "/api/trial/")) for path, _ in screen.requests)


def test_lpcm_validation_and_established_list_survive_one_review(display_page):
    original, page = _open_audio_form(display_page)
    dlg = page.locator(".ew-dialog[open]")
    dlg.locator('[data-field="format_code"]').select_option("1")
    dlg.locator('[data-field="channels"]').fill("2")
    dlg.locator('[data-field="sample_rates_khz"]').fill("")
    dlg.locator('[data-field="bit_depths"]').fill("16, 24")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-error:visible").wait_for()
    assert not display_page.bodies("/api/modify")
    dlg.locator('[data-field="sample_rates_khz"]').fill("44.1, 48, 96")
    dlg.locator('[data-field="bit_depths"]').fill("")
    dlg.get_by_role("button", name="Review changes", exact=True).click()
    dlg.locator(".ew-error:visible").wait_for()
    assert not display_page.bodies("/api/modify")
    dlg.locator('[data-field="bit_depths"]').fill("16, 24")
    params = {"format_code": 1, "channels": 2, "sample_rates_khz": [44.1, 48, 96], "bit_depths": [16, 24]}
    _apply_audio_form(display_page, original, params, "09 16 05")


@pytest.mark.parametrize(
    ("code", "details", "descriptor"),
    [
        (2, {"channels": 6, "max_bitrate_kbps": 640}, "15 06 50"),
        (14, {"channels": 2, "profile": 2}, "71 06 02"),
        (
            15,
            {"channels": None, "format_code_extension": 11, "level": 3, "codec_flags": {"baseline": True}},
            "7b 06 5a",
        ),
    ],
    ids=["ac3", "wma-pro", "mpeg-h"],
)
def test_switching_audio_formats_excludes_hidden_values(display_page, code, details, descriptor):
    original, page = _open_audio_form(display_page)
    dlg = page.locator(".ew-dialog[open]")
    codec = dlg.locator('[data-field="format_code"]')
    codec.select_option("1")
    channels = dlg.locator('[data-field="channels"]')
    rates = dlg.locator('[data-field="sample_rates_khz"]')
    depths = dlg.locator('[data-field="bit_depths"]')
    rates.fill("44.1, 48")
    depths.fill("")
    codec.select_option("2")
    assert depths.is_hidden()
    dlg.locator('[data-field="max_bitrate_kbps"]').fill("640")
    if code == 2:
        channels.fill("6")
    else:
        channels.fill("2")
        codec.select_option("14")
        dlg.locator('[data-field="profile"]').fill("2")
        assert dlg.locator('[data-field="max_bitrate_kbps"]').is_hidden()
    if code == 15:
        codec.select_option("15")
        ext = dlg.locator('[data-field="format_code_extension"]')
        ext.select_option("13")
        assert depths.is_visible()
        channels.fill("25")
        ext.select_option("11")
        assert channels.is_hidden() and depths.is_hidden()
        dlg.locator('[data-field="level"]').fill("3")
        dlg.locator('[data-field="baseline"]').select_option("true")
    params = {"format_code": code, "sample_rates_khz": [44.1, 48], **details}
    _apply_audio_form(display_page, original, params, descriptor)


@pytest.fixture()
def check_block_origins():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    client = authenticated_client(create_app())

    def check(before, after, origins, *steps, **binding):
        response = client.post("/api/modify", json={"edid_hex": before.hex(), "modifications": steps, **binding})
        result = response.get_json()
        assert response.status_code == 200, result
        assert result["edid_hex"] == after.hex()
        assert result["block_origins"] == origins
        assert len(origins) == len(result["document"]["extensions"])
        assert all(index is None or type(index) is int for index in result["block_origins"])
        # The mapping is request-local metadata. Parsing those bytes has no prior block list.
        parsed = client.post("/api/parse", json={"edid_hex": after.hex()}).get_json()
        assert "block_origins" not in parsed
        assert result["parsed"] == parsed["parsed"] and result["document"] == parsed["document"]
        return result["origin"]

    return check


def test_block_origins_track_identical_rows_even_when_the_bytes_do_not_change(check_block_origins):
    a = _cta("41 10")
    twins = _declaration_source(a, a)
    check_block_origins(twins, twins, [2, 1], op("move_extension", index=1, destination=2))
    check_block_origins(twins, _declaration_source(a, a, a), [1, None, 2],
                        op("add_extension", copy_from=2, before=2))
    check_block_origins(twins, _declaration_source(a), [2], op("remove_extension", index=1))
    check_block_origins(_declaration_source(a), _declaration_source(), [], op("remove_extension", index=1))


def test_block_origins_follow_automatic_maps_and_use_the_immediate_input(check_block_origins):
    # EDID 1.3 inserts a map before its second data extension. The return edit
    # compares against the same authenticated original but starts from three extensions.
    a = _cta("41 10")
    original = _declaration_source(a, revision=3)
    map_two = bytes.fromhex("f0 02 02") + bytes(124) + b"\x0c"
    mapped = _declaration_source(map_two, _cta(), a, revision=3)
    origin = check_block_origins(original, mapped, [None, None, 1], op("add_extension", kind="cta", before=1))
    check_block_origins(mapped, mapped, [None, 2, 3], op("set_block_map", enabled=True))
    check_block_origins(mapped, original, [3], op("remove_extension", index=2),
                        original_hex=original.hex(), origin=origin)


def test_block_origins_compose_physical_indices_across_a_plan(check_block_origins):
    a, b = _cta("41 10"), _cta("41 04")
    start = _declaration_source(a, b)
    map_three = bytes.fromhex("f0 02 02 02") + bytes(123) + b"\x0a"
    mapped = _declaration_source(map_three, b, a, a)
    check_block_origins(start, mapped, [None, 2, None, 1],
                        op("set_block_map", enabled=True), op("move_extension", index=2, destination=3),
                        op("add_extension", copy_from=3, before=3))
    check_block_origins(mapped, start, [4, 2],
                        op("remove_extension", index=3), op("set_block_map", enabled=False),
                        op("move_extension", index=2, destination=1))


def test_block_origins_paste_retains_the_destination_only_on_replacement(check_block_origins):
    a, b, incoming = _cta("41 10"), _cta("41 04"), _cta("41 1f")
    source = _declaration_source(incoming).hex()
    start = _declaration_source(a, b)
    check_block_origins(start, _declaration_source(incoming, a), [2, 1],
                        op("copy_extension", source=source, source_index=1, index=2),
                        op("move_extension", index=2, destination=1))
    check_block_origins(start, _declaration_source(a, b, incoming), [1, 2, None],
                        op("copy_extension", source=source, source_index=1))


def test_block_origins_automatic_cta_insertion_precedes_displayid(check_block_origins):
    from tests.test_displayid_records import _section

    a = _cta("41 10")
    did = _section(bytes(121))
    check_block_origins(_declaration_source(a, did), _declaration_source(a, _cta(), did),
                        [1, None, 2], op("add_extension", kind="cta"))
