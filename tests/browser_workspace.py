"""Isolated browser fixture. Only document requests reach the authenticated Flask test client."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from tests.persist_lab import DISPLAY, PORT

ALT = "card1-DP-1"
ORIGIN = "http://127.0.0.1:5000"
DOCUMENT = {
    "/api/connectors", "/api/catalog", "/api/diff", "/api/modify", "/api/import", "/api/parse",
    "/api/timing-preview",
    "/api/import/recovery", "/api/import/complete", "/api/import/defaults",
    "/api/import/copy-extensions", "/api/import/replace-extensions", "/api/import/inf-extension",
    "/api/import/cru-file-copy", "/api/import/cru-extension-copy", "/api/import/cru-indexed-copy",
    "/api/export", "/api/vic-table", "/api/hw-limits", "/api/read/" + PORT, "/api/read/" + ALT,
    "/api/signal", "/api/signal/" + PORT, "/api/signal/" + ALT, "/api/diagnose",
    "/api/capabilities", "/api/shutdown", "/api/status",
}


def display_with_cta_timing() -> bytes:
    """Real base timing and a separate, valid CTA 1080p60 detailed timing."""
    from edid_wizard.modifier.dtd import add_detailed_timing
    from edid_wizard.parser import parse_edid

    base = bytearray(DISPLAY[:128])
    base[126] = 1
    base[127] = -sum(base[:127]) & 255
    cta = bytearray(128)
    cta[:4] = b"\x02\x03\x04\x00"
    cta[127] = -sum(cta[:127]) & 255
    return add_detailed_timing(
        parse_edid(bytes(base + cta)),
        pixel_clock_khz=148500, h_active=1920, h_blanking=280,
        h_front_porch=88, h_sync_width=44, v_active=1080, v_blanking=45,
        v_front_porch=4, v_sync_width=5, h_sync_positive=True, v_sync_positive=True,
        interlaced=False, target="cta",
    ).raw


@pytest.fixture(scope="module")
def browser():
    pytest.importorskip("flask")
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as playwright:
        executable = os.environ.get("EDID_WIZARD_TEST_BROWSER") or playwright.chromium.executable_path
        if not Path(executable).is_file():
            pytest.skip("Browser tests require Chromium or EDID_WIZARD_TEST_BROWSER")
        instance = playwright.chromium.launch(
            executable_path=executable, headless=True, args=["--disable-background-networking"],
        )
        try:
            yield instance
        finally:
            instance.close()


class DisplayPage:
    """A fresh authenticated tab, two display records and no access to any real service."""

    def __init__(self, page, monkeypatch):
        from edid_wizard import _polkit, _signal
        from edid_wizard._polkit_contract import PolkitStatus
        from edid_wizard._signal_contract import SignalReading
        from edid_wizard.web import _persistence, _trials
        from edid_wizard.web import app as web
        from tests.web_helpers import authenticated_client

        self.page = page
        self.devices = {PORT: DISPLAY, ALT: DISPLAY}
        self.requests = []
        self.errors = []
        self.trials = []
        self.forward = set()
        self.replies = {}
        self.held = []
        self.delay = set()
        self.failures = {}
        self.missing_csrf = []
        self.status = {}

        def read(name):
            if not self.devices.get(name):
                raise OSError("Simulated disconnection")
            return self.devices[name]

        def read_signal(name, **kwargs):
            if not self.devices.get(name):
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

        def read_all_signals(**kwargs):
            return [read_signal(name) for name in self.devices]

        def unavailable_polkit(**kwargs):
            return PolkitStatus(available=False, reason="policy_missing")

        monkeypatch.setattr(web, "list_drm_connectors", lambda: list(self.devices))
        monkeypatch.setattr(web, "read_edid_from_drm", read)
        monkeypatch.setattr(web.system, "connector_connected", lambda name, **kwargs: bool(self.devices.get(name)))
        monkeypatch.setattr(_signal, "read_live_signal", read_signal)
        monkeypatch.setattr(_signal, "read_all_live_signals", read_all_signals)
        monkeypatch.setattr(_polkit, "is_polkit_available", lambda **kwargs: False)
        monkeypatch.setattr(_polkit, "polkit_status", unavailable_polkit)
        monkeypatch.setattr(
            web,
            "_persistence_capabilities",
            lambda _host, _sb: {
                "uses_systemd_udev": True,
                "lockdown_mode": None,
                "default_method": "systemd",
                "persist_methods": {
                    "firmware": {"available": True, "reason": ""},
                    "systemd": {"available": True, "reason": ""},
                    "udev": {"available": True, "reason": ""},
                },
            },
        )
        for module in (web, _persistence, _trials):
            if hasattr(module, "read_live_signal"):
                monkeypatch.setattr(module, "read_live_signal", read_signal)
            if hasattr(module, "read_all_live_signals"):
                monkeypatch.setattr(module, "read_all_live_signals", read_all_signals)
            if hasattr(module, "is_polkit_available"):
                monkeypatch.setattr(module, "is_polkit_available", lambda **kwargs: False)
            if hasattr(module, "polkit_status"):
                monkeypatch.setattr(module, "polkit_status", unavailable_polkit)
        self.client = authenticated_client(web.create_app(), csrf=False)
        page.on("pageerror", lambda error: self.errors.append(error.message))
        page.route("**/*", self._route)
        timeout = int(os.environ.get("EDID_WIZARD_BROWSER_TIMEOUT_MS", "4500"))
        if not 1 <= timeout <= 180_000:
            raise ValueError("EDID_WIZARD_BROWSER_TIMEOUT_MS must be between 1 and 180000")
        page.set_default_timeout(timeout)
        page.goto(ORIGIN + "/#token=discard-this-fragment")
        page.locator("#connector-select:enabled").wait_for(state="attached")

    def read(self, connector=PORT):
        quick_sel = self.page.locator("#guided-connector-select")
        if quick_sel.is_visible():
            quick_sel.select_option(connector)
            self.page.locator("#guided-read-btn").click()
            self.page.locator("#guided-source", has_text=connector).wait_for(state="attached")
        else:
            self.page.locator("#connector-select").select_option(connector)
            self.page.locator("#read-btn").click()
            self.page.locator("#workspace-source", has_text=connector).wait_for(state="attached")

    def upload(self, data=DISPLAY):
        self.page.locator("#file-input").set_input_files({
            "name": "fixture.bin", "mimeType": "application/octet-stream", "buffer": data,
        })
        self.page.locator("#workspace-source", has_text="Offline file").wait_for(state="attached")

    def release(self):
        path, route, body = self.held.pop(0)
        self._respond(path, route, body)

    def bodies(self, path):
        return [body for name, body in self.requests if path == name]

    def _route(self, route):
        request = route.request
        address = urlsplit(request.url)
        if address.netloc != "127.0.0.1:5000" or address.scheme != "http":
            self.errors.append("Unexpected external request")
            route.abort()
            return
        path = address.path
        content_type = request.headers.get("content-type", "")
        body = json.loads(request.post_data_buffer) if content_type.startswith("application/json") else {}
        if path.startswith("/api/"):
            self.requests.append((path, body))
            if request.method == "POST" and not request.headers.get("x-csrf-token"):
                self.missing_csrf.append(path)
        if path in self.delay:
            self.held.append((path, route, body))
            return
        self._respond(path, route, body)

    def _dispatch(self, path, route):
        request = route.request
        headers = {
            k: v for k, v in request.headers.items() if k.lower() in ("content-type", "x-csrf-token", "origin")
        }
        response = self.client.open(path, method=request.method, headers=headers, data=request.post_data_buffer)
        route.fulfill(status=response.status_code, body=response.data, headers={
            k: v for k, v in response.headers.items() if k.lower() not in ("set-cookie", "content-length")
        })

    def _respond(self, path, route, body):
        if path in self.failures:
            status, data = self.failures[path]
            route.fulfill(status=status, json=data)
        elif path in self.replies:
            route.fulfill(status=200, json=self.replies[path](body))
        elif path in self.forward:
            self._dispatch(path, route)
        elif path == "/api/installations":
            route.fulfill(json={"connectors": list(self.status)})
        elif path == "/api/installations/status":
            connector = body.get("connector")
            names = sorted(self.status)
            targets = list(dict.fromkeys(([connector] if connector else []) + names))
            statuses = {
                name: {
                    "connector": name, "effective_hex": DISPLAY.hex(), "persisted_hex": None, "issues": [],
                    "apply_verified": False, "installation_id": None, **self.status.get(name, {}),
                }
                for name in targets
            }
            route.fulfill(json={
                "connectors": names, "statuses": statuses,
                "host_environment": None, "secure_boot": None,
                "list_error": None, "list_status": 0,
            })
        elif path == "/api/persist-status":
            connector = body.get("connector", PORT)
            route.fulfill(json={
                "connector": connector, "effective_hex": DISPLAY.hex(), "persisted_hex": None, "issues": [],
                "apply_verified": False, "installation_id": None, **self.status.get(connector, {}),
            })
        elif path == "/api/trials":
            route.fulfill(json={"trials": self.trials})
        elif path == "/api/write":
            trial = {
                "trial_id": "sandbox-trial", "connector": body["connector"], "state": "pending",
                "apply_verified": True, "activation": "active", "pending_confirmation": True,
                "backup_path": "/simulated/backup.bin", "timeout_seconds": body["timeout_seconds"],
                "seconds_remaining": body["timeout_seconds"],
                "sha256": hashlib.sha256(bytes.fromhex(body["edid_hex"])).hexdigest(),
            }
            self.trials.insert(0, trial)
            route.fulfill(json=trial)
        elif path == "/api/trial":
            trial = next(t for t in self.trials if t["trial_id"] == body["trial_id"])
            if body.get("decision") == "refresh_signal":
                route.fulfill(json=trial)
            else:
                state = {"keep": "kept", "undo": "reverted"}[body["decision"]]
                trial.update(
                    state=state, apply_verified=state == "kept", pending_confirmation=False, seconds_remaining=0,
                )
                route.fulfill(json=trial)
        elif path in DOCUMENT or path in ("/", "/favicon.ico") or path.startswith(("/static/", "/api/signal/")):
            self._dispatch(path, route)
        else:
            self.errors.append("Unexpected request " + path)
            route.abort()


def open_header_menu_item(page, item_id):
    """Open the enclosing header <details> menu if needed, then click item_id."""
    item = page.locator(item_id)
    if not item.is_visible():
        parent_summary = item.locator("xpath=ancestor::details[1]/summary")
        if parent_summary.count():
            parent_summary.first.click()
    item.click()


def select_option_matching(select_locator, prefix):
    """Select an option whose trimmed text equals prefix or starts with prefix + ' (' / ' ·'."""
    value = select_locator.evaluate(
        """(el, pfx) => {
            const opts = [...el.options];
            const exact = opts.find(o => o.text.trim() === pfx);
            if (exact) return exact.value;
            const match = opts.find(o => {
                const t = o.text.trim();
                return t.startsWith(pfx + " (") || t.startsWith(pfx + " ·");
            });
            return match ? match.value : null;
        }""",
        prefix,
    )
    if value is None:
        available = select_locator.locator("option").all_text_contents()
        raise AssertionError(f"No option matching {prefix!r} in {available!r}")
    select_locator.select_option(value)


@pytest.fixture
def display_page(browser, monkeypatch):
    context = browser.new_context(viewport={"width": 1366, "height": 768}, service_workers="block")
    try:
        display = DisplayPage(context.new_page(), monkeypatch)
        yield display
        assert not display.errors
        assert not display.missing_csrf
    finally:
        context.close()
