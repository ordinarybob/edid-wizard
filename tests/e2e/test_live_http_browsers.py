"""End-to-end GUI walkthroughs over real loopback HTTP in Chromium and Firefox."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from urllib.parse import quote, urlsplit

import pytest
from werkzeug.serving import make_server

from tests.persist_lab import DISPLAY

pytestmark = pytest.mark.e2e

DISCONNECTED = ("card1-DP-1", "card1-DP-2", "card1-HDMI-A-1")
CONNECTED = "card2-HDMI-A-2"


def _available_browsers() -> list[str]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return ["chromium"]
    names: list[str] = []
    with sync_playwright() as playwright:
        chromium_exe = os.environ.get("EDID_WIZARD_TEST_BROWSER") or playwright.chromium.executable_path
        if chromium_exe and Path(chromium_exe).is_file():
            names.append("chromium")
        firefox_exe = os.environ.get("EDID_WIZARD_TEST_FIREFOX") or playwright.firefox.executable_path
        if firefox_exe and Path(firefox_exe).is_file():
            names.append("firefox")
    return names or ["chromium"]


def _launch_browser(playwright, browser_name: str):
    if browser_name == "chromium":
        exe = os.environ.get("EDID_WIZARD_TEST_BROWSER") or playwright.chromium.executable_path
        if not exe or not Path(exe).is_file():
            pytest.skip("Browser tests require Chromium or EDID_WIZARD_TEST_BROWSER")
        return playwright.chromium.launch(
            executable_path=exe,
            headless=True,
            args=["--disable-background-networking"],
        )
    if browser_name == "firefox":
        exe = os.environ.get("EDID_WIZARD_TEST_FIREFOX") or playwright.firefox.executable_path
        if not exe or not Path(exe).is_file():
            pytest.skip("Firefox browser executable not available")
        return playwright.firefox.launch(executable_path=exe, headless=True)
    raise ValueError(f"Unsupported browser: {browser_name}")


@pytest.fixture(params=_available_browsers())
def browser_name(request):
    return request.param


@pytest.fixture
def live_server(monkeypatch):
    pytest.importorskip("flask")
    from edid_wizard import _polkit, _signal, persist, system
    from edid_wizard._polkit_contract import PolkitStatus
    from edid_wizard._signal_contract import SignalReading
    from edid_wizard.web import _persistence, _trials, listener_config
    from edid_wizard.web import app as web

    devices: dict[str, bytes] = {name: b"" for name in DISCONNECTED}
    devices[CONNECTED] = DISPLAY

    def list_connectors():
        return list(devices)

    def is_connected(name, **_kwargs):
        return bool(devices.get(name))

    def read_edid(name, **_kwargs):
        raw = devices.get(name, b"")
        if not raw:
            raise system._EmptyEdid(f"EDID file is empty for connector: {name}")
        return raw

    def override_status(name, allow_empty=False, **_kwargs):
        raw = devices.get(name, b"")
        if not raw and not allow_empty:
            raise FileNotFoundError(name)
        return system.OverrideStatus(bool(raw), raw, None)

    def read_signal(name, **_kwargs):
        if not devices.get(name):
            return SignalReading(
                connector=name,
                connected=False,
                enabled=False,
                sources=("sysfs",),
                summary="Disconnected",
            )
        return SignalReading(
            connector=name,
            connected=True,
            enabled=True,
            dpms="On",
            width=3840,
            height=2160,
            refresh_hz=120.0,
            bpc=10,
            pixel_format="RGB",
            link_status="Good",
            sources=("sysfs",),
            summary="3840×2160 @ 120.00 Hz · 10-bit RGB · Link Good",
        )

    def read_all_signals(**_kwargs):
        return [read_signal(name) for name in devices]

    def persist_status(name, **_kwargs):
        raw = devices.get(name, b"")
        return {
            "connector": name,
            "effective_hex": raw.hex() if raw else None,
            "persisted_hex": None,
            "issues": [],
            "apply_verified": False,
            "installation_id": None,
        }

    def unavailable_polkit(**_kwargs):
        return PolkitStatus(available=False, reason="policy_missing")

    monkeypatch.setattr(web, "list_drm_connectors", list_connectors)
    monkeypatch.setattr(web, "read_edid_from_drm", read_edid)
    monkeypatch.setattr(system, "connector_connected", is_connected)
    monkeypatch.setattr(system, "override_status", override_status)
    monkeypatch.setattr(persist, "list_installations", lambda **_kwargs: [])
    monkeypatch.setattr(persist, "get_persistence_status", persist_status)
    monkeypatch.setattr(_signal, "read_live_signal", read_signal)
    monkeypatch.setattr(_signal, "read_all_live_signals", read_all_signals)
    monkeypatch.setattr(_polkit, "is_polkit_available", lambda **_kwargs: False)
    monkeypatch.setattr(_polkit, "polkit_status", unavailable_polkit)
    for module in (web, _persistence, _trials):
        if hasattr(module, "list_installations"):
            monkeypatch.setattr(module, "list_installations", lambda **_kwargs: [])
        if hasattr(module, "get_persistence_status"):
            monkeypatch.setattr(module, "get_persistence_status", persist_status)
        if hasattr(module, "read_live_signal"):
            monkeypatch.setattr(module, "read_live_signal", read_signal)
        if hasattr(module, "read_all_live_signals"):
            monkeypatch.setattr(module, "read_all_live_signals", read_all_signals)
        if hasattr(module, "is_polkit_available"):
            monkeypatch.setattr(module, "is_polkit_available", lambda **_kwargs: False)
        if hasattr(module, "polkit_status"):
            monkeypatch.setattr(module, "polkit_status", unavailable_polkit)

    app = web.create_app()
    server = make_server("127.0.0.1", 0, app, threaded=True, request_handler=web.LocalRequestHandler)
    port = server.server_port
    app.config.update(listener_config(port))
    stopped = threading.Event()

    def shutdown():
        if not stopped.is_set():
            stopped.set()
            threading.Thread(target=server.shutdown, daemon=True).start()

    app.config["EDID_WIZARD_SHUTDOWN"] = shutdown
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "app": app,
            "origin": f"http://127.0.0.1:{port}",
            "token": app.config["EDID_WIZARD_AUTH_TOKEN"],
            "stopped": stopped,
        }
    finally:
        shutdown()
        thread.join(timeout=5)
        server.server_close()
        app.extensions["edid_wizard_trials"].shutdown()


def test_full_live_http_walkthrough(browser_name, live_server):
    sync = pytest.importorskip("playwright.sync_api")
    origin = live_server["origin"]
    token = live_server["token"]
    stopped = live_server["stopped"]
    launch_url = f"{origin}/#token={quote(token, safe='')}"

    with sync.sync_playwright() as playwright:
        browser = _launch_browser(playwright, browser_name)
        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            accept_downloads=True,
            service_workers="block",
        )
        page = context.new_page()
        timeout = int(os.environ.get("EDID_WIZARD_BROWSER_TIMEOUT_MS", "15000"))
        page.set_default_timeout(timeout)

        page_errors: list[str] = []
        console_errors: list[str] = []
        bad_responses: list[tuple[str, int]] = []
        request_failures: list[tuple[str, str | None]] = []
        expected_empty_read = False

        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text)
            if msg.type == "error" and DISCONNECTED[0] not in msg.text and "400" not in msg.text
            else None,
        )
        page.on("requestfailed", lambda req: request_failures.append((urlsplit(req.url).path, req.failure)))

        def on_response(resp):
            path = urlsplit(resp.url).path
            if expected_empty_read and path == f"/api/read/{DISCONNECTED[0]}" and resp.status == 400:
                return
            if resp.status >= 400:
                bad_responses.append((path, resp.status))

        page.on("response", on_response)
        page.add_init_script("""
            window.__cspViolations = [];
            document.addEventListener("securitypolicyviolation", e => window.__cspViolations.push(e.violatedDirective));
        """)

        try:
            # 1. Auto-login over real HTTP with #token=... stripped.
            with page.expect_response(f"{origin}/api/login") as login_resp:
                page.goto(launch_url)
            assert login_resp.value.status == 200
            assert login_resp.value.headers.get("referrer-policy") == "same-origin"
            page.locator("#guided-home-heading").wait_for()
            assert page.url == f"{origin}/"
            assert token not in page.content()

            # 2. Connected display is ordered first and auto-selected.
            page.locator("#connector-select:enabled").wait_for(state="attached")
            page.wait_for_load_state("networkidle")
            options = page.locator("#guided-connector-select option").all_text_contents()
            assert options[0].startswith(f"{CONNECTED} · ") and "LG TV SSCR2" in options[0]
            assert options[0].endswith(" · connected")
            assert f"{DISCONNECTED[0]} · disconnected" in options[1:]
            assert page.locator("#guided-connector-select").input_value() == CONNECTED
            assert page.locator("#connector-select").input_value() == CONNECTED

            # 3. Switching to Expert mode before loading an EDID still offers clear return controls.
            page.locator("#mode-toggle-expert").click()
            assert page.locator("#mode-toggle-expert").get_attribute("aria-pressed") == "true"
            assert page.locator("#mode-toggle-quick").is_visible()
            quick_bg = page.locator("#mode-toggle-quick").evaluate(
                "el => getComputedStyle(el).backgroundColor"
            )
            assert quick_bg not in ("rgba(0, 0, 0, 0)", "transparent")
            page.locator("#mode-toggle-quick").click()
            assert page.locator("#mode-toggle-quick").get_attribute("aria-pressed") == "true"
            assert page.locator("#guided-home").is_visible()

            # 4. Reading the connected display succeeds over real POST.
            page.locator("#guided-read-btn:enabled").wait_for()
            with page.expect_response(f"{origin}/api/read/{CONNECTED}") as read_resp:
                page.locator("#guided-read-btn").click()
            assert read_resp.value.status == 200
            page.locator("#guided-source", has_text=CONNECTED).wait_for()
            page.locator('#guided-tasks-section [data-wizard-id="cap_refresh"]:enabled').wait_for()
            page.locator('#persist-status-bar[data-state-label="loaded_only"]').wait_for()
            page.locator("#signal-strip").wait_for(state="visible")

            # 5. Identify displays returns model/name metadata.
            with page.expect_response(f"{origin}/api/status") as status_resp:
                page.locator("#guided-refresh-btn").click()
            assert status_resp.value.status == 200
            disconnected = page.locator("#guided-connector-select option", has_text="disconnected")
            disconnected.first.wait_for(state="attached")
            identified_labels = page.locator("#guided-connector-select option").all_text_contents()
            assert identified_labels[0].startswith(CONNECTED) and "LG TV SSCR2" in identified_labels[0]
            assert identified_labels[0].endswith("connected")

            # 6. Reading a disconnected port reports a plain-English error (not a 403/URL error).
            expected_empty_read = True
            page.locator("#guided-connector-select").select_option(DISCONNECTED[0])
            with page.expect_response(f"{origin}/api/read/{DISCONNECTED[0]}") as empty_resp:
                page.locator("#guided-read-btn").click()
            assert empty_resp.value.status == 400
            page.locator("#guided-step1-error", has_text="No display is currently detected").wait_for()
            assert "URL" not in page.locator("#guided-step1-error").inner_text()
            expected_empty_read = False

            page.locator("#guided-connector-select").select_option(CONNECTED)
            with page.expect_response(f"{origin}/api/read/{CONNECTED}") as reread_resp:
                page.locator("#guided-read-btn").click()
            assert reread_resp.value.status == 200
            page.locator("#guided-source", has_text=CONNECTED).wait_for()
            page.locator('#guided-tasks-section [data-wizard-id="cap_refresh"]:enabled').wait_for()

            # 7. Display sources works over real POST.
            with page.expect_response(f"{origin}/api/override-status") as slot_resp:
                page.locator("#guided-sources-btn").click()
            assert slot_resp.value.status == 200
            page.locator("#modal-root[open]").wait_for()
            page.locator("#modal-close").click()
            page.locator("#modal-root[open]").wait_for(state="detached")

            # 8. Quick fix inline wizard modifies over real POST and applies to the browser copy.
            with page.expect_response(f"{origin}/api/modify") as wiz_resp:
                page.locator('[data-wizard-id="cap_refresh"]').click()
            assert wiz_resp.value.status == 200
            page.locator("#guided-inline-panel").wait_for(state="visible")
            if page.locator("#wiz-max-hz").input_value() != "120":
                with page.expect_response(f"{origin}/api/modify") as wiz_resp:
                    page.locator("#wiz-max-hz").fill("120")
                assert wiz_resp.value.status == 200
            page.locator("#guided-inline-live").wait_for(state="visible")
            page.locator("#guided-inline-apply:enabled").wait_for()
            page.locator("#guided-inline-apply").click()
            page.locator("#guided-inline-panel").wait_for(state="hidden")
            page.locator("#guided-feedback", has_text="Applied to browser copy").wait_for()

            # 9. Enter Expert editor, edit a field via Organizer dialog, export, then return via Quick fix toggle.
            page.locator("#guided-expert-btn").click()
            assert page.locator("#mode-toggle-quick").is_visible()
            quick_bg = page.locator("#mode-toggle-quick").evaluate(
                "el => getComputedStyle(el).backgroundColor"
            )
            assert quick_bg not in ("rgba(0, 0, 0, 0)", "transparent")
            for area in ("extensions", "modes", "timings"):
                page.locator(f'#organizer [data-area="{area}"]').click()
            page.locator('#organizer [data-operation="set_base_features"]').click()
            dlg = page.locator(".ew-dialog[open]")
            dlg.locator('[data-field="gamma"]').fill("2.40")
            with page.expect_response(f"{origin}/api/modify") as edit_resp:
                dlg.get_by_role("button", name="Review changes", exact=True).click()
            assert edit_resp.value.status == 200
            dlg.get_by_role("button", name="Apply changes", exact=True).click()
            page.locator(".ew-dialog").wait_for(state="detached")

            if not page.locator("#mod-export-btn").is_visible():
                page.locator("#header-file-menu > summary").click()
            page.locator("#mod-export-btn").click()
            page.locator("#export-download").wait_for()
            with page.expect_download() as download_info, page.expect_response(f"{origin}/api/export") as export_resp:
                page.locator("#export-download").click()
            assert export_resp.value.status == 200
            saved_bytes = Path(download_info.value.path()).read_bytes()
            assert len(saved_bytes) == len(DISPLAY) and saved_bytes != DISPLAY

            page.locator("#mode-toggle-quick").click()
            assert page.locator("#mode-toggle-quick").get_attribute("aria-pressed") == "true"
            assert page.locator("#guided-home").is_visible()

            # 9b. Real multipart/form-data upload to /api/import over loopback HTTP.
            csrf_token = page.evaluate('document.querySelector(\'meta[name="csrf-token"]\').content')
            import_resp = context.request.post(
                f"{origin}/api/import",
                headers={"X-CSRF-Token": csrf_token, "Origin": origin},
                multipart={"file": {"name": "upload.bin", "mimeType": "application/octet-stream", "buffer": DISPLAY}},
            )
            assert import_resp.status == 200
            assert import_resp.json()["edid_hex"] == DISPLAY.hex()

            # 10. Stop server sends real POST /api/shutdown and displays stopped state.
            if not page.locator("#stop-server-btn").is_visible():
                page.locator("#header-more-menu > summary").click()
            page.locator("#stop-server-btn").click()
            with page.expect_response(f"{origin}/api/shutdown") as shutdown_resp:
                page.locator("#confirm-stop-server-btn").click()
            assert shutdown_resp.value.status == 200
            page.locator("#server-stopped-banner").wait_for()
            assert "EDID Wizard server stopped" in page.locator("#server-stopped-banner").inner_text()
            assert stopped.wait(timeout=5)

            assert page_errors == []
            assert console_errors == []
            assert page.evaluate("window.__cspViolations") == []
            assert bad_responses == []
            assert request_failures == []
        finally:
            context.close()
            browser.close()


def test_login_origin_null_403_and_needs_sudo_paths(browser_name, live_server):
    sync = pytest.importorskip("playwright.sync_api")
    origin = live_server["origin"]
    token = live_server["token"]

    with sync.sync_playwright() as playwright:
        browser = _launch_browser(playwright, browser_name)
        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            accept_downloads=True,
            service_workers="block",
        )
        page = context.new_page()
        page.set_default_timeout(int(os.environ.get("EDID_WIZARD_BROWSER_TIMEOUT_MS", "15000")))
        page_errors: list[str] = []
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        try:
            # 1. Server rejects Origin: null on /api/login with HTTP 403.
            login_page = context.request.get(f"{origin}/")
            assert login_page.status == 200
            rejected = context.request.post(
                f"{origin}/api/login",
                headers={"Origin": "null"},
                data={"token": token},
            )
            assert rejected.status == 403

            # 2. login.js surfaces HTTP 403 clearly in #message without redirecting.
            def reject_origin_null(route):
                route.fulfill(
                    status=403,
                    content_type="application/json",
                    body='{"error":"Origin null rejected"}',
                )

            page.route(f"{origin}/api/login", reject_origin_null)
            page.goto(f"{origin}/")
            page.locator("#token").fill(token)
            page.locator('#login button[type="submit"]').click()
            page.locator("#message", has_text="Origin null rejected").wait_for()
            assert page.url == f"{origin}/"
            page.unroute(f"{origin}/api/login")

            # 3. Sign in normally, then verify mocked needs_sudo responses in Quick fix and Expert.
            with page.expect_response(f"{origin}/api/login") as ok_login:
                page.goto(f"{origin}/#token={quote(token, safe='')}")
            assert ok_login.value.status == 200
            page.locator("#guided-home-heading").wait_for()
            page.wait_for_load_state("networkidle")

            def deny_read(route):
                route.fulfill(
                    status=403,
                    content_type="application/json",
                    body='{"error":"Permission denied","needs_sudo":true,"command":"sudo edid-wizard read"}',
                )

            page.route(f"{origin}/api/read/{CONNECTED}", deny_read)
            page.locator("#guided-read-btn:enabled").wait_for()
            page.locator("#guided-read-btn").click()
            page.locator("#guided-step1-error", has_text="Permission denied").wait_for()

            page.locator("#mode-toggle-expert").click()
            page.locator("#read-btn").click()
            alert = page.get_by_role("alertdialog")
            alert.wait_for()
            assert "Administrator" in alert.inner_text() or "Permission denied" in alert.inner_text()
            page.keyboard.press("Escape")
            page.locator("#modal-root").wait_for(state="hidden")
            page.unroute(f"{origin}/api/read/{CONNECTED}")

            assert page_errors == []
        finally:
            context.close()
            browser.close()


def test_auto_shutdown_when_last_tab_closes(browser_name, live_server):
    import time

    from edid_wizard.web._lifecycle import ClientLifecycle

    sync = pytest.importorskip("playwright.sync_api")
    app = live_server["app"]
    origin = live_server["origin"]
    token = live_server["token"]
    stopped = live_server["stopped"]
    launch_url = f"{origin}/#token={quote(token, safe='')}"

    lifecycle = ClientLifecycle(
        grace_seconds=0.6,
        heartbeat_timeout=10.0,
        startup_timeout=10.0,
        heartbeat_interval_ms=250,
    )
    app.config["EDID_WIZARD_AUTO_SHUTDOWN"] = lifecycle
    lifecycle.start(app.extensions["edid_wizard_trials"], app.config["EDID_WIZARD_SHUTDOWN"])

    def wait_for_count(expected: int, timeout_s: float = 4.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if lifecycle.active_count() == expected:
                return
            time.sleep(0.05)
        assert lifecycle.active_count() == expected

    with sync.sync_playwright() as playwright:
        browser = _launch_browser(playwright, browser_name)
        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            accept_downloads=True,
            service_workers="block",
        )
        page1 = context.new_page()
        page_errors: list[str] = []
        page1.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page1.set_default_timeout(int(os.environ.get("EDID_WIZARD_BROWSER_TIMEOUT_MS", "15000")))
        try:
            # 1. Opening the launch URL authenticates and registers Tab 1 via heartbeat.
            with page1.expect_response(f"{origin}/api/session/heartbeat") as hb_resp:
                page1.goto(launch_url)
            assert hb_resp.value.status == 200
            page1.locator("#connector-select:enabled").wait_for(state="attached")
            wait_for_count(1)
            assert not stopped.is_set()

            # 2. Reloading Tab 1 extends grace and keeps the server alive past grace_seconds.
            page1.reload()
            page1.locator("#connector-select:enabled").wait_for(state="attached")
            page1.wait_for_timeout(900)
            assert not stopped.is_set()
            wait_for_count(1)

            # 3. Opening Tab 2 and closing Tab 1 keeps the server alive.
            page2 = context.new_page()
            page2.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page2.set_default_timeout(int(os.environ.get("EDID_WIZARD_BROWSER_TIMEOUT_MS", "15000")))
            with page2.expect_response(f"{origin}/api/session/heartbeat") as hb2_resp:
                page2.goto(f"{origin}/")
            assert hb2_resp.value.status == 200
            page2.locator("#connector-select:enabled").wait_for(state="attached")
            wait_for_count(2)

            page1.close()
            page2.wait_for_timeout(900)
            assert not stopped.is_set()
            wait_for_count(1)

            # 4. Closing the last remaining tab sends pagehide leave and shuts down cleanly.
            page2.close()
            assert stopped.wait(timeout=4.0)
            assert page_errors == []
        finally:
            lifecycle.stop()
            context.close()
            browser.close()
