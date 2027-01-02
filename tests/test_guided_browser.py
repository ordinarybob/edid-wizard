"""Quick fix and installation recovery through the shipped page, with isolated Linux responses."""

from __future__ import annotations

import hashlib

import pytest

from edid_wizard.persist._state import admin_cli
from tests.browser_workspace import ALT, browser, display_page, open_header_menu_item  # noqa: F401
from tests.persist_lab import DISPLAY, PORT, display_variant

pytestmark = pytest.mark.e2e
OWNER = "card3-DP-4"
RECORD = "f3" * 16
REVIEW = "ba" * 32
BOOT_TARGETS = ["/simulated/vmlinuz", "/simulated/initrd"]
PERSIST = "/api/persist"
STATUS = "/api/persist-status"
INSTALLATIONS_STATUS = "/api/installations/status"
METHOD_LABELS = {
    "firmware": "Firmware at boot",
    "systemd": "Systemd service",
    "udev": "Udev connector rule",
}


def _status(page, label):
    page.locator(f'#persist-status-bar[data-state-label="{label}"]').wait_for(state="attached")


def _installations_reply(model, *, connectors=None, list_error=None, list_status=0, status_override=None):
    def reply(body):
        requested = body.get("connector")
        names = list(connectors) if connectors is not None else sorted(model.status)
        targets = list(dict.fromkeys(([requested] if requested else []) + names))
        statuses = {}
        for name in targets:
            if status_override and name in status_override:
                statuses[name] = status_override[name]
            else:
                statuses[name] = {
                    "connector": name, "effective_hex": DISPLAY.hex(), "persisted_hex": None, "issues": [],
                    "apply_verified": False, "installation_id": None, **model.status.get(name, {}),
                }
        return {
            "connectors": names, "statuses": statuses,
            "host_environment": None, "secure_boot": None,
            "list_error": list_error, "list_status": list_status,
        }

    return reply


def _edit(model, *, expect_ready=True):
    model.read()
    page = model.page
    page.evaluate("""async () => {
        const w = EDIDWIZ.workspace;
        const preview = await w.prepare([{type: "set_hdr_static", extension: 2,
            params: {record_index: 7, eotf_hlg: false}}]);
        await w.commit(preview);
    }""")
    if expect_ready:
        page.locator("#guided-persist-btn:enabled").wait_for()
    return page


def _record(**values):
    return {
        "installation_id": RECORD, "installed_method": "systemd", "pending_confirmation": True,
        "systemd_service_enabled": True, "effective_hex": DISPLAY.hex(), "persisted_hex": DISPLAY.hex(),
        "apply_verified": True, "backup_path": "/test/backup.bin", **values,
    }


def _installer(model):
    def persist(body):
        connector = body["connector"]
        method = body["method"] if body["method"] != "auto" else "systemd"
        common = {key: body[key] for key in ("grace", "oneshot", "connector")}
        if body.get("dry_run"):
            previous = model.status.get(connector, {}).get("installation_id")
            return {"dry_run": True, "planned_paths": ["/simulated/override.bin", "/simulated/service"],
                    "review_sha256": REVIEW, "boot_targets": BOOT_TARGETS if method == "firmware" else [],
                    "recovery_entry": method == "firmware",
                    "method": method, "previous_installation_id": previous, **common}
        model.status[connector] = _record(
            installed_method=method, pending_confirmation=body["grace"] or body["oneshot"],
            apply_verified=body["oneshot"], udev_oneshot=body["oneshot"], persisted_hex=body["edid_hex"],
            effective_hex=body["edid_hex"] if body["oneshot"] else DISPLAY.hex(),
        )
        return {"success": True, "dry_run": False, "method": method, **common, **model.status[connector]}

    model.replies[PERSIST] = persist


def _recovery(model, *, ready=True, connector=OWNER, **values):
    model.status[connector] = _record(apply_verified=ready, **values)
    page = model.page
    page.reload()
    page.locator("#status-manage-btn", has_text="pending").wait_for()
    page.locator("#status-manage-btn").click()
    page.locator("#guided-revert-btn:enabled").wait_for()
    return page


def test_sources_stepper_and_failed_read_cannot_reuse_an_old_target(display_page):  # noqa: F811
    model = display_page
    p = model.page
    assert p.get_by_role("heading", level=2, name="Quick fix", exact=True).is_visible()
    assert p.locator("#guided-source-section").is_visible()
    assert p.locator("#guided-tasks-section").is_visible()
    assert p.locator("#guided-delivery-bar").is_visible()
    assert p.locator("#guided-tasks-section [data-wizard-id]:disabled").count() == 11
    for btn_id in ("trial", "persist", "export", "preview", "reset"):
        assert p.locator(f"#guided-{btn_id}-btn").is_disabled()
    p.locator("#guided-read-btn").click()
    _status(p, "loaded_only")
    first_task = p.locator("#guided-tasks-section [data-wizard-id]:not(:disabled)").first
    assert first_task.evaluate("el => el === document.activeElement")
    assert PORT in p.locator("#guided-source").inner_text()
    for task in (
        "cap_refresh", "fix-vrr-range", "custom-resolution", "limit-color-depth", "fix-hdr",
        "push-refresh", "hdmi-link-dsc", "displayport-link", "blanking-power", "audio-bandwidth",
        "probe-ladder",
    ):
        p.locator(f'[data-wizard-id="{task}"]').click()
        p.locator("#guided-inline-panel").wait_for(state="visible")
        assert p.locator("#guided-inline-error").is_hidden()
        p.locator("#guided-inline-close").click()
        p.locator("#guided-inline-panel").wait_for(state="hidden")
    p.locator("#guided-connector-select").select_option(ALT)
    _status(p, "different_connector_selected")
    assert p.locator("#connector-select").input_value() == ALT
    model.devices[ALT] = b""
    p.locator("#guided-read-btn").click()
    p.locator("#guided-step1-error").wait_for()
    assert p.locator("#guided-step1-error").get_attribute("role") == "alert"
    assert p.locator("#guided-persist-btn").is_disabled()
    assert p.evaluate("EDIDWIZ.workspace.snapshot() === null")
    model.devices[ALT] = DISPLAY
    p.locator("#guided-read-btn").click()
    p.locator("#guided-tasks-section [data-wizard-id]:enabled").first.wait_for()
    assert not p.locator("#guided-step1-error").text_content()
    assert p.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") == ALT
    assert not model.bodies("/api/write") and not model.bodies(PERSIST)


@pytest.mark.parametrize("late", [False, True])
def test_header_file_replaces_quick_read_without_a_stale_alert(display_page, late):  # noqa: F811
    model, page = display_page, display_page.page
    path = "/api/read/" + PORT
    model.failures[path] = (400, {"error": "Read failed."})
    if late:
        model.delay.add(path)
    with page.expect_request("**" + path):
        page.locator("#guided-read-btn").click()
    if not late:
        page.locator("#guided-step1-error", has_text="Read failed.").wait_for()
        page.locator("#guided-feedback").wait_for(state="hidden")

    model.upload(display_variant())
    if late:
        model.release()
        page.locator("#guided-feedback").wait_for(state="hidden")
    assert not page.locator("#guided-step1-error").text_content()
    assert not page.locator("#warning-text").text_content()
    page.locator("#guided-tasks-section [data-wizard-id]:enabled").first.wait_for()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == display_variant().hex()


@pytest.mark.parametrize("temporary_copy", [False, True])
def test_new_file_supersedes_delayed_quick_display_sources(display_page, temporary_copy):  # noqa: F811
    model, page = display_page, display_page.page
    path = "/api/override-status"
    trigger = "#guided-sources-btn"
    if temporary_copy:
        model.replies[path] = lambda body: {
            **body, "connected": True, "active": False, "edid_sha256": hashlib.sha256(DISPLAY).hexdigest(),
            "override_sha256": hashlib.sha256(display_variant(2)).hexdigest(),
        }
        page.locator(trigger).click()
        trigger = "#open-staged-btn"
        page.locator(trigger).wait_for()
    model.delay.add(path)
    model.failures[path] = (409, {"error": "The temporary override changed."})
    with page.expect_request("**" + path):
        page.locator(trigger).click()
    model.upload(display_variant())
    model.release()
    page.locator("#guided-feedback").wait_for(state="hidden")
    assert not page.locator("#warning-text").text_content()
    page.locator("#guided-tasks-section [data-wizard-id]:enabled").first.wait_for()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == display_variant().hex()


def test_cancel_opening_quick_fix_releases_controls_before_catalog_returns(display_page):  # noqa: F811
    model = display_page
    p = model.page
    # The organizer starts the same catalog request that the custom wizard awaits.
    model.delay.add("/api/catalog")
    with p.expect_request("**/api/catalog"):
        p.locator("#guided-read-btn").click()
    p.locator("#guided-tasks-section [data-wizard-id]:enabled").first.wait_for()
    custom = p.locator('[data-wizard-id="custom-resolution"]')
    custom.click()
    p.locator("#guided-inline-panel").wait_for(state="visible")
    p.locator("#guided-inline-close").click()
    p.locator("#guided-inline-panel").wait_for(state="hidden")
    assert custom.is_enabled() and p.locator("#guided-connector-select").is_enabled()
    assert custom.evaluate("el => el === document.activeElement")
    p.locator('[data-wizard-id="fix-vrr-range"]').click()
    p.locator("#wiz-vrr-min").fill("48")
    with p.expect_response("**/api/catalog"):
        model.release()
    assert p.locator("#guided-inline-title").inner_text() == "Adjust variable refresh"
    assert p.locator("#wiz-vrr-min").input_value() == "48"
    assert p.locator("#guided-inline-error").is_hidden()
    p.locator("#guided-inline-cancel").click()
    p.get_by_role("button", name="Discard", exact=True).click()
    p.locator("#guided-inline-panel").wait_for(state="hidden")
    assert not model.bodies("/api/modify") and not model.bodies("/api/write")


def test_expert_audio_and_video_require_different_cta_space(display_page):  # noqa: F811
    from edid_wizard.editor import OperationError, edit_document
    from tests.test_web_workspace import _open_cta, read_in_fields

    # The existing lists have room for one video code but no three-byte audio descriptor.
    read_in_fields(display_page)
    p = display_page.page
    _open_cta(p)
    cta_menu = p.locator('select[aria-label="CTA controls…"]')
    video_opt = cta_menu.locator("option", has_text="Add video mode")
    audio_opt = cta_menu.locator("option", has_text="Add audio format")
    assert not video_opt.is_disabled()
    assert audio_opt.is_disabled()
    assert "Needs " in audio_opt.inner_text()
    with pytest.raises(OperationError, match="Not enough space"):
        edit_document(DISPLAY, [{
            "type": "add_audio_format", "extension": 2,
            "params": {"format_code": 2, "channels": 2, "sample_rates_khz": [48], "max_bitrate_kbps": 640},
        }])
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert not display_page.bodies("/api/modify") and not display_page.bodies("/api/write")


