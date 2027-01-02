"""Browser resources and edit routes through the production authentication handshake."""

from __future__ import annotations

import json
from html.parser import HTMLParser

import pytest

from tests.browser_workspace import display_with_cta_timing

pytest.importorskip("flask")


@pytest.fixture
def client():
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    return authenticated_client(create_app())


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.html = html
        self.elements = {}
        self.assets = []
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = dict(attrs)
        if "id" in node:
            assert node["id"] not in self.elements, "Duplicate ID " + node["id"]
            self.elements[node["id"]] = node
        self.tags.append((tag, node))
        if tag == "script":
            self.assets.append(node["src"])
        if tag == "link" and node.get("rel") == "stylesheet":
            self.assets.append(node["href"])


@pytest.fixture
def page(client):
    response = client.get("/")
    assert response.status_code == 200
    return Page(response.get_data(as_text=True))


def test_status_strings_cover_offline_installation_and_recovery(client):
    response = client.get("/static/strings.json")
    assert response.status_code == 200
    payload = json.loads(response.data)
    assert {
        "none", "file", "unbound", "display_trial", "loaded_only", "active_matches_persisted",
        "persisted_pending_reboot", "persisted_drifted_from_loaded", "mismatch_needs_investigation",
        "status_fetch_failed", "access_limited", "trial_ready", "trial_waiting", "checking",
    }.issubset(payload)
    for item in payload.values():
        for key in ("headline", "body"):
            assert isinstance(item[key], str) and item[key].strip()


def test_authenticated_page_serves_each_local_resource_once(page, client):
    assert len(page.assets) == len(set(page.assets))
    for url in page.assets:
        assert url.startswith("/static/") and "?" not in url
        reply = client.get(url)
        assert reply.status_code == 200 and reply.data.strip(), url
        assert reply.mimetype in ("application/javascript", "text/javascript", "text/css")
    for name in ("workspace_ui", "workspace_trials", "session_recorder", "tooltips"):
        assert page.assets.index("/static/" + name + ".js") < page.assets.index("/static/app.js")
    scripts = {node["src"]: node for tag, node in page.tags if tag == "script"}
    for name in ("signal", "test_patterns", "probe_log", "diagnose"):
        url = f"/static/{name}.js"
        assert url in scripts
        assert "defer" not in scripts[url] and "async" not in scripts[url]
        assert page.assets.index(url) < page.assets.index("/static/app.js")
    assert "/static/workspace_fields.js" not in page.assets
    for name in ("status_bar", "guided_flow"):
        assert page.assets.index("/static/app.js") < page.assets.index("/static/" + name + ".js")


def test_more_menu_includes_diagnose_and_probe_log_before_danger_section(page):
    html = page.html
    menu_start = html.index('id="header-more-menu"')
    menu_end = html.index("</details>", menu_start)
    menu_html = html[menu_start:menu_end]

    assert 'id="more-diagnose-btn"' in menu_html
    assert 'id="more-probe-log-btn"' in menu_html
    assert ("button", page.elements["more-diagnose-btn"]) in page.tags
    assert ("button", page.elements["more-probe-log-btn"]) in page.tags
    assert "disabled" in page.elements["more-diagnose-btn"]
    assert "menu-item-danger" not in page.elements["more-probe-log-btn"].get("class", "").split()

    diagnose_pos = menu_html.index('id="more-diagnose-btn"')
    probe_pos = menu_html.index('id="more-probe-log-btn"')
    danger_pos = menu_html.index("menu-item-danger")
    assert diagnose_pos < danger_pos
    assert probe_pos < danger_pos
    assert "<hr" in menu_html[probe_pos:danger_pos]


def test_page_distinguishes_editor_actions_and_device_operations(page):
    elements = page.elements
    for name in ("guided-home", "guided-read-btn", "persist-status-bar", "mode-toggle",
                 "guided-inline-panel", "guided-delivery-bar", "installations-dialog",
                 "guided-trial-reason", "wiz-live", "wiz-download-draft",
                 "organizer", "toggle-inspector-btn", "toggle-hex-btn", "expert-owner-help",
                 "mod-preview-btn", "mod-export-btn", "mod-reset-btn", "mod-write-reason"):
        assert name in elements
    for name in ("guided-confirm-btn", "mod-write-btn", "mod-persist-btn"):
        assert "disabled" in elements[name]
    for retired in ("mod-apply-btn", "mod-write-debugfs-details", "mod-actions-expert"):
        assert retired not in elements
    assert "hidden" in elements["mod-actions"]
    assert "hidden" in elements["mod-write-reason"]
    assert "hidden" in elements["expert-owner-help"]


