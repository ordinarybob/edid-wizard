"""Privilege denials expose safe recovery choices without executing or echoing commands."""

from __future__ import annotations

import re

import pytest

from edid_wizard.persist._state import admin_cli
from tests import browser_workspace
from tests.persist_lab import DISPLAY, PORT

pytestmark = pytest.mark.e2e

browser = browser_workspace.browser
display_page = browser_workspace.display_page
INSTALLATION = "35" * 16


@pytest.mark.parametrize(("route", "button", "status"), [
    ("/api/confirm", "#guided-confirm-btn", 403),
    ("/api/confirm", "#guided-confirm-btn", 409),
    ("/api/unpersist", "#guided-revert-btn", 403),
])
def test_recovery_refusal_never_suggests_a_new_install_or_accepts_a_remote_command(
    display_page, route, button, status,
):
    screen, page = display_page, display_page.page
    screen.status[PORT] = {
        "installation_id": INSTALLATION, "installed_method": "systemd", "pending_confirmation": True,
        "systemd_service_enabled": True, "effective_hex": DISPLAY.hex(), "persisted_hex": DISPLAY.hex(),
        "apply_verified": True,
    }
    page.reload()
    page.locator("#status-manage-btn", has_text="pending").click()
    page.locator(button + ":enabled").click()
    page.locator("#modal-root[open]").wait_for()
    screen.failures[route] = status, {
        "error": "Verification refused <i>for this trial</i>", "needs_sudo": status == 403,
        "suggested_cmd": "untrusted command text", "instructions": "execute untrusted command text",
    }
    screen.status[PORT]["apply_verified"] = False
    page.locator("#modal-footer .mod-btn-write").click()
    alert = page.get_by_role("alertdialog")
    alert.wait_for()
    assert re.search(rf"for {re.escape(PORT)}(?: · |$)", alert.locator("h2").inner_text())
    assert "Verification refused <i>for this trial</i>" in alert.inner_text()
    assert not alert.locator("i").count()
    details = alert.locator("details.guided-command")
    if not details.evaluate("el => el.open"):
        details.locator("summary").click()
    assert "untrusted command text" not in alert.inner_text()
    commands = alert.locator("code").all_inner_texts()
    assert commands == [
        f"sudo {admin_cli()} persist-status {PORT}",
        f"sudo {admin_cli()} unpersist {PORT} --installation-id {INSTALLATION} --dry-run",
    ]
    page.keyboard.press("Escape")
    page.locator("#modal-root").wait_for(state="hidden")
    assert page.locator("#guided-confirm-btn").is_disabled()
    assert screen.bodies(route) == [{"installation_id": INSTALLATION, "connector": PORT, "confirm": True}]
    assert not screen.bodies("/api/persist")
    assert not screen.bodies("/api/write")