@pytest.mark.parametrize(("area", "trigger", "field_selector", "value", "kind"), [
    ("cta", "Add video mode", '[data-field="vic"]', "219", "select"),
    ("cta", "Add audio format", '[data-field="format_code"]', "2", "select"),
    ("timings", "program_timing", '[data-field="width"]', "1920", "fill"),
], ids=["video-dialog", "audio-dialog", "resolution-dialog"])
def test_quick_fix_waits_for_open_expert_entry(display_page, area, trigger, field_selector, value, kind):  # noqa: F811
    from tests.test_web_workspace import _open_cta, read_in_fields

    p = display_page.page
    assert p.locator("#mode-toggle-quick").get_attribute("aria-pressed") == "true"
    if trigger in ("Add audio format", "program_timing"):
        from tests.browser_workspace import display_with_cta_timing

        display_page.devices[PORT] = display_with_cta_timing()
        p.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    read_in_fields(display_page)
    if area == "cta":
        _open_cta(p)
        menu = p.locator('select[aria-label="CTA controls…"]')
        val = menu.locator("option", has_text=trigger).get_attribute("value")
        menu.select_option(val)
    else:
        p.locator('#organizer button[data-area="timings"]').click()
        p.locator('select[aria-label="Resolution block"]').select_option("1")
        p.locator('#organizer [data-operation="program_timing"]', has_text="+ Add").first.click()
    dlg = p.locator(".ew-dialog[open]")
    dlg.wait_for()
    entry = dlg.locator(field_selector).first
    if kind == "fill":
        entry.fill(value)
    else:
        entry.select_option(value)
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == display_page.devices[PORT].hex()
    assert not p.evaluate("EDIDWIZ.workspace.hasPending()")
    p.keyboard.press("Escape")
    p.locator(".ew-dialog").wait_for(state="detached")
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == display_page.devices[PORT].hex()
    p.locator("#mode-toggle-quick").click()
    assert p.locator("#mode-toggle-quick").get_attribute("aria-pressed") == "true"
    p.locator("#status-manage-btn").click()
    p.locator("#installations-dialog[open]").wait_for()
    assert not display_page.bodies("/api/modify") and not display_page.bodies("/api/write")
    assert not display_page.bodies(PERSIST) and not display_page.errors


def test_cancel_pending_quick_fix_keeps_expert_fields_for_restart(display_page):  # noqa: F811
    from tests.test_web_workspace import _open_field_dialog, read_in_fields

    model = display_page
    p = model.page
    read_in_fields(model)
    dlg, gamma_selector = _open_field_dialog(p, "gamma")
    dlg.locator(gamma_selector).first.fill("2.40")
    assert not p.evaluate("EDIDWIZ.workspace.hasPending()")
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    dlg.get_by_role("button", name="Cancel", exact=True).click()
    p.locator(".ew-dialog").wait_for(state="detached")
    p.locator("#mode-toggle-quick").click()
    model.delay.add("/api/modify")
    with p.expect_request("**/api/modify"):
        p.locator('[data-wizard-id="fix-hdr"]').click()
        p.locator("#wiz-hdr-eotf_hlg").uncheck()
    p.locator("#guided-inline-cancel").click()
    p.get_by_role("button", name="Discard", exact=True).click()
    p.locator("#guided-inline-panel").wait_for(state="hidden")
    model.delay.remove("/api/modify")
    p.locator('[data-wizard-id="cap_refresh"]').click()
    p.locator("#wiz-max-hz").fill("120")
    with p.expect_response("**/api/modify"):
        model.release()
    assert p.locator("#guided-inline-title").inner_text() == "Limit refresh rate"
    assert p.locator("#wiz-max-hz").input_value() == "120"
    assert p.locator("#guided-inline-error").is_hidden()
    p.locator("#guided-inline-cancel").click()
    p.get_by_role("button", name="Discard", exact=True).click()
    p.locator("#guided-inline-panel").wait_for(state="hidden")
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert not model.bodies("/api/write") and not model.bodies(PERSIST)


def test_saved_vrr_rejects_unreachable_maximum_and_cancel_preserves_each_display(display_page, lg_g4):  # noqa: F811
    from edid_wizard.modifier.goals import cap_refresh
    from edid_wizard.modifier.hdmi import set_vrr_range

    source = set_vrr_range(cap_refresh(lg_g4, 143), 40, 143)
    model = display_page
    model.devices[ALT] = display_variant()
    model.page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    p = _edit(model)
    current = "EDIDWIZ.workspace.snapshot().data.edid_hex"
    draft = p.evaluate(current)
    with p.expect_file_chooser() as chooser:
        p.locator("#guided-open-btn").click()
    chooser.value.set_files({"name": "saved.bin", "mimeType": "application/octet-stream", "buffer": source.raw})
    p.locator("#replace-document").click()
    _status(p, "file")
    p.locator('[data-wizard-id="fix-vrr-range"]').click()
    low, high = p.locator("#wiz-vrr-min"), p.locator("#wiz-vrr-max")
    assert "Disable variable refresh" in low.get_attribute("title")
    assert "positive" in high.get_attribute("title")
    assert "even if the saved maximum" in p.locator("#guided-inline-settings").inner_text()
    low.fill("48")
    high.fill("143")
    p.locator("#guided-inline-live", has_text="143 Hz exceeds the achievable 120 Hz").wait_for()
    assert p.locator("#guided-inline-apply").is_disabled()
    assert p.evaluate(current) == source.raw.hex()
    high.fill("120")
    p.locator("#guided-inline-live .wiz-summary", has_text="HDMI VRR · 48 Hz to 120 Hz").wait_for()
    assert p.locator("#guided-inline-apply").is_enabled()
    assert model.bodies("/api/modify")[-1]["modifications"] == [
        {"type": "set_vrr_goal", "params": {"min_hz": 48, "max_hz": 120}}
    ]
    p.locator("#guided-inline-cancel").click()
    p.get_by_role("button", name="Discard", exact=True).click()
    p.locator("#guided-inline-panel").wait_for(state="hidden")
    assert p.evaluate(current) == source.raw.hex()
    assert not p.evaluate("EDIDWIZ.workspace.readyForDevice()")
    for connector, expected in ((ALT, model.devices[ALT].hex()), (PORT, draft)):
        p.locator("#guided-connector-select").select_option(connector)
        p.locator("#guided-read-btn").click()
        p.wait_for_function("name => EDIDWIZ.workspace.snapshot()?.origin.connector === name", arg=connector)
        assert p.evaluate(current) == expected
    assert not model.bodies("/api/write") and not model.bodies(PERSIST)


@pytest.mark.parametrize("path", ["/api/diff", "/api/modify", "/api/export"])
@pytest.mark.parametrize("outcome", ["superseded", "superseded-error", "current-error"])
def test_quick_file_review_only_reports_the_current_copy(display_page, path, outcome):  # noqa: F811
    model, page = display_page, display_page.page
    model.read()
    downloads = []
    page.on("download", downloads.append)
    if outcome != "current-error":
        model.delay.add(path)
    if outcome.endswith("-error"):
        model.failures[path] = (400, {"error": "File review failed."})
    if path == "/api/export":
        page.locator("#guided-export-btn").click()
        with page.expect_request("**" + path):
            page.locator("#export-download").click()
    elif path == "/api/modify":
        page.locator('[data-wizard-id="fix-hdr"]').click()
        with page.expect_request("**" + path):
            page.locator("#wiz-hdr-eotf_hlg").uncheck()
    else:
        with page.expect_request("**" + path):
            page.locator("#guided-preview-btn").click()
    if outcome != "current-error":
        # The header remains available while Quick fix waits for the server.
        page.locator("#file-input").set_input_files({
            "name": "new.bin", "mimeType": "application/octet-stream", "buffer": display_variant(),
        })
        page.locator("#workspace-source", has_text="new.bin").wait_for(state="attached")
        message = page.locator("#status-text").text_content()
        model.release()
    elif path == "/api/modify":
        page.locator("#guided-inline-live", has_text="File review failed.").wait_for()
    else:
        page.locator("#warning-text", has_text="File review failed.").wait_for()
    page.locator("#guided-feedback").wait_for(state="hidden")
    warning = page.locator("#warning-text").text_content()
    if outcome == "current-error":
        if path == "/api/modify":
            assert "File review failed." in page.locator("#guided-inline-live").inner_text()
        else:
            assert warning == "File review failed."
    else:
        assert not warning and page.locator("#status-text").text_content() == message
        assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == display_variant().hex()
    assert page.locator("#modal-root").is_hidden() and not downloads
    assert not model.bodies("/api/write") and not model.bodies(PERSIST)


def test_file_upload_wizard_review_export_reset_and_re_read(display_page):  # noqa: F811
    model = display_page
    p = model.page
    with p.expect_file_chooser() as chooser:
        p.locator("#guided-open-btn").click()
    chooser.value.set_files({"name": "display.bin", "mimeType": "application/octet-stream", "buffer": DISPLAY})
    _status(p, "file")
    p.locator('[data-wizard-id="fix-hdr"]').click()
    p.locator("#wiz-hdr-eotf_hlg").uncheck()
    p.locator("#guided-inline-apply:enabled").wait_for()
    p.locator("#guided-inline-apply").click()
    p.locator("#guided-inline-panel").wait_for(state="hidden")
    p.locator("#guided-preview-btn").click()
    p.locator("#modal-body .diff-byte-dump").first.wait_for()
    candidate = p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    assert candidate != DISPLAY.hex()
    assert model.bodies("/api/diff")[-1] == {"original_hex": DISPLAY.hex(), "modified_hex": candidate}
    p.locator("#modal-footer").get_by_text("Export or apply options").click()
    p.locator("#guided-feedback").wait_for(state="hidden")
    assert p.locator("#guided-trial-btn").is_disabled()
    assert p.locator("#guided-persist-btn").is_disabled()
    assert "offline" in p.locator("#guided-delivery-reason").inner_text()
    p.locator("#guided-export-btn").click()
    with p.expect_download() as download:
        p.locator("#export-download").click()
    assert download.value.suggested_filename == "edid-modified.bin"
    assert download.value.path().read_bytes().hex() == candidate
    p.locator("#guided-reset-btn").click()
    p.locator("#modal-footer").get_by_text("Reset", exact=True).click()
    p.locator("#guided-feedback").wait_for(state="hidden")
    assert p.locator("#guided-reset-btn").is_disabled()
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert "edited" not in p.locator("#status-loaded").inner_text()
    p.locator("#guided-read-btn").click()
    _status(p, "loaded_only")
    assert p.locator("#status-active").inner_text() == "Matches browser copy"
    assert not model.bodies("/api/write") and not model.bodies(PERSIST)


