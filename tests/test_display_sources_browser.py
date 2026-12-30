"""Both selectors and offline source switching through isolated authenticated browser sessions."""

from __future__ import annotations

from hashlib import sha256
from unittest.mock import Mock

import pytest

from edid_wizard import system
from tests.browser_workspace import ALT, browser, display_page, open_header_menu_item  # noqa: F401
from tests.persist_lab import DISPLAY, PORT, display_variant

pytestmark = pytest.mark.e2e
SLOT = "/api/override-status"
BEFORE = "/api/installation-original"


def _offline(model, data, name):
    page = model.page
    page.locator("#workspace-source", has_text=name).wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") is None
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex") == data.hex()
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not any(model.bodies(path) for path in ("/api/write", "/api/persist", "/api/confirm", "/api/unpersist"))


def test_identify_displays_keeps_both_selectors_and_rejects_a_changed_read(display_page, monkeypatch):  # noqa: F811
    model, page = display_page, display_page.page
    empty = "card0-DP-4"
    model.devices = {empty: b"", PORT: DISPLAY, ALT: DISPLAY}
    model.forward.add("/api/status")
    monkeypatch.setattr(system, "override_status", Mock(side_effect=FileNotFoundError()))
    initial_status_calls = len(model.bodies("/api/status"))
    assert initial_status_calls >= 1
    page.locator("#guided-connector-select").select_option(ALT)
    page.locator("#guided-refresh-btn").click()
    page.locator("#guided-connector-select option", has_text=f"{empty} · disconnected").wait_for(state="attached")
    assert len(model.bodies("/api/status")) == initial_status_calls + 1
    quick, expert = page.locator("#guided-connector-select"), page.locator("#connector-select")
    labels = quick.locator("option").all_text_contents()
    assert labels == expert.locator("option").all_text_contents()
    assert quick.input_value() == expert.input_value() == ALT
    product = f"{int.from_bytes(DISPLAY[10:12], 'little'):04X}"
    assert labels[0].startswith(PORT) and labels[1].startswith(ALT) and labels[2].startswith(empty)
    assert product in labels[0] and product in labels[1] and labels[0].endswith("connected")
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    model.devices[ALT] = display_variant()
    page.locator("#guided-read-btn").click()
    page.locator("#guided-step1-error", has_text="changed since identification").wait_for()
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    del model.devices[empty]
    page.locator("#mode-toggle-expert").click()
    page.locator("#refresh-btn").click()
    page.locator("#guided-connector-select option", has_text=f"{empty} · disconnected").wait_for(state="detached")
    page.locator("#read-btn").click()
    page.locator("#workspace-source", has_text=ALT).wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")


@pytest.mark.parametrize("phase", ["read", "restore"])
def test_identify_during_read_or_draft_restore_cannot_bind_stale_edid(display_page, monkeypatch, phase):  # noqa: F811
    from tests.test_display_drafts import _source

    model, page = display_page, display_page.page
    model.forward.add("/api/status")
    monkeypatch.setattr(system, "override_status", Mock(side_effect=FileNotFoundError()))
    if phase == "restore":
        edited = _source(page, PORT, 2.3)
        page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", ALT)
    path = "/api/modify" if phase == "restore" else "/api/read/" + PORT
    model.delay.add(path)
    page.locator("#mode-toggle-expert").click()
    page.locator("#connector-select").select_option(PORT)
    with page.expect_request("**" + path):
        page.locator("#read-btn").click()
    # The newer Identify sees either a different display or a port with no readable EDID.
    model.devices[PORT] = b"" if phase == "restore" else display_variant()
    page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
    model.devices[PORT] = DISPLAY  # Fulfil the earlier request with its original bytes.
    with page.expect_response("**" + path):
        model.release()
    page.locator("#warning-text", has_text="changed since identification").wait_for(state="attached")
    assert page.evaluate("EDIDWIZ.workspace.snapshot()") is None
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    if phase == "restore":
        assert page.evaluate("EDIDWIZ.workspace.displayDrafts()[0].data.edid_hex") == edited


def test_display_sources_distinguishes_temporary_and_installed_copies(display_page, monkeypatch):  # noqa: F811
    model, page = display_page, display_page.page
    staged, installed = display_variant(), display_variant(2)
    model.status[PORT] = {
        "installed_method": "systemd", "installation_id": "11" * 16, "pending_confirmation": False,
        "installation_sha256": sha256(installed).hexdigest(), "persisted_hex": installed.hex(),
    }
    model.forward.add(SLOT)
    monkeypatch.setattr(system, "override_status", Mock(return_value=system.OverrideStatus(True, DISPLAY, staged)))
    page.locator("#guided-sources-btn").click()
    page.locator("#open-staged-btn").wait_for()
    content = page.locator("#modal-body").text_content()
    assert "Staged · inactive" in content and "systemd · activation unverified" in content
    assert all(sha256(data).hexdigest() in content for data in (DISPLAY, installed, staged))
    assert f"clear-override {PORT} --rescan --dry-run" in content and f"reprobe {PORT} --dry-run" in content
    assert not page.evaluate("EDIDWIZ.workspace.snapshot()")
    page.locator("#open-staged-btn").click()
    _offline(model, staged, PORT + "-temporary.bin")
    assert model.bodies(SLOT) == [{"connector": PORT}, {"connector": PORT, "sha256": sha256(staged).hexdigest()}]
    assert not model.bodies("/api/read/" + PORT)