def test_unique_label_targets_and_no_inline_actions(page):
    for _, node in page.tags:
        assert all(not attr.startswith("on") for attr in node)
        for attribute in ("for", "aria-labelledby", "aria-controls", "aria-describedby"):
            for element in node.get(attribute, "").split():
                assert element in page.elements, (attribute, node.get("id"), element)


@pytest.mark.parametrize(("target", "clock"), [("cta", 297000), ("base", 100000)])
def test_set_detailed_timing_modifies_only_the_requested_record(client, target, clock):
    from edid_wizard.parser import parse_edid

    raw = display_with_cta_timing()
    params = {"index": 0, "pixel_clock_khz": clock}
    if target == "cta":
        params["target"] = "cta"
    reply = client.post("/api/modify", json={
        "edid_hex": raw.hex(),
        "modifications": [{"type": "set_detailed_timing", "params": params}],
    })
    assert reply.status_code == 200, reply.get_json()
    changed = bytes.fromhex(reply.get_json()["edid_hex"])
    assert changed != raw
    state = parse_edid(changed)
    if target == "cta":
        assert changed[:128] == raw[:128]
        assert state.cta.detailed_timings[0].pixel_clock_khz == clock
    else:
        assert changed[128:] == raw[128:]
        assert state.base.detailed_timings[0].pixel_clock_khz == clock
    assert sum(changed[:128]) % 256 == sum(changed[128:]) % 256 == 0
    assert reply.get_json()["origin"]["connector"] is None


def test_failed_batch_returns_discarded_operations_without_any_committed_copy(client):
    raw = display_with_cta_timing().hex()
    response = client.post("/api/modify", json={
        "edid_hex": raw,
        "modifications": [
            {"type": "set_model_code", "params": {"model_code": 123}},
            {"type": "set_detailed_timing", "params": {"index": 40, "target": "cta", "pixel_clock_khz": 100000}},
        ],
    })
    assert response.status_code == 400
    data = response.get_json()
    assert data["committed"] is False and data["applied_before_error"] == ["set_model_code"]
    assert "edid_hex" not in data and "review_token" not in data


def test_native_file_open_and_bounded_history_controls_have_distinct_roles(page):
    for picker, action in (("file-input", "file-label"), ("guided-file-input", "guided-open-btn")):
        assert "hidden" in page.elements[picker] and page.elements[picker]["type"] == "file"
        assert ("button", page.elements[action]) in page.tags
    for name in ("history-drawer", "modal-root", "installations-dialog"):
        panel = page.elements[name]
        assert ("dialog", panel) in page.tags
        assert "open" not in panel and panel["aria-labelledby"] in page.elements
    assert page.elements["workspace-tooltip"]["role"] == "tooltip"
    assert page.elements["record-btn"]["aria-pressed"] == "false"
    assert "hidden" in page.elements["record-download-btn"]
    assert "disabled" in page.elements["history-btn"]


def test_quick_fix_and_expert_mode_controls(page):
    for name, active in (("quick", "true"), ("expert", "false")):
        control = page.elements["mode-toggle-" + name]
        assert control["aria-pressed"] == active and control["data-mode"] == name
        assert ("button", control) in page.tags
    assert {attrs["data-wizard-id"] for tag, attrs in page.tags if tag == "button" and "data-wizard-id" in attrs} == {
        "cap_refresh", "fix-vrr-range", "custom-resolution", "limit-color-depth", "fix-hdr",
        "push-refresh", "hdmi-link-dsc", "displayport-link", "blanking-power", "audio-bandwidth",
        "probe-ladder",
    }


def test_history_and_review_backdrops_follow_the_active_theme(client):
    style = client.get("/static/workspace.css").get_data(as_text=True)
    assert ".history-drawer::backdrop" in style and ".workspace-dialog::backdrop" in style
    assert "var(--scrim)" in style
    theme = client.get("/static/style.css").get_data(as_text=True)
    assert "--scrim:" in theme