@pytest.mark.parametrize("recovery,method,expert", [
    ("grace", "systemd", False), ("oneshot", "udev", False), ("permanent", "firmware", True),
])
def test_review_locks_exact_bytes_method_and_confirmation(display_page, recovery, method, expert):  # noqa: F811
    model = display_page
    _installer(model)
    if method == "firmware":
        # A staged installation owns the method even without active readback.
        model.status[PORT] = _record(
            installation_id="e5" * 16, installed_method=method, pending_confirmation=False, apply_verified=False,
        )
    p = _edit(model)
    if expert:
        p.locator("#mode-toggle-expert").click()
    trigger = p.locator("#mod-persist-btn" if expert else "#guided-persist-btn")
    trigger.click()
    if method == "firmware":
        assert p.locator("#persist-method").is_disabled()
        assert p.locator('#persist-mode option[value="oneshot"]').is_disabled()
    p.locator("#persist-mode").select_option(recovery)
    choice = "open Installations → Keep installation and confirm before rebooting"
    if recovery == "oneshot":
        assert choice in p.locator("#persist-recovery-description").inner_text()
    assert p.locator("#persist-method").input_value() == ("auto" if recovery == "grace" else method)
    p.locator("#persist-check").click()
    p.locator("#persist-confirm").wait_for()
    plan, = model.bodies(PERSIST)
    assert plan["dry_run"] and "confirm" not in plan and plan["connector"] == PORT
    assert plan["edid_hex"] == p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    assert plan["original_hex"] == DISPLAY.hex()
    p.locator("#modal-body details.guided-tech-details > summary").click()
    text = p.locator("#modal-body").inner_text()
    sha = p.evaluate("EDIDWIZ.workspace.snapshot().data.review.sha256")
    for value in (METHOD_LABELS[method], PORT, "/simulated/service", sha):
        assert value in text
    assert "review_sha256" not in plan
    help_panel = p.locator("#modal-body .guided-command")
    help_panel.locator("summary").click()
    instructions = help_panel.inner_text()
    assert hashlib.sha256(bytes.fromhex(plan["edid_hex"])).hexdigest() in instructions
    assert "--review-sha256 DIGEST --confirm" in instructions
    assert REVIEW not in instructions
    if recovery == "oneshot":
        assert choice in text and "Otherwise the trial ends at reboot" in text
        assert "--confirm starts the trial" in instructions and "separate confirm command" in instructions
    if method == "firmware":
        assert "e5" * 16 in text and "Replaces installation" in text
        assert "Boot targets" in text and all(target in text for target in BOOT_TARGETS)
        menu_text = p.locator('#modal-body dt:has-text("Bootloader recovery menu") + dd').inner_text()
        assert "recovery boot menu" in menu_text
        assert "--previous-installation-id " + "e5" * 16 in instructions
    else:
        assert "Boot targets" not in text and "--previous-installation-id" not in instructions
    assert p.locator("#modal-body .diff-byte-dump").count()
    model.delay.add(PERSIST)
    with p.expect_request("**/api/persist"):
        p.locator("#persist-confirm").click()
    assert trigger.is_disabled()
    assert trigger.get_attribute("aria-busy") == "true"
    assert p.locator("#guided-feedback").text_content()
    p.evaluate("document.getElementById('mod-persist-btn').dispatchEvent(new Event('click'))")
    assert len(model.bodies(PERSIST)) == 2
    submitted = model.bodies(PERSIST)[-1]
    assert submitted == {
        **{k: v for k, v in plan.items() if k != "dry_run"},
        "confirm": True, "method": method, "review_sha256": REVIEW,
        "previous_installation_id": "e5" * 16 if method == "firmware" else None,
    }
    assert submitted["grace"] == (recovery == "grace")
    assert submitted["oneshot"] == (recovery == "oneshot")
    model.release()
    p.locator("#modal-title", has_text="Installed for").wait_for()
    p.locator("#modal-body details.guided-tech-details > summary").click()
    assert RECORD in p.locator("#modal-body").inner_text()
    assert "/test/backup.bin" in p.locator("#modal-body").inner_text()
    if recovery == "oneshot":
        assert choice in p.locator("#modal-body").inner_text()
        help_panel.locator("summary").click()
        assert "keep the installation for later boots" in help_panel.inner_text()
        assert f"confirm {PORT} --installation-id {RECORD} --confirm" in help_panel.inner_text()
    p.keyboard.press("Escape")
    p.locator("#guided-feedback").wait_for(state="hidden")
    if not expert:
        p.locator("#status-manage-btn").click()
        assert p.locator("#installations-dialog[open]").is_visible()
        p.locator("#guided-recovery-select:enabled").wait_for()
        assert p.locator("#guided-confirm-btn").is_enabled() == (recovery == "oneshot")
    assert not model.bodies("/api/write")


@pytest.mark.parametrize("method,field,value", [
    ("systemd", "review_sha256", None), ("systemd", "review_sha256", "AB" * 32),
    ("systemd", "boot_targets", BOOT_TARGETS),
    ("firmware", "boot_targets", []), ("firmware", "boot_targets", [42]),
    ("firmware", "recovery_entry", None), ("firmware", "recovery_entry", "false"),
])
def test_incomplete_installation_plan_never_offers_confirmation(display_page, method, field, value):  # noqa: F811
    model = display_page
    _installer(model)
    reply = model.replies[PERSIST]

    def incomplete(body):
        plan = reply(body)
        if value is None:
            del plan[field]
        else:
            plan[field] = value
        return plan

    model.replies[PERSIST] = incomplete
    page = _edit(model)
    page.locator("#guided-persist-btn").click()
    page.locator("#persist-method").select_option(method)
    page.locator("#persist-check").click()
    page.locator("#persist-plan-preview [role=alert]").wait_for()
    assert page.locator("#persist-confirm").is_disabled()
    request, = model.bodies(PERSIST)
    assert request["dry_run"] and "confirm" not in request


def test_owned_replacement_uses_only_the_matching_installation(display_page, monkeypatch):  # noqa: F811
    from edid_wizard.modifier.hdmi import set_vrr_range
    from edid_wizard.parser import parse_edid
    from edid_wizard.validation import validate_candidate

    model = display_page
    reduced = set_vrr_range(parse_edid(DISPLAY), 40, 100).raw
    model.devices[PORT] = reduced
    model.page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    model.status[PORT] = _record(pending_confirmation=False, persisted_hex=reduced.hex(), effective_hex=reduced.hex())

    def review(connector, active, candidate):
        assert connector == PORT and active == reduced
        validate_candidate(DISPLAY, candidate)
        return RECORD

    monkeypatch.setattr("edid_wizard.web.app.validate_delivery", review)
    _installer(model)
    model.read()
    page = model.page
    page.evaluate("""async () => {
        const w = EDIDWIZ.workspace;
        await w.commit(await w.prepare([{type: "set_vrr_range", extension: 2,
            params: {min_hz: 48, max_hz: 120}}]));
    }""")
    page.locator("#guided-persist-btn:enabled").wait_for()
    assert page.locator("#guided-trial-btn").is_disabled() and page.locator("#mod-write-btn").is_disabled()
    assert "saved original" in page.locator("#guided-delivery-reason").inner_text()
    page.locator("#guided-export-btn").click()
    page.locator("#mod-export-draft").wait_for()
    assert page.locator("#export-download").is_disabled()
    page.locator("#mod-export-draft").check()
    with page.expect_download() as download:
        page.locator("#export-download").click()
    assert download.value.suggested_filename == "edid-draft.bin"
    assert download.value.path().read_bytes().hex() == page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    page.locator("#guided-persist-btn").click()
    method = page.locator("#persist-method")
    assert method.input_value() == "systemd" and method.is_disabled()
    assert page.locator('#persist-mode option[value="oneshot"]').is_disabled()
    page.locator("#persist-check").click()
    page.locator("#persist-confirm:enabled").wait_for()
    page.locator("#modal-body details.guided-tech-details > summary").click()
    assert RECORD in page.locator("#modal-body").inner_text()
    help_panel = page.locator("#modal-body .guided-command")
    if not help_panel.evaluate("el => el.open"):
        help_panel.locator("summary").click()
    assert "offline draft" in help_panel.inner_text()
    assert "edid-modified.bin" not in help_panel.inner_text()
    assert help_panel.locator("code").all_inner_texts() == [f"sudo {admin_cli()} persist-status {PORT}"]
    page.keyboard.press("Escape")
    page.locator("#guided-persist-btn:enabled").wait_for()
    model.status[PORT]["installation_id"] = "bc" * 16
    page.evaluate("EDIDWIZ.statusBar.refresh()")
    assert page.locator("#guided-persist-btn").is_disabled()
    assert not model.bodies("/api/write") and all(body["dry_run"] for body in model.bodies(PERSIST))


def test_dry_run_cancellation_and_connector_change_never_install(display_page):  # noqa: F811
    model = display_page
    _installer(model)
    p = _edit(model)
    p.locator("#guided-persist-btn").click()
    p.locator("#persist-check").click()
    p.locator("#persist-confirm:enabled").wait_for()
    p.keyboard.press("Escape")
    p.locator("#guided-persist-btn:enabled").wait_for()
    assert p.locator("#guided-persist-btn").evaluate("el => el === document.activeElement")
    # A newly staged record was absent when we chose the method. Require a fresh review.
    p.locator("#guided-persist-btn").click()
    p.locator("#persist-method").select_option("systemd")
    model.status[PORT] = _record(pending_confirmation=False)
    p.locator("#persist-check").click()
    inline_err = p.locator("#persist-plan-preview [role=alert]")
    inline_err.wait_for()
    assert "saved installation changed" in inline_err.inner_text()
    assert inline_err.locator("code").all_text_contents() == [f"sudo {admin_cli()} persist-status {PORT}"]
    assert p.locator("#persist-confirm").is_disabled()
    p.keyboard.press("Escape")
    p.locator("#guided-feedback").wait_for(state="hidden")
    p.locator("#guided-persist-btn").click()
    assert p.locator("#persist-method").is_disabled() and p.locator("#persist-method").input_value() == "systemd"
    assert p.locator('#persist-mode option[value="oneshot"]').is_disabled()
    p.locator("#persist-check").click()
    p.locator("#persist-confirm:enabled").wait_for()
    model.status[PORT]["installation_id"] = "ab" * 16
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    p.locator("#persist-confirm").click()
    p.locator("#warning-text", has_text="changed during review").wait_for(state="attached")
    p.locator("#modal-root").wait_for(state="hidden")
    p.locator("#guided-feedback").wait_for(state="hidden")
    p.locator("#guided-persist-btn").click()
    model.delay.add(PERSIST)
    with p.expect_request("**/api/persist"):
        p.locator("#persist-check").click()
    p.evaluate("name => EDIDWIZ.workspace.selectConnector(name)", ALT)
    model.release()
    _status(p, "different_connector_selected")
    p.locator("#guided-feedback").wait_for(state="hidden")
    assert p.locator("#modal-root").is_hidden()
    assert p.locator("#mod-persist-btn").is_disabled()
    assert len(model.bodies(PERSIST)) == 4 and all(body["dry_run"] for body in model.bodies(PERSIST))