def test_display_sources_separates_actual_file_and_recorded_digest_on_drift(display_page):  # noqa: F811
    model, page = display_page, display_page.page
    stored, recorded = display_variant(), display_variant(2)
    model.status[PORT] = {
        "installed_method": "systemd", "installation_id": "11" * 16, "pending_confirmation": False,
        "installation_sha256": sha256(recorded).hexdigest(), "persisted_hex": stored.hex(),
        "issues": ["The saved EDID differs from the installation record"],
    }
    model.replies[SLOT] = lambda body: system.OverrideStatus(True, DISPLAY, None).summary(PORT)
    open_header_menu_item(page, "#display-sources-btn")
    page.locator("#modal-body", has_text="Installation record").wait_for()
    text = page.locator("#modal-body").text_content()
    actual, expected = text.split("Installation record")
    assert "Unverified" in actual and sha256(recorded).hexdigest() not in actual
    installed_digest = page.locator(
        "#modal-body .technical-details-list dt:text-is('Installed file SHA-256') + dd code.workspace-digest"
    ).text_content().strip()
    recorded_digest = page.locator(
        "#modal-body .technical-details-list dt:text-is('Recorded SHA-256') + dd code.workspace-digest"
    ).text_content().strip()
    assert installed_digest == sha256(stored).hexdigest()
    assert recorded_digest == sha256(recorded).hexdigest()
    assert installed_digest != recorded_digest
    assert not model.bodies(BEFORE) and not model.bodies("/api/parse")


def test_display_sources_keeps_unknown_distinct_from_disconnected_and_denied(display_page, monkeypatch):  # noqa: F811
    model, page = display_page, display_page.page
    model.forward.add(SLOT)
    model.status[PORT] = {"effective_hex": None}
    read = Mock(return_value=system.OverrideStatus(False, b"", DISPLAY, connection_unknown=True))
    monkeypatch.setattr(system, "override_status", read)
    open_header_menu_item(page, "#display-sources-btn")
    page.locator("#open-staged-btn").wait_for()
    content = page.locator("#modal-body").inner_text()
    assert "Connection unknown" in content and "Disconnected" not in content and "activation unverified" in content
    page.locator("#modal-close").click()
    model.status[PORT] = {"effective_hex": DISPLAY.hex()}
    read.side_effect = PermissionError()
    open_header_menu_item(page, "#display-sources-btn")
    page.locator("#modal-body", has_text="Unavailable").wait_for()
    content = page.locator("#modal-body").inner_text()
    assert sha256(DISPLAY).hexdigest() in content and "No override in the slot" not in content
    assert not page.locator("#open-staged-btn").count() and not model.bodies("/api/parse")


@pytest.mark.parametrize("staged", [True, False])
def test_display_source_previews_for_connected_empty_property(display_page, monkeypatch, staged):  # noqa: F811
    model, page = display_page, display_page.page
    model.forward.add(SLOT)
    model.status[PORT] = {"effective_hex": None}
    current = system.OverrideStatus(True, b"", DISPLAY if staged else None, activation_issue="Empty EDID")
    monkeypatch.setattr(system, "override_status", Mock(return_value=current))
    open_header_menu_item(page, "#display-sources-btn")
    preview = page.locator("#modal-body .guided-command code")
    preview.wait_for(state="attached")
    command = f"clear-override {PORT} --rescan" if staged else f"reprobe {PORT}"
    assert preview.count() == 1 and preview.text_content().endswith(command + " --dry-run")
    assert not model.bodies("/api/write") and not model.bodies("/api/trial/recovery")


def test_changed_temporary_override_preserves_the_editor(display_page, monkeypatch):  # noqa: F811
    model, page = display_page, display_page.page
    model.upload()
    model.forward.add(SLOT)
    read = Mock(return_value=system.OverrideStatus(True, DISPLAY, display_variant()))
    monkeypatch.setattr(system, "override_status", read)
    open_header_menu_item(page, "#display-sources-btn")
    page.locator("#open-staged-btn").wait_for()
    read.return_value = system.OverrideStatus(True, DISPLAY, display_variant(2))
    page.locator("#open-staged-btn").click()
    page.locator("#warning-text", has_text="temporary override changed").wait_for()
    _offline(model, DISPLAY, "fixture.bin")
    assert len(model.bodies("/api/parse")) == 1


def test_open_pre_install_copy_offline_rechecks_detached_installation(display_page):  # noqa: F811
    model, page = display_page, display_page.page
    del model.devices[ALT]
    installed = display_variant()
    record = {
        "installed_method": "systemd", "installation_id": "12" * 16, "pending_confirmation": False,
        "backup_verified": True, "transaction_pending": False, "persisted_hex_source": "override_file",
        "installation_sha256": sha256(installed).hexdigest(), "persisted_hex": installed.hex(),
        "pre_install_sha256": sha256(DISPLAY).hexdigest(), "effective_hex": None,
    }
    model.status[ALT] = record
    page.reload()
    page.locator("#status-manage-btn", has_text="Installations (1)").click()
    trigger = page.locator("#guided-open-original-btn")
    page.locator("#guided-open-original-btn:enabled").wait_for()
    record["pending_confirmation"] = True
    page.evaluate("EDIDWIZ.statusBar.refresh()")
    assert trigger.is_disabled()
    record["pending_confirmation"] = False
    page.evaluate("EDIDWIZ.statusBar.refresh()")
    model.replies[BEFORE] = lambda body: {**body, "edid_hex": installed.hex()}
    trigger.click()
    page.locator("#warning-text", has_text="do not match").wait_for()
    assert not model.bodies("/api/parse")
    model.replies[BEFORE] = lambda body: {**body, "edid_hex": DISPLAY.hex()}
    trigger.click()
    _offline(model, DISPLAY, ALT + "-before-install.bin")
    assert model.bodies(BEFORE)[-1] == {
        "connector": ALT, "installation_id": record["installation_id"], "sha256": record["pre_install_sha256"],
    }
    assert not model.bodies("/api/read/" + ALT)