@pytest.mark.parametrize("review,expert", [(False, False), (True, False), (True, True)])
def test_connector_change_closes_stale_install_dialog_and_restores_focus(
    display_page, review, expert,  # noqa: F811
):
    model = display_page
    _installer(model)
    p = _edit(model)
    if expert:
        p.locator("#mode-toggle-expert").click()
    p.locator("#mod-persist-btn" if expert else "#guided-persist-btn").click()
    p.locator("#persist-check").wait_for()
    if review:
        p.locator("#persist-check").click()
        p.locator("#persist-confirm:enabled").wait_for()
    p.evaluate("name => EDIDWIZ.workspace.selectConnector(name)", ALT)
    _status(p, "different_connector_selected")
    p.locator("#modal-root").wait_for(state="hidden")
    # Expert mode hides the Quick fix panel throughout. Wait for the action to finish after dialog close.
    p.locator("#guided-feedback[hidden]").wait_for(state="attached")
    assert not p.locator("#persist-confirm, #persist-check").count()
    target = "connector-select" if expert else "guided-connector-select"
    assert p.evaluate("document.activeElement.id") == target
    assert len(model.bodies(PERSIST)) == int(review)
    assert all(body["dry_run"] for body in model.bodies(PERSIST))


def test_rapid_dialog_close_restores_the_install_trigger(display_page):  # noqa: F811
    p = _edit(display_page)
    trigger = p.locator("#guided-persist-btn")
    trigger.click()
    # Close while the browser may still report the dialog button as focused.
    p.locator("#modal-close").evaluate("button => { button.focus(); button.click(); }")
    p.locator("#guided-persist-btn:enabled").wait_for()
    assert trigger.evaluate("button => button === document.activeElement")
    assert not display_page.bodies(PERSIST)


@pytest.mark.parametrize("code,method", [("kernel_lockdown", "firmware"), ("permission", "systemd")])
def test_error_dialog_shows_safe_administrative_check_for_resolved_method(display_page, code, method):  # noqa: F811
    model = display_page
    _installer(model)
    p = _edit(model)
    p.locator("#guided-persist-btn").click()
    failure = (403, {"error": "An administrator needs to check this configuration.\nMore details.",
                     "code": code, "needs_sudo": code == "permission"})
    if code == "kernel_lockdown":
        model.failures[PERSIST] = failure
        p.locator("#persist-mode").select_option("oneshot")
    p.locator("#persist-check").click()
    if code == "permission":
        p.locator("#persist-confirm").wait_for()
        model.failures[PERSIST] = failure
        p.locator("#persist-confirm").click()
        error = p.get_by_role("alertdialog")
    else:
        error = p.locator("#persist-plan-preview [role=alert]")
    error.wait_for()
    assert "More details." in error.inner_text()
    assert "More details." not in p.locator("#status-text").inner_text()
    assert error.locator("details.guided-command").evaluate("el => el.open")
    commands = error.locator("code").all_inner_texts()
    step1 = f"sudo {admin_cli()} persist {PORT} edid-modified.bin --method {method} --grace --dry-run"
    step2 = (
        f"sudo {admin_cli()} persist {PORT} edid-modified.bin --method {method} "
        "--grace --review-sha256 DIGEST --confirm"
    )
    expected = hashlib.sha256(bytes.fromhex(model.bodies(PERSIST)[0]["edid_hex"])).hexdigest()
    assert commands == [step1, expected, step2]
    assert expected in error.inner_text() and "--review-sha256 DIGEST --confirm" in error.inner_text()
    if code == "kernel_lockdown":
        assert "Firmware at boot cannot run a one-shot trial" in error.inner_text()
        p.keyboard.press("Escape")
        p.locator("#guided-feedback").wait_for(state="hidden")
        model.status[PORT] = _record(pending_confirmation=False)
        p.evaluate("EDIDWIZ.statusBar.refresh()")
        p.locator("#guided-persist-btn").click()
        p.locator("#persist-check").click()
        inline_err = p.locator(
            "#persist-plan-preview [role=alert]",
            has_text="Switching to Firmware at boot requires removing",
        )
        inline_err.wait_for()
        if not inline_err.locator("details").evaluate("el => el.open"):
            inline_err.locator("summary").click()
        assert inline_err.locator("code").all_inner_texts() == [f"sudo {admin_cli()} persist-status {PORT}"]


def test_detached_ownerless_journal_is_visible_without_mutation_controls(display_page):  # noqa: F811
    model, page = display_page, display_page.page
    journal = f"/test/transaction-{OWNER}.json"
    model.status[OWNER] = {
        "transaction_pending": True, "effective_hex": None, "issues": [f"Recovery record: {journal}"],
    }

    def assert_read_only():
        for action in ("open-saved", "confirm", "revert", "reload"):
            assert page.locator(f"#guided-{action}-btn").is_disabled()
        assert page.locator("#guided-reload-btn").is_hidden()
        assert page.locator("#guided-remove-group").is_hidden()

    page.evaluate("EDIDWIZ.statusBar.refresh()")
    # Manage rechecks the inventory. Hold that request to exercise both states.
    model.delay.add(INSTALLATIONS_STATUS)
    with page.expect_request("**" + INSTALLATIONS_STATUS):
        page.locator("#status-manage-btn", has_text="1 pending").click()
    assert page.locator("#guided-recovery-select").is_disabled()
    assert_read_only()
    model.delay.clear()
    model.release()
    page.locator("#guided-recovery-select:enabled").wait_for()
    assert page.locator("#guided-recovery-select").input_value() == OWNER
    notice = page.locator("#guided-recovery-notice")
    assert notice.is_visible() and journal in notice.inner_text()
    assert_read_only()
    page.locator("#guided-recovery-details summary").click()
    commands = page.locator("#guided-recovery-details code").all_inner_texts()
    assert commands == [f"sudo {admin_cli()} persist-status {OWNER}"]
    for route in (PERSIST, "/api/confirm", "/api/unpersist", "/api/unpersist-group", "/api/retry-service-reload"):
        assert not model.bodies(route)


def test_consumed_one_shot_offers_removal_without_keep_or_restart(display_page):  # noqa: F811
    model, page = display_page, display_page.page
    model.status[PORT] = _record(
        installed_method="udev", udev_rule=True, udev_oneshot=True, state_label="oneshot_consumed",
        apply_verified=False, persisted_hex=display_variant().hex(),
    )
    _edit(model, expect_ready=False)
    _status(page, "oneshot_consumed")
    page.locator("#status-summary-body", has_text="Remove").wait_for(state="attached")
    reason = page.locator("#guided-delivery-reason", has_text="Remove installation").inner_text()
    assert "keep" not in reason.lower() and page.locator("#guided-persist-btn").is_disabled()
    page.locator("#status-manage-btn").click()
    page.locator("#guided-revert-btn:enabled").wait_for()
    assert page.locator("#guided-confirm-btn").is_disabled()
    notice = page.locator("#guided-recovery-notice").inner_text()
    assert notice == reason and "restart" not in notice.lower()


@pytest.mark.parametrize("oneshot", [False, True], ids=["grace", "oneshot"])
def test_udev_confirmation_explains_what_keeping_the_trial_changes(display_page, oneshot):  # noqa: F811
    page = _recovery(
        display_page, connector=PORT, installed_method="udev", udev_rule=True, udev_oneshot=oneshot,
        trial_boot_id=None if oneshot else "4e" * 16,
    )
    notice = page.locator("#guided-recovery-notice").inner_text()
    assert ("later display events and boots" in notice) == oneshot
    page.locator("#guided-confirm-btn").click()
    page.locator("#modal-root[open]").wait_for()
    message = page.locator("#modal-body").inner_text()
    assert "checked the picture" in message
    assert ("later display events and boots" in message) == oneshot
    assert ("ends automatic trial recovery" in message) == (not oneshot)
    page.keyboard.press("Escape")
    page.locator("#modal-root").wait_for(state="hidden")
    assert not display_page.bodies("/api/confirm")


@pytest.mark.parametrize("remove", [False, True])
def test_recovery_after_reload_uses_recorded_owner_even_if_disconnected(display_page, remove):  # noqa: F811
    model = display_page
    p = _recovery(model)
    assert OWNER not in model.devices
    assert p.locator("#guided-recovery-select").input_value() == OWNER
    assert p.locator("#connector-select").input_value() == PORT
    assert p.evaluate("EDIDWIZ.workspace.snapshot() === null")
    route = "/api/unpersist" if remove else "/api/confirm"
    trigger = p.locator("#guided-revert-btn" if remove else "#guided-confirm-btn")
    trigger.click()
    p.locator("#modal-root[open]").wait_for()
    p.locator("#modal-body details.guided-tech-details > summary").click()
    assert RECORD in p.locator("#modal-body").inner_text()
    model.delay.add(route)
    with p.expect_request("**" + route):
        p.locator("#modal-footer .mod-btn-write").click()
    assert trigger.is_disabled() and p.locator("#guided-feedback").is_visible()
    trigger.dispatch_event("click")
    assert model.bodies(route) == [{"connector": OWNER, "installation_id": RECORD, "confirm": True}]

    def result(body):
        if remove:
            model.status.clear()
        else:
            model.status[OWNER]["pending_confirmation"] = False
        return {"success": True, **body}

    model.replies[route] = result
    model.release()
    p.locator("#guided-feedback").wait_for(state="hidden")
    assert p.locator("#guided-confirm-btn").is_disabled()
    assert p.locator("#guided-revert-btn").is_disabled() == remove
    assert not p.locator("#guided-recovery-details").locator("code", has_text="wizard confirm").count()


def _installed_copy(model):
    saved = display_variant()
    model.status[OWNER] = _record(
        pending_confirmation=False, transaction_pending=False, backup_verified=True,
        effective_hex=None, apply_verified=False, persisted_hex=saved.hex(), persisted_hex_source="override_file",
        installation_sha256=hashlib.sha256(saved).hexdigest(),
    )
    p = model.page
    p.reload()
    p.locator("#status-manage-btn", has_text="Installations (1)").wait_for()
    _edit(model)
    p.locator("#status-manage-btn").click()
    p.locator("#guided-open-saved-btn:enabled").wait_for()
    assert OWNER not in model.devices and p.locator("#guided-recovery-select").input_value() == OWNER
    return p


def test_late_pre_install_copy_cannot_supersede_a_read_from_an_empty_workspace(display_page):  # noqa: F811
    model, page = display_page, display_page.page
    model.status[OWNER] = _record(
        pending_confirmation=False, transaction_pending=False, backup_verified=True,
        persisted_hex_source="override_file",
        installation_sha256=hashlib.sha256(DISPLAY).hexdigest(),
        pre_install_sha256=hashlib.sha256(display_variant()).hexdigest(),
    )
    page.reload()
    page.locator("#status-manage-btn", has_text="Installations (1)").click()
    assert page.evaluate("EDIDWIZ.workspace.snapshot()") is None
    saved = "/api/installation-original"
    live = "/api/read/" + PORT
    model.replies[saved] = lambda body: {**body, "edid_hex": display_variant().hex()}
    model.delay.update((saved, live))
    with page.expect_request("**" + saved):
        page.locator("#guided-open-original-btn").click()
    with page.expect_request("**" + live):
        page.evaluate("name => { window.__lateLoad = EDIDWIZ.workspace.loadConnector(name); }", PORT)
    model.release()
    page.locator("#guided-feedback").wait_for(state="hidden")
    assert not model.bodies("/api/parse") and not page.locator("#warning-text").text_content()
    model.release()
    page.evaluate("() => window.__lateLoad")
    page.locator("#workspace-source", has_text=PORT).wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()


def test_open_saved_copy_offline_keeps_reviewed_edits_and_drops_device_binding(display_page):  # noqa: F811
    model = display_page
    p = _installed_copy(model)
    trigger = p.locator("#guided-open-saved-btn")
    prior = p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    trigger.click()
    p.locator("#modal-footer").get_by_role("button", name="Cancel").click()
    p.locator("#guided-feedback").wait_for(state="hidden")
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == prior
    assert p.evaluate("EDIDWIZ.workspace.readyForDevice()") and not model.bodies("/api/parse")
    trigger.click()
    p.locator("#replace-document").click()
    _status(p, "file")
    p.locator("#guided-feedback").wait_for(state="hidden")
    assert OWNER + "-installed.bin" in p.locator("#guided-source").inner_text()
    assert p.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") is None
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == display_variant().hex()
    assert not p.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert p.locator("#drafts-btn").text_content() == "Saved copies (1)"
    p.evaluate("""async () => {
        const w = EDIDWIZ.workspace;
        await w.commit(await w.prepare([{type: "set_hdr_static", extension: 2,
            params: {record_index: 7, eotf_hlg: false}}]));
    }""")
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.review.changed")
    assert p.locator("#guided-trial-btn").is_disabled() and p.locator("#guided-persist-btn").is_disabled()
    assert not model.bodies("/api/read/" + OWNER)
    assert not any(model.bodies(route) for route in (PERSIST, "/api/write", "/api/confirm", "/api/unpersist"))


def test_saved_copy_rejects_pending_stale_or_unverified_data_before_source_switch(display_page):  # noqa: F811
    model = display_page
    p = _installed_copy(model)
    saved = model.status[OWNER]
    trigger = p.locator("#guided-open-saved-btn")
    prior = p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex")
    for bad in (
        {"pending_confirmation": True}, {"transaction_pending": True}, {"backup_verified": False},
        {"issues": ["File changed"]}, {"persisted_hex": None}, {"persisted_hex": "00ff"},
        {"installation_sha256": None}, {"service_reload_id": "a1" * 32},
    ):
        model.status[OWNER] = saved | bad
        p.evaluate("EDIDWIZ.statusBar.refresh()")
        assert trigger.is_disabled(), bad

    model.status[OWNER] = saved | {"persisted_hex": DISPLAY.hex()}
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    trigger.click()
    p.locator("#replace-document").click()
    p.locator("#warning-text", has_text="do not match").wait_for()
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == prior

    model.status[OWNER] = saved
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    trigger.click()
    p.locator("#replace-document").wait_for()
    model.status[OWNER] = saved | {"installation_id": "aa" * 16}
    p.locator("#replace-document").click()
    p.locator("#warning-text", has_text="installation changed").wait_for()
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == prior
    assert p.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not model.bodies("/api/parse")


def test_unverified_or_mismatched_trial_cannot_be_kept_or_retargeted(display_page):  # noqa: F811
    model = display_page
    p = _recovery(model, ready=False)
    assert p.locator("#guided-confirm-btn").is_disabled()
    model.status[OWNER].update(apply_verified=True, effective_hex=None)
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    assert p.locator("#guided-confirm-btn").is_disabled()
    assert "Pending reboot (not active yet)" in p.locator("#guided-recovery-details").inner_text()
    assert "Active" not in p.locator("#guided-recovery-details").inner_text()
    p.locator("#guided-revert-btn").click()
    p.locator("#modal-root[open]").wait_for()
    model.status[OWNER].update(installation_id="0" * 32)
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    p.locator("#modal-footer .mod-btn-write").click()
    p.locator("#warning-text", has_text="changed").wait_for()
    assert not model.bodies("/api/unpersist") and not model.bodies("/api/confirm")


@pytest.mark.parametrize("route,selector", [
    ("/api/confirm", "#guided-confirm-btn"), ("/api/unpersist", "#guided-revert-btn"),
])
def test_recovery_errors_do_not_drop_commands_or_leave_stale_details(display_page, route, selector):  # noqa: F811
    model = display_page
    p = _recovery(model)
    model.failures[route] = (403, {"error": "Administrator required", "needs_sudo": True})
    p.locator(selector).click()
    p.locator("#modal-footer .mod-btn-write").click()
    alert = p.get_by_role("alertdialog")
    alert.wait_for()
    assert "Administrator required" in alert.inner_text()
    assert alert.locator("details.guided-command").evaluate("el => el.open")
    assert f"confirm {OWNER} --installation-id {RECORD} --confirm" in alert.inner_text()
    assert f"unpersist {OWNER} --installation-id {RECORD} --dry-run" in alert.inner_text()
    p.keyboard.press("Escape")
    p.locator("#guided-feedback").wait_for(state="hidden")
    assert "Administrator required" not in p.locator("#modal-body").text_content()
    assert p.locator(selector).is_enabled()


def test_temporary_test_uses_separate_identity_and_status(display_page):  # noqa: F811
    model = display_page
    p = _edit(model)
    p.locator("#guided-trial-btn").click()
    p.locator("#start-display-trial").click()
    p.locator("#trial-dialog[open]").wait_for()
    _status(p, "display_trial")
    assert model.bodies("/api/write")[-1]["connector"] == PORT
    p.locator('[data-decision="undo"]').click()
    _status(p, "invalidated")
    assert model.bodies("/api/trial") == [{"trial_id": "sandbox-trial", "decision": "undo"}]
    assert not model.bodies("/api/unpersist") and not model.bodies(PERSIST)


def test_restricted_installation_files_do_not_look_absent(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    model.replies[INSTALLATIONS_STATUS] = _installations_reply(model, connectors=[])
    model.status[PORT] = {
        "state_label": "access_limited", "issues": ["Run persist-status as administrator."],
        "effective_hex": DISPLAY.hex(),
    }
    model.read()
    _status(p, "access_limited")
    summary_body = p.locator("#status-summary-body").inner_text()
    assert "Polkit" in summary_body and "sudo" in summary_body
    assert p.locator("#status-persisted").inner_text() == "Unavailable"
    assert p.locator("#status-active").inner_text() == "Matches browser copy"
    assert p.locator("#guided-confirm-btn").is_disabled()
    notice = p.locator("#guided-recovery-notice")
    assert "Run persist-status as administrator." in notice.text_content()
    assert PORT in p.locator("#guided-recovery-details code").first.text_content()

    # Discovery lists only managed installations. A bound port can still have a conflict.
    del model.status[PORT]
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    _edit(model)
    issue = "Reboot without this mapping and read the display again before installing."
    model.status[PORT] = {"issues": [issue]}
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    _status(p, "mismatch_needs_investigation")
    assert p.locator("#status-persisted").inner_text() == "Unverified"
    assert issue in p.locator("#status-summary-body").text_content()
    assert issue in p.locator("#guided-delivery-reason").text_content()
    assert issue in notice.text_content()
    assert p.locator("#guided-persist-btn").is_disabled() and p.locator("#mod-persist-btn").is_disabled()
    assert p.locator("#guided-confirm-btn").is_disabled() and p.locator("#guided-revert-btn").is_disabled()
    assert p.locator("#guided-trial-btn").is_enabled()
    model.status[OWNER] = _record(pending_confirmation=False)
    model.replies[INSTALLATIONS_STATUS] = _installations_reply(model, connectors=[OWNER])
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    assert PORT in p.locator("#guided-owner-help code").first.text_content()
    assert OWNER in p.locator("#guided-recovery-details code").first.text_content()
    assert p.locator("#guided-persist-btn").is_disabled() and not model.bodies(PERSIST)

    # A failed check of this display cannot borrow the other display's valid installation.
    model.status[PORT] = {"issues": None}
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    _status(p, "status_fetch_failed")
    assert "Refresh status" in p.locator("#guided-delivery-reason").text_content()
    assert p.locator("#guided-persist-btn").is_disabled() and p.locator("#mod-persist-btn").is_disabled()
    assert p.locator("#guided-trial-btn").is_enabled() and not model.bodies(PERSIST)
    assert OWNER in p.locator("#guided-recovery-details code").first.text_content()
    del model.status[PORT]
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    p.locator("#guided-persist-btn:enabled").wait_for()
    assert issue not in notice.text_content()
    assert issue not in p.locator("#guided-delivery-reason").text_content()
    assert not p.locator("#guided-owner-help").count()


def test_status_requires_matching_evidence_and_tolerates_discovery_failures(display_page):  # noqa: F811
    model = display_page
    p = model.page
    model.replies[INSTALLATIONS_STATUS] = _installations_reply(
        model, connectors=[], list_error="Directory not accessible", list_status=403,
    )
    model.status[PORT] = _record(pending_confirmation=False)
    model.read()
    _status(p, "active_matches_persisted")
    assert "verified" in p.locator("#status-active").inner_text().lower()
    assert "Directory not accessible" in p.locator("#guided-recovery-notice").text_content()
    model.status[PORT]["effective_hex"] = None
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    _status(p, "persisted_pending_reboot")
    assert "unverified" in p.locator("#status-summary-headline").inner_text()
    model.status[PORT]["issues"] = ["Broken service"]
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    _status(p, "mismatch_needs_investigation")
    assert "Broken service" in p.locator("#guided-recovery-notice").text_content()
    model.failures[INSTALLATIONS_STATUS] = (500, {"error": "Backend unavailable"})
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    _status(p, "status_fetch_failed")
    assert p.locator("#guided-confirm-btn").is_disabled()
    assert p.locator("#guided-revert-btn").is_disabled()


def test_failed_discovery_does_not_claim_no_installations(display_page):  # noqa: F811
    model = display_page
    p = model.page
    model.failures[INSTALLATIONS_STATUS] = (403, {"error": "Cannot list installations"})
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    p.locator("#status-manage-btn").click()
    p.locator("#guided-recovery-notice", has_text="Cannot list").wait_for()
    notice = p.locator("#guided-recovery-notice").inner_text()
    assert "Cannot list" in notice and "No recorded installation" not in notice
    p.locator("#guided-recovery-details details.guided-command summary").click()
    assert p.locator("#guided-recovery-details code").all_inner_texts() == [f"sudo {admin_cli()} persist-status"]
    assert p.locator("#guided-confirm-btn").is_disabled() and p.locator("#guided-revert-btn").is_disabled()


def test_late_status_and_window_focus_never_replace_the_current_binding(display_page):  # noqa: F811
    model = display_page
    p = model.page
    model.read()
    _status(p, "loaded_only")
    old = len(model.bodies(INSTALLATIONS_STATUS))
    model.delay.add(INSTALLATIONS_STATUS)
    with p.expect_request("**" + INSTALLATIONS_STATUS):
        p.evaluate("window.dispatchEvent(new Event('focus'));document.dispatchEvent(new Event('visibilitychange'))")
    _status(p, "checking")
    assert len(model.held) == 1
    model.delay.clear()
    model.read(ALT)
    _status(p, "loaded_only")
    assert len(model.bodies(INSTALLATIONS_STATUS)) == old + 2
    model.status[PORT] = _record()
    with p.expect_response("**" + INSTALLATIONS_STATUS):
        model.release()
    assert p.locator("#status-loaded").inner_text().startswith(ALT)
    assert p.locator("#persist-status-bar").get_attribute("data-state-label") == "loaded_only"
    assert p.locator("#guided-recovery-select").input_value() == ""


@pytest.mark.parametrize("width", [360, 1024, 1366])
def test_status_and_stepper_layout_and_appearance(display_page, width):  # noqa: F811
    model = display_page
    p = model.page
    p.set_viewport_size({"width": width, "height": 740})
    model.failures[INSTALLATIONS_STATUS] = (500, {"error": "X" * 2500})
    model.read()
    _status(p, "status_fetch_failed")
    p.locator("#status-summary-headline", has_text="Status unavailable").wait_for()
    for selector in (
        "#guided-home", "#guided-source-section", "#guided-tasks-section",
        "#guided-delivery-bar", "#persist-status-bar", "#status-cell-summary",
    ):
        assert p.locator(selector).evaluate("el => el.scrollWidth <= el.clientWidth")
    values = p.evaluate("""() => {
        const css = s => getComputedStyle(document.querySelector(s));
        const swatch = document.createElement('span');
        document.body.append(swatch);
        function color(token) { swatch.style.color = 'var(--' + token + ')'; return getComputedStyle(swatch).color; }
        const result = {
            heading: css('#status-summary-headline').textTransform === 'none',
            summary: css('#status-summary-body').fontFamily === css('#persist-status-bar').fontFamily,
            error: css('#status-cell-summary').borderLeftColor === color('error'),
            card: css('#guided-home .guided-card').backgroundColor === color('bg-secondary'),
            margin: css('#guided-home h3').margin === '0px',
            visible: document.querySelector('#guided-home').clientHeight > 0,
        };
        swatch.remove();
        return result;
    }""")
    assert all(values.values()), values


@pytest.mark.parametrize("route_state", ["current", "changed", "cancel", "failed"])
def test_service_recovery_is_bound_to_reviewed_journal(display_page, route_state):  # noqa: F811
    screen = display_page
    page = screen.page
    route = "/api/retry-service-reload"
    key = "9a" * 32
    screen.status[OWNER] = {"service_reload_id": key, "issues": ["Service reload failed"]}

    def finish(body):
        del screen.status[OWNER]
        return {"success": True, "connector": OWNER, "action": "service_reloaded"}

    screen.replies[route] = finish
    page.evaluate("EDIDWIZ.statusBar.refresh()")
    page.locator("#status-manage-btn").click()
    button = page.locator("#guided-reload-btn")
    button.wait_for(state="visible")
    page.locator("#guided-recovery-select:enabled").wait_for()
    assert page.locator("#guided-recovery-select").input_value() == OWNER
    assert button.is_enabled() and button.is_visible()
    assert page.locator("#guided-revert-btn").is_disabled()
    assert page.locator("#guided-confirm-btn").is_disabled()
    page.locator("#guided-recovery-details summary").click()
    commands = page.locator("#guided-recovery-details code").all_inner_texts()
    assert commands[-1] == f"sudo {admin_cli()} retry-service-reload {OWNER} --recovery-id {key} --dry-run"
    button.click()
    page.locator("#modal-root[open]").wait_for()
    assert not screen.bodies(route)
    if route_state == "cancel":
        page.keyboard.press("Escape")
    else:
        if route_state == "changed":
            screen.status[OWNER]["service_reload_id"] = "9b" * 32
            page.evaluate("EDIDWIZ.statusBar.refresh()")
        if route_state == "failed":
            screen.failures[route] = (409, {"error": "The service files changed."})
        page.locator("#modal-footer .mod-btn-write").click()
    if route_state == "failed":
        error = page.get_by_role("alertdialog")
        error.wait_for()
        assert "service files changed" in error.inner_text()
        page.keyboard.press("Escape")
    page.locator("#guided-feedback").wait_for(state="hidden")
    expected = [{"connector": OWNER, "recovery_id": key, "confirm": True}]
    assert screen.bodies(route) == (expected if route_state in ("current", "failed") else [])
    assert button.is_hidden() == (route_state == "current")
    assert not screen.bodies("/api/unpersist") and not screen.bodies("/api/confirm")


def test_malformed_recovery_status_does_not_offer_reload(display_page):  # noqa: F811
    screen = display_page
    screen.status[OWNER] = {"service_reload_id": "not a digest"}
    screen.page.evaluate("EDIDWIZ.statusBar.refresh()")
    screen.page.locator("#status-manage-btn").click()
    screen.page.locator("#guided-recovery-notice", has_text="valid status").wait_for()
    assert screen.page.locator("#guided-reload-btn").is_hidden()
    assert "valid status" in screen.page.locator("#guided-recovery-notice").inner_text()


@pytest.mark.parametrize("outcome", ["cancel", "confirm", "changed", "refused"])
def test_group_removal_reviews_saved_owners_even_when_unplugged(display_page, outcome):  # noqa: F811
    screen, page = display_page, display_page.page
    route = "/api/unpersist-group"
    digest = "ab" * 32
    screen.status[PORT] = _record(installation_id="3d" * 16, pending_confirmation=False)
    screen.status[OWNER] = _record(effective_hex=None, apply_verified=False)
    screen.status[ALT] = _record(installation_id="7c" * 16, installed_method="firmware", pending_confirmation=False)
    assert OWNER not in screen.devices
    owners = [
        {"connector": name, "installation_id": screen.status[name]["installation_id"]}
        for name in (PORT, OWNER)
    ]
    screen.replies[route] = lambda body: {"installations": owners, "review_sha256": digest}
    page.evaluate("EDIDWIZ.statusBar.refresh()")
    page.locator("#status-manage-btn").click()
    page.locator("#guided-remove-group").wait_for()
    checked = page.locator("#guided-remove-group-list input:checked")
    choices = page.locator("#guided-remove-group-list input[type=checkbox]")
    review = page.locator("#guided-remove-group-review")
    clear = page.locator("#guided-remove-group-clear")
    assert set(choices.evaluate_all("items => items.map(item => item.value)")) == {PORT, OWNER}
    page.locator(f'#guided-remove-group-list input[value="{PORT}"]').check()
    assert review.is_disabled()
    page.locator(f'#guided-remove-group-list input[value="{OWNER}"]').check()
    if outcome == "cancel":
        # Confirmation elsewhere does not change the installation ID.
        screen.status[OWNER].update(
            pending_confirmation=False, backup_verified=False, issues=["Original backup unavailable"],
        )
    review.click()
    confirm = page.locator("#guided-remove-group-confirm")
    confirm.wait_for()
    preview = {"installations": owners, "dry_run": True}
    assert screen.bodies(route) == [preview]
    for summary in page.locator("#modal-body details.guided-tech-details > summary").all():
        summary.click()
    details = page.locator("#modal-body").inner_text()
    assert all(row["connector"] in details and row["installation_id"] in details for row in owners)
    assert "backup" in details.lower()

    calls = [preview]
    if outcome == "cancel":
        assert f"{OWNER} (pending trial)" not in details and "Original backup unavailable" in details
        page.keyboard.press("Escape")
    elif outcome == "changed":
        screen.status[OWNER]["installation_id"] = "9f" * 16
        page.evaluate("EDIDWIZ.statusBar.refresh()")
        confirm.click()
        page.locator("#warning-text", has_text="changed").wait_for(state="attached")
    else:
        calls.append({"installations": owners, "confirm": True, "review_sha256": digest})
        if outcome == "refused":
            message = "The reviewed installations changed on disk."
            screen.failures[route] = (409, {"error": message})
            confirm.click()
            page.locator("#warning-text", has_text=message).wait_for(state="attached")
        else:
            def removed(body):
                for row in body["installations"]:
                    del screen.status[row["connector"]]
                return {"success": True, "installations": owners}

            screen.replies[route] = removed
            confirm.click()
            page.locator("#modal-root[open] #modal-title", has_text="Installations removed").wait_for()
            receipt = page.locator("#modal-body").inner_text()
            assert PORT in receipt and OWNER in receipt and "backup" in receipt.lower()
            page.keyboard.press("Escape")

    page.locator("#modal-root").wait_for(state="hidden")
    page.locator("#guided-feedback").wait_for(state="hidden")
    assert screen.bodies(route) == calls
    if outcome == "confirm":
        assert page.evaluate("EDIDWIZ.statusBar.owners()") == [ALT]
        assert page.locator("#guided-remove-group").is_hidden()
    else:
        assert set(screen.status) == {PORT, OWNER, ALT}
        if outcome in ("cancel", "refused"):
            assert checked.count() == 2
            if outcome == "cancel":
                clear.click()
                assert choices.count() == 2 and checked.count() == 0
                assert review.is_disabled() and clear.is_disabled()
            else:
                assert review.is_enabled() and clear.is_enabled()
        else:
            assert choices.count() == 2 and checked.count() == 0
            assert review.is_disabled() and clear.is_disabled()
    assert not any(path.startswith("/api/read/") for path, _ in screen.requests)
    assert not any(screen.bodies(path) for path in (
        "/api/write", "/api/write-group", "/api/confirm", "/api/persist", "/api/persist-group", "/api/unpersist",
    ))


def test_interrupted_journal_blocks_batch_but_leaves_unrelated_disconnected_owner(display_page):  # noqa: F811
    screen, page = display_page, display_page.page
    screen.status[PORT] = _record(installation_id="3d" * 16)
    screen.status[ALT] = _record(installation_id="7c" * 16)
    screen.status[OWNER] = _record(effective_hex=None, apply_verified=False, pending_confirmation=False)
    page.evaluate("EDIDWIZ.statusBar.refresh()")
    page.locator("#status-manage-btn").click()
    boxes = page.locator("#guided-remove-group-list input")
    page.locator("#guided-remove-group-list input:enabled").first.wait_for()
    review = page.locator("#guided-remove-group-review")
    select = page.locator("#guided-recovery-select")
    for item in (PORT, OWNER):
        page.locator(f'#guided-remove-group-list input[value="{item}"]').press("Space")
    assert review.is_enabled()

    # A shared recovery record appeared after selection but before the review.
    journal = "/test/transaction-group.json"
    for port, row in screen.status.items():
        row["group_recovery_path"] = journal
        if port != OWNER:
            row.update(transaction_pending=True, apply_verified=False, issues=[f"Recovery record: {journal}"])
    review.press("Enter")
    page.locator("#warning-text", has_text="changed").wait_for(state="attached")
    assert journal in page.locator("#guided-remove-group-notice").inner_text()
    assert review.is_disabled() and all(boxes.nth(i).is_disabled() for i in range(3))
    assert not screen.bodies("/api/unpersist-group")
    select.select_option(PORT)
    assert journal in page.locator("#guided-recovery-notice").inner_text()
    assert page.locator("#guided-revert-btn").is_disabled() and page.locator("#guided-confirm-btn").is_disabled()
    select.select_option(OWNER)
    assert page.locator("#guided-revert-btn").is_enabled()

    # A connector-only journal blocks just that owner.
    for row in screen.status.values():
        del row["group_recovery_path"]
    screen.status[ALT].update(transaction_pending=False, issues=[])
    screen.status[PORT]["issues"] = ["Recovery record: /test/transaction-connector.json"]
    page.evaluate("EDIDWIZ.statusBar.refresh()")
    assert page.locator(f'#guided-remove-group-list input[value="{PORT}"]').is_disabled()
    assert page.locator(f'#guided-remove-group-list input[value="{OWNER}"]').is_enabled()
    assert page.locator(f'#guided-remove-group-list input[value="{ALT}"]').is_enabled()
    assert not page.locator("#guided-remove-group-list input:checked").count()
    assert not screen.bodies("/api/unpersist") and not screen.bodies("/api/confirm")


def test_access_limited_shows_polkit_verify_deadline_and_confirm_fallback(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    limited = _record(
        pending_confirmation=True, apply_verified=False, state_label="access_limited",
        verification_access_limited=True, access_notes=["Backup archive requires administrator access."],
        issues=[], grace_deadline_seconds=420,
    )
    verified = _record(
        pending_confirmation=True, apply_verified=True, state_label="active_matches_persisted",
        verification_access_limited=False, access_notes=[], issues=[], grace_deadline_seconds=420,
    )
    model.status[PORT] = limited
    model.read()
    _status(p, "access_limited")
    summary_body = p.locator("#status-summary-body").inner_text()
    assert "Backup archive requires administrator access." in summary_body
    assert "Verify with Polkit" in summary_body
    assert p.locator("#status-persisted").inner_text() == "Systemd startup service · trial"
    assert not any(body.get("elevate") for body in model.bodies(STATUS))

    p.locator("#status-manage-btn").click()
    verify_btn = p.locator("#guided-verify-polkit-btn")
    p.locator("#guided-verify-polkit-btn:enabled").wait_for()
    assert verify_btn.is_visible() and verify_btn.is_enabled()
    assert p.locator("#guided-confirm-btn").is_disabled()
    notice = p.locator("#guided-recovery-notice").inner_text()
    assert "Backup archive requires administrator access." in notice
    assert "Verify with Polkit" in notice
    assert "420 s" in notice and "60-second warning" in notice
    p.locator("#guided-recovery-details details.guided-command summary").click()
    assert f"sudo {admin_cli()} confirm {PORT} --installation-id {RECORD} --confirm" in (
        p.locator("#guided-recovery-details code").all_inner_texts()
    )

    model.failures[STATUS] = (403, {"error": "Authentication was cancelled. No changes were made.",
                                    "code": "polkit_cancelled"})
    verify_btn.click()
    p.locator("#status-text", has_text="Authentication was cancelled. No changes were made.").wait_for()
    assert not p.locator("#warning-text").text_content()
    assert p.locator("#modal-root").is_hidden()
    assert verify_btn.is_visible() and verify_btn.is_enabled()
    elevated = [body for body in model.bodies(STATUS) if body.get("elevate")]
    assert elevated == [{"connector": PORT, "loaded_hex": DISPLAY.hex(), "elevate": True}]

    del model.failures[STATUS]
    model.replies[STATUS] = lambda body: {
        "connector": body["connector"], **(verified if body.get("elevate") else limited),
    }
    verify_btn.click()
    p.locator("#guided-confirm-btn:enabled").wait_for()
    assert verify_btn.is_hidden()
    _status(p, "trial_ready")
    assert "420 s" in p.locator("#guided-recovery-details").inner_text()


def test_verify_polkit_recovers_from_403_installations_listing(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    model.replies[INSTALLATIONS_STATUS] = _installations_reply(
        model, connectors=[], list_error="Cannot list installations", list_status=403,
    )
    model.status[OWNER] = _record(
        pending_confirmation=True, apply_verified=False, state_label="access_limited",
        verification_access_limited=True, access_notes=["Backup access restricted."], issues=[],
    )

    def verify_list(body):
        model.replies.pop(INSTALLATIONS_STATUS, None)
        return {"connectors": [OWNER]}

    model.replies["/api/installations/verify"] = verify_list
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    p.locator("#status-manage-btn").click()
    verify_btn = p.locator("#guided-verify-polkit-btn")
    p.locator("#guided-verify-polkit-btn:enabled").wait_for()
    assert verify_btn.is_visible() and verify_btn.is_enabled()
    verify_btn.click()
    p.locator(f'#guided-recovery-select option[value="{OWNER}"]').wait_for(state="attached")
    assert model.bodies("/api/installations/verify") == [{}]
    assert not any(body.get("elevate") for body in model.bodies(STATUS))


def test_install_failed_surfaces_errors_and_rollback_details(display_page):  # noqa: F811
    model = display_page
    _installer(model)
    p = _edit(model)
    p.locator("#guided-persist-btn").click()
    p.locator("#persist-check").click()
    p.locator("#persist-confirm").wait_for()
    model.failures[PERSIST] = (500, {
        "error": "Installation failed. Check its status and recovery details.",
        "code": "install_failed",
        "rolled_back": True,
        "errors": ["initramfs rebuild exited 1", "missing edid firmware"],
    })
    p.locator("#persist-confirm").click()
    alert = p.get_by_role("alertdialog")
    alert.wait_for()
    text = alert.inner_text()
    assert "Rollback reported" in text
    assert "initramfs rebuild exited 1" in text
    assert "missing edid firmware" in text


@pytest.mark.parametrize("cancel_stage", ["none", "dry_run", "confirm"])
def test_group_boot_review_discloses_deadline_and_handles_polkit_cancel_calmly(display_page, cancel_stage):  # noqa: F811
    model, p = display_page, display_page.page
    route = "/api/persist-group"
    for connector in (PORT, ALT):
        p.evaluate("""async name => {
            const w = EDIDWIZ.workspace;
            await w.loadConnector(name);
            await w.commit(await w.prepare([{type: "set_base_features", params: {gamma: 2.4}}]));
        }""", connector)
    open_header_menu_item(p, "#drafts-btn")
    boxes = p.locator("#modal-root[open] .workspace-draft input[type=checkbox]")
    boxes.nth(0).check()
    boxes.nth(1).check()
    p.locator("#drafts-review").click()
    p.locator("#check-group-boot").wait_for()

    if cancel_stage == "dry_run":
        model.failures[route] = (403, {"error": "Authentication was cancelled. No changes were made.",
                                       "code": "polkit_cancelled"})
        p.locator("#check-group-boot").click()
        p.locator("#status-text", has_text="Authentication was cancelled. No changes were made.").wait_for()
        assert not p.locator("#warning-text").text_content()
        assert p.locator("#modal-root").is_hidden()
        return

    digest = "ab" * 32
    model.replies[route] = lambda body: {
        "review_sha256": digest,
        "displays": [
            {"connector": name, "paths": [f"/simulated/{name}.bin", f"/simulated/{name}.service"]}
            for name in (PORT, ALT)
        ],
    }
    p.locator("#check-group-boot").click()
    p.locator("#confirm-group-boot").wait_for()
    dialog_text = p.locator("#modal-body").inner_text()
    assert "There is no countdown." not in dialog_text
    assert "5-minute (300 s)" in dialog_text and "60-second warning" in dialog_text

    if cancel_stage == "confirm":
        model.failures[route] = (403, {"error": "Authentication was cancelled. No changes were made.",
                                       "code": "polkit_cancelled"})
        p.locator("#confirm-group-boot").click()
        p.locator("#status-text", has_text="Authentication was cancelled. No changes were made.").wait_for()
        assert not p.locator("#warning-text").text_content()
        assert p.locator("#modal-root").is_hidden()
    else:
        p.keyboard.press("Escape")
        p.locator("#modal-root").wait_for(state="hidden")


def test_unknown_trials_and_pre_op_refusal_do_not_claim_active_trial(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    model.failures["/api/trials"] = (500, {"error": "Trial service down"})
    p.reload()
    _status(p, "trials_unknown")
    assert "Recheck trials" in p.locator("#trial-status-btn").inner_text()
    assert "Trial service down" in p.locator("#status-summary-body").inner_text()
    p.locator("#trial-status-btn").click()
    p.locator("#trial-dialog[open]").wait_for()
    assert "Trial service down" in p.locator("#trial-dialog .trial-sync-error").inner_text()
    assert p.locator("#trial-dialog .trial-sync-error button", has_text="Retry").is_visible()
    del model.failures["/api/trials"]
    p.locator("#trial-dialog .trial-sync-error button", has_text="Retry").click()
    p.locator("#trial-dialog .trial-sync-error").wait_for(state="hidden")
    p.keyboard.press("Escape")

    model.failures["/api/write"] = (403, {
        "error": "This operation requires administrator access. Nothing was applied.",
        "needs_sudo": True,
        "polkit_reason": "pkexec_missing",
    })
    _edit(model)
    p.locator("#guided-trial-btn").click()
    p.locator("#start-display-trial").click()
    alert = p.get_by_role("alertdialog")
    alert.wait_for()
    text = alert.inner_text()
    assert "pkexec is not installed" in text
    assert f"sudo {admin_cli()} write {PORT} edid-modified.bin --dry-run" in text
    alert.locator("#modal-close").click()
    assert p.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert p.locator("#persist-status-bar").get_attribute("data-state-label") != "display_trial"


def test_signal_hardware_button_and_separate_non_wire_fields(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    model.replies[f"/api/signal/{PORT}"] = lambda body: {
        "connector": PORT, "connected": True, "enabled": True, "dpms": "On",
        "width": 3840, "height": 2160, "refresh_hz": 120.0,
        "bpc": None, "pixel_format": None,
        "max_bpc": 12, "colorspace": "BT2020_RGB", "framebuffer_format": "XBGR16161616F",
        "vrr_capable": True, "vrr_active": None, "vrr_mode": "automatic",
        "preferred_mode": "3840x2160@60",
        "debugfs_enriched": False, "debugfs_access_limited": True,
        "sources": ["compositor"], "summary": "3840×2160 @ 120 Hz",
    }
    model.read()
    hw_btn = p.locator("#signal-hardware-btn")
    hw_btn.wait_for(state="visible")
    p.locator("#signal-details-toggle").click()
    details = p.locator("#signal-details-panel").inner_text()
    assert "12-bit cap" in details and "colorimetry, not chroma" in details
    assert "buffer, not wire format" in details and "Auto (fullscreen)" in details
    assert "EDID preferred, not active" in details

    model.failures[f"/api/signal/{PORT}/hardware"] = (403, {
        "error": "Authentication was cancelled. No changes were made.",
        "code": "polkit_cancelled",
    })
    hw_btn.click()
    p.locator("#status-text", has_text="Authentication was cancelled. No changes were made.").wait_for()
    assert not p.locator("#warning-text").text_content()

    del model.failures[f"/api/signal/{PORT}/hardware"]
    model.replies[f"/api/signal/{PORT}/hardware"] = lambda body: {
        "connector": PORT, "connected": True, "enabled": True, "dpms": "On",
        "width": 3840, "height": 2160, "refresh_hz": 120.0,
        "bpc": 10, "pixel_format": "RGB",
        "debugfs_enriched": True, "debugfs_access_limited": False,
        "sources": ["compositor", "debugfs"], "summary": "3840×2160 @ 120 Hz · 10-bit RGB",
    }
    hw_btn.click()
    p.locator("#signal-summary-text", has_text="10-bit RGB").wait_for()
    assert hw_btn.is_hidden()


def test_reset_all_review_confirm_and_temp_override_note(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    model.status[PORT] = _record(
        installed_method="systemd", pending_confirmation=False, apply_verified=True,
    )
    model.status[OWNER] = _record(
        installation_id="ab" * 16, installed_method="udev", pending_confirmation=False,
        apply_verified=False, effective_hex=None,
    )
    model.replies["/api/reset-all"] = lambda body: (
        {
            "review_sha256": REVIEW,
            "installations": [
                {"connector": PORT, "method": "systemd", "mode": "ordinary",
                 "installation_id": RECORD, "outcome": "reviewed", "backups": ["/test/a.bin"], "issue": ""},
                {"connector": OWNER, "method": "udev", "mode": "ordinary",
                 "installation_id": "ab" * 16, "outcome": "reviewed", "backups": ["/test/b.bin"], "issue": ""},
            ],
        }
        if body.get("dry_run")
        else {
            "review_sha256": REVIEW,
            "installations": [
                {"connector": PORT, "method": "systemd", "outcome": "removed", "issue": ""},
                {"connector": OWNER, "method": "udev", "outcome": "removed", "issue": ""},
            ],
        }
    )
    p.reload()
    p.locator("#status-manage-btn", has_text="Installations (2)").click()
    reset_btn = p.locator("#guided-reset-all-btn")
    reset_btn.wait_for(state="visible")
    reset_btn.click()
    confirm_btn = p.locator("#guided-reset-all-confirm")
    confirm_btn.wait_for()
    dialog_text = p.locator("#modal-body").inner_text()
    assert PORT in dialog_text and OWNER in dialog_text
    assert "Systemd service" in dialog_text and "Udev connector rule" in dialog_text
    confirm_btn.click()
    p.locator("#modal-title", has_text="Reset all complete").wait_for()
    assert model.bodies("/api/reset-all") == [
        {"dry_run": True},
        {"confirm": True, "review_sha256": REVIEW},
    ]
    p.keyboard.press("Escape")

    model.status[PORT] = {
        "effective_hex": DISPLAY.hex(),
        "temporary_override_active": True,
        "temporary_override_sha256": "cd" * 32,
        "issues": [],
    }
    p.evaluate("EDIDWIZ.statusBar.refresh()")
    note = p.locator("#guided-temp-override-note")
    note.wait_for(state="visible")
    assert PORT in note.inner_text() and "Display sources" in note.inner_text()


def test_capabilities_hint_and_install_failure_survives_revision_drift(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    model.replies["/api/capabilities"] = lambda body: {
        "polkit_available": False,
        "polkit_reason": "policy_mismatch",
        "admin_cli": admin_cli(),
        "is_root": False,
        "host_environment": {
            "kind": "steamos",
            "firmware_supported": False,
            "firmware_refusal_reason": "SteamOS uses a read-only root filesystem.",
        },
        "secure_boot": {"enabled": True, "can_rebuild_uki": False, "reason": "sbctl not enrolled"},
    }
    p.reload()
    _installer(model)
    _edit(model)
    hint = p.locator("#guided-capability-hint")
    hint.wait_for(state="visible")
    hint_text = hint.inner_text()
    assert "policy does not match" in hint_text
    assert "SteamOS uses a read-only root filesystem." in hint_text
    assert "sbctl not enrolled" in hint_text

    p.locator("#guided-persist-btn").click()
    env_note = p.locator("#persist-env-note")
    env_note.wait_for(state="visible")
    assert "SteamOS" in env_note.inner_text()
    p.locator("#persist-check").click()
    p.locator("#persist-confirm").wait_for()
    model.failures[PERSIST] = (500, {
        "error": "Installation failed.",
        "code": "install_failed",
        "rolled_back": False,
        "backup_path": "/var/lib/edid-wizard/backups/x.bin",
        "errors": ["dracut failed"],
    })
    model.delay.add(PERSIST)
    with p.expect_request("**/api/persist"):
        p.locator("#persist-confirm").click()
    p.evaluate("name => EDIDWIZ.workspace.selectConnector(name)", ALT)
    model.release()
    alert = p.get_by_role("alertdialog")
    alert.wait_for()
    text = alert.inner_text()
    assert "dracut failed" in text
    assert "/var/lib/edid-wizard/backups/x.bin" in text
    assert "Rollback was not confirmed" in text


def test_identify_preserves_connected_unreadable_and_selection(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    model.replies["/api/connectors"] = lambda body: {
        "connectors": [ALT, PORT],
        "connected": [PORT],
        "statuses": {ALT: "disconnected", PORT: "connected"},
    }
    model.replies["/api/status"] = lambda body: {
        "connector_count": 2,
        "connected_displays": [],
        "read_errors": {PORT: "Empty EDID", ALT: "Disconnected"},
        "statuses": {PORT: "connected", ALT: "disconnected"},
    }
    p.reload()
    p.locator("#guided-refresh-btn").click()
    p.locator("#guided-connector-select option", has_text="connected · EDID unavailable").wait_for(state="attached")
    assert p.locator("#guided-connector-select").input_value() == PORT
    labels = p.locator("#guided-connector-select option").all_text_contents()
    assert labels[0].startswith(PORT) and "connected · EDID unavailable" in labels[0]
    assert labels[1] == f"{ALT} · disconnected"


def test_polkit_ready_access_limited_allows_review_and_preserves_verified_on_visibility(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    model.capabilities = {
        "is_root": False,
        "polkit_available": True,
        "polkit_reason": "ready",
        "polkit_detail": "",
        "uses_systemd_udev": True,
        "lockdown_mode": None,
        "default_method": "systemd",
        "persist_methods": {
            "firmware": {"available": True, "reason": ""},
            "systemd": {"available": True, "reason": ""},
            "udev": {"available": True, "reason": ""},
        },
        "host_environment": None,
        "secure_boot": None,
    }
    model.replies["/api/capabilities"] = lambda _body: model.capabilities
    model.replies[INSTALLATIONS_STATUS] = _installations_reply(
        model, connectors=[], list_error="Permission denied", list_status=403,
    )
    model.status[PORT] = {
        "state_label": "access_limited",
        "verification_access_limited": True,
        "issues": ["Backup or system verification needs administrator access."],
        "effective_hex": DISPLAY.hex(),
    }
    p.reload()
    _edit(model, expect_ready=False)
    _status(p, "access_limited")
    assert p.locator("#persist-status-bar").get_attribute("data-polkit-ready") == "true"
    summary_body = p.locator("#status-summary-body").inner_text()
    assert "Administrator verification is needed to inspect saved installations." in summary_body
    assert "Installations check failed:" not in summary_body
    assert p.locator("#guided-persist-btn").is_enabled()
    assert p.locator("#mod-persist-btn").is_enabled()
    assert p.locator("#guided-owner-help").count() == 0

    # Verify with Polkit finds an existing installation, and a passive visibilitychange keeps it.
    verified_rec = _record(
        connector=PORT, pending_confirmation=False, apply_verified=True,
        state_label="active_matches_persisted", verification_access_limited=False,
        issues=[],
    )
    model.replies["/api/installations/verify"] = lambda _body: {"connectors": [PORT]}
    model.replies[STATUS] = lambda body: {"connector": body["connector"], **verified_rec}
    p.locator("#status-manage-btn").click()
    p.locator("#guided-verify-polkit-btn:enabled").click()
    p.locator(f'#guided-recovery-select option[value="{PORT}"]').wait_for(state="attached")
    p.locator("#installations-dialog-close").click()
    p.evaluate("EDIDWIZ.statusBar.refresh({passive: true})")
    p.wait_for_timeout(150)
    assert p.evaluate("EDIDWIZ.statusBar.owners()") == [PORT]
    assert p.evaluate("EDIDWIZ.statusBar.problem()") == ""


def test_push_refresh_and_hdmi_link_dsc_experimental_confirmation(display_page):  # noqa: F811
    model, p = display_page, display_page.page
    model.read()
    # 1. Push higher refresh rate to 165 Hz (exceeds default display range / timing bounds).
    p.locator('[data-wizard-id="push-refresh"]').click()
    p.locator("#guided-inline-panel").wait_for(state="visible")
    p.locator("#wiz-push-hz").fill("165")
    p.locator("#guided-inline-apply:enabled").wait_for()
    p.locator("#guided-inline-apply").click()
    p.locator("#guided-inline-panel").wait_for(state="hidden")
    # Experimental settings stay enabled for Test on display with confirmation checkbox.
    assert p.locator("#guided-trial-btn").is_enabled()
    p.locator("#guided-trial-btn").click()
    p.locator("#trial-allow-experimental").wait_for(state="visible")
    assert p.locator("#start-display-trial").is_disabled()
    p.locator("#trial-allow-experimental").check()
    assert p.locator("#start-display-trial").is_enabled()
    model.replies["/api/write"] = lambda body: {
        "trial_id": "t1", "connector": body["connector"], "state": "active",
        "timeout_seconds": 15, "remaining_seconds": 15,
    }
    p.locator("#start-display-trial").click()
    p.wait_for_timeout(100)
    writes = model.bodies("/api/write")
    assert writes and writes[-1].get("allow_experimental") is True
    p.evaluate("EDIDWIZ.trials?.close?.()")

    # 2. HDMI link & DSC card opens and applies a Force DSC preset.
    p.locator('[data-wizard-id="hdmi-link-dsc"]').click()
    p.locator("#guided-inline-panel").wait_for(state="visible")
    p.get_by_role("button", name="Force DSC 24 Gbit/s (FRL 3)").click()
    p.locator("#guided-inline-apply:enabled").wait_for()
    p.locator("#guided-inline-apply").click()
    p.locator("#guided-inline-panel").wait_for(state="hidden")
    assert p.evaluate("EDIDWIZ.workspace.snapshot().data.review.changed") is True
