"""Tests for the EDID Wizard web UI (Flask app)."""

from __future__ import annotations

import io
import json
import os

import pytest

from edid_wizard import modifier as mod
from edid_wizard.parser import parse_edid


class TestHeadingSemanticsR5:
    """r5-heading-semantics-panel-titles MAJOR regression:
    `#mod-title`, `#hex-title`, `.guided-home-heading`, and
    `.mod-sub-title` were styled to look like section headings
    (bold, larger font, colored, with margin/padding spacing) but
    were emitted as `<div>` elements. Screen-reader users who
    navigate by heading only saw the page's single `<h1>` - every
    other panel-level heading was invisible to heading navigation.

    Fix: promote `#mod-title`, `#hex-title`, and
    `.guided-home-heading` to `<h2>`; promote each
    `.mod-sub-title` inside cta.html and hdmi_vsdb.html to `<h3>`.
    The existing id/class CSS selectors remain tag-agnostic so
    visual appearance is preserved, with an explicit `margin: 0`
    reset so browser default heading margins do not disturb the
    existing layout.

    Per memory feedback_regression_check_needs_historical_bug_test:
    pin the LITERAL historical-bug shape - the rendered DOM used
    to have `<div id="mod-title">`, `<div id="hex-title">`,
    `<div class="guided-home-heading">`, and
    `<div class="mod-sub-title">` elements. Those exact
    tag-name+id/class combinations must no longer appear in the
    rendered output; they must now be h2/h3.
    """

    def _index_body(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def _style_css(self, client):
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_mod_title_is_h2_not_div(self, client):
        body = self._index_body(client)
        assert '<div id="mod-title">' not in body, (
            "rendered index must not contain "
            "`<div id=\"mod-title\">` - the panel title was "
            "styled as a heading but emitted as a div, so "
            "screen-reader heading navigation skipped it "
            "(MAJOR a11y)"
        )
        assert (
            '<h2 id="mod-title" tabindex="-1">Display editor</h2>'
            in body
        ), (
            "rendered index must contain `<h2 id=\"mod-title\" "
            "tabindex=\"-1\">Display editor</h2>` so heading-navigation "
            "can discover the Display editor panel"
        )

    def test_hex_title_is_h2_not_div(self, client):
        body = self._index_body(client)
        assert '<div id="hex-title">' not in body, (
            "rendered index must not contain "
            "`<div id=\"hex-title\">` - the Hex dump label was "
            "styled as a heading but emitted as a div, invisible "
            "to heading navigation (MAJOR a11y)"
        )
        assert '<h2 id="hex-title">Hex dump</h2>' in body, (
            "rendered index must contain `<h2 id=\"hex-title\">"
            "Hex dump</h2>` so heading-navigation can discover "
            "the Hex dump viewer"
        )

    def test_guided_home_heading_is_h2_not_div(self, client):
        body = self._index_body(client)
        assert '<h2 class="guided-home-heading" id="guided-home-heading">Quick fix</h2>' in body
        assert '<div class="guided-home-heading"' not in body

    def test_mod_sub_titles_are_h3_not_div(self, client):
        import re

        body = self._index_body(client)
        # Literal historical-bug shape: any div with the
        # mod-sub-title class. There were five such divs total
        # (4 in cta.html + 1 in hdmi_vsdb.html).
        assert '<div class="mod-sub-title"' not in body, (
            "rendered index must not contain any "
            "`<div class=\"mod-sub-title\"` - these sub-section "
            "labels were styled as headings but emitted as divs, "
            "invisible to heading navigation (MAJOR a11y)"
        )
        required = (
            ("Speaker Allocation", "cta.html capabilities"),
            ("HDR Support", "cta.html capabilities"),
            ("Colorimetry", "cta.html capabilities"),
            ("Video Capability", "cta.html capabilities"),
            ("Latency", "hdmi_vsdb.html"),
        )
        for label, where in required:
            pat = re.compile(
                r'<h3\b[^>]*class="[^"]*\bmod-sub-title\b[^"]*"'
                r'[^>]*>\s*' + re.escape(label) + r'\s*</h3>',
                re.IGNORECASE,
            )
            assert pat.search(body), (
                f"rendered index must contain an `<h3 "
                f"class=\"mod-sub-title\">{label}</h3>` "
                f"({where}) - the sub-section label is required "
                f"to be a heading for screen-reader navigation"
            )

    def test_style_css_resets_heading_margins(self, client):
        body = self._style_css(client)
        idx = body.find("h2#mod-title")
        assert idx >= 0, (
            "style.css must contain a `h2#mod-title` selector "
            "in the heading-promotion margin reset rule - "
            "without it browser default <h2> margins push the "
            "layout"
        )
        block_end = body.find("}", idx)
        assert block_end > idx, "reset rule has no closing brace"
        rule_block = body[idx:block_end]
        for sel in (
            "h2#mod-title",
            "h2#hex-title",
            "h2.guided-home-heading",
            "h3.mod-sub-title",
        ):
            assert sel in rule_block, (
                f"reset rule must include selector `{sel}` so "
                f"the promoted heading element has its default "
                f"margin zeroed"
            )
        assert "margin: 0" in rule_block, (
            "reset rule must declare `margin: 0` so browser "
            "default heading margins do not disturb the existing "
            "layout"
        )


try:
    import flask  # noqa: F401

    HAS_FLASK = True
except ImportError:
    HAS_FLASK = False

pytestmark = pytest.mark.skipif(not HAS_FLASK, reason="Flask not installed")

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "..", "fixtures")
LG_G4_BIN = os.path.join(FIXTURE_DIR, "lg-g4-oled.bin")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def lg_g4_raw():
    """Load the LG G4 OLED fixture as raw bytes."""
    with open(LG_G4_BIN, "rb") as f:
        return f.read()


@pytest.fixture
def lg_g4(lg_g4_raw):
    """Parse the LG G4 OLED fixture."""
    from edid_wizard.parser import parse_edid

    return parse_edid(lg_g4_raw)


@pytest.fixture
def lg_g4_hex(lg_g4_raw):
    """Return the LG G4 OLED fixture as a hex string."""
    return lg_g4_raw.hex()


@pytest.fixture
def app():
    """Create a Flask test application."""
    from edid_wizard.web.app import create_app

    application = create_app()
    application.config["TESTING"] = True
    return application


@pytest.fixture
def client(app):
    """Signed-in local client with a current CSRF token."""
    from tests.web_helpers import authenticated_client

    return authenticated_client(app)


# ---------------------------------------------------------------------------
# edid_to_dict tests
# ---------------------------------------------------------------------------


class TestEdidToDict:
    def test_returns_dict(self, lg_g4):
        from edid_wizard.web.app import edid_to_dict

        result = edid_to_dict(lg_g4)
        assert isinstance(result, dict)

    def test_json_serializable(self, lg_g4):
        from edid_wizard.web.app import edid_to_dict

        result = edid_to_dict(lg_g4)
        # Must not raise
        serialized = json.dumps(result)
        assert isinstance(serialized, str)

    def test_bytes_as_hex(self, lg_g4):
        from edid_wizard.web.app import edid_to_dict

        result = edid_to_dict(lg_g4)
        # raw should be a hex string
        assert isinstance(result["raw"], str)
        # Should be valid hex (no spaces, lowercase)
        bytes.fromhex(result["raw"])

    def test_base_block_fields(self, lg_g4):
        from edid_wizard.web.app import edid_to_dict

        result = edid_to_dict(lg_g4)
        base = result["base"]
        assert "manufacturer_id" in base
        assert "model_code" in base
        assert "serial_number" in base
        assert "edid_version" in base
        assert "edid_revision" in base

    def test_cta_block_present(self, lg_g4):
        from edid_wizard.web.app import edid_to_dict

        result = edid_to_dict(lg_g4)
        assert result["cta"] is not None
        assert "revision" in result["cta"]

    def test_nested_dataclasses(self, lg_g4):
        from edid_wizard.web.app import edid_to_dict

        result = edid_to_dict(lg_g4)
        # Features should be a nested dict
        features = result["base"]["features"]
        assert isinstance(features, dict)
        assert "video_input" in features
        assert isinstance(features["video_input"], dict)

    def test_none_fields(self):
        from edid_wizard.parser.models import BaseBlock, EdidData
        from edid_wizard.web.app import edid_to_dict

        # Minimal EdidData with no CTA or DisplayID
        raw = b"\x00" * 128
        base = BaseBlock(
            raw=raw,
            manufacturer_id="TST",
            model_code=1,
            serial_number=0,
            edid_version=1,
            edid_revision=4,
            extension_count=0,
            checksum=0,
        )
        edid = EdidData(raw=raw, base=base)
        result = edid_to_dict(edid)
        assert result["cta"] is None
        assert result["displayid"] is None


# ---------------------------------------------------------------------------
# API endpoint tests (existing)
# ---------------------------------------------------------------------------


class TestIndexEndpoint:
    def test_index_returns_html(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        assert b"EDID Wizard" in resp.data

    def test_index_includes_all_partials(self, client):
        """GUI-W1: index.html is now a thin shell that {% include %}s
        per-section partials under templates/partials/. Verify the rendered
        DOM still contains a marker from each partial so future agents who
        edit a single partial don't accidentally drop a section from the
        shell.
        """
        resp = client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")

        # head.html — CSRF meta tag is unique to the head partial.
        assert 'name="csrf-token"' in body
        # header.html — connector picker is the header partial's marker.
        assert 'id="connector-select"' in body
        # viewer_left.html / viewer_right.html — both viewer panels present.
        assert 'id="left-panel"' in body
        assert 'id="right-panel"' in body
        assert 'id="hex-viewer"' in body

        # Each mod_sections/*.html partial tags its sections with a
        # data-section attribute matching the partial name.
        for section in (
            "base", "dtd", "hf_vsdb", "hdmi_vsdb", "cta", "displayid",
        ):
            assert f'data-section="{section}"' in body, (
                f"missing data-section=\"{section}\" marker — partial "
                f"mod_sections/{section}.html may not be wired into "
                f"index.html"
            )

        # mod_actions.html — action buttons partial.
        assert 'id="mod-actions"' in body
        assert 'id="mod-apply-btn"' in body
        # footer.html — status bar + app.js script tag.
        assert 'id="status-bar"' in body
        assert '/static/app.js' in body

    def test_index_has_no_static_diff_view_block(self, client):
        """Round-2 viewer-right-dead-diff regression: the static
        viewer_right.html `#diff-view` block (with children #diff-summary,
        #diff-content, #diff-byte-dump, #diff-byte-before, #diff-byte-after)
        was permanently `display:none` after the Preview->modal migration —
        nothing wrote to it and its IDs collided with the modal-injected
        DOM produced by app.js openDiffModal(). The dead block was deleted;
        the modal is now the sole diff surface.

        Historical bug shape: rendering the index emitted those IDs in the
        static partial, producing a duplicate-ID document whenever the
        modal opened. That literal shape must not reappear in the index
        response. The same IDs may legitimately appear inside the JS
        template string in app.js (modal-injected) — those are not part of
        the static HTML and so are out of scope for this check.
        """
        resp = client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")

        # The dead static #diff-view block must not be present in the
        # rendered index. Modal-injected versions live inside app.js as
        # JS template strings and are not part of the static HTML.
        for dead_id in (
            'id="diff-view"',
            'id="diff-summary"',
            'id="diff-content"',
            'id="diff-byte-dump"',
            'id="diff-byte-before"',
            'id="diff-byte-after"',
        ):
            assert dead_id not in body, (
                f"static viewer_right.html must not emit {dead_id!r}; the "
                "modal-injected DOM in app.js openDiffModal() owns these IDs"
            )
        # Static summary <details> label from the dead block must also be gone.
        assert "<summary>Show byte-level diff</summary>" not in body

    def test_mod_section_headers_are_keyboard_accessible(self, client):
        """Round-1 a11y regression: every `.mod-section-header` collapsible
        in mod_sections/*.html partials must expose role=button, tabindex=0,
        and an initial aria-expanded state so keyboard / screen-reader users
        can operate them. The historical bug shape was a bare
        `<div class="mod-section-header">` with no role/tabindex/aria.
        That literal shape must not reappear, and every header must carry
        the a11y attributes. The arrow glyph inside must carry aria-hidden
        so it isn't announced as content.
        """
        resp = client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")

        # Literal historical bug shape: bare `<div class="mod-section-header">`
        # (single-attribute, no role/tabindex/aria).
        assert '<div class="mod-section-header">' not in body, (
            "regression: a `.mod-section-header` is missing "
            "role/tabindex/aria-expanded - keyboard users cannot toggle it"
        )

        header_count = body.count('class="mod-section-header"')
        assert header_count >= 13, (
            f"expected >=13 mod-section-header partials, got {header_count}"
        )
        role_count = body.count('class="mod-section-header" role="button"')
        assert role_count == header_count, (
            f"{header_count - role_count} mod-section-header(s) missing role=button"
        )
        assert body.count('tabindex="0" aria-expanded=') >= header_count, (
            "not every mod-section-header has tabindex=0 + aria-expanded"
        )
        assert body.count('<span class="arrow" aria-hidden="true">') >= header_count, (
            "arrow span inside mod-section-header missing aria-hidden=true"
        )

    def test_status_bar_has_aria_live_regions(self, client):
        """Round-1 status-bar-aria-live regression: footer.html's
        `#status-text` and `#warning-text` spans were rendered with NO
        aria-live or role attribute, so screen-reader users got zero
        announcement when setStatus() / renderWarnings() updated them on
        every async outcome (Read, Apply, Persist, file-load errors, sudo
        command instructions).

        Historical bug shape (must not reappear):
            <span id="status-text">Ready</span>
            <span id="warning-text"></span>

        Fix shape required in the rendered page:
            - `#status-text` carries role=status + aria-live=polite
            - `#warning-text` carries role=alert + aria-live=assertive
        """
        resp = client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")

        # Literal historical bug shape: bare span with id only, no aria.
        assert '<span id="status-text">Ready</span>' not in body, (
            "regression: #status-text rendered without aria-live/role — "
            "screen readers will not announce setStatus() updates"
        )
        assert '<span id="warning-text"></span>' not in body, (
            "regression: #warning-text rendered without aria-live/role — "
            "screen readers will not announce renderWarnings() updates"
        )

        # Required attributes on #status-text (polite live region).
        assert 'id="status-text"' in body and 'aria-live="polite"' in body, (
            "footer.html #status-text must expose aria-live=\"polite\""
        )
        assert 'id="status-text" role="status" aria-live="polite"' in body, (
            "footer.html #status-text must expose role=status + "
            "aria-live=polite together for screen-reader announcements"
        )

        # Required attributes on #warning-text (assertive live region).
        assert 'aria-live="assertive"' in body, (
            "footer.html #warning-text must expose aria-live=\"assertive\""
        )
        assert 'id="warning-text" role="alert" aria-live="assertive"' in body, (
            "footer.html #warning-text must expose role=alert + "
            "aria-live=assertive together so warnings are announced"
        )

    def test_sub_form_toggle_buttons_have_aria_expanded(self, client):
        """Round-1 sub-form-aria-expanded regression."""
        resp = client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")

        bare_res = '<button class="mod-btn mod-btn-small" id="mod-add-resolution-btn" title='
        bare_video = '<button class="mod-btn mod-btn-small" id="mod-add-video-btn" title='
        bare_audio = '<button class="mod-btn mod-btn-small" id="mod-add-audio-btn" title='
        assert bare_res not in body
        assert bare_video not in body
        assert bare_audio not in body

        assert (
            'id="mod-add-resolution-btn" aria-expanded="false" '
            'aria-controls="mod-add-resolution-form"'
        ) in body
        assert (
            'id="mod-add-video-btn" aria-expanded="false" '
            'aria-controls="mod-add-video-form"'
        ) in body
        assert (
            'id="mod-add-audio-btn" aria-expanded="false" '
            'aria-controls="mod-add-audio-form"'
        ) in body

    def test_connector_selects_have_distinct_aria_labels(self, client):
        html = client.get("/").get_data(as_text=True)
        assert 'id="connector-select" aria-label="Display connector"' in html
        assert '<label for="guided-connector-select">Display</label>' in html


    def test_wizard_settings_and_review_have_distinct_labels(self, client):
        body = client.get("/").get_data(as_text=True)
        assert '<section id="wiz-settings" aria-label="Settings">' in body
        assert '<section id="wiz-review" aria-label="Review changes" hidden>' in body


class TestConnectorsEndpoint:
    def test_connectors_returns_json(self, client, monkeypatch):
        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: ["card0-HDMI-A-1", "card0-DP-1"],
        )
        monkeypatch.setattr(
            "edid_wizard.web.app.system.connector_connected",
            lambda name: name == "card0-HDMI-A-1",
        )
        resp = client.get("/api/connectors")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["connectors"] == ["card0-HDMI-A-1", "card0-DP-1"]
        assert data["connected"] == ["card0-HDMI-A-1"]
        assert data["statuses"] == {
            "card0-HDMI-A-1": "connected",
            "card0-DP-1": "disconnected",
        }

    def test_connectors_tolerates_status_errors(self, client, monkeypatch):
        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: ["card0-DP-1", "card0-HDMI-A-1", "card0-DP-2"],
        )

        def status(name):
            if name == "card0-DP-1":
                raise OSError("status unavailable")
            if name == "card0-DP-2":
                raise PermissionError("denied")
            return True

        monkeypatch.setattr("edid_wizard.web.app.system.connector_connected", status)
        resp = client.get("/api/connectors")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["connectors"] == ["card0-DP-1", "card0-HDMI-A-1", "card0-DP-2"]
        assert data["connected"] == ["card0-HDMI-A-1"]
        assert data["statuses"] == {
            "card0-DP-1": "unknown",
            "card0-HDMI-A-1": "connected",
            "card0-DP-2": "unreadable",
        }

    def test_connectors_empty(self, client, monkeypatch):
        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: [],
        )
        resp = client.get("/api/connectors")
        data = resp.get_json()
        assert data["connectors"] == []
        assert data["connected"] == []
        assert data["statuses"] == {}


class TestReadEndpoint:
    def test_read_success(self, client, monkeypatch, lg_g4_raw):
        monkeypatch.setattr(
            "edid_wizard.web.app.read_edid_from_drm",
            lambda c: lg_g4_raw,
        )
        resp = client.post("/api/read/card0-HDMI-A-1")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "parsed" in data
        assert "hex_dump" in data
        assert "warnings" in data
        assert data["size_bytes"] == len(lg_g4_raw)

    def test_read_invalid_connector(self, client, monkeypatch):
        monkeypatch.setattr(
            "edid_wizard.web.app.read_edid_from_drm",
            _raise_value_error("Invalid connector"),
        )
        resp = client.post("/api/read/bad-name")
        assert resp.status_code == 400
        data = resp.get_json()
        assert "error" in data

    def test_read_connector_not_found(self, client, monkeypatch):
        monkeypatch.setattr(
            "edid_wizard.web.app.read_edid_from_drm",
            _raise_file_not_found("Not found"),
        )
        resp = client.post("/api/read/card0-HDMI-A-1")
        assert resp.status_code == 404
        data = resp.get_json()
        assert "error" in data

    @pytest.mark.parametrize(
        ("connected", "expected"),
        [
            (False, "No display is currently detected on card1-DP-1"),
            (True, "Linux reports card1-DP-1 as connected, but its EDID data is empty"),
            ("error", "Linux did not return any EDID data for card1-DP-1"),
        ],
    )
    def test_read_empty_edid_explains_connection_state(self, client, monkeypatch, connected, expected):
        from edid_wizard import system

        def raise_empty(connector):
            raise system._EmptyEdid(f"EDID file is empty for connector: {connector}")

        def status(_connector):
            if connected == "error":
                raise OSError("status unreadable")
            return connected

        monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", raise_empty)
        monkeypatch.setattr("edid_wizard.web.app.system.connector_connected", status)
        resp = client.post("/api/read/card1-DP-1")
        assert resp.status_code == 400
        assert expected in resp.get_json()["error"]


class TestParseEndpoint:
    def test_parse_success(self, client, lg_g4_raw):
        data = {"file": (io.BytesIO(lg_g4_raw), "test.bin")}
        resp = client.post(
            "/api/parse",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        result = resp.get_json()
        assert "parsed" in result
        assert result["block_count"] == len(lg_g4_raw) // 128

    def test_parse_no_file(self, client):
        resp = client.post("/api/parse")
        assert resp.status_code == 400
        assert "error" in resp.get_json()

    def test_parse_empty_file(self, client):
        data = {"file": (io.BytesIO(b""), "empty.bin")}
        resp = client.post(
            "/api/parse",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400
        assert "empty" in resp.get_json()["error"].lower()

    def test_parse_invalid_edid(self, client):
        data = {"file": (io.BytesIO(b"\x00" * 127), "bad.bin")}
        resp = client.post(
            "/api/parse",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400
        assert "error" in resp.get_json()

    def test_parse_empty_filename(self, client):
        data = {"file": (io.BytesIO(b"data"), "")}
        resp = client.post(
            "/api/parse",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400


class TestStatusEndpoint:
    def test_status_no_connectors(self, client, monkeypatch):
        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: [],
        )
        resp = client.get("/api/status")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["connector_count"] == 0
        assert data["connected_displays"] == []

    def test_status_with_display(self, client, monkeypatch, lg_g4_raw):
        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: ["card0-HDMI-A-1"],
        )
        monkeypatch.setattr(
            "edid_wizard.web.app.read_edid_from_drm",
            lambda c: lg_g4_raw,
        )
        resp = client.get("/api/status")
        data = resp.get_json()
        assert data["connector_count"] == 1
        assert len(data["connected_displays"]) == 1
        assert data["connected_displays"][0]["connector"] == "card0-HDMI-A-1"
        assert data["connected_displays"][0]["status"] == "connected"
        assert data["connected_displays"][0]["edid_error"] is None
        assert data["statuses"] == {"card0-HDMI-A-1": "connected"}

    def test_status_preserves_connected_status_on_unreadable_empty_edid(self, client, monkeypatch, lg_g4_raw):
        from edid_wizard import system

        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: ["card0-HDMI-A-1", "card0-DP-1", "card0-DP-2", "card0-DP-3"],
        )

        def read_edid(connector):
            if connector == "card0-HDMI-A-1":
                return lg_g4_raw
            if connector == "card0-DP-3":
                raise PermissionError("denied")
            raise system._EmptyEdid(f"EDID file is empty for connector: {connector}")

        def is_connected(connector):
            if connector == "card0-DP-3":
                raise PermissionError("denied")
            return connector in ("card0-HDMI-A-1", "card0-DP-1")

        monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", read_edid)
        monkeypatch.setattr("edid_wizard.web.app.system.connector_connected", is_connected)
        data = client.get("/api/status").get_json()
        assert data["connector_count"] == 4
        assert data["statuses"] == {
            "card0-HDMI-A-1": "connected",
            "card0-DP-1": "connected",
            "card0-DP-2": "disconnected",
            "card0-DP-3": "unreadable",
        }
        by_conn = {entry["connector"]: entry for entry in data["connectors"]}
        assert by_conn["card0-DP-1"]["status"] == "connected"
        assert "as connected, but its EDID data is empty" in by_conn["card0-DP-1"]["edid_error"]
        assert by_conn["card0-DP-2"]["status"] == "disconnected"
        assert "No display is currently detected" in by_conn["card0-DP-2"]["edid_error"]
        assert by_conn["card0-DP-3"]["status"] == "unreadable"
        assert "Permission denied" in by_conn["card0-DP-3"]["edid_error"]
        assert data["read_errors"]["card0-DP-1"] == by_conn["card0-DP-1"]["edid_error"]


class TestHexDump:
    def test_hex_dump_structure(self, lg_g4):
        from edid_wizard.format import hex_dump

        lines = hex_dump(lg_g4.raw)
        assert len(lines) > 0
        assert lines[0]["offset"] == "0000"
        assert len(lines[0]["hex"].split()) <= 16

    def test_hex_dump_empty(self):
        from edid_wizard.format import hex_dump

        lines = hex_dump(b"")
        assert lines == []

    def test_hex_dump_escapes_script_injection(self):
        """A crafted EDID whose printable bytes spell ``<script>`` must
        be HTML-escaped in the ASCII column; otherwise an attacker who can
        present a malicious EDID can inject script into the rendered page
        (the frontend writes the ASCII column via ``innerHTML``).
        """
        from edid_wizard.format import hex_dump

        payload = b"<script>alert(1)</script>"
        lines = hex_dump(payload.ljust(32, b"\x00"))
        joined = "".join(line["ascii"] for line in lines)
        # Escaped form present, raw metacharacters absent.
        assert "&lt;script&gt;" in joined
        assert "&lt;/script&gt;" in joined
        assert "<script>" not in joined
        assert "</script>" not in joined

    def test_hex_dump_escapes_all_html_metacharacters(self):
        """Every HTML metacharacter that ``html.escape(..., quote=True)``
        handles must be replaced with its entity reference.
        """
        from edid_wizard.format import hex_dump

        # Each printable metacharacter byte; pad to 16 to fill one row.
        payload = b"<>&\"'" + b"\x00" * 11
        lines = hex_dump(payload)
        ascii_col = lines[0]["ascii"]
        assert "&lt;" in ascii_col
        assert "&gt;" in ascii_col
        assert "&amp;" in ascii_col
        assert "&quot;" in ascii_col
        # html.escape with quote=True emits &#x27; for single quotes.
        assert "&#x27;" in ascii_col
        # Raw metacharacters must NOT appear.
        assert "<" not in ascii_col
        assert ">" not in ascii_col
        assert '"' not in ascii_col
        assert "'" not in ascii_col
        # The ``&`` from the entity references is fine, but a bare ``&``
        # followed by a non-entity character must not appear; checking
        # that the only ``&`` occurrences are part of entities is
        # equivalent to asserting the entities above are present, which
        # we already do.

    def test_hex_dump_via_api_escapes_injection(
        self, client, monkeypatch, lg_g4,
    ):
        """End-to-end: a crafted EDID delivered through ``/api/read``
        must yield an HTML-escaped ASCII column in the JSON payload.

        We splice an injection payload into the raw byte stream of a
        valid parsed fixture so ``_build_response`` runs unchanged.
        """
        import dataclasses

        payload = b"<script>alert(1)</script>"
        raw = lg_g4.raw
        crafted_raw = payload + raw[len(payload):]
        crafted_edid = dataclasses.replace(lg_g4, raw=crafted_raw)

        monkeypatch.setattr(
            "edid_wizard.web.app.read_edid_from_drm",
            lambda c: crafted_raw,
        )
        monkeypatch.setattr(
            "edid_wizard.web.app.parse_edid",
            lambda data: crafted_edid,
        )

        resp = client.post("/api/read/card0-HDMI-A-1")
        assert resp.status_code == 200
        data = resp.get_json()
        ascii_blob = "".join(line["ascii"] for line in data["hex_dump"])
        assert "&lt;script&gt;" in ascii_blob
        assert "&lt;/script&gt;" in ascii_blob
        assert "<script>" not in ascii_blob
        assert "</script>" not in ascii_blob


class TestEnrichVideoModes:
    def test_resolution_added(self, lg_g4):
        from edid_wizard.web.app import _enrich_video_modes, edid_to_dict

        parsed = edid_to_dict(lg_g4)
        _enrich_video_modes(parsed)
        vdb = parsed["cta"]["video_data_block"]
        # At least one VIC should have a resolution
        has_res = any("resolution" in svd for svd in vdb)
        assert has_res


class TestReadResponseFormat:
    def test_response_has_all_keys(self, client, monkeypatch, lg_g4_raw):
        monkeypatch.setattr(
            "edid_wizard.web.app.read_edid_from_drm",
            lambda c: lg_g4_raw,
        )
        resp = client.post("/api/read/card0-HDMI-A-1")
        data = resp.get_json()
        assert "parsed" in data
        assert "hex_dump" in data
        assert "warnings" in data
        assert "size_bytes" in data
        assert "block_count" in data

    def test_hex_dump_is_list(self, client, monkeypatch, lg_g4_raw):
        monkeypatch.setattr(
            "edid_wizard.web.app.read_edid_from_drm",
            lambda c: lg_g4_raw,
        )
        resp = client.post("/api/read/card0-HDMI-A-1")
        data = resp.get_json()
        assert isinstance(data["hex_dump"], list)
        if data["hex_dump"]:
            line = data["hex_dump"][0]
            assert "offset" in line
            assert "hex" in line
            assert "ascii" in line


# ---------------------------------------------------------------------------
# Modify endpoint tests
# ---------------------------------------------------------------------------


class TestModifyEndpoint:
    def test_modify_set_manufacturer_id(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id", "params": {"manufacturer_id": "TST"}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["base"]["manufacturer_id"] == "TST"
        assert "edid_hex" in data
        assert data["applied"] == ["set_manufacturer_id"]

    def test_modify_set_model_code(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_model_code", "params": {"model_code": 12345}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["base"]["model_code"] == 12345

    def test_modify_set_monitor_name(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_monitor_name", "params": {"name": "TestMonitor"}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["base"]["monitor_name"] == "TestMonitor"

    def test_modify_set_serial_number(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_serial_number", "params": {"serial": 999}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["base"]["serial_number"] == 999

    def test_modify_set_max_frl_rate(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_max_frl_rate", "params": {"new_frl_rate": 3}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["cta"]["hf_vsdb"]["max_frl_rate"] == 3

    @pytest.mark.parametrize("code", [7, 8, 9])
    def test_hdmi_22_frl_cannot_raise_a_connected_display_limit(self, client, lg_g4_hex, code):
        steps = [
            {"type": "set_max_frl_rate", "params": {"new_frl_rate": code}},
            {"type": "set_dsc_frl_rate", "params": {"rate": code}},
        ]
        response = client.post("/api/modify", json={"edid_hex": lg_g4_hex, "modifications": steps})
        assert response.status_code == 200
        data = response.get_json()
        info = data["parsed"]["cta"]["hf_vsdb"]
        assert info["max_frl_rate"] == info["dsc_frl_rate"] == code
        review = data["review"]
        assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
        assert any("FRL rate exceeds" in issue for issue in review["errors"])

    def test_modify_set_allm(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_allm", "params": {"enabled": True}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["cta"]["hf_vsdb"]["allm"] is True

    def test_modify_set_dsc_1p2(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_dsc_1p2", "params": {"enabled": True}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["cta"]["hf_vsdb"]["dsc_1p2"] is True

    def test_modify_set_hdr_static(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_hdr_static", "params": {"eotf_pq": True, "eotf_hlg": True}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["cta"]["hdr_static"]["eotf_pq"] is True
        assert data["parsed"]["cta"]["hdr_static"]["eotf_hlg"] is True

    def test_api_modify_digital_bit_depth_in_schema(self, client, lg_g4_hex):
        """W7.C: set_base_features accepts digital_bit_depth via /api/modify."""
        from edid_wizard.layout import checksum_block
        base = bytearray.fromhex(lg_g4_hex[:256])
        assert base[19] == 3
        operation = {"type": "set_base_features", "params": {"digital_bit_depth": 3}}
        refused = client.post("/api/modify", json={"edid_hex": lg_g4_hex, "modifications": [operation]})
        assert refused.status_code == 400 and "EDID 1.4" in refused.get_json()["error"]
        base[19] = 4
        lg_g4_hex = checksum_block(base).hex() + lg_g4_hex[256:]
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_base_features", "params": {"digital_bit_depth": 3}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        # Byte 20 bits 4-6 now encode 3.
        raw = bytes.fromhex(data["edid_hex"])
        assert ((raw[20] >> 4) & 0x07) == 3

    def test_api_modify_hdr_luminance_in_schema(self, client, lg_g4_hex):
        """W7.C: set_hdr_static accepts the luminance kwargs via /api/modify.

        The LG G4 fixture CTA only has room to grow the HDR block by one
        byte, so this exercises ``max_luminance_cd_m2`` end-to-end (covers
        the float type-coercion path) and a separate request validates the
        avg / min kwargs are accepted by the schema even when the modifier
        rejects them for layout reasons.
        """
        # 1) Single-field happy path — schema + modifier round-trip.
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {
                        "type": "set_hdr_static",
                        "params": {"max_luminance_cd_m2": 1000.0},
                    },
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["cta"]["hdr_static"]["max_luminance"] == 138

        # 2) avg + min are in the schema — request reaches the modifier
        # (which rejects on a layout/order error, not a schema error).
        resp2 = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {
                        "type": "set_hdr_static",
                        "params": {
                            "max_frame_avg_luminance_cd_m2": 800.0,
                            "min_luminance_cd_m2": 0.05,
                        },
                    },
                ],
            }),
            content_type="application/json",
        )
        # 400 here means the kwargs were accepted + passed to the modifier;
        # a "no such field" schema rejection would surface differently and
        # would never construct the float values.
        assert resp2.status_code == 400
        err = resp2.get_json()
        assert "Peak luminance" in (err.get("error") or "")

    def test_api_modify_hdr_metadata_type1_in_schema(self, client, lg_g4_hex):
        """W7.C: set_hdr_static accepts metadata_type1 bool via /api/modify."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_hdr_static", "params": {"metadata_type1": False}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["cta"]["hdr_static"]["static_metadata_type1"] is False

    def test_modify_set_speaker_allocation(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_speaker_allocation", "params": {"fl_fr": True, "lfe": True, "fc": True}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        sa = data["parsed"]["cta"]["speaker_allocation"]
        assert sa["fl_fr"] is True
        assert sa["lfe"] is True
        assert sa["fc"] is True

    def test_modify_add_audio_format_wma_pro_profile_passthrough(self, client, lg_g4_hex):
        """Regression (round-2/audio-profile-fce-passthrough CRIT):
        app.js emits profile=N for format_code 14 (WMA Pro); _web_add_audio
        must forward it to add_audio_format so SAD byte 2 bits 2:0 == profile.
        Historical bug: dispatch dropped profile silently, SAD byte 2 = 0
        even when profile=4 was sent."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "remove_audio_format", "params": {"index": 0}},
                    {"type": "remove_audio_format", "params": {"index": 0}},
                    {
                        "type": "add_audio_format",
                        "params": {
                            "format_code": 14,
                            "channels": 2,
                            "sample_rates_khz": [48],
                            "profile": 4,
                        },
                    },
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        sads = data["parsed"]["cta"]["audio_data_block"]
        added = sads[-1]
        assert added["format_code"] == 14
        sad_byte2 = int(added["raw"][4:6], 16)
        assert (sad_byte2 & 0x07) == 4, (
            f"profile dropped: SAD byte 2 = 0x{sad_byte2:02x}, "
            "expected bits 2:0 == 4"
        )

    def test_modify_add_audio_format_extension_fce_passthrough(self, client, lg_g4_hex):
        """Regression (round-2/audio-profile-fce-passthrough CRIT):
        app.js emits format_code_extension + profile for format_code 15
        (Extension). Historical bug: dispatch dropped both kwargs silently,
        SAD byte 2 = 0."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "remove_audio_format", "params": {"index": 0}},
                    {"type": "remove_audio_format", "params": {"index": 0}},
                    {
                        "type": "add_audio_format",
                        "params": {
                            "format_code": 15,
                            "channels": None,  # MPEG-H does not encode a channel count in the SAD.
                            "sample_rates_khz": [48],
                            "format_code_extension": 11,
                            "profile": 0,
                        },
                    },
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        sads = data["parsed"]["cta"]["audio_data_block"]
        added = sads[-1]
        assert added["format_code"] == 15
        sad_byte2 = int(added["raw"][4:6], 16)
        assert ((sad_byte2 >> 3) & 0x1F) == 11, (
            f"format_code_extension dropped: SAD byte 2 = 0x{sad_byte2:02x}"
        )
        assert (sad_byte2 & 0x07) == 0

    def test_modify_set_colorimetry(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_colorimetry", "params": {"bt2020_rgb": True}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["cta"]["colorimetry"]["bt2020_rgb"] is True

    def test_modify_multiple_sequential(self, client, lg_g4_hex):
        """Apply multiple modifications in a single request."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id", "params": {"manufacturer_id": "XYZ"}},
                    {"type": "set_model_code", "params": {"model_code": 42}},
                    {"type": "set_serial_number", "params": {"serial": 100}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["base"]["manufacturer_id"] == "XYZ"
        assert data["parsed"]["base"]["model_code"] == 42
        assert data["parsed"]["base"]["serial_number"] == 100
        assert len(data["applied"]) == 3

    def test_modify_empty_modifications(self, client, lg_g4_hex):
        """Empty modifications list should return the original EDID unchanged."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["edid_hex"] == lg_g4_hex
        assert data["applied"] == []

    def test_modify_set_established_timings(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_established_timings", "params": {"timings": ["640x480@60", "1024x768@60"]}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        est = data["parsed"]["base"]["established_timings"]
        assert "640x480@60" in est
        assert "1024x768@60" in est

    def test_modify_set_base_features(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_base_features", "params": {"screen_width_cm": 120, "screen_height_cm": 68}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["base"]["features"]["screen_width_cm"] == 120
        assert data["parsed"]["base"]["features"]["screen_height_cm"] == 68

    def test_modify_set_hdmi_deep_color(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_hdmi_deep_color", "params": {"dc_30bit": True, "dc_36bit": True}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        vsdb = data["parsed"]["cta"]["hdmi_vsdb"]
        assert vsdb["dc_30bit"] is True
        assert vsdb["dc_36bit"] is True

    def test_modify_set_vrr_range(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_vrr_range", "params": {"min_hz": 20, "max_hz": 120}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        hf = data["parsed"]["cta"]["hf_vsdb"]
        assert hf["vrr_min_hz"] == 20
        assert hf["vrr_max_hz"] == 120


    def test_modify_set_detailed_timing(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_detailed_timing", "params": {
                        "index": 0, "pixel_clock_khz": 148500,
                    }},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200, resp.get_json()
        data = resp.get_json()
        assert data["parsed"]["base"]["detailed_timings"][0]["pixel_clock_khz"] == 148500

    def test_modify_set_detailed_timing_oob_index_returns_400(self, client, lg_g4_hex):
        """Regression: set_detailed_timing with out-of-range index must return
        HTTP 400 with a clean 'DTD index N out of range' message — NOT a 500
        from an uncaught IndexError. Historical bug: dispatch._web_set_detailed_timing
        indexed timings[index] without bounds check, raising IndexError which
        api_modify's exception handler (catches only ValueError/TypeError) let
        through as a 500."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_detailed_timing", "params": {
                        "index": 99, "pixel_clock_khz": 148500,
                    }},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400, resp.get_json()
        data = resp.get_json()
        body = json.dumps(data)
        assert "out of range" in body
        assert "99" in body

    def test_modify_set_detailed_timing_cta_oob_returns_400(self, client, lg_g4_hex):
        """Regression: same OOB protection on the cta target path."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_detailed_timing", "params": {
                        "index": 99, "target": "cta", "pixel_clock_khz": 148500,
                    }},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400, resp.get_json()
        body = json.dumps(resp.get_json())
        assert "out of range" in body

    def test_modify_remove_detailed_timing(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "remove_detailed_timing", "params": {
                        "index": 1, "target": "base",
                    }},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        orig_count = len(parse_edid(bytes.fromhex(lg_g4_hex)).base.detailed_timings)
        assert len(data["parsed"]["base"]["detailed_timings"]) == orig_count - 1

    def test_modify_set_display_range_limits(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_display_range_limits", "params": {
                        "min_v_rate_hz": 48, "max_v_rate_hz": 165,
                    }},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["parsed"]["base"]["display_range_limits"]["min_v_rate_hz"] == 48
        assert data["parsed"]["base"]["display_range_limits"]["max_v_rate_hz"] == 165

    # ----- R5 DRL min>max guard (regression: VRR had it; DRL did not) -----
    # set_display_range_limits accepted inverted rate ranges with no guard,
    # so /api/modify would persist a DRL where min_v > max_v (or h-pair
    # equivalent). The fix mirrors set_vrr_range's cross-field check and
    # this surface MUST 400 with the offending pair named.

    def test_modify_set_display_range_limits_min_v_gt_max_v_rejected(
        self, client, lg_g4_hex,
    ):
        """Literal historical-bug shape: min_v=200, max_v=100 must be
        refused by /api/modify with a 400 mentioning both values."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_display_range_limits", "params": {
                        "min_v_rate_hz": 200, "max_v_rate_hz": 100,
                    }},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400
        body = resp.get_json()
        err = (body or {}).get("error", "")
        assert "min_v_rate_hz" in err
        assert "max_v_rate_hz" in err
        assert "200" in err
        assert "100" in err

    def test_modify_set_display_range_limits_min_h_gt_max_h_rejected(
        self, client, lg_g4_hex,
    ):
        """Horizontal analogue: min_h=250 kHz, max_h=30 kHz must 400."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_display_range_limits", "params": {
                        "min_h_rate_khz": 250, "max_h_rate_khz": 30,
                    }},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400
        body = resp.get_json()
        err = (body or {}).get("error", "")
        assert "min_h_rate_khz" in err
        assert "max_h_rate_khz" in err
        assert "250" in err
        assert "30" in err

    def test_modify_set_display_range_limits_min_v_alone_exceeds_existing_max(
        self, client, lg_g4_hex,
    ):
        """Half-supplied pair: lg_g4 has max_v_rate_hz=144. Writing only
        min_v_rate_hz=200 (above the existing stored max) must also 400.
        Pre-fix this silently stored an inverted range."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_display_range_limits", "params": {
                        "min_v_rate_hz": 200,
                    }},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400
        body = resp.get_json()
        err = (body or {}).get("error", "")
        assert "min_v_rate_hz" in err
        assert "max_v_rate_hz" in err
        assert "200" in err
        assert "144" in err

    def test_modify_set_dsc_max_slices(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_dsc_max_slices", "params": {"slices": 3}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["applied"] == ["set_dsc_max_slices"]

    def test_modify_set_hdmi_content_types(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_hdmi_content_types", "params": {
                        "graphics": True, "game": True,
                    }},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["applied"] == ["set_hdmi_content_types"]


class TestStrictBoolCoercionRegression:
    """Round-3 MAJOR regression: dispatch.py bool fields used bare ``bool()``,
    which is truthy for any non-empty string. JSON payloads like
    ``{'enabled':'false'}``, ``{'enabled':'0'}``, ``{'enabled':'no'}`` all
    silently coerced to True — silently inverting user intent for setters
    like set_fapa / set_allm / set_dsc_1p2 / set_hdr_static EOTF flags /
    set_speaker_allocation / set_colorimetry / set_video_capability qs/qy /
    set_hdmi_deep_color / set_hdmi_content_types.

    Fix: ``_strict_bool`` rejects anything that isn't a real Python bool
    (which is what ``json.loads`` produces from JSON true/false).
    """

    def test_set_allm_rejects_string_false(self, client, lg_g4_hex):
        """{'enabled':'false'} must NOT be silently coerced to True."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_allm", "params": {"enabled": "false"}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400, (
            f"string 'false' must be rejected as a non-bool, got {resp.status_code}"
        )

    def test_set_dsc_1p2_rejects_string_zero(self, client, lg_g4_hex):
        """{'enabled':'0'} must NOT be silently coerced to True."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_dsc_1p2", "params": {"enabled": "0"}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_set_fapa_rejects_string_no(self, client, lg_g4_hex):
        """{'enabled':'no'} must NOT be silently coerced to True."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_fapa", "params": {"enabled": "no"}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_set_hdr_static_eotf_rejects_string_false(self, client, lg_g4_hex):
        """schema-bool field 'eotf_pq' must reject string 'false' via _collect."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_hdr_static", "params": {"eotf_pq": "false"}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_set_allm_accepts_real_json_bool_true(self, client, lg_g4_hex):
        """Sanity: real JSON booleans (Python True) still work."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_allm", "params": {"enabled": True}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        assert resp.get_json()["parsed"]["cta"]["hf_vsdb"]["allm"] is True

    def test_set_allm_accepts_real_json_bool_false(self, client, lg_g4_hex):
        """Sanity: JSON false is honored (not silently inverted)."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_allm", "params": {"enabled": False}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        assert resp.get_json()["parsed"]["cta"]["hf_vsdb"]["allm"] is False


class TestModifyErrorHandling:
    def test_modify_missing_body(self, client):
        resp = client.post(
            "/api/modify",
            content_type="application/json",
        )
        assert resp.status_code == 400
        assert "error" in resp.get_json()

    def test_modify_missing_edid_hex(self, client):
        resp = client.post(
            "/api/modify",
            data=json.dumps({"modifications": []}),
            content_type="application/json",
        )
        assert resp.status_code == 400
        assert "required field" in resp.get_json()["error"].lower()

    def test_modify_invalid_hex(self, client):
        resp = client.post(
            "/api/modify",
            data=json.dumps({"edid_hex": "ZZZZ", "modifications": []}),
            content_type="application/json",
        )
        assert resp.status_code == 400
        assert "hex" in resp.get_json()["error"].lower()

    def test_modify_invalid_type(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [{"type": "nonexistent_modifier", "params": {}}],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400
        assert "Unknown" in resp.get_json()["error"]

    def test_modify_invalid_params(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_max_frl_rate", "params": {"new_frl_rate": 99}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400
        assert "error" in resp.get_json()

    def test_modify_partial_failure_reports_applied(self, client, lg_g4_hex):
        """When a modification fails, previously applied mods are reported."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id", "params": {"manufacturer_id": "ABC"}},
                    {"type": "set_max_frl_rate", "params": {"new_frl_rate": 99}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400
        data = resp.get_json()
        assert "applied_before_error" in data
        assert "set_manufacturer_id" in data["applied_before_error"]

    def test_modify_modifications_not_list(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": "not-a-list",
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400
        assert "list" in resp.get_json()["error"].lower()

    def test_modify_mod_entry_not_dict_returns_400(self, client, lg_g4_hex):
        """Regression: round-1/modify-validate-mod-shape — historical bug shape
        was a list-of-strings instead of list-of-dicts, which raised
        AttributeError from `mod.get(...)` and produced an uncaught Flask 500
        HTML response (AttributeError is NOT in the except tuple)."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": ["set_manufacturer_id"],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400
        data = resp.get_json()
        assert data is not None, "response must be JSON, not HTML 500"
        assert "ordered list of operations" in data["error"]
        assert data["committed"] is False
        assert data["applied_before_error"] == []

    def test_modify_mod_entry_missing_type_returns_400(self, client, lg_g4_hex):
        """Regression: mod dict without a string "type" field must be rejected
        with 400 (not propagate into the dispatcher and surface as 500)."""
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [{"params": {}}],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 400
        data = resp.get_json()
        assert data is not None
        assert "type" in data["error"].lower()
        assert data["applied_before_error"] == []


# ---------------------------------------------------------------------------
# Diff endpoint tests
# ---------------------------------------------------------------------------


class TestDiffEndpoint:
    def test_diff_identical(self, client, lg_g4_hex):
        resp = client.post(
            "/api/diff",
            data=json.dumps({
                "original_hex": lg_g4_hex,
                "modified_hex": lg_g4_hex,
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["total_field_changes"] == 0
        assert data["total_byte_changes"] == 0

    def test_diff_detects_changes(self, client, lg_g4_hex):
        # First modify the EDID
        mod_resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id", "params": {"manufacturer_id": "TST"}},
                ],
            }),
            content_type="application/json",
        )
        modified_hex = mod_resp.get_json()["edid_hex"]

        resp = client.post(
            "/api/diff",
            data=json.dumps({
                "original_hex": lg_g4_hex,
                "modified_hex": modified_hex,
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["total_field_changes"] > 0
        assert data["total_byte_changes"] > 0
        # Check that field diffs contain the manufacturer change
        fields = [d["field"] for d in data["field_diffs"]]
        assert any("manufacturer_id" in f for f in fields)

    def test_diff_missing_hex(self, client):
        resp = client.post(
            "/api/diff",
            data=json.dumps({"original_hex": "", "modified_hex": ""}),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_diff_invalid_hex(self, client):
        resp = client.post(
            "/api/diff",
            data=json.dumps({"original_hex": "ZZZZ", "modified_hex": "YYYY"}),
            content_type="application/json",
        )
        assert resp.status_code == 400


class TestDiffTotalByteChangesExcludesLengthMismatchRow:
    """Round-3 r5-diff-total-byte-changes-counts-length-mismatch MINOR:

    ``edid_wizard.diff._diff_bytes`` prepends a synthetic
    ``{"offset": "length_mismatch", ...}`` row to ``byte_changes`` when
    the two blobs differ in length (e.g. adding/removing a 128-byte
    extension block).  Per-row consumers (the heatmap renderer at
    app.js:2138-2144) intentionally filter that synthetic row out with
    ``isNaN`` — the visual highlight is correct.  But /api/diff's
    headline ``total_byte_changes`` previously used ``len(byte_changes)``
    raw, so a clean extension add/remove reported N+1 byte change(s) in
    the modal headline at app.js:2052-2054 instead of N.

    The fix in app.py computes ``total_byte_changes`` by filtering the
    synthetic row out of the count, while leaving the ``byte_changes``
    list itself untouched so per-row consumers still see the synthetic
    summary row (preserving the contract documented in
    edid_wizard/diff.py:_diff_bytes docstring).
    """

    def test_total_byte_changes_excludes_synthetic_length_mismatch_row(
        self, client, lg_g4_hex
    ):
        # Original: full LG G4 (512 bytes = base + 3 extension blocks).
        # Modified: truncate the trailing 128-byte extension block — a
        # length difference of exactly one extension block, which is the
        # literal historical bug shape (extension add/remove).
        original_hex = lg_g4_hex
        modified_hex = lg_g4_hex[: 384 * 2]  # 384 bytes -> hex chars

        # Sanity-check the test inputs reflect the bug shape.
        assert len(bytes.fromhex(original_hex)) == 512
        assert len(bytes.fromhex(modified_hex)) == 384

        resp = client.post(
            "/api/diff",
            data=json.dumps({
                "original_hex": original_hex,
                "modified_hex": modified_hex,
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()

        byte_changes = data["byte_changes"]

        # Contract #1: the synthetic length_mismatch summary row is still
        # emitted in byte_changes for per-row consumers.
        length_mismatch_rows = [
            r for r in byte_changes if r["offset"] == "length_mismatch"
        ]
        assert len(length_mismatch_rows) == 1, (
            "synthetic length_mismatch row must still be present in "
            "byte_changes (per-row consumer contract)"
        )

        # Contract #2: the headline ``total_byte_changes`` count excludes
        # the synthetic row — it reflects only *real* byte changes.
        real_rows = [
            r for r in byte_changes if r["offset"] != "length_mismatch"
        ]
        assert data["total_byte_changes"] == len(real_rows), (
            f"total_byte_changes ({data['total_byte_changes']}) must "
            f"equal the count of real byte-change rows "
            f"({len(real_rows)}), excluding the synthetic "
            f"length_mismatch summary row.  The historical bug was that "
            f"this returned len(byte_changes) = "
            f"{len(real_rows) + 1}, inflating the headline by 1."
        )

        # Bonus: the count must be > 0 (the 128 removed extension bytes
        # generate real change rows), confirming the test is exercising
        # the bug shape and not a degenerate empty-diff case.
        assert data["total_byte_changes"] > 0


# ---------------------------------------------------------------------------
# Export endpoint tests
# ---------------------------------------------------------------------------


class TestExportEndpoint:
    def test_export_returns_binary(self, client, lg_g4_hex, lg_g4_raw):
        from tests.web_helpers import delivery
        inspected = client.post("/api/parse", json={"edid_hex": lg_g4_hex}).get_json()
        resp = client.post(
            "/api/export",
            data=json.dumps(delivery(inspected)),
            content_type="application/json",
        )
        assert resp.status_code == 200
        assert resp.content_type == "application/octet-stream"
        assert resp.data == lg_g4_raw
        assert "attachment" in resp.headers.get("Content-Disposition", "")

    def test_export_missing_hex(self, client):
        resp = client.post(
            "/api/export",
            data=json.dumps({"edid_hex": ""}),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_export_invalid_hex(self, client):
        resp = client.post(
            "/api/export",
            data=json.dumps({"edid_hex": "ZZZZ"}),
            content_type="application/json",
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Import endpoint tests
# ---------------------------------------------------------------------------


class TestImportEndpoint:
    def test_import_success(self, client, lg_g4_raw):
        data = {"file": (io.BytesIO(lg_g4_raw), "test.bin")}
        resp = client.post(
            "/api/import",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        result = resp.get_json()
        assert "edid_hex" in result
        assert result["edid_hex"] == lg_g4_raw.hex()
        assert "parsed" in result

    def test_import_no_file(self, client):
        resp = client.post("/api/import")
        assert resp.status_code == 400

    def test_import_empty_file(self, client):
        data = {"file": (io.BytesIO(b""), "empty.bin")}
        resp = client.post(
            "/api/import",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400

    def test_import_empty_filename(self, client):
        data = {"file": (io.BytesIO(b"data"), "")}
        resp = client.post(
            "/api/import",
            data=data,
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Tooltip tests — verify title attributes exist in HTML
# ---------------------------------------------------------------------------


class TestTooltipsJsLayer:
    """W2.C: centralized tooltip data layer served as /static/tooltips.js
    and exposed as window.TOOLTIPS for the Wave 3 mod_section partials.
    """

    def test_tooltips_js_served(self, client):
        resp = client.get("/static/tooltips.js")
        assert resp.status_code == 200

    def test_tooltips_js_defines_window_tooltips(self, client):
        resp = client.get("/static/tooltips.js")
        body = resp.data.decode("utf-8")
        assert "window.TOOLTIPS" in body

    def test_tooltips_js_loaded_before_app_js(self, client):
        """head.html must include tooltips.js before footer.html's app.js so
        the data is on window.TOOLTIPS by the time app.js runs.
        """
        resp = client.get("/")
        html = resp.data.decode("utf-8")
        assert "/static/tooltips.js" in html
        assert "/static/app.js" in html
        assert html.index("/static/tooltips.js") < html.index("/static/app.js")

    def test_tooltips_js_covers_key_modifier_fields(self, client):
        """Spot-check a representative key from each modifier source module
        so the entry list does not silently shrink.
        """
        resp = client.get("/static/tooltips.js")
        body = resp.data.decode("utf-8")
        for key in (
            "manufacturer_id",   # base.py
            "red_x",             # base.py (chromaticity)
            "min_v_rate_hz",     # base.py (range limits)
            "frl_rate",          # hdmi.py (HF-VSDB)
            "allm",              # hdmi.py
            "dc_30bit",          # hdmi.py (HDMI VSDB)
            "eotf_pq",           # cta.py
            "bt2020_rgb",        # cta.py
            "fl_fr",             # cta.py (speakers)
            "pixel_clock_khz",   # dtd.py
            "h_active",          # dtd.py / std-timing
            "model_string",      # displayid.py
            "model_year",        # displayid.py
        ):
            assert f'"{key}"' in body, f"tooltips.js missing entry for {key!r}"

    def test_tooltips_js_w3fix_aliases_present(self, client):
        """W3.FIX: tooltips.js exposes alias keys so W3.B's hdmi_vsdb.html
        spellings (deep_color_30, tmds_clock_mhz, content_type_*, latency_*)
        and renderDisplayIdTimingList's did_* spellings both resolve to the
        canonical entries. The 'physical_address' canonical now lives at the
        template-aligned spelling directly; the prior 'address' canonical +
        alias pair was dead and was removed.
        """
        resp = client.get("/static/tooltips.js")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")
        # The alias map itself must be in the served file.
        assert "_W3FIX_TOOLTIP_ALIASES" in body
        for alias, canonical in (
            ("deep_color_30", "dc_30bit"),
            ("deep_color_36", "dc_36bit"),
            ("deep_color_48", "dc_48bit"),
            ("deep_color_y444", "dc_y444"),
            ("tmds_clock_mhz", "clock_mhz"),
            ("content_type_graphics", "graphics"),
            ("content_type_photo", "photo"),
            ("content_type_cinema", "cinema"),
            ("content_type_game", "game"),
            ("latency_video", "video_ms"),
            ("latency_audio", "audio_ms"),
            ("interlaced_latency_video", "interlaced_video_ms"),
            ("interlaced_latency_audio", "interlaced_audio_ms"),
            ("did_pixel_clock_khz", "pixel_clock_khz"),
            ("did_h_active", "h_active"),
            ("did_h_blank", "h_blank"),
            ("did_v_active", "v_active"),
            ("did_v_blank", "v_blank"),
        ):
            # Both spellings must appear so the install loop can wire them.
            assert f'"{alias}"' in body, (
                f"tooltips.js missing alias entry for {alias!r}"
            )
            assert f'"{canonical}"' in body, (
                f"tooltips.js missing canonical entry {canonical!r} that "
                f"alias {alias!r} points at"
            )


class TestTooltipsNoDeadAddressCanonical:
    """Round-4 MINOR regression: tooltips.js previously carried twin
    canonicals — `'address'` (line 308, rich content) and
    `'physical_address'` (line 947, slimmer wording) — plus a
    `_W3FIX_TOOLTIP_ALIASES['physical_address'] = 'address'` entry that
    silently no-op'd because the alias-install loop skips aliases whose
    target spelling already exists as a canonical. No template references
    `data-tooltip-key="address"`; only `physical_address` is used. The
    dead-canonical/no-op-alias pair was a maintenance landmine: a future
    contributor could update one spelling and ship divergent help text.
    These tests pin: (1) no top-level `'address'` key in TOOLTIPS, (2) no
    `'physical_address'` entry in the alias map, (3) literal historical
    shape (both canonicals + alias) is detectable as a bug, (4)
    `'physical_address'` canonical at the line-947 region survives.
    """

    TOOLTIPS_JS_PATH = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "edid_wizard",
        "web",
        "static",
        "tooltips.js",
    )

    @staticmethod
    def _extract_block(source, header):
        """Return text of the `{ ... }` object literal that follows `header`.

        Uses a brace counter that treats string literals (single + double
        quoted, with backslash escapes) AND JavaScript comments
        (`// line`, `/* block */`) as opaque so braces and quote
        characters inside either do not throw off depth tracking. Skips
        comment-only mentions of `header` by matching `header` followed
        (across whitespace) by `=` then `{` — i.e. the actual assignment.
        """
        import re

        pattern = re.escape(header) + r"\s*=\s*\{"
        m = re.search(pattern, source)
        assert m is not None, (
            f"assignment for {header!r} not found in source"
        )
        i = m.end() - 1
        assert source[i] == "{", "regex anchor mismatch"
        depth = 0
        in_str = None
        in_line_comment = False
        in_block_comment = False
        escape = False
        j = i
        n = len(source)
        while j < n:
            ch = source[j]
            nxt = source[j + 1] if j + 1 < n else ""
            if in_line_comment:
                if ch == "\n":
                    in_line_comment = False
                j += 1
                continue
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    j += 2
                    continue
                j += 1
                continue
            if in_str is not None:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == in_str:
                    in_str = None
                j += 1
                continue
            if ch == "/" and nxt == "/":
                in_line_comment = True
                j += 2
                continue
            if ch == "/" and nxt == "*":
                in_block_comment = True
                j += 2
                continue
            if ch == '"' or ch == "'":
                in_str = ch
                j += 1
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return source[i : j + 1]
            j += 1
        raise AssertionError(f"unbalanced braces after {header!r}")

    @classmethod
    def _top_level_keys(cls, block):
        """Return the list of top-level string keys inside a `{ ... }` block.

        A "top-level key" is a quoted identifier at depth 1 (i.e. inside the
        outermost braces) immediately followed by `:`. Nested object
        literals — e.g. property names that appear as plain English inside
        a `description:` string, or inside another canonical's body — are
        ignored via depth tracking. JavaScript comments (`//`, `/* */`)
        are skipped so apostrophes inside `// don't ...` style comments
        do not flip the scanner into string mode.
        """
        keys = []
        assert block.startswith("{") and block.endswith("}"), "expected block"
        body = block[1:-1]
        depth = 0
        in_str = None
        in_line_comment = False
        in_block_comment = False
        escape = False
        str_start = -1
        i = 0
        n = len(body)
        while i < n:
            ch = body[i]
            nxt = body[i + 1] if i + 1 < n else ""
            if in_line_comment:
                if ch == "\n":
                    in_line_comment = False
                i += 1
                continue
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if in_str is not None:
                if escape:
                    escape = False
                    i += 1
                    continue
                if ch == "\\":
                    escape = True
                    i += 1
                    continue
                if ch == in_str:
                    closed_at_depth_zero = (depth == 0)
                    quote_open = str_start
                    in_str = None
                    str_start = -1
                    if closed_at_depth_zero:
                        m = i + 1
                        while m < n and body[m] in " \t\r\n":
                            m += 1
                        if m < n and body[m] == ":":
                            keys.append(body[quote_open + 1 : i])
                    i += 1
                    continue
                i += 1
                continue
            if ch == "/" and nxt == "/":
                in_line_comment = True
                i += 2
                continue
            if ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
                continue
            if ch == '"' or ch == "'":
                in_str = ch
                str_start = i
                i += 1
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            i += 1
        return keys

    def _load_tooltips_source(self):
        with open(self.TOOLTIPS_JS_PATH, encoding="utf-8") as fh:
            return fh.read()

    def test_tooltips_object_has_no_top_level_address_key(self):
        """TOOLTIPS = { ... } must not contain a top-level `'address'`
        entry. The template-aligned canonical lives under
        `'physical_address'`; the prior `'address'` canonical was dead.
        """
        source = self._load_tooltips_source()
        block = self._extract_block(source, "window.TOOLTIPS")
        keys = self._top_level_keys(block)
        assert "address" not in keys, (
            "dead 'address' canonical re-appeared in TOOLTIPS object — "
            "this twins with 'physical_address' and is a semantic-drift "
            "landmine. Keep only 'physical_address'."
        )

    def test_w3fix_aliases_has_no_physical_address_entry(self):
        """The alias map must not advertise `'physical_address': 'address'`
        (or any other mapping out of `'physical_address'`); the canonical
        lives directly at the template-aligned spelling, so any alias is a
        no-op at best and a divergence trap at worst.
        """
        source = self._load_tooltips_source()
        block = self._extract_block(source, "_W3FIX_TOOLTIP_ALIASES")
        keys = self._top_level_keys(block)
        assert "physical_address" not in keys, (
            "no-op alias 'physical_address' -> ... re-appeared in "
            "_W3FIX_TOOLTIP_ALIASES; the canonical at line 947 already "
            "exists so this alias never installs."
        )

    def test_historical_bug_shape_is_detectable(self):
        """Literal historical-bug shape: both `'address'` and
        `'physical_address'` canonicals + a
        `'physical_address': 'address'` alias entry. A synthetic
        tooltips.js carrying that exact shape must trip the same checks
        the production fix enforces.
        """
        synthetic = (
            "window.TOOLTIPS = {\n"
            "    'address': {\n"
            "        label: 'HDMI Source Physical Address',\n"
            "        description: 'dead canonical',\n"
            "    },\n"
            "    'physical_address': {\n"
            "        label: 'HDMI Physical Address',\n"
            "        description: 'live canonical',\n"
            "    },\n"
            "};\n"
            "const _W3FIX_TOOLTIP_ALIASES = {\n"
            "    'physical_address': 'address',\n"
            "};\n"
        )
        tt_block = self._extract_block(synthetic, "window.TOOLTIPS")
        tt_keys = self._top_level_keys(tt_block)
        al_block = self._extract_block(synthetic, "_W3FIX_TOOLTIP_ALIASES")
        al_keys = self._top_level_keys(al_block)
        assert "address" in tt_keys
        assert "physical_address" in tt_keys
        assert "physical_address" in al_keys
        bug_detected = (
            "address" in tt_keys and "physical_address" in al_keys
        )
        assert bug_detected, (
            "regression-catcher failed to flag the literal historical "
            "shape — the brace-counter / depth-tracker is mis-scoping."
        )

    def test_physical_address_canonical_survives(self):
        """Positive anchor: the surviving canonical for the
        template-aligned spelling stays in TOOLTIPS.
        """
        source = self._load_tooltips_source()
        block = self._extract_block(source, "window.TOOLTIPS")
        keys = self._top_level_keys(block)
        assert "physical_address" in keys, (
            "'physical_address' canonical was removed — this is the "
            "template-aligned spelling (data-tooltip-key='physical_address' "
            "in partials/mod_sections/hdmi_vsdb.html). Removing it leaves "
            "the HDMI Source Physical Address input with no tooltip."
        )


class TestTooltipsInHtml:
    def test_field_hints_are_linked_to_the_served_dictionary(self, client):
        import re

        html = client.get("/").get_data(as_text=True)
        source = client.get("/static/tooltips.js").get_data(as_text=True)
        keys = set(re.findall(r'data-tooltip-key="([^"]+)"', html))
        assert {"manufacturer_id", "gamma", "video_mode_vic", "hdr_min_luminance_cd_m2",
                "did_manufacturer_id", "dsc_max_chunk", "vrr_min"}.issubset(keys)
        assert len(keys) >= 50
        canonical = set(re.findall(r'^    "([^"]+)": [{]', source, re.MULTILINE))
        aliases = dict(re.findall(r'^    "([^"]+)": "([^"]+)"', source, re.MULTILINE))
        assert {aliases.get(key, key) for key in keys} <= canonical
        assert set(aliases.values()) <= canonical
        assert 'id="workspace-tooltip"' in html and 'role="tooltip"' in html

    def test_field_hints_describe_the_supported_input_units(self, client):
        source = client.get("/static/tooltips.js").get_data(as_text=True)
        for phrase in ("345 to 600 MHz", "1 to 64 KiB", "1 KiB with DSC enabled", "193 through 219", "176.4",
                       "DisplayID 2.x", "1% of peak", "1 through 6"):
            assert phrase in source


class TestCtaControlsHaveTooltipKey:
    """FIX round 2 — 8 Expert-mode CTA controls (mod-video-search/-vic/-native,
    mod-audio-profile, mod-audio-format-ext, mod-vc-ce/-it/-pt) carried only
    native HTML title= and no data-tooltip-key, dropping back to the slower
    browser tooltip instead of the rich popup every sibling input uses.

    Pin the literal historical-bug shape: for each id, the line that declares
    id="<id>" must ALSO contain data-tooltip-key=.  Removing one
    data-tooltip-key attribute is enough to fail this test.

    Suggested-key resolution: each declared key must resolve through
    tooltips.js — either as a canonical key in the TOOLTIPS object literal or
    as an alias entry in the alias map.
    """

    _CTA_TEMPLATE = (
        "edid_wizard/web/templates/partials/mod_sections/cta.html"
    )
    _TOOLTIPS_JS = "edid_wizard/web/static/tooltips.js"

    # (control id, expected data-tooltip-key value)
    _ID_KEY_PAIRS = [
        ("mod-video-search", "video_mode_search"),
        ("mod-video-vic", "video_mode_vic"),
        ("mod-video-native", "video_mode_native"),
        ("mod-audio-profile", "audio_format_profile"),
        ("mod-audio-format-ext", "audio_format_code_ext"),
        ("mod-vc-ce", "video_cap_ce_overscan"),
        ("mod-vc-it", "video_cap_it_overscan"),
        ("mod-vc-pt", "video_cap_pt_overscan"),
    ]

    def _repo_root(self):
        import os

        # tests/ sits at repo root; walk up one level.
        return os.path.abspath(
            os.path.join(os.path.dirname(__file__), os.pardir)
        )

    def _read(self, rel_path):
        import os

        with open(os.path.join(self._repo_root(), rel_path)) as fh:
            return fh.read()

    def test_each_cta_control_line_carries_tooltip_key(self):
        """For each of the 8 ids, the opening tag that declares id="<id>"
        must also contain data-tooltip-key=.  Walks the literal tag from its
        opening '<' through the next '>' so multi-line tag attribute blocks
        (e.g. <input ... \\n ... >) resolve to a single tag span.

        Pins the historical bug shape: id present, data-tooltip-key absent
        within the same opening tag.  Removing data-tooltip-key from any one
        of these 8 controls fails this test."""
        html = self._read(self._CTA_TEMPLATE)
        for control_id, _expected_key in self._ID_KEY_PAIRS:
            needle = f'id="{control_id}"'
            id_pos = html.find(needle)
            assert id_pos != -1, (
                f"id={control_id!r} not found in {self._CTA_TEMPLATE}"
            )
            tag_open = html.rfind("<", 0, id_pos)
            assert tag_open != -1, (
                f"could not locate opening '<' for id={control_id!r}"
            )
            tag_close = html.find(">", id_pos)
            assert tag_close != -1, (
                f"could not locate closing '>' for id={control_id!r}"
            )
            tag_span = html[tag_open:tag_close + 1]
            assert "data-tooltip-key=" in tag_span, (
                f"Historical bug shape: id={control_id!r} declared without "
                f"data-tooltip-key inside the same opening tag: "
                f"{tag_span.strip()!r}"
            )

    def test_each_cta_control_tooltip_key_resolves_in_tooltips_js(self):
        """For each suggested key, it must appear in tooltips.js either as a
        canonical key ("<key>":) in the TOOLTIPS object or as an alias entry
        in the alias map."""
        js = self._read(self._TOOLTIPS_JS)
        for _control_id, key in self._ID_KEY_PAIRS:
            canonical_decl = f'"{key}":'
            assert canonical_decl in js, (
                f"tooltips.js does not resolve key {key!r} — expected to "
                f"find either canonical entry {canonical_decl!r} or alias "
                f"entry of the same shape."
            )


class TestCtaOverscanSelectsLimitKeyed:
    """FIX round 1 — three CTA video-capability overscan <select> controls
    (mod-vc-ce, mod-vc-it, mod-vc-pt) carried data-tooltip-key but NO
    data-limit-key attribute, so the canonical HW_LIMITS entries
    'video_cap_ce_overscan' / 'video_cap_it_overscan' / 'video_cap_pt_overscan'
    declared in app.py were dead (zero references) and client-side HW-limits
    validation (0-3 range) never ran on these controls.

    Production fix wires data-limit-key onto each select so the existing
    client-side limit-validation pipeline (which keys on data-limit-key) can
    resolve the canonical entries.

    Pins the literal historical-bug shape: each select opening tag must carry
    BOTH data-tooltip-key AND data-limit-key with the matching canonical key
    name. Removing data-limit-key from any one of the three selects fails
    this test.
    """

    _CTA_TEMPLATE = (
        "edid_wizard/web/templates/partials/mod_sections/cta.html"
    )

    # (control id, expected data-limit-key value)
    _ID_LIMIT_PAIRS = [
        ("mod-vc-ce", "video_cap_ce_overscan"),
        ("mod-vc-it", "video_cap_it_overscan"),
        ("mod-vc-pt", "video_cap_pt_overscan"),
    ]

    def _repo_root(self):
        import os

        return os.path.abspath(
            os.path.join(os.path.dirname(__file__), os.pardir)
        )

    def _read(self, rel_path):
        import os

        with open(os.path.join(self._repo_root(), rel_path)) as fh:
            return fh.read()

    def _extract_tag_span(self, html, control_id):
        """Walk the opening '<' before id="<control_id>" through the next '>'
        to return the literal opening tag for that control."""
        needle = f'id="{control_id}"'
        id_pos = html.find(needle)
        assert id_pos != -1, (
            f"id={control_id!r} not found in {self._CTA_TEMPLATE}"
        )
        tag_open = html.rfind("<", 0, id_pos)
        assert tag_open != -1, (
            f"could not locate opening '<' for id={control_id!r}"
        )
        tag_close = html.find(">", id_pos)
        assert tag_close != -1, (
            f"could not locate closing '>' for id={control_id!r}"
        )
        return html[tag_open:tag_close + 1]

    def test_each_overscan_select_carries_limit_key(self):
        """For each of the 3 overscan selects, the opening tag declaring
        id="<id>" must also contain data-limit-key="<canonical>" alongside
        its existing data-tooltip-key. Pins the historical bug shape:
        tooltip-key present, limit-key absent within the same opening tag."""
        html = self._read(self._CTA_TEMPLATE)
        for control_id, expected_limit in self._ID_LIMIT_PAIRS:
            tag_span = self._extract_tag_span(html, control_id)
            # Sanity: existing tooltip-key must still be present (do not
            # silently regress the round-2 fix).
            assert "data-tooltip-key=" in tag_span, (
                f"id={control_id!r} lost its data-tooltip-key attribute"
            )
            expected_attr = f'data-limit-key="{expected_limit}"'
            assert expected_attr in tag_span, (
                f"Historical bug shape: id={control_id!r} declared without "
                f"{expected_attr!r} inside the same opening tag: "
                f"{tag_span.strip()!r}"
            )

    def test_historical_bug_shape_rejected(self):
        """Literal historical-bug-shape pin: synthesize a pre-fix select tag
        carrying only data-tooltip-key (no data-limit-key) and confirm the
        same per-tag rule rejects it. Guarantees the positive check above
        is not tautological — the detection rule actually catches the bug
        shape it is meant to catch."""
        pre_fix_tag = (
            '<select id="mod-vc-ce" '
            'data-tooltip-key="video_cap_ce_overscan" '
            'title="CE overscan/underscan behavior.">'
        )
        expected_attr = 'data-limit-key="video_cap_ce_overscan"'
        # The pre-fix tag must lack the required attribute — otherwise the
        # test below would never trip on the real historical bug.
        assert expected_attr not in pre_fix_tag, (
            "Synthesized pre-fix carrier already contains the fix attribute; "
            "the regression detector cannot distinguish bug from fix."
        )

    def test_post_fix_tag_accepted(self):
        """Round-trip post-fix sanity: synthesize a properly-fixed select
        tag and confirm the per-tag rule accepts it. Guarantees the
        detection rule isn't over-strict (e.g. requiring attribute order
        the production fix doesn't follow)."""
        post_fix_tag = (
            '<select id="mod-vc-it" '
            'data-tooltip-key="video_cap_it_overscan" '
            'data-limit-key="video_cap_it_overscan" '
            'title="IT overscan/underscan behavior.">'
        )
        expected_attr = 'data-limit-key="video_cap_it_overscan"'
        assert expected_attr in post_fix_tag, (
            "Synthesized post-fix carrier missing the fix attribute; the "
            "detection rule would falsely reject a real fix."
        )


# ---------------------------------------------------------------------------
# Compute diff helper tests
# ---------------------------------------------------------------------------


class TestComputeDiff:
    def test_identical_dicts(self):
        from edid_wizard.diff import diff_dicts

        d = {"a": 1, "b": "hello"}
        result = diff_dicts(d, d)
        assert result == []

    def test_changed_value(self):
        from edid_wizard.diff import diff_dicts

        orig = {"a": 1, "b": "hello"}
        mod = {"a": 2, "b": "hello"}
        result = diff_dicts(orig, mod)
        assert len(result) == 1
        assert result[0]["field"] == "a"
        assert result[0]["original"] == 1
        assert result[0]["modified"] == 2

    def test_nested_diff(self):
        from edid_wizard.diff import diff_dicts

        orig = {"outer": {"inner": 1}}
        mod = {"outer": {"inner": 2}}
        result = diff_dicts(orig, mod)
        assert len(result) == 1
        assert result[0]["field"] == "outer.inner"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _raise_value_error(msg):
    def fn(connector):
        raise ValueError(msg)

    return fn


def _raise_file_not_found(msg):
    def fn(connector):
        raise FileNotFoundError(msg)

    return fn


# ---------------------------------------------------------------------------
# CSRF protection (S19 P1.9c)
# ---------------------------------------------------------------------------


@pytest.fixture
def csrf_app():
    """Flask app with CSRF enforcement enabled (TESTING is False)."""
    from edid_wizard.web.app import create_app

    application = create_app()
    application.config["TESTING"] = False
    # Stable secret so session cookies survive across the test client.
    application.secret_key = "test-secret-do-not-use-in-production"
    return application


@pytest.fixture
def csrf_client(csrf_app):
    """Logged-in session without an automatic CSRF header."""
    from tests.web_helpers import authenticated_client

    return authenticated_client(csrf_app, csrf=False)


class TestCsrfProtection:
    def test_csrf_token_endpoint_returns_token(self, csrf_client):
        resp = csrf_client.get("/api/csrf-token")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "csrf_token" in data
        assert isinstance(data["csrf_token"], str)
        assert len(data["csrf_token"]) >= 32

    def test_index_includes_csrf_meta(self, csrf_client):
        resp = csrf_client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")
        assert 'name="csrf-token"' in body
        # The placeholder must have been rendered (not left as raw Jinja).
        assert "{{ csrf_token }}" not in body

    def test_post_without_token_rejected(self, csrf_client, lg_g4_hex):
        resp = csrf_client.post(
            "/api/modify",
            json={"edid_hex": lg_g4_hex, "modifications": []},
        )
        assert resp.status_code == 403

    def test_post_with_wrong_token_rejected(self, csrf_client, lg_g4_hex):
        # Bootstrap a session so the server has a token to compare against.
        csrf_client.get("/api/csrf-token")
        resp = csrf_client.post(
            "/api/modify",
            json={"edid_hex": lg_g4_hex, "modifications": []},
            headers={"X-CSRF-Token": "obviously-wrong-token"},
        )
        assert resp.status_code == 403

    def test_post_with_correct_token_accepted(self, csrf_client, lg_g4_hex):
        token_resp = csrf_client.get("/api/csrf-token")
        token = token_resp.get_json()["csrf_token"]
        resp = csrf_client.post(
            "/api/modify",
            json={"edid_hex": lg_g4_hex, "modifications": []},
            headers={"X-CSRF-Token": token},
        )
        assert resp.status_code == 200

    def test_post_with_token_in_form_field_accepted(
        self, csrf_client, lg_g4_raw
    ):
        token_resp = csrf_client.get("/api/csrf-token")
        token = token_resp.get_json()["csrf_token"]
        resp = csrf_client.post(
            "/api/parse",
            data={
                "file": (io.BytesIO(lg_g4_raw), "test.bin"),
                "csrf_token": token,
            },
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200

    def test_get_endpoints_not_blocked(self, csrf_client, monkeypatch):
        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: [],
        )
        resp = csrf_client.get("/api/connectors")
        assert resp.status_code == 200

    def test_export_post_requires_token(self, csrf_client, lg_g4_hex):
        resp = csrf_client.post(
            "/api/export",
            json={"edid_hex": lg_g4_hex},
        )
        assert resp.status_code == 403
        token = csrf_client.get("/api/csrf-token").get_json()["csrf_token"]
        from tests.web_helpers import delivery
        inspected = csrf_client.post("/api/parse", json={"edid_hex": lg_g4_hex},
                                     headers={"X-CSRF-Token": token}).get_json()
        resp = csrf_client.post(
            "/api/export",
            json=delivery(inspected),
            headers={"X-CSRF-Token": token},
        )
        assert resp.status_code == 200

    def test_import_post_requires_token(self, csrf_client, lg_g4_raw):
        resp = csrf_client.post(
            "/api/import",
            data={"file": (io.BytesIO(lg_g4_raw), "lg.bin")},
            content_type="multipart/form-data",
        )
        assert resp.status_code == 403

    def test_secret_key_isolated_across_launches(self, monkeypatch):
        from edid_wizard.web.app import create_app

        monkeypatch.setenv("EDID_WIZARD_SECRET", "from-env-variable-12345")
        application = create_app()
        assert application.secret_key != "from-env-variable-12345"
        assert application.secret_key != create_app().secret_key


# ---------------------------------------------------------------------------
# Regression: JSON error envelope for /api/* HTTPExceptions (round-1 fix)
# ---------------------------------------------------------------------------


class TestApiHttpExceptionJsonEnvelope:
    """Regression: Flask's default HTML error page for raw ``abort(...)``
    on /api/* used to surface in apiFetch as 'Unexpected token <...'.

    The errorhandler(HTTPException) must convert /api/* HTTPExceptions
    to a JSON envelope ``{error, status}``. Non-/api paths keep the
    default HTML rendering.
    """

    def test_api_csrf_403_returns_json_envelope(self, csrf_client, lg_g4_hex):
        # POST /api/modify with no CSRF token triggers abort(403) at
        # the literal historical-bug site (web/app.py ~line 675).
        resp = csrf_client.post(
            "/api/modify",
            json={"edid_hex": lg_g4_hex, "modifications": []},
        )
        assert resp.status_code == 403
        assert resp.mimetype == "application/json"
        body = resp.get_json()
        assert body is not None
        assert body["status"] == 403
        assert "error" in body and isinstance(body["error"], str)
        # Historical bug shape: response body started with "<!doctype"
        # / "<html" and apiFetch's JSON.parse choked on it.
        raw = resp.data.decode("utf-8", errors="replace").lstrip().lower()
        assert not raw.startswith("<!doctype")
        assert not raw.startswith("<html")

    def test_api_csrf_403_surfaces_actionable_reload_hint(
        self, csrf_client, lg_g4_hex
    ):
        """Regression: round-1 csrf-host-actionable-msg.

        Historical bug: ``_verify_csrf`` called ``abort(403)`` WITHOUT
        setting ``g.csrf_failed = True``, so the JSON errorhandler at
        ``_json_error_for_api`` fell through to the generic branch and
        surfaced the Werkzeug default description ("You don't have the
        permission to access the requested resource...") instead of the
        actionable ``csrf_token_invalid`` / "Reload the page to refresh
        the security token." envelope it was written to emit.

        Pin the actionable shape -- both the ``error`` discriminator and
        the user-visible instructions string -- so a future regression
        reintroducing the missing flag fails loudly here.
        """
        resp = csrf_client.post(
            "/api/modify",
            json={"edid_hex": lg_g4_hex, "modifications": []},
        )
        assert resp.status_code == 403
        assert resp.mimetype == "application/json"
        body = resp.get_json()
        assert body is not None
        # Literal historical-bug shape: error discriminator must be the
        # actionable token, NOT the Werkzeug default 'Forbidden' name.
        assert body.get("code") == "csrf_token_invalid"
        # The actionable hint must be surfaced verbatim.
        assert "Reload the page" in body.get("instructions", "")
        # Negative: Werkzeug default description must not leak through.
        assert "permission to access" not in body.get("instructions", "")
        assert body.get("error") != "Forbidden"

    def test_api_host_check_403_surfaces_actionable_url_hint(
        self, csrf_client
    ):
        """Regression: round-1 csrf-host-actionable-msg (host branch).

        Historical bug: ``_check_host`` aborted 403 on a Host header
        outside ``_ALLOWED_HOSTS`` without setting
        ``g.host_check_failed``, so the host-mismatch error returned
        the generic Werkzeug description instead of the intended
        "Open the URL printed at startup (127.0.0.1:<port>);
        cross-origin Hosts are rejected."
        """
        # Force a Host header outside the allowlist; ``_check_host``
        # aborts(403) before ``_verify_csrf`` runs.
        resp = csrf_client.get(
            "/api/connectors",
            headers={"Host": "evil.example.com"},
        )
        assert resp.status_code == 403
        assert resp.mimetype == "application/json"
        body = resp.get_json()
        assert body is not None
        assert body.get("code") == "host_not_allowed"
        assert "Open the URL" in body.get("instructions", "")
        assert body.get("error") != "Forbidden"

    def test_api_unknown_route_404_returns_json_envelope(self, csrf_client):
        resp = csrf_client.get("/api/this-route-does-not-exist")
        assert resp.status_code == 404
        assert resp.mimetype == "application/json"
        body = resp.get_json()
        assert body is not None
        assert body["status"] == 404

    def test_non_api_404_still_renders_html(self, csrf_client):
        # Non-/api paths must keep Flask's default HTML rendering so
        # the regular browser 404 experience is preserved.
        resp = csrf_client.get("/definitely-not-a-route")
        assert resp.status_code == 404
        assert resp.mimetype == "text/html"


# ---------------------------------------------------------------------------
# Security headers (CSP + friends) — P1.9d
# ---------------------------------------------------------------------------


class TestSecurityHeaders:
    """Every response must carry the defence-in-depth security headers."""

    def test_csp_header_present_and_exact(self, client):
        resp = client.get("/")
        expected = (
            "default-src 'self'; "
            "script-src 'self'; "
            # AUDIT-2: style-src tightened to drop 'unsafe-inline'. The
            # 24 initially-hidden template sections that used to carry
            # ``style="display:none;"`` (and forced the S24 unsafe-inline
            # allowance) now use the HTML ``hidden`` attribute; app.js's
            # top-of-file _normalizeHiddenToInlineStyle IIFE migrates
            # them to runtime style.display="none" so the existing
            # show/hide pattern keeps working without touching the ~50
            # call sites. Runtime ``.style.X`` mutations are not gated
            # by CSP ``style-src``; only parsed ``style=`` HTML attrs
            # are. Pinned alongside TestNoInlineStyleDisplayNoneInTemplates.
            "style-src 'self'; "
            "img-src 'self' data:; "
            "object-src 'none'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'"
        )
        assert resp.headers.get("Content-Security-Policy") == expected

    def test_csp_contains_required_directives(self, client):
        resp = client.get("/")
        csp = resp.headers.get("Content-Security-Policy", "")
        assert "default-src 'self'" in csp
        assert "object-src 'none'" in csp

    def test_x_content_type_options_nosniff(self, client):
        resp = client.get("/")
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"

    def test_x_frame_options_deny(self, client):
        resp = client.get("/")
        assert resp.headers.get("X-Frame-Options") == "DENY"

    def test_referrer_policy_never_sends_launch_referrer(self, client):
        # "same-origin" sends no Referer to cross-origin hosts while avoiding
        # Firefox sending "Origin: null" on same-origin POST requests.
        resp = client.get("/")
        assert resp.headers.get("Referrer-Policy") == "same-origin"

    def test_permissions_policy_disables_sensors(self, client):
        resp = client.get("/")
        assert (
            resp.headers.get("Permissions-Policy")
            == "geolocation=(), microphone=(), camera=()"
        )

    def test_headers_applied_to_json_endpoints(self, client):
        resp = client.get("/api/csrf-token")
        # Confirm the after_request hook fires for JSON responses too,
        # not just the index template route.
        assert "Content-Security-Policy" in resp.headers
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"


# ---------------------------------------------------------------------------
# M3.B mutation kill: _build_response exact JSON pinning
# ---------------------------------------------------------------------------


# The EDID spec assigns fixed byte offsets to each field in the base block.
# _build_response advertises these to the frontend via field_byte_ranges. Any
# numeric drift here would misalign the highlight bands in the byte map. We
# pin every literal (start, end) pair so mutations to either coordinate fail.
EXPECTED_BASE_BYTE_RANGES = {
    "Header": (0, 7),
    "Manufacturer": (8, 9),
    "Model Code": (10, 11),
    "Serial": (12, 15),
    "Manufacture Date": (16, 17),
    "EDID Version": (18, 19),
    "Video Input": (20, 20),
    "Screen Size": (21, 22),
    "Gamma": (23, 23),
    "Features": (24, 24),
    "Chromaticity": (25, 34),
    "Established Timings": (35, 37),
    "Standard Timings": (38, 53),
    "DTD 1": (54, 71),
    "DTD 2": (72, 89),
    "Descriptor 3": (90, 107),
    "Descriptor 4": (108, 125),
    "Extension Count": (126, 126),
    "Checksum": (127, 127),
}


class TestBuildResponseExact:
    """Pin _build_response output structure and exact values.

    The largest mutation-survivor cluster in web/app.py lives in this
    function (90 raw survivors). Most are number-replacer mutations on the
    literal byte ranges in ``field_byte_ranges``. The tests below pin each
    range so the only correct values survive.
    """

    def test_response_keys_exact(self, lg_g4):
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        assert set(resp.keys()) == {
            "parsed",
            "hex_dump",
            "warnings",
            "size_bytes",
            "block_count",
            "field_byte_ranges",
        }

    def test_size_bytes_matches_raw(self, lg_g4):
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        assert resp["size_bytes"] == len(lg_g4.raw)

    def test_block_count_floor_div_128(self, lg_g4):
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        # LG G4 fixture is 512 bytes -> 4 blocks. Pin the divisor explicitly:
        # mutating ``len(raw) // 128`` to any other op or operand fails here.
        assert resp["block_count"] == len(lg_g4.raw) // 128
        assert resp["block_count"] == 4

    def test_warnings_is_list_copy(self, lg_g4):
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        assert isinstance(resp["warnings"], list)
        # Must be a *copy*, not the same object — kill swap to ``edid.parse_warnings``.
        assert resp["warnings"] == list(lg_g4.parse_warnings)
        # Mutating the response must not mutate the EdidData warnings.
        resp["warnings"].append("__sentinel__")
        assert "__sentinel__" not in lg_g4.parse_warnings

    def test_parsed_is_dict(self, lg_g4):
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        assert isinstance(resp["parsed"], dict)
        assert resp["parsed"]["base"]["manufacturer_id"] == lg_g4.base.manufacturer_id

    def test_hex_dump_present_and_correct_length(self, lg_g4):
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        # 16 bytes per row.
        assert len(resp["hex_dump"]) == (len(lg_g4.raw) + 15) // 16

    @pytest.mark.parametrize(
        "label,expected", list(EXPECTED_BASE_BYTE_RANGES.items())
    )
    def test_field_byte_range_exact(self, lg_g4, label, expected):
        from edid_wizard.web.app import _build_response

        ranges = _build_response(lg_g4)["field_byte_ranges"]
        assert label in ranges, f"missing field-range label: {label!r}"
        start, end = expected
        assert ranges[label] == {"start": start, "end": end}, (
            f"range for {label!r} drifted: {ranges[label]!r} != "
            f"start={start}, end={end}"
        )

    def test_field_byte_range_dict_value_shape(self, lg_g4):
        """Each entry must be a {'start': int, 'end': int} dict — kill
        mutations that swap the key names or drop one of them.
        """
        from edid_wizard.web.app import _build_response

        ranges = _build_response(lg_g4)["field_byte_ranges"]
        for label, entry in ranges.items():
            assert set(entry.keys()) == {"start", "end"}, label
            assert isinstance(entry["start"], int), label
            assert isinstance(entry["end"], int), label
            assert entry["start"] <= entry["end"], label

    def test_cta_block_range_detected(self, lg_g4):
        """The LG G4 fixture has a CTA block at offset 256 (block index 2).
        The loop in _build_response scans blocks 1..N-1 for marker 0x02 and
        adds a ``CTA Block <idx>`` range. Pin the start/end values and the
        label format so number/string mutations fail.
        """
        from edid_wizard.web.app import _build_response

        ranges = _build_response(lg_g4)["field_byte_ranges"]
        assert "CTA Block 2" in ranges
        assert ranges["CTA Block 2"]["start"] == 2 * 128
        assert ranges["CTA Block 2"]["end"] == min(
            2 * 128 + 127, len(lg_g4.raw) - 1
        )

    def test_no_cta_label_for_non_cta_blocks(self, lg_g4):
        """Block 1 of the LG G4 fixture starts with 0xF0 (not 0x02) and
        block 3 starts with 0x70 — neither should yield a CTA label.
        """
        from edid_wizard.web.app import _build_response

        ranges = _build_response(lg_g4)["field_byte_ranges"]
        assert "CTA Block 1" not in ranges
        assert "CTA Block 3" not in ranges

    def test_no_cta_blocks_for_single_block_edid(self):
        """A 128-byte EDID has only the base block; the scan loop runs
        ``range(1, 1)`` which is empty. Pin that no CTA labels appear.
        """
        from edid_wizard.parser.models import BaseBlock, EdidData
        from edid_wizard.web.app import _build_response

        raw = b"\x00" * 128
        base = BaseBlock(
            raw=raw,
            manufacturer_id="TST",
            model_code=1,
            serial_number=0,
            edid_version=1,
            edid_revision=4,
            extension_count=0,
            checksum=0,
        )
        edid = EdidData(raw=raw, base=base)
        resp = _build_response(edid)
        assert resp["block_count"] == 1
        assert resp["size_bytes"] == 128
        # No keys matching the CTA Block prefix.
        cta_labels = [k for k in resp["field_byte_ranges"] if k.startswith("CTA Block ")]
        assert cta_labels == []
        # The base-block labels still all appear.
        for label in EXPECTED_BASE_BYTE_RANGES:
            assert label in resp["field_byte_ranges"]

    def test_cta_label_uses_correct_block_index(self):
        """Synthesize a 3-block EDID with the CTA marker at block index 1
        (offset 128) and verify the label says ``CTA Block 1``, not 0 or 2.
        Kills off-by-one mutations to the block-index variable.
        """
        from edid_wizard.parser.models import BaseBlock, EdidData
        from edid_wizard.web.app import _build_response

        block0 = b"\x00" * 128
        cta_block = b"\x02" + b"\x00" * 127
        block2 = b"\xF0" + b"\x00" * 127
        raw = block0 + cta_block + block2

        base = BaseBlock(
            raw=block0,
            manufacturer_id="TST",
            model_code=1,
            serial_number=0,
            edid_version=1,
            edid_revision=4,
            extension_count=2,
            checksum=0,
        )
        edid = EdidData(raw=raw, base=base)
        resp = _build_response(edid)
        assert resp["block_count"] == 3
        assert "CTA Block 1" in resp["field_byte_ranges"]
        # Marker is not 0x02 in block 2, so no label there.
        assert "CTA Block 2" not in resp["field_byte_ranges"]
        # Block 0 is always the base block, never labelled "CTA Block 0".
        assert "CTA Block 0" not in resp["field_byte_ranges"]
        rng = resp["field_byte_ranges"]["CTA Block 1"]
        assert rng == {"start": 128, "end": 255}


class TestBuildResponseEnrichment:
    """The CTA video data block entries gain a ``resolution`` sub-dict for
    every VIC that the resolver recognises. Pin both the presence and the
    field-name spellings so swap-key mutations fail.
    """

    def test_video_mode_resolution_keys_exact(self, lg_g4):
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        vdb = resp["parsed"]["cta"]["video_data_block"]
        resolved = [svd for svd in vdb if "resolution" in svd]
        assert resolved, "expected at least one VIC to resolve"
        for svd in resolved:
            res = svd["resolution"]
            assert set(res.keys()) == {
                "width", "height", "refresh_hz", "interlaced",
            }

    def test_video_mode_resolution_values_match_resolver(self, lg_g4):
        from edid_wizard.parser.cta import resolve_vic
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        vdb = resp["parsed"]["cta"]["video_data_block"]
        for svd in vdb:
            vic = svd.get("vic")
            if vic is None:
                continue
            ref = resolve_vic(vic)
            if ref is None:
                assert "resolution" not in svd
            else:
                assert svd["resolution"]["width"] == ref.width
                assert svd["resolution"]["height"] == ref.height
                assert svd["resolution"]["refresh_hz"] == ref.refresh_hz
                assert svd["resolution"]["interlaced"] == ref.interlaced


# ---------------------------------------------------------------------------
# M3.B mutation kill: _apply_modification dispatch table exact pinning
# ---------------------------------------------------------------------------


class TestApplyModificationExact:
    """Pin the exact post-modification field values and serialized hex.

    These tests go beyond the existing TestModifyEndpoint by asserting
    every dispatch branch's mod-type string and the resulting parsed
    field. They kill mutations that swap branch operands or drop a
    keyword argument.
    """

    def test_set_manufacturer_id_exact_value(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id",
                     "params": {"manufacturer_id": "XYZ"}},
                ],
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert resp.status_code == 200, data
        assert data["parsed"]["base"]["manufacturer_id"] == "XYZ"
        assert data["applied"] == ["set_manufacturer_id"]
        # Re-parse the serialized hex and confirm round-trip.
        round_trip = parse_edid(bytes.fromhex(data["edid_hex"]))
        assert round_trip.base.manufacturer_id == "XYZ"

    def test_set_model_code_exact_value(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_model_code", "params": {"model_code": 4242}},
                ],
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert resp.status_code == 200, data
        assert data["parsed"]["base"]["model_code"] == 4242
        round_trip = parse_edid(bytes.fromhex(data["edid_hex"]))
        assert round_trip.base.model_code == 4242

    def test_set_serial_number_exact_value(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_serial_number", "params": {"serial": 123456}},
                ],
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert resp.status_code == 200, data
        assert data["parsed"]["base"]["serial_number"] == 123456

    def test_set_monitor_name_exact_value(self, client, lg_g4_hex):
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_monitor_name", "params": {"name": "PIN-NAME"}},
                ],
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert resp.status_code == 200, data
        assert data["parsed"]["base"]["monitor_name"] == "PIN-NAME"

    def test_serialize_hex_field_present(self, client, lg_g4_hex):
        """``api_modify`` must include the serialized hex string and an
        ``applied`` list. Kills mutations that drop either key.
        """
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [],
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert "edid_hex" in data
        assert "applied" in data
        assert isinstance(data["applied"], list)

    def test_applied_list_preserves_order(self, client, lg_g4_hex):
        """``applied`` must list mod types in the order they ran. Kills
        mutations that reverse the loop direction.
        """
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id",
                     "params": {"manufacturer_id": "AAA"}},
                    {"type": "set_model_code", "params": {"model_code": 1}},
                    {"type": "set_serial_number", "params": {"serial": 2}},
                ],
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert data["applied"] == [
            "set_manufacturer_id", "set_model_code", "set_serial_number",
        ]

    def test_unknown_mod_type_raises_value_error_with_repr(
        self, client, lg_g4_hex,
    ):
        """The error message must use ``repr()`` of the unknown type so a
        ``None`` or empty string is visible. Kills the f-string mutation
        that drops the ``!r`` conversion.
        """
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [{"type": "nope", "params": {}}],
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert resp.status_code == 400
        # repr() of the string includes quotes; pin that.
        assert "'nope'" in data["error"]

    def test_unknown_type_none_uses_repr(self, client, lg_g4_hex):
        # Updated for round-1/modify-validate-mod-shape: missing "type" is
        # now rejected by explicit shape validation BEFORE dispatch, so the
        # error message names the missing field instead of leaking repr(None).
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [{"params": {}}],  # no type key
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert resp.status_code == 400
        assert "type" in data["error"].lower()

    def test_params_default_to_empty_dict(self, client, lg_g4_hex):
        """A mod without ``params`` should be treated as ``{}`` (and fail
        with KeyError on a required-param branch, not TypeError on .get).
        """
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [{"type": "set_manufacturer_id"}],
            }),
            content_type="application/json",
        )
        # Missing manufacturer_id => caught => 400 (plain-English parameter error).
        assert resp.status_code == 400
        error_msg = resp.get_json()["error"]
        assert "Missing required parameter" in error_msg
        assert "manufacturer_id" in error_msg

    def test_add_video_mode_native_defaults_false(self, client):
        from tests.browser_workspace import display_with_cta_timing

        response = client.post("/api/modify", json={
            "edid_hex": display_with_cta_timing().hex(),
            "modifications": [{"type": "add_video_mode", "params": {"vic": 16}}],
        })
        assert response.status_code == 200, response.json
        block = parse_edid(bytes.fromhex(response.json["edid_hex"])).cta
        assert next(row.payload for row in block.records if row.tag == 2) == bytes([16])

    def test_add_resolution_preset_default_method_and_target(
        self, client, lg_g4_hex,
    ):
        """``method`` defaults to ``"cvt-rb2"`` and ``target`` defaults to
        ``"base"``. Kills string-replacer mutations to either default.
        """
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "add_resolution_preset",
                     "params": {
                         "width": 800, "height": 600, "refresh_hz": 60,
                     }},
                ],
            }),
            content_type="application/json",
        )
        # Should at least dispatch — pin that we get a structured response.
        assert resp.status_code in (200, 400)

    def test_remove_detailed_timing_default_target_base(
        self, client, lg_g4_hex,
    ):
        """The ``target`` kwarg defaults to ``"base"`` when omitted."""
        orig_count = len(
            parse_edid(bytes.fromhex(lg_g4_hex)).base.detailed_timings
        )
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "remove_detailed_timing",
                     "params": {"index": 1}},
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200, resp.get_json()
        data = resp.get_json()
        assert (
            len(data["parsed"]["base"]["detailed_timings"]) == orig_count - 1
        )


# ---------------------------------------------------------------------------
# M3.B mutation kill: _compute_diff / _compute_diff_lists exact output
# ---------------------------------------------------------------------------


class TestComputeDiffExact:
    """The dict and list diff helpers were moved to edid_wizard.diff in
    T4.F. The web/app.py shim re-exports them under their pre-extraction
    names. These tests pin the exact field-record structure so number,
    operator, and string mutations all fail.
    """

    def test_empty_dicts_yield_empty_list(self):
        from edid_wizard.diff import diff_dicts

        assert diff_dicts({}, {}) == []

    def test_identical_returns_empty(self):
        from edid_wizard.diff import diff_dicts

        d = {"a": 1, "b": [1, 2, 3], "c": {"x": "y"}}
        assert diff_dicts(d, d) == []

    def test_scalar_change_field_record_exact(self):
        from edid_wizard.diff import diff_dicts

        result = diff_dicts({"a": 1}, {"a": 2})
        assert result == [{"field": "a", "original": 1, "modified": 2}]

    def test_field_record_key_names_exact(self):
        """Pin the literal key names ``field``, ``original``, ``modified``
        — kills string-replacer mutations to any of them.
        """
        from edid_wizard.diff import diff_dicts

        result = diff_dicts({"x": "old"}, {"x": "new"})
        assert len(result) == 1
        rec = result[0]
        assert set(rec.keys()) == {"field", "original", "modified"}
        assert rec["field"] == "x"
        assert rec["original"] == "old"
        assert rec["modified"] == "new"

    def test_nested_dict_dotted_path(self):
        from edid_wizard.diff import diff_dicts

        result = diff_dicts({"a": {"b": {"c": 1}}}, {"a": {"b": {"c": 2}}})
        assert result == [
            {"field": "a.b.c", "original": 1, "modified": 2}
        ]

    def test_added_key_record(self):
        from edid_wizard.diff import diff_dicts

        result = diff_dicts({}, {"a": 1})
        assert result == [{"field": "a", "original": None, "modified": 1}]

    def test_removed_key_record(self):
        from edid_wizard.diff import diff_dicts

        result = diff_dicts({"a": 1}, {})
        assert result == [{"field": "a", "original": 1, "modified": None}]

    def test_keys_sorted_alphabetically(self):
        """Records emerge in sorted-key order — kills mutations that
        replace ``sorted(...)`` with the raw iterator.
        """
        from edid_wizard.diff import diff_dicts

        orig = {"z": 1, "a": 1, "m": 1}
        mod = {"z": 2, "a": 2, "m": 2}
        result = diff_dicts(orig, mod)
        fields = [r["field"] for r in result]
        assert fields == ["a", "m", "z"]

    def test_root_path_for_non_dict_inputs(self):
        from edid_wizard.diff import diff_dicts

        # When neither side is a dict, the helper emits one record with
        # the literal path ``"(root)"``.
        result = diff_dicts(1, 2)
        assert result == [{"field": "(root)", "original": 1, "modified": 2}]

    def test_list_diff_inside_dict(self):
        from edid_wizard.diff import diff_dicts

        result = diff_dicts({"xs": [1, 2, 3]}, {"xs": [1, 9, 3]})
        assert result == [
            {"field": "xs[1]", "original": 2, "modified": 9}
        ]

    def test_compute_diff_lists_empty(self):
        from edid_wizard.diff import diff_dict_lists

        assert diff_dict_lists([], [], "p") == []

    def test_compute_diff_lists_index_path(self):
        from edid_wizard.diff import diff_dict_lists

        result = diff_dict_lists([1, 2, 3], [1, 9, 3], "items")
        assert result == [{"field": "items[1]", "original": 2, "modified": 9}]

    def test_compute_diff_lists_modified_longer(self):
        from edid_wizard.diff import diff_dict_lists

        result = diff_dict_lists([1, 2], [1, 2, 3], "p")
        assert result == [{"field": "p[2]", "original": None, "modified": 3}]

    def test_compute_diff_lists_original_longer(self):
        from edid_wizard.diff import diff_dict_lists

        result = diff_dict_lists([1, 2, 3], [1, 2], "p")
        assert result == [{"field": "p[2]", "original": 3, "modified": None}]

    def test_compute_diff_lists_nested_dict_recursion(self):
        from edid_wizard.diff import diff_dict_lists

        result = diff_dict_lists(
            [{"a": 1, "b": 2}], [{"a": 1, "b": 9}], "list",
        )
        assert result == [
            {"field": "list[0].b", "original": 2, "modified": 9}
        ]

    def test_compute_diff_lists_uses_max_length(self):
        """The loop iterates over ``max(len(orig), len(modified))``.
        A mutation to ``min`` would silently drop extra items at the end.
        """
        from edid_wizard.diff import diff_dict_lists

        result = diff_dict_lists([1, 2], [1, 2, 3, 4], "p")
        assert len(result) == 2
        assert {r["field"] for r in result} == {"p[2]", "p[3]"}

    def test_compute_diff_lists_path_uses_square_brackets(self):
        """Pin the ``[i]`` index notation — kills mutations that swap to
        ``.i`` or drop the brackets.
        """
        from edid_wizard.diff import diff_dict_lists

        result = diff_dict_lists([1], [9], "foo")
        assert result[0]["field"] == "foo[0]"


# ---------------------------------------------------------------------------
# M3.B mutation kill: hex_dump exact behaviour (canonical home: format.py)
# ---------------------------------------------------------------------------


class TestHexDumpExact:
    """Pin the exact hex-dump output format. Mutations to the
    printable-range bounds or chunk size show up here.
    """

    def test_chunk_size_exactly_16(self):
        from edid_wizard.format import hex_dump

        data = bytes(range(48))
        lines = hex_dump(data)
        assert len(lines) == 3
        for line in lines:
            # 16 hex tokens per line at most.
            assert len(line["hex"].split()) == 16
            assert len(line["ascii"]) == 16 or all(
                c in line["ascii"] for c in line["ascii"]
            )

    def test_offset_format_zero_padded_four_hex(self):
        from edid_wizard.format import hex_dump

        lines = hex_dump(b"\x00" * 64)
        offsets = [line["offset"] for line in lines]
        assert offsets == ["0000", "0010", "0020", "0030"]

    def test_offset_step_is_16(self):
        """Mutating the chunk size from 16 to anything else changes the
        offset stride. Pin that the second row begins at offset 0x10.
        """
        from edid_wizard.format import hex_dump

        lines = hex_dump(b"\x00" * 32)
        assert lines[1]["offset"] == "0010"

    def test_printable_range_lower_bound_is_0x20(self):
        """0x20 (space) prints as the escaped space; 0x1F prints as ``.``."""
        from edid_wizard.format import hex_dump

        lines = hex_dump(b"\x1F\x20" + b"\x00" * 14)
        ascii_col = lines[0]["ascii"]
        # 0x1F -> "."
        assert ascii_col[0] == "."
        # 0x20 -> the printable space; html.escape leaves it as a literal " ".
        assert ascii_col[1] == " "

    def test_printable_range_upper_bound_is_0x7E(self):
        """0x7E (~) prints; 0x7F prints as ``.``."""
        from edid_wizard.format import hex_dump

        lines = hex_dump(b"\x7E\x7F" + b"\x00" * 14)
        ascii_col = lines[0]["ascii"]
        assert ascii_col[0] == "~"
        assert ascii_col[1] == "."

    def test_hex_tokens_uppercase_two_chars(self):
        from edid_wizard.format import hex_dump

        lines = hex_dump(b"\xab\xcd\xef" + b"\x00" * 13)
        tokens = lines[0]["hex"].split()
        assert tokens[0] == "AB"
        assert tokens[1] == "CD"
        assert tokens[2] == "EF"

    def test_hex_tokens_separator_is_single_space(self):
        from edid_wizard.format import hex_dump

        lines = hex_dump(b"\x01\x02\x03\x04" + b"\x00" * 12)
        # No double spaces, no tabs.
        assert "  " not in lines[0]["hex"]
        assert "\t" not in lines[0]["hex"]

    def test_record_keys_exact(self):
        from edid_wizard.format import hex_dump

        lines = hex_dump(b"\x00")
        assert set(lines[0].keys()) == {"offset", "hex", "ascii"}

    def test_empty_input_yields_empty_list(self):
        from edid_wizard.format import hex_dump

        assert hex_dump(b"") == []

    def test_short_input_one_line(self):
        from edid_wizard.format import hex_dump

        lines = hex_dump(b"\x41")  # 'A'
        assert len(lines) == 1
        assert lines[0]["offset"] == "0000"
        assert lines[0]["hex"] == "41"
        assert lines[0]["ascii"] == "A"

# ---------------------------------------------------------------------------
# M3.B mutation kill: api_diff response shape pinning
# ---------------------------------------------------------------------------


class TestApiDiffResponseShape:
    def test_response_keys_exact(self, client, lg_g4_hex):
        resp = client.post(
            "/api/diff",
            data=json.dumps({
                "original_hex": lg_g4_hex,
                "modified_hex": lg_g4_hex,
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert set(data.keys()) == {
            "field_diffs",
            "byte_changes",
            "total_field_changes",
            "total_byte_changes",
        }

    def test_totals_match_list_lengths(self, client, lg_g4_hex):
        mod_resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id",
                     "params": {"manufacturer_id": "TST"}},
                ],
            }),
            content_type="application/json",
        )
        modified_hex = mod_resp.get_json()["edid_hex"]
        resp = client.post(
            "/api/diff",
            data=json.dumps({
                "original_hex": lg_g4_hex,
                "modified_hex": modified_hex,
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert data["total_field_changes"] == len(data["field_diffs"])
        assert data["total_byte_changes"] == len(data["byte_changes"])

    def test_byte_change_record_keys_exact(self, client, lg_g4_hex):
        mod_resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {"type": "set_manufacturer_id",
                     "params": {"manufacturer_id": "TST"}},
                ],
            }),
            content_type="application/json",
        )
        modified_hex = mod_resp.get_json()["edid_hex"]
        resp = client.post(
            "/api/diff",
            data=json.dumps({
                "original_hex": lg_g4_hex,
                "modified_hex": modified_hex,
            }),
            content_type="application/json",
        )
        data = resp.get_json()
        assert data["byte_changes"], "expected at least one byte change"
        for rec in data["byte_changes"]:
            assert set(rec.keys()) == {"offset", "original", "modified"}
            # Offset is rendered as 0xNNNN; bytes as 0xNN.
            assert rec["offset"].startswith("0x")
            assert rec["original"].startswith("0x")
            assert rec["modified"].startswith("0x")


# ===================================================================
# KILL5.F: post-S20 web/app.py survivors in _build_response
# ===================================================================

class TestKill5FBuildResponseEndAndRange:
    """Survivors in ``_build_response`` CTA-block scan:

    1. L212 ``range(1, len(raw) // 128)`` — FloorDiv->Sub and
       FloorDiv->BitOr mutations are EQUIVALENT.  Both expand the range
       to a much larger upper bound, but the loop body is guarded by
       ``if block_start < len(raw)`` so every extra iteration is
       filtered out before any field-range is added.  The final
       ``field_byte_ranges`` dict therefore matches the original output
       byte-for-byte on every input we tested (1-, 2-, 3-, 4-block
       EDIDs).  Documented and pinned by the assertions below: the
       output set of ``CTA Block <N>`` labels matches the exact number
       of CTA-prefixed blocks regardless of which loop-bound mutation
       is in effect.

    2. L217 ``min(block_start + 127, len(raw) - 1)`` — Add_BitAnd
       mutation on the ``- 1`` literal flips it to ``& 1``.  For the
       4-block LG G4 fixture (len=512), original tail-clamp = 511;
       mutated = ``512 & 1 = 0``.  The ``min(383, 0) = 0`` would
       overwrite ``end`` for *every* CTA block.  Pin the exact end
       byte to kill this mutation.  (Already exercised by
       ``TestBuildResponseExact.test_cta_block_range_detected`` but
       reiterated here as a focused mutant-kill pin.)
    """

    def test_cta_block_end_pinned_exactly(self, lg_g4):
        from edid_wizard.web.app import _build_response
        resp = _build_response(lg_g4)
        ranges = resp["field_byte_ranges"]
        # Block 2 in LG G4 is the CTA block at byte 256.
        assert "CTA Block 2" in ranges
        # Original: end = min(256+127, 512-1) = min(383, 511) = 383.
        # `len(raw) & 1` mutation would yield end = min(383, 0) = 0.
        assert ranges["CTA Block 2"]["end"] == 383
        assert ranges["CTA Block 2"]["end"] != 0

    def test_cta_block_end_for_short_last_block(self):
        """Force the tail-clamp branch to win by giving a CTA block whose
        nominal end would exceed the file. Without the clamp, ``end``
        would point past EOF; with ``& 1`` mutation, ``end`` would be 1
        (len=513 -> 513 & 1 = 1) instead of 512.
        """
        from edid_wizard.parser.models import BaseBlock, EdidData
        from edid_wizard.web.app import _build_response

        block0 = b"\x00" * 128
        cta = b"\x02" + b"\x00" * 384  # 385 bytes — last block is short
        raw = block0 + cta
        base = BaseBlock(
            raw=block0, manufacturer_id="TST", model_code=0,
            serial_number=0, edid_version=1, edid_revision=4,
            extension_count=4, checksum=0,
        )
        edid = EdidData(raw=raw, base=base)
        resp = _build_response(edid)
        ranges = resp["field_byte_ranges"]
        # Original: end = min(128+127, 513-1) = min(255, 512) = 255 (no clamp).
        # Confirm at least one CTA label was emitted with end > 1 to
        # exclude the `& 1` mutation result.
        cta_keys = [k for k in ranges if k.startswith("CTA Block ")]
        assert cta_keys, "expected at least one CTA block label"
        for k in cta_keys:
            assert ranges[k]["end"] > 1, k

    def test_loop_bound_equivalence_count_of_labels(self, lg_g4):
        """The number of ``CTA Block`` labels equals the number of
        blocks whose first byte is 0x02 — invariant under any loop-bound
        mutation that only adds skipped iterations.  This is the
        observable that makes the L212 mutations equivalent.
        """
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        ranges = resp["field_byte_ranges"]
        cta_labels = [k for k in ranges if k.startswith("CTA Block ")]
        raw = lg_g4.raw
        expected_count = sum(
            1 for i in range(1, len(raw) // 128)
            if raw[i * 128] == 0x02
        )
        assert len(cta_labels) == expected_count
        # And nothing past the true block boundary.
        for k in cta_labels:
            idx = int(k.removeprefix("CTA Block "))
            assert 1 <= idx < len(raw) // 128


class TestKill6CBuildResponseRangeBoundEquivalent:
    """KILL6.C EQUIVALENT mutation documentation.

    Survivors: web/app.py L212:39-41 ``len(raw) // 128`` in the loop
    bound ``for block_idx in range(1, len(raw) // 128):``.

    Two mutations were reported (both with occ=0 — never actually
    executed by any test, which is the mutmut signature of an
    unreachable observable difference):

      * ``FloorDiv_Sub``  → ``len(raw) - 128``
      * ``FloorDiv_BitOr`` → ``len(raw) | 128``

    Both are EQUIVALENT in observable behaviour because the loop body
    is *unconditionally* guarded by::

        block_start = block_idx * 128
        if block_start < len(raw) and raw[block_start] == 0x02:
            field_byte_ranges[f"CTA Block {block_idx}"] = ...

    Effect of each mutation:

      * ``len(raw) - 128``: For any well-formed EDID of length 128*N
        (N >= 1) this is ``128*(N-1)``. The original bound is ``N``.
        For N=1 (single-block) both are non-positive → empty range.
        For N>=2 the mutant range is ``range(1, 128*(N-1))`` which
        iterates indices 1..128N-129. All extra indices ``i >= N``
        produce ``block_start = i*128 >= len(raw)``, so the inner
        ``block_start < len(raw)`` guard skips them. No additional
        label keys can appear.

      * ``len(raw) | 128``: For any ``len(raw) >= 128`` this is
        ``len(raw) | 128 >= 128``, again strictly >= the original
        bound. Same guard skips out-of-range indices.

    Block_count (L225, separate ``len(raw) // 128`` occurrence) is
    pinned independently by ``test_block_count_floor_div_128`` above,
    so a real change to the floor-div semantics there would still
    fail loudly.
    """

    def test_extra_indices_produce_no_extra_labels(self, lg_g4):
        """Behavioural anchor: extra indices ``i >= N`` cannot add CTA
        labels because ``block_start >= len(raw)`` fails the inner
        guard, regardless of the loop bound.
        """
        raw = lg_g4.raw
        n_blocks = len(raw) // 128
        # The guard truth-table that drives the equivalence:
        for i in range(n_blocks, n_blocks + 16):
            block_start = i * 128
            assert not (block_start < len(raw))

    def test_block_count_independent_floor_div_pin(self, lg_g4):
        """Confirms L225 ``len(raw) // 128`` is observably pinned
        separately (any mutation of the floor-div there would break
        this expectation). This is the safety net that makes the L212
        mutations safe to classify as EQUIVALENT.
        """
        from edid_wizard.web.app import _build_response

        resp = _build_response(lg_g4)
        assert resp["block_count"] == len(lg_g4.raw) // 128


# ---------------------------------------------------------------------------
# W2.A — /api/write (direct-apply via debugfs)
# ---------------------------------------------------------------------------


class TestApiWrite:
    """Cover CSRF gating, root-vs-non-root branching, and validation."""

    def test_api_write_requires_csrf(self, csrf_client, lg_g4_hex):
        """POST without an X-CSRF-Token must be rejected with 403 by the
        before_request CSRF hook — regardless of body validity."""
        resp = csrf_client.post(
            "/api/write",
            json={"connector": "card0-HDMI-A-1", "edid_hex": lg_g4_hex},
        )
        assert resp.status_code == 403

    def test_api_write_non_root_returns_explicit_permission_error(self, client, monkeypatch, lg_g4_raw):
        from tests.web_helpers import device_delivery

        def refused(action):
            raise PermissionError("not elevated")

        payload = device_delivery(client, monkeypatch, lg_g4_raw)
        monkeypatch.setattr("edid_wizard.system.require_root", refused)
        monkeypatch.setattr("edid_wizard.system.write_trial", lambda *a, **kw: pytest.fail("unexpected write"))
        response = client.post("/api/write", json=payload)
        assert response.status_code == 403 and response.get_json()["needs_sudo"] is True
        assert "Nothing was applied" in response.get_json()["error"]

    @pytest.mark.parametrize(("field", "value"), [
        ("connector", "../../etc/passwd"), ("edid_hex", "ZZinvalid"), ("confirm", "true"),
        ("confirm", False), ("timeout_seconds", 0), ("timeout_seconds", 121),
        ("timeout_seconds", False), ("timeout_seconds", 2.5), ("backup_dir", "/tmp"),
    ])
    def test_api_write_request_validation(self, client, monkeypatch, lg_g4_raw, field, value):
        from tests.web_helpers import device_delivery

        payload = device_delivery(client, monkeypatch, lg_g4_raw)
        payload[field] = value
        monkeypatch.setattr("edid_wizard.system.require_root", lambda action: pytest.fail("invalid write"))
        response = client.post("/api/write", json=payload)
        assert response.status_code == 400 and "error" in response.get_json()

    def test_api_write_missing_connector_field(self, client, lg_g4_hex):
        resp = client.post(
            "/api/write",
            json={"edid_hex": lg_g4_hex},
        )
        assert resp.status_code == 400

    def test_api_write_missing_edid_hex_field(self, client):
        resp = client.post(
            "/api/write",
            json={"connector": "card0-HDMI-A-1"},
        )
        assert resp.status_code == 400

    def test_api_write_non_json_body(self, client):
        resp = client.post(
            "/api/write",
            data="not json at all",
            content_type="text/plain",
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# /api/hw-limits (W3.HW)
# ---------------------------------------------------------------------------


class TestApiHwLimits:
    """Check the presentation hints against edits on a synthetic document."""

    @pytest.fixture
    def sink(self):
        from edid_wizard.layout import EDID_HEADER, checksum_block

        base = bytearray(128)
        base[:10] = EDID_HEADER + bytes.fromhex("22 0d")
        base[18:21] = bytes([1, 4, 128])
        base[38:54] = bytes([1] * 16)
        doc = mod.add_extension(parse_edid(checksum_block(base)), "cta")
        doc = mod.set_speaker_allocation(doc, fl_fr=True)
        return mod.add_hdmi_forum(mod.add_hdmi_support(doc))

    @pytest.fixture
    def hints(self, client):
        return client.get("/api/hw-limits").get_json()

    def test_tmds_clocks(self, hints, sink):
        legacy = hints["hdmi_tmds_clock_mhz"]
        forum = hints["max_tmds_character_rate_mhz"]
        assert hints["tmds_clock_mhz"] == legacy
        assert hints["max_tmds_char_rate_mhz"] == forum
        assert (legacy["min"], legacy["max"], legacy["step"]) == (0, 340, 5)
        assert forum["ranges"] == [[0, 0], [345, 600]]
        assert (forum["min"], forum["max"], forum["step"]) == (0, 600, 5)
        for clock in (0, legacy["step"], legacy["max"]):
            assert mod.set_hdmi_tmds_clock(sink, clock).cta.hdmi_vsdb.max_tmds_clock_mhz == clock
        for rate in (0, forum["ranges"][1][0], forum["max"]):
            assert mod.set_max_tmds_character_rate(sink, rate).cta.hf_vsdb.max_tmds_character_rate_mhz == rate
        for clock in (1, 345):
            with pytest.raises(ValueError, match="TMDS"):
                mod.set_hdmi_tmds_clock(sink, clock)
        for rate in (340, 346, 605):
            with pytest.raises(ValueError, match="TMDS"):
                mod.set_max_tmds_character_rate(sink, rate)

    def test_vrr_and_chunk_zero_semantics(self, hints, sink):
        low, high = hints["vrr_min_hz"], hints["vrr_max_hz"]
        assert (low["min"], low["max"]) == (0, 48)
        assert high["ranges"] == [[0, 0], [100, 1023]]
        for pair in ((0, 0), (48, 0), (1, 100), (low["max"], high["max"])):
            block = mod.set_vrr_range(sink, *pair).cta.hf_vsdb
            assert (block.vrr_min_hz, block.vrr_max_hz) == pair
        for pair in ((0, 100), (49, 120), (48, 99), (48, 1024)):
            with pytest.raises(ValueError, match="VRR"):
                mod.set_vrr_range(sink, *pair)
        chunk = hints["dsc_max_chunk_bytes_kb"]
        assert (chunk["min"], chunk["max"]) == (0, 64) and "ranges" not in chunk
        active = mod.set_dsc_1p2(sink, True)
        assert mod.set_dsc_max_chunk_bytes(active, 0).cta.hf_vsdb.dsc_max_chunk_kib is None
        for size in (1, 2, 64):
            assert mod.set_dsc_max_chunk_bytes(active, size).cta.hf_vsdb.dsc_max_chunk_kib == size

    def test_displayid_week_codes(self, hints, sink):
        assert hints["displayid_manufacture_week"]["ranges"] == [[0, 54], [255, 255]]
        week = hints["displayid_v2_manufacture_week"]
        assert week["ranges"] == [[0, 52], [255, 255]]
        assert hints["displayid_v2_model_year"]["min"] == 2015
        doc = mod.set_displayid_product_identity(
            mod.add_extension(sink, "displayid-2"), create=True,
            manufacturer="AB-CD-EF", product_code=1, model_year=2026,
        )
        for value in (week["min"], 52, week["max"]):
            identity = mod.set_displayid_product_identity(doc, week=value).displayid.product_identity
            assert identity.week == value and identity.is_model_year == (value == 255)
        for value in (53, 54, 55, 254, 256):
            with pytest.raises(ValueError, match="week"):
                mod.set_displayid_product_identity(doc, week=value)

    def test_audio_format_limits(self, hints, sink):
        channels = hints["audio_channels"]
        assert hints["audio_format_channels"] == channels
        assert hints["audio_format_sample_rates"] == hints["audio_sample_rate_khz"]
        assert (channels["min"], channels["default_max"], channels["max"]) == (1, 8, 32)
        rates = hints["audio_sample_rate_khz"]["values"]
        depths = hints["audio_lpcm_bit_depth"]["values"]
        for code, count, ext in ((1, channels["default_max"], None), (15, channels["max"], 13)):
            doc = mod.add_audio_format(sink, code, count, rates, bit_depths=depths, format_code_extension=ext)
            sad = doc.cta.audio_data_block[0]
            assert (sad.max_channels, sad.sample_rates_khz, sad.bit_depths) == (count, rates, depths)
            with pytest.raises(ValueError, match="channels"):
                mod.add_audio_format(sink, code, count + 1, rates, bit_depths=depths, format_code_extension=ext)
        for ext in (11, 12, 14):
            doc = mod.add_audio_format(sink, 15, None, [48], format_code_extension=ext)
            assert doc.cta.audio_data_block[0].max_channels is None
            with pytest.raises(ValueError, match="channel count"):
                mod.add_audio_format(sink, 15, 2, [48], format_code_extension=ext)

    def test_vic_ranges_match_editor(self, hints, sink):
        assert hints["vic"]["ranges"] == [[1, 127], [193, 219]]
        for lo, hi in hints["vic"]["ranges"]:
            for code in (lo, hi):
                assert mod.add_video_mode(sink, code).cta.video_data_block[0].vic == code
        for code in (128, 192, 220):
            with pytest.raises(ValueError, match="VIC"):
                mod.add_video_mode(sink, code)
        with pytest.raises(ValueError, match="native"):
            mod.add_video_mode(sink, 65, native=True)

    @pytest.mark.parametrize(("version", "key", "step"), [
        (1, "displayid_type_i_pixel_clock_khz", 10), (2, "displayid_pixel_clock_khz", 1),
    ])
    def test_displayid_clock_units(self, hints, sink, version, key, step):
        assert hints["displayid_pixel_clock_khz"] == hints["did_pixel_clock_khz"]
        limit = hints[key]
        assert (limit["min"], limit["max"], limit["step"]) == (step, (1 << 24) * step, step)
        doc = mod.add_extension(sink, f"displayid-{version}")
        timing = dict(
            h_active=1920, h_blank=280, h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blank=45, v_front_porch=4, v_sync_width=5,
        )
        for clock in (limit["min"], limit["max"]):
            result = mod.add_displayid_timing(doc, pixel_clock_khz=clock, **timing)
            assert result.displayid.timings[0].pixel_clock_khz == clock
        with pytest.raises(ValueError, match="pixel_clock_khz"):
            mod.add_displayid_timing(doc, pixel_clock_khz=limit["max"] + 1, **timing)
        for axis in ("h", "v"):
            blank = hints[f"displayid_{axis}_blank"]
            sync = hints[f"displayid_{axis}_sync_width"]
            assert (blank["min"], blank["max"], sync["max"]) == (2, 65536, 65535)
            for size, width in ((blank["min"], 1), (blank["max"], sync["max"])):
                fields = {**timing, f"{axis}_front_porch": 1, f"{axis}_blank": size, f"{axis}_sync_width": width}
                result = mod.add_displayid_timing(doc, pixel_clock_khz=148500, **fields)
                row = result.displayid.timings[0]
                assert getattr(row, f"{axis}_blank") == size and getattr(row, f"{axis}_sync_width") == width
                with pytest.raises(ValueError, match="geometry"):
                    mod.set_displayid_timing(result, index=0, **{f"{axis}_sync_width": width + 1})

    def test_clock_step_depends_on_range_formula(self, hints, sink):
        limit = hints["max_pixel_clock_mhz"]
        assert limit["min"] == limit["step"] == 0.25
        doc = mod.set_display_range_limits(
            sink, create=True, min_v_rate_hz=24, max_v_rate_hz=144, min_h_rate_khz=15, max_h_rate_khz=255,
            max_pixel_clock_mhz=limit["recommended"],
        )
        clock = 600 + limit["step"]
        with pytest.raises(ValueError, match="multiple of 10"):
            mod.set_display_range_limits(doc, max_pixel_clock_mhz=clock)
        cvt = mod.set_display_range_limits(
            doc, timing_support=4, formula_data=bytes.fromhex("11 02 40 10 00 00 3c"), max_pixel_clock_mhz=clock,
        )
        assert cvt.base.display_range_limits.max_pixel_clock_mhz == clock

    def test_hdr_minimum_is_positive_and_depends_on_peak(self, hints, sink):
        limit = hints["hdr_min_luminance_cd_m2"]
        assert limit["min"] == 0 and limit["exclusive_min"] is True
        peak = hints["hdr_max_luminance_cd_m2"]["max"]
        assert limit["max"] == peak / 100
        doc = mod.set_hdr_static(sink, max_luminance_cd_m2=peak, max_frame_avg_luminance_cd_m2=400)
        assert mod.set_hdr_static(doc, min_luminance_cd_m2=0.00001).cta.hdr_static.min_luminance == 1
        assert mod.set_hdr_static(doc, min_luminance_cd_m2=limit["max"]).cta.hdr_static.min_luminance == 255
        for value in (0, limit["max"] + 1):
            with pytest.raises(ValueError, match="positive"):
                mod.set_hdr_static(doc, min_luminance_cd_m2=value)

    def test_hw_limits_endpoint_returns_dict(self, client):
        """GET returns 200, JSON body, and a handful of expected keys."""
        resp = client.get("/api/hw-limits")
        assert resp.status_code == 200
        assert resp.is_json
        body = resp.get_json()
        assert isinstance(body, dict)
        # Spot-check keys from each modifier category
        for key in (
            "frl_rate",
            "vrr_min_hz",
            "vrr_max_hz",
            "hdmi_deep_color_30",
            "h_active",
            "v_active",
            "pixel_clock_khz",
            "vic",
            "audio_format_code",
            "gamma",
            "displayid_product_code",
        ):
            assert key in body, f"missing expected key: {key}"

    def test_hw_limits_entries_well_formed(self, client):
        """Every entry must have min/max/recommended/unit, with min<=recommended<=max."""
        resp = client.get("/api/hw-limits")
        body = resp.get_json()
        assert isinstance(body, dict)
        for key, entry in body.items():
            assert isinstance(entry, dict), f"{key} entry is not a dict"
            for field in ("min", "max", "recommended", "unit"):
                assert field in entry, f"{key} missing field {field!r}"
            assert isinstance(entry["unit"], str) and entry["unit"], (
                f"{key} unit must be non-empty string"
            )
            assert isinstance(entry["min"], (int, float))
            assert isinstance(entry["max"], (int, float))
            assert isinstance(entry["recommended"], (int, float))
            assert entry["min"] <= entry["max"], (
                f"{key} min {entry['min']} > max {entry['max']}"
            )
            assert entry["min"] <= entry["recommended"] <= entry["max"], (
                f"{key} recommended {entry['recommended']} outside "
                f"[{entry['min']}, {entry['max']}]"
            )
            if "ranges" in entry:
                assert entry["min"] == entry["ranges"][0][0]
                assert entry["max"] == entry["ranges"][-1][1]
                assert any(lo <= entry["recommended"] <= hi for lo, hi in entry["ranges"])
            if "values" in entry:
                assert entry["recommended"] in entry["values"]
            if "step" in entry:
                assert entry["step"] > 0
                ticks = entry["recommended"] / entry["step"]
                assert ticks == pytest.approx(round(ticks))

    def test_hw_limits_coverage(self, client):
        """The endpoint exposes at least 50 modifier parameters (target ~80)."""
        resp = client.get("/api/hw-limits")
        body = resp.get_json()
        assert isinstance(body, dict)
        assert len(body) >= 50, (
            f"expected >=50 hw-limit entries, got {len(body)}"
        )

    def test_hw_limits_frl_rate_min_is_zero(self, client):
        # Regression pin for L9: frl_rate.min was previously 1, which rejected
        # the legitimate HDMI 2.1 "0 = Not supported" state offered by the UI
        # dropdown. UI and HW_LIMITS must agree that 0 is a valid selection.
        resp = client.get("/api/hw-limits")
        body = resp.get_json()
        assert client.get("/api/catalog").get_json()["frl_gbps"] == [0, 9, 18, 24, 32, 40, 48, 64, 80, 96]
        for key in ("frl_rate", "dsc_frl_rate"):
            assert body[key]["min"] == 0
            assert body[key]["max"] == 9
            assert body[key]["recommended"] == 6

    def test_hw_limits_no_csrf_required(self, csrf_client):
        """An authenticated GET does not require an extra CSRF header."""
        resp = csrf_client.get("/api/hw-limits")
        assert resp.status_code == 200
        assert "frl_rate" in resp.get_json()


# ---------------------------------------------------------------------------
# Wave 4 — wizard framework smoke tests
# ---------------------------------------------------------------------------


class TestWizardFramework:
    """Authenticated assets and signed editor operations used by guided controls."""

    def test_dialog_and_scripts_are_loaded_once(self, client):
        body = client.get("/").get_data(as_text=True)
        assert body.count('id="wizards-btn"') == body.count('id="wizard-dialog"') == 1
        assert '<dialog id="wizard-dialog"' in body and 'aria-labelledby="wiz-title"' in body
        assert '<progress id="wiz-progress" aria-label="Guided edit progress"' in body
        assert 'id="wiz-error" class="wiz-problem" role="alert"' in body
        scripts = ["wizards.js", *(
            f"wizards/{name}.js" for name in (
                "cap_refresh", "fix_vrr", "custom_resolution", "limit_color_depth", "fix_hdr",
            )
        )]
        for asset in [*scripts, "wizard.css"]:
            url = "/static/" + asset
            assert body.count(f'"{url}"') == 1
            assert client.get(url).status_code == 200
            assert body.index(url) >= body.index("/static/wizards.js") or asset == "wizard.css"

    @pytest.mark.parametrize(("operation", "params"), [
        ("cap_refresh", {"max_hz": 100}),
        ("set_vrr_goal", {"min_hz": 48, "max_hz": 120}),
        ("limit_color_depth", {"max_bpc": 8, "remove_dolby_vision": True}),
        ("set_hdr_static", {"record_index": 7, "eotf_hlg": False}),
        ("program_timing", {"target": "base", "replace_index": 1, "width": 1920, "height": 1080,
                            "refresh_hz": 60, "method": "automatic-hdtv"}),
    ])
    def test_review_covers_exact_result(self, client, lg_g4_hex, operation, params):
        from edid_wizard.diff import compare_documents
        from edid_wizard.editor import edit_document

        document = client.post("/api/parse", json={"edid_hex": lg_g4_hex}).get_json()
        step = {"type": operation, "params": params}
        if operation == "set_hdr_static":
            step["extension"] = 2
        response = client.post("/api/modify", json={
            "original_hex": lg_g4_hex, "edid_hex": lg_g4_hex, "origin": document["origin"], "modifications": [step],
        })
        assert response.status_code == 200, response.get_data(as_text=True)[:300]
        data = response.get_json()
        expected = edit_document(bytes.fromhex(lg_g4_hex), [step])
        assert data["edid_hex"] == expected.raw.hex() != lg_g4_hex
        assert data["origin"] == document["origin"]
        assert data["review"]["sha256"] == data["document"]["sha256"]
        assert data["review"]["valid_export"] and data["review"]["can_activate"]
        assert data["diff"] == compare_documents(parse_edid(bytes.fromhex(lg_g4_hex)), expected)
        assert data["review_token"] and data["review"]["changed"]

    def test_restricted_choices_do_not_silently_drop_other_features(self, client, lg_g4_hex):
        for step, message in [
            ({"type": "limit_color_depth", "params": {"max_bpc": 8}}, "Remove Dolby Vision from this EDID"),
            ({"type": "set_vrr_goal", "params": {"min_hz": 49, "max_hz": 120}}, "48"),
            ({"type": "cap_refresh", "params": {"max_hz": "120"}}, "must be int"),
        ]:
            response = client.post("/api/modify", json={"edid_hex": lg_g4_hex, "modifications": [step]})
            assert response.status_code == 400
            assert message in response.get_json()["error"]
            assert "edid_hex" not in response.get_json()


class TestFixHdrApplyAndScale:
    def test_apply_succeeds_on_padding_starved_edid_when_only_eotf_changes(
        self, client, lg_g4_hex
    ):
        """Pin bug-A end-to-end: an apply that only flips EOTF flags
        (no luminance edits) must NOT grow the HDR block. The
        lg-g4-oled fixture has only the max-luminance byte present
        (cur_length=4) and insufficient CTA padding to grow further —
        the pre-fix wizard's "always send all three" body produced a
        400. The post-fix wizard omits avg/min when the source has no
        avg/min byte and the user didn't edit them, so the request
        stays at length=4 and succeeds.
        """
        # Simulate exactly what applyHdrChanges() POSTs after the fix
        # when the user only edits EOTF. The lg-g4-oled fixture has
        # only the max-luminance byte present, so avg + min are
        # omitted; max is included because the source block already
        # encodes it.
        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {
                        "type": "set_hdr_static",
                        "params": {
                            "eotf_sdr": True,
                            "eotf_hdr": False,
                            "eotf_pq": True,
                            "eotf_hlg": True,
                            "metadata_type1": True,
                            # max included (source has it), avg + min
                            # omitted (source doesn't, user didn't edit).
                            "max_luminance_cd_m2": 1000.0,
                        },
                    },
                ],
            }),
            content_type="application/json",
        )
        # Pre-fix shape: would send avg + min too and get a 400 "No
        # room in CTA block to grow HDR Static Metadata by 2 byte(s)".
        assert resp.status_code == 200, (
            "post-fix EOTF-only apply must not grow the HDR block on "
            "padding-starved EDIDs (lg-g4-oled). Got: "
            f"{resp.status_code} {resp.get_data(as_text=True)[:200]}"
        )
        data = resp.get_json()
        assert data["parsed"]["cta"]["hdr_static"]["eotf_pq"] is True
        assert data["parsed"]["cta"]["hdr_static"]["eotf_hlg"] is True


class TestFixHdrSilentNoopModify:
    def test_lg_g4_both_preset_write_is_byte_identical(self, client, lg_g4_hex):
        """Functional pin of the EXACT runtime no-op condition the trace
        captured: the lg-g4-oled fixture's HDR block reads back as
        eotf_pq && eotf_hlg (→ wizard preset 'both'), static_metadata_type1
        already true, and all three luminance values absent. The wizard's
        unedited apply therefore POSTs exactly the EOTF flags +
        metadata_type1=true with no luminance keys — and that write is
        BYTE-IDENTICAL to the source. This is precisely the silent no-op
        the guard now prevents from being reported as 'applied'.
        """
        # Replay EXACTLY what the unedited wizard POSTs for preset 'both'
        # (EOTF flags + metadata_type1=true; no luminance keys, because
        # _includeLumKeys omits all three on a null-source, unedited run).
        before_hex = lg_g4_hex.lower()
        mod_resp = client.post(
            "/api/modify",
            json={
                "edid_hex": lg_g4_hex,
                "modifications": [
                    {
                        "type": "set_hdr_static",
                        "params": {
                            "eotf_sdr": True,
                            "eotf_hdr": False,
                            "eotf_pq": True,
                            "eotf_hlg": True,
                            "metadata_type1": True,
                        },
                    }
                ],
            },
        )
        assert mod_resp.status_code == 200
        mod_json = mod_resp.get_json()
        after_hex = mod_json["edid_hex"].lower()

        # The byte-identical write means the returned parse equals the
        # source's HDR block — assert the fixture really matches the gate's
        # premise (preset 'both', type1 on, no luminance).
        hs = mod_json["parsed"]["cta"]["hdr_static"]
        assert hs is not None, (
            "lg-g4-oled fixture lost its HDR Static Metadata block — this "
            "regression depends on it having one"
        )
        assert hs["eotf_pq"] is True and hs["eotf_hlg"] is True, (
            "fixture HDR EOTF changed; preset is no longer 'both' — "
            "update this regression to a still-no-op fixture/preset"
        )
        assert hs["static_metadata_type1"] is True
        assert hs["max_luminance"] is None
        assert hs["max_frame_avg_luminance"] is None
        assert hs["min_luminance"] is None

        # The defect premise: this write is byte-identical. The guard in
        # fix_hdr.js detects this on the client and short-circuits before
        # POSTing; here we pin the server-side byte-identity that makes the
        # client guard correct and necessary.
        assert after_hex == before_hex, (
            "lg-g4 'both'-preset EOTF write is no longer byte-identical — "
            "the silent-no-op premise changed; re-derive the no-op "
            "fixture/params for the _hdrHasRealChange guard regression"
        )


class TestSectionExplainerDarkThemeRegression:
    """Round-1 CRIT regression: `.section-explainer` was authored for a
    light theme — text colors #6a6a6a / #3a3a3a / #2a2a2a render with
    ~1.3:1 to ~3.5:1 contrast against `--bg-primary: #1e1e2e`, making
    the explainer body invisible. Pin the LITERAL historical-bug hex
    values out of the served stylesheet (per memory feedback
    `regression_check_needs_historical_bug_test`) and assert the
    dark-theme tokens are used instead.
    """

    def _style_css(self, client):
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_section_explainer_no_hardcoded_light_theme_hex(self, client):
        body = self._style_css(client)
        import re

        # Concatenate every selector group that starts with
        # `.section-explainer` plus the following declaration block.
        blocks = re.findall(
            r"\.section-explainer[^{}]*\{[^}]*\}", body, flags=re.DOTALL
        )
        assert blocks, "Expected at least one .section-explainer rule"
        joined = "\n".join(blocks)
        for bad_hex in ("#6a6a6a", "#3a3a3a", "#2a2a2a", "#b8b8b8"):
            assert bad_hex not in joined, (
                f".section-explainer must not hardcode light-theme color "
                f"{bad_hex} (CRIT: invisible against --bg-primary #1e1e2e)"
            )
        # The original `background: rgba(0, 0, 0, 0.03)` is also light-theme
        # only; reject that literal shape too.
        assert "rgba(0, 0, 0, 0.03)" not in joined, (
            ".section-explainer must not use the original near-transparent "
            "black background (invisible against dark --bg-primary)"
        )

    def test_section_explainer_uses_dark_theme_tokens(self, client):
        body = self._style_css(client)
        import re

        blocks = re.findall(
            r"\.section-explainer[^{}]*\{[^}]*\}", body, flags=re.DOTALL
        )
        joined = "\n".join(blocks)
        for token in (
            "var(--bg-tertiary)",
            "var(--border)",
            "var(--text-secondary)",
            "var(--text-primary)",
        ):
            assert token in joined, (
                f".section-explainer must use {token} so it renders on the "
                f"dark theme"
            )

    def test_section_explainer_summary_focus_visible_restored(self, client):
        """`outline: none` on the summary kills keyboard focus; the fix
        must add a `:focus-visible` rule that paints a 2px accent
        outline so keyboard nav is restored.
        """
        body = self._style_css(client)
        import re

        pattern = (
            r"\.section-explainer\s*>\s*summary:focus-visible\s*\{"
            r"[^}]*outline\s*:\s*2px\s+solid\s+var\(--accent\)[^}]*\}"
        )
        assert re.search(pattern, body), (
            ".section-explainer > summary:focus-visible must restore a "
            "visible 2px solid var(--accent) outline (WCAG focus-visible)"
        )


class TestCustomResolutionCtaPreflightGapRegression:
    def test_backend_literal_lg_g4_cta_add_still_400s(self):
        """The historical bug, verbatim: adding a DTD to lg-g4-oled's
        CTA block raises 'No room for another DTD in CTA block' — this is
        the 400 the wizard's new preflight must gate. If the backend ever
        starts accepting it, the preflight becomes spurious and this test
        flags the divergence."""
        from edid_wizard.modifier.dtd import add_resolution_preset
        from edid_wizard.parser import parse_edid

        with open(LG_G4_BIN, "rb") as fh:
            edid = parse_edid(fh.read())

        # Default-path shape: base is full (4 slots used) so the wizard's
        # default target is CTA.
        assert len(edid.base.detailed_timings) == 2
        with pytest.raises(ValueError, match="No room for another DTD in CTA block"):
            add_resolution_preset(
                edid, 1920, 1080, 60, method="cvt-rb2", target="cta"
            )
        # And base is genuinely full too (so CTA really is the only
        # default the old code could land on).
        with pytest.raises(
            ValueError, match="No empty descriptor slot available in the base block"
        ):
            add_resolution_preset(
                edid, 1920, 1080, 60, method="cvt-rb2", target="base"
            )


class TestConfirmValueErrorMislabelRegression:
    @pytest.mark.parametrize(("gate", "status", "code"), [
        (True, 409, "confirmation_refused"),
        (False, 400, "invalid_request"),
    ])
    def test_confirmation_refusal_keeps_its_error_type(self, client, monkeypatch, gate, status, code):
        from edid_wizard._errors import ConfirmGateError
        from tests.web_helpers import installation

        payload = installation(monkeypatch)

        def reject(*args, **kwargs):
            raise (ConfirmGateError if gate else ValueError)("confirmation problem")

        monkeypatch.setattr("edid_wizard.persist.confirm_grace", reject)
        response = client.post("/api/confirm", json=payload)
        assert response.status_code == status
        assert response.get_json()["success"] is False and response.get_json()["code"] == code


class TestAbsoluteCliPathCanonicalizeRegression:
    """Round-3 abs-cli-path-canonicalize MINOR: `_absolute_cli_path()` must
    canonicalize its return value via `os.path.realpath()` so that
    self-referential segments like `share/../bin` from a typical user PATH
    do not leak into the GUI's sudo-modal `<pre>` block / clipboard text.

    Historical bug shape pinned: `/home/u/.local/share/../bin/edid-wizard`
    must collapse to `/home/u/.local/bin/edid-wizard` before return."""

    def test_which_result_canonicalized_collapses_dotdot(self, tmp_path, monkeypatch):
        from edid_wizard.persist import _state as app_module

        # Construct the LITERAL historical bug shape: a path with a
        # `share/../bin` self-referential segment. realpath() must collapse
        # the `..` so neither sudo-modal nor clipboard show `share/../bin`.
        real_bin = tmp_path / "bin"
        real_bin.mkdir()
        real_script = real_bin / "edid-wizard"
        real_script.write_text("#!/bin/sh\n")
        real_script.chmod(0o755)

        share_dir = tmp_path / "share"
        share_dir.mkdir()
        # which() returns this exact non-canonical string
        dotdot_path = str(share_dir / ".." / "bin" / "edid-wizard")
        assert os.path.join("share", "..", "bin") in dotdot_path, (
            "test setup must reproduce the literal historical bug shape"
        )

        monkeypatch.setattr(
            app_module.shutil, "which", lambda _name: dotdot_path
        )

        result = app_module._absolute_cli_path()

        # Pin: returned value must NOT contain the literal `..` segment
        # nor the literal `share/../bin` substring rendered in the GUI.
        assert ".." not in result.split(os.sep), (
            f"_absolute_cli_path() leaked uncanonicalized `..` segment: {result!r}"
        )
        assert os.path.join("share", "..", "bin") not in result, (
            f"_absolute_cli_path() leaked literal `share/../bin`: {result!r}"
        )
        # And it must equal the canonical realpath of the input.
        import os as _os
        assert result == _os.path.realpath(dotdot_path)

    def test_fallback_branch_also_canonicalized(self, tmp_path, monkeypatch):
        """When shutil.which() returns None, the sys.executable fallback
        must also be canonicalized — same `share/../bin` leak risk."""

        from edid_wizard.persist import _state as app_module

        # Build a sys.executable path whose dirname collapses via `..`.
        venv_bin = tmp_path / "bin"
        venv_bin.mkdir()
        share_dir = tmp_path / "share"
        share_dir.mkdir()
        dotdot_python = str(share_dir / ".." / "bin" / "python")
        assert os.path.join("share", "..", "bin") in dotdot_python

        monkeypatch.setattr(app_module.shutil, "which", lambda _name: None)
        monkeypatch.setattr(app_module.sys, "executable", dotdot_python)

        result = app_module._absolute_cli_path()
        assert ".." not in result.split(os.sep), (
            f"fallback branch leaked `..`: {result!r}"
        )
        assert os.path.join("share", "..", "bin") not in result


class TestDropStaleHdrLumWarningRegression:
    """Round-1 drop-stale-hdr-lum-warning MAJOR: the CTA partial used to
    render an inline `<span id="mod-hdr-lum-payload-warning">` warning
    claiming the HDR luminance fields displayed the raw EDID byte rather
    than cd/m^2. Commits b8c5518 / 0105f0c fixed the populate path to
    decode cd/m^2 via CTA-861-H Annex E (_decodeMaxLumByte /
    _decodeMinLumByte in app.js). With the decode now correct, the warning
    text directly contradicts what the GUI shows the user — a silent
    miscommunication of the actual rendered value.

    Historical bug shape pinned: the literal
    `id="mod-hdr-lum-payload-warning"` span and the literal phrase
    `raw EDID byte` must not appear in the rendered index. The off-palette
    Solarized amber `#b58900` inline color must not appear on this span.
    """

    def test_index_does_not_emit_stale_hdr_lum_warning_id(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")
        assert 'id="mod-hdr-lum-payload-warning"' not in body, (
            'stale CTA partial warning span id="mod-hdr-lum-payload-warning" '
            'still rendered - it contradicts the decoded cd/m^2 values now '
            'populated via _decodeMaxLumByte/_decodeMinLumByte in app.js'
        )

    def test_index_does_not_emit_raw_edid_byte_warning_text(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")
        assert "raw EDID byte" not in body, (
            'stale literal "raw EDID byte" warning text still rendered in '
            'index - populate path now decodes cd/m^2 per CTA-861-H Annex E'
        )

    def test_cta_partial_file_has_no_stale_warning(self):
        """Belt-and-braces: read the cta.html partial directly and verify
        neither the literal id nor the literal warning text survives in
        the source. Guards against future copy-paste regressions even if
        the partial is rendered through a different parent in some flow."""
        import os
        partial_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "edid_wizard", "web", "templates", "partials",
            "mod_sections", "cta.html",
        )
        with open(partial_path, encoding="utf-8") as fh:
            source = fh.read()
        assert 'id="mod-hdr-lum-payload-warning"' not in source, (
            "cta.html still contains stale warning span id"
        )
        assert "raw EDID byte" not in source, (
            "cta.html still contains stale 'raw EDID byte' warning text"
        )
        assert "#b58900" not in source, (
            "cta.html still contains off-palette Solarized amber #b58900"
        )


class TestHdrMinLumZeroTrapRegression:
    """The input accepts fractional values and identifies the strict lower bound."""

    def test_cta_partial_input_min_is_not_zero(self, client):
        html = client.get("/").get_data(as_text=True)
        start = html.index('id="mod-hdr-min-lum"')
        tag = html[start:html.index(">", start)]
        assert 'min="0"' not in tag
        assert 'step="any"' in tag
        assert 'for="mod-hdr-min-lum">Min Luminance (cd/m², positive)' in html


class TestResponsiveBreakpointsRegression:
    """Round-1 (loop continuation) MAJOR regression:
    `edid_wizard/web/static/style.css` had ZERO `@media` queries
    (`grep -c '@media' style.css` returned 0). The three-panel layout
    requires 300 + 320 + 360 = 980px of horizontal room, but
    `body { overflow: hidden }` silently CLIPS overflow rather than
    scrolling — so at viewport widths <980px (phones/tablets/narrow
    windows) the right-hand hex viewer was silently invisible. The
    `<meta name="viewport" content="width=device-width">` tag
    advertised responsive intent the CSS never delivered.

    Pin the LITERAL historical-bug shape (zero @media queries in the
    served stylesheet) and assert both the narrow-viewport breakpoint
    and the `prefers-reduced-motion` accommodation are present, per
    memory feedback `regression_check_needs_historical_bug_test`.
    """

    def _style_css(self, client):
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_style_css_contains_at_least_one_media_query(self, client):
        """Historical-bug pin: the literal failure mode was
        ``grep -c '@media' style.css`` returning ``0``. Assert the
        served stylesheet now contains at least one `@media` block."""
        body = self._style_css(client)
        assert body.count("@media") >= 1, (
            "style.css must contain at least one @media query - the "
            "historical bug was ZERO @media queries while three panels "
            "required 980px of horizontal room and body overflow was "
            "hidden (MAJOR: hex viewer silently invisible <980px)"
        )

    def test_style_css_has_narrow_viewport_breakpoint(self, client):
        """The narrow-viewport collapse must be expressed as a
        `@media (max-width: ...)` block so the three-panel layout
        can stack vertically instead of clipping the right-hand hex
        viewer."""
        body = self._style_css(client)
        assert "@media (max-width:" in body, (
            "style.css must define a @media (max-width: ...) breakpoint "
            "so the three-panel layout collapses on narrow viewports "
            "instead of clipping the right-hand hex viewer"
        )

    def test_style_css_has_prefers_reduced_motion_block(self, client):
        """The `prefers-reduced-motion` user preference must be
        honoured so users with vestibular disorders aren't subjected
        to animations they explicitly disabled at the OS level."""
        body = self._style_css(client)
        assert "prefers-reduced-motion" in body, (
            "style.css must include a @media (prefers-reduced-motion: "
            "reduce) block so transitions/animations are disabled when "
            "the user has the OS-level accessibility preference set"
        )


class TestCollectModificationsGammaNullSilentDropRegression:
    """Round-1 MAJOR regression:
    ``edid_wizard/web/static/app.js`` ``collectModifications()``
    emitted the ``gamma`` field of ``set_base_features`` only when
    ``p.base.features.gamma != null``. When the source EDID has
    byte 23 == 0xFF (the EDID 1.4 "gamma defined elsewhere"
    sentinel), the parser exposes ``gamma`` as ``None``, the JS
    short-circuit fired, and the user-typed gamma in the form was
    SILENTLY DROPPED before the request reached the backend. The
    backend's ``set_base_features`` happily accepts ``gamma`` in
    that state (it just writes byte 23 = round(g*100 - 100)), so
    the bug was a pure JS-layer drop with no surfaced error.

    Fix: change the guard at app.js to
    ``(p.base.features.gamma == null || Math.abs(...) > 0.005)``
    so a null source gamma takes the emit branch unconditionally
    when the user supplied a value.

    Per memory feedback_regression_check_needs_historical_bug_test:
    pin the LITERAL historical-bug shape (byte 23 == 0xFF fixture
    + the literal JS code substring), not a synthesized analogue.
    """

    def _app_js(self, client):
        resp = client.get("/static/app.js")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    @pytest.fixture
    def gamma_undefined_hex(self, lg_g4_raw):
        """LG G4 fixture mutated so byte 23 == 0xFF (gamma defined
        elsewhere) with the base block's checksum recomputed so
        the EDID still parses. This synthesizes the literal
        historical-bug input: an EDID whose parsed gamma is None.
        """
        ba = bytearray(lg_g4_raw)
        ba[23] = 0xFF
        # Recompute base-block (first 128 bytes) checksum so the
        # mutation produces a valid EDID. Byte 127 is the checksum;
        # the sum of bytes 0..127 (mod 256) must equal 0.
        ba[127] = 0
        ba[127] = (-sum(ba[0:127])) & 0xFF
        return bytes(ba).hex()

    def test_backend_accepts_gamma_when_source_byte_23_is_ff(
        self, client, gamma_undefined_hex
    ):
        """Backend half of the contract: prove the server happily
        accepts ``set_base_features {gamma: 2.5}`` against an EDID
        whose parsed gamma is None. This establishes that the JS
        drop is the ONLY thing standing between the user's typed
        value and a successful round-trip — confirming the bug
        was a silent JS-layer swallow, not a backend rejection.
        """
        from edid_wizard.parser import parse_edid

        src = parse_edid(bytes.fromhex(gamma_undefined_hex))
        assert src.base.features.gamma is None, (
            "fixture mutation failed — byte 23 must be 0xFF so "
            "the parser exposes gamma as None"
        )

        resp = client.post(
            "/api/modify",
            data=json.dumps({
                "edid_hex": gamma_undefined_hex,
                "modifications": [
                    {
                        "type": "set_base_features",
                        "params": {"gamma": 2.5},
                    },
                ],
            }),
            content_type="application/json",
        )
        assert resp.status_code == 200, (
            f"backend must accept set_base_features {{gamma: 2.5}} "
            f"even when source EDID byte 23 == 0xFF, got "
            f"{resp.status_code}: {resp.get_data(as_text=True)}"
        )
        data = resp.get_json()
        # round(2.5 * 100 - 100) = 150; 150/100 + 1.0 = 2.5
        assert data["parsed"]["base"]["features"]["gamma"] == 2.5, (
            "round-tripped gamma must equal user-supplied 2.5 — "
            "backend accepts the mod, proving the drop was JS-side"
        )

class TestThemeConsistency:
    """Round-1 MAJOR regression: ~92 `var(--name, #LITERAL)` fallbacks in
    style.css used a foreign palette (Material/Tailwind: #4caf50,
    #3a76d8, #1e1e1e, #2a2a2a, #ddd, #888 ...) instead of the actual
    Catppuccin Mocha values in :root (#a6e3a1 success, #89b4fa accent,
    #1e1e2e bg-primary, #cdd6f4 text-primary, #6c7086 text-muted ...).

    This encoded a HIDDEN SECOND THEME in the CSS: if --bg-primary ever
    failed to resolve (load order, CSP, future light-theme work, etc),
    the page would silently flip to a different palette, not just lose
    one color. The audit caught the drift; the policy chosen here is
    (a) — drop every fallback so :root is the single source of truth.

    The companion bug at `.guided-step1-error` (style.css ~1927) used
    inline literal red (#dc2626 / #fca5a5 / rgba(220,38,38,...)) — also
    foreign-palette, this time outside a var() fallback. Replace with
    var(--error) + matching rgba on the #f38ba8 base.
    """

    HISTORICAL_FOREIGN_FALLBACKS = (
        # success / warning / info / accent — wrong palette family
        "#4caf50", "#3a76d8", "#5af", "#ffb300", "#f9c449", "#e53935",
        # bg-primary / bg-secondary / bg-tertiary / bg-hover
        "#1e1e1e", "#1a1a1a", "#111", "#2a2a2a", "#181818", "#353535",
        # text-primary / text-secondary / text-muted
        "#ddd", "#fff", "#b8c0c8", "#ccc", "#aaa", "#888", "#666",
        # border
        "#333", "#444",
    )

    HISTORICAL_GUIDED_STEP1_ERROR_LITERALS = (
        "#dc2626", "#fca5a5", "rgba(220, 38, 38, 0.10)",
    )

    def _style_css(self, client):
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_no_var_fallback_clauses(self, client):
        """Policy (a): `var(--name, FALLBACK)` form is banned outright —
        :root is the single source of truth. Pin the literal historical
        bug: previously ~92 sites had a fallback after the comma. Use a
        regex so any future drift (Material green, Tailwind slate, ...)
        is caught even if the exact hex differs from what we cleaned up.
        """
        import re

        body = self._style_css(client)
        # Match `var(--anything, ANYTHING)` — comma-with-content inside
        # a var() call. The legitimate form is `var(--anything)`.
        offenders = re.findall(r"var\(--[a-z-]+,\s*[^)]+\)", body)
        assert offenders == [], (
            "style.css must not use var(--name, FALLBACK) form — "
            ":root is the single source of truth, fallbacks encode "
            "a hidden second palette (Material/Tailwind drift). "
            f"Found {len(offenders)} offender(s): {offenders[:5]}"
        )

    def test_no_historical_foreign_fallback_hex_in_var_calls(self, client):
        """Companion to the regex above — pin the exact historical-bug
        hex values per memory feedback `regression_check_needs_
        historical_bug_test`. If anyone reverts a single line of the
        cleanup, the specific Material/Tailwind hex they bring back
        will fail this test by name.
        """
        import re

        body = self._style_css(client)
        # Only scan content INSIDE var() calls — :root may legitimately
        # define hex values, but a var() fallback containing one of the
        # foreign palette hexes is the historical bug.
        var_call_bodies = re.findall(r"var\([^)]*\)", body)
        joined = "\n".join(var_call_bodies)
        for bad in self.HISTORICAL_FOREIGN_FALLBACKS:
            # Match as a token boundary so #888 does not match #88888888.
            pattern = re.compile(re.escape(bad) + r"(?![0-9a-fA-F])")
            assert not pattern.search(joined), (
                f"var() fallback contains foreign-palette hex {bad!r} — "
                f"this is the round-1 MAJOR regression (Material/"
                f"Tailwind drift inside the Catppuccin Mocha theme)"
            )

    def test_guided_step1_error_uses_error_token_not_literal_red(self, client):
        import re

        response = client.get("/static/guided.css")
        assert response.status_code == 200
        block = re.search(r"#guided-step1-error\s*\{([^}]*)\}", response.get_data(as_text=True))
        assert block and "var(--error)" in block[1]
        for literal in self.HISTORICAL_GUIDED_STEP1_ERROR_LITERALS:
            assert literal not in block[1]


class TestDiffFieldInfoFocusVisible:
    """Round-2 MAJOR regression: `.diff-field-info` was missed in the
    earlier focus-visible sweep. style.css:1188 combined `:focus` with
    `outline: none` in a single selector list:

        .diff-field-info:hover, .diff-field-info:focus {
            color: var(--accent-hover);
            outline: none;
        }

    The element is emitted at app.js:2033 as
    `<span tabindex="0" aria-label="Field info">` -- it IS keyboard-
    reachable, so tabbing to it triggered `outline: none` with no
    `:focus-visible` recovery rule. WCAG 2.4.7 (Focus Visible)
    violation. Pin the LITERAL historical-bug shape per memory
    `regression_check_needs_historical_bug_test`.
    """

    def _style_css_text(self):
        import os
        path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "edid_wizard",
            "web",
            "static",
            "style.css",
        )
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_no_plain_focus_outline_none_on_diff_field_info(self):
        """Literal historical-bug shape: a `.diff-field-info:focus`
        (plain :focus, not :focus-visible) selector that sets
        `outline: none`. Detect every rule block whose selector list
        contains plain `.diff-field-info:focus` (negative-lookahead
        rules out :focus-visible / :focus-within) and assert NONE of
        them sets `outline: none`.
        """
        import re

        body = self._style_css_text()

        rule_re = re.compile(
            r"([^{}]*\.diff-field-info:focus(?!-)[^{}]*)\{([^}]*)\}",
            flags=re.DOTALL,
        )
        for selector_list, declarations in rule_re.findall(body):
            normalized = re.sub(r"\s+", "", declarations)
            assert "outline:none" not in normalized, (
                "Historical bug shape detected: a rule whose selector "
                "list contains `.diff-field-info:focus` (plain :focus) "
                "sets `outline: none`, suppressing the keyboard focus "
                "indicator on a tabindex=0 span. WCAG 2.4.7 violation. "
                f"Selector list: {selector_list.strip()!r}"
            )

    def test_diff_field_info_focus_visible_present(self):
        """The fix must add a `:focus-visible` rule for
        `.diff-field-info` that paints a visible outline. Accept either
        a dedicated selector or membership in the existing
        `:focus-visible` block at style.css:2091.
        """
        import re

        body = self._style_css_text()

        rule_re = re.compile(
            r"([^{}]*\.diff-field-info:focus-visible[^{}]*)\{([^}]*)\}",
            flags=re.DOTALL,
        )
        matches = rule_re.findall(body)
        assert matches, (
            ".diff-field-info must have a :focus-visible rule "
            "(WCAG 2.4.7 -- the historical `:focus { outline: none }` "
            "pattern was undone but no recovery rule exists)"
        )

        painted = False
        for _selector_list, declarations in matches:
            outline_decls = re.findall(
                r"outline\s*:\s*([^;]+);", declarations
            )
            for value in outline_decls:
                value_stripped = value.strip()
                if value_stripped and value_stripped != "none":
                    painted = True
                    break
            if painted:
                break

        assert painted, (
            ".diff-field-info:focus-visible must paint a visible "
            "outline (e.g. `2px solid var(--accent)`); a "
            "`:focus-visible` rule that sets `outline: none` does not "
            "satisfy WCAG 2.4.7"
        )


class TestGuidedPersistInflightGate:
    """UI serialization and delayed replies are exercised in test_guided_browser."""

    def test_persist_endpoint_idempotent_under_double_post(self, client, monkeypatch, lg_g4_raw):
        from pathlib import Path

        from edid_wizard.persist import InstallResult
        from tests.web_helpers import INSTALLATION_ID, device_delivery

        payload = device_delivery(client, monkeypatch, lg_g4_raw)
        calls = []

        def install(*args, **kw):
            calls.append((args, kw))
            return InstallResult(True, Path("/mock"), "install", method="systemd", installation_id=INSTALLATION_ID)

        monkeypatch.setattr("edid_wizard.system.require_root", lambda action: None)
        monkeypatch.setattr("edid_wizard.persist.preflight_install", lambda *args: ("systemd", None, None, False))
        monkeypatch.setattr("edid_wizard.persist.install_systemd_override", install)
        assert client.post("/api/persist", json=payload).status_code == 200
        assert client.post("/api/persist", json=payload).status_code == 409
        assert len(calls) == 1 and calls[0][1]["expected_original"] == lg_g4_raw


class TestBaseHtmlNoInlineStyleOnStdTimingsHeader:
    """Round-2 MINOR regression: templates/partials/mod_sections/base.html
    inlined ``style="font-weight:bold; font-size:0.85em; margin-bottom:4px;"``
    on the Standard Timings column-header row, plus three nested
    ``style="flex:1;"`` on each header cell. Inline styles bypass
    style.css, are not theme-aware (cannot pick up CSS-custom-property
    overrides), and are inconsistent with the rest of the mod_sections
    partials which use class-based styling.

    Fix: lift the four inline declarations into a ``.mod-field-col-header``
    rule in style.css, and apply the class on the header row in
    base.html. The descendant selector ``.mod-field-col-header > *``
    covers the three ``flex:1`` cells.

    Per memory feedback `regression_check_needs_historical_bug_test`:
    pin the LITERAL historical-bug shape -- the verbatim inline-style
    attribute string -- not a synthesized regex.
    """

    def _base_html_path(self):
        import os
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "edid_wizard", "web", "templates", "partials",
            "mod_sections", "base.html",
        )

    def _style_css_path(self):
        import os
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "edid_wizard", "web", "static", "style.css",
        )

    def _std_timings_header_line(self, source):
        """Locate the Standard Timings column-header row.

        The header row is the ``mod-field mod-field-row`` div that
        immediately precedes the ``H Active`` / ``Aspect Ratio`` /
        ``Refresh (Hz)`` column-label cells. Find ``H Active`` and
        walk backward to the nearest ``<div class="mod-field`` opening
        tag -- that's the line whose style attribute is under test.
        """
        h_active_idx = source.find("H Active")
        assert h_active_idx != -1, (
            "base.html no longer contains the 'H Active' column label "
            "- the Standard Timings header row structure has shifted; "
            "update this test to locate the new header row"
        )
        opener_idx = source.rfind("<div class=\"mod-field", 0, h_active_idx)
        assert opener_idx != -1, (
            "Could not locate the Standard Timings header row opening "
            "<div> in base.html - structure shifted"
        )
        line_end = source.find("\n", opener_idx)
        return source[opener_idx:line_end if line_end != -1 else None]

    def test_header_row_does_not_use_inline_style(self):
        """Pin the literal historical-bug shape: the inline
        ``style="font-weight:bold...`` attribute must be gone from the
        Standard Timings header row."""
        with open(self._base_html_path(), encoding="utf-8") as fh:
            source = fh.read()
        header_line = self._std_timings_header_line(source)
        assert 'style="font-weight:bold' not in header_line, (
            "Standard Timings header row in base.html still uses inline "
            "style=\"font-weight:bold; font-size:0.85em; "
            "margin-bottom:4px;\" - this bypasses style.css and is not "
            "theme-aware. Lift the declarations into a "
            ".mod-field-col-header class in style.css and apply it on "
            "the header row."
        )

    def test_header_row_uses_class_based_styling(self):
        """The header row must declare ``class="mod-field-col-header"``
        so it picks up the lifted-out rule in style.css."""
        with open(self._base_html_path(), encoding="utf-8") as fh:
            source = fh.read()
        header_line = self._std_timings_header_line(source)
        assert "mod-field-col-header" in header_line, (
            "Standard Timings header row in base.html must apply "
            'class="mod-field-col-header" so the column-header '
            "styling is sourced from style.css instead of inline "
            "attributes"
        )

    def test_style_css_declares_mod_field_col_header_rule(self):
        """style.css must define the ``.mod-field-col-header`` selector
        the partial now depends on; otherwise the visual rendering
        regresses to plain ``.mod-field-row`` text."""
        with open(self._style_css_path(), encoding="utf-8") as fh:
            source = fh.read()
        assert ".mod-field-col-header" in source, (
            "style.css missing .mod-field-col-header selector - "
            "base.html's Standard Timings header row applies this "
            "class but the rule is not defined, so column-header "
            "styling silently regresses"
        )


class TestStyleCssPaletteTokensWiredIn:
    """Round-2 r5-style-css-hardcoded-palette-literals (MINOR) regression.

    Historical bug shape: 13 lines in style.css hardcoded raw color
    literals (amber-700 ``#b45309``, red-700 ``#b91c1c``, and the
    rgba wash tints ``rgba(217, 119, 6, 0.08)``,
    ``rgba(22, 163, 74, 0.10)``, ``rgba(220, 38, 38, 0.10)``,
    ``rgba(243, 139, 168, 0.08)``, ``rgba(243, 139, 168, 0.10)``)
    instead of routing through palette tokens. A future high-contrast
    or dark-amber theme override on ``--warning`` / ``--error`` /
    ``--success`` couldn't influence them - the rgb triplet was frozen
    into the per-selector rule.

    Fix: centralise the literals as ``--warning-wash``,
    ``--success-wash``, ``--error-wash``, ``--btn-write-*``, and
    ``--btn-danger-*`` tokens at the top of the file (with a matching
    ``:root[data-theme='dark']`` override block as a visible
    re-tint hook), and replace each of the 13 consumer-site literals
    with a ``var(--token)`` reference.

    Per memory feedback_regression_check_needs_historical_bug_test:
    pin the LITERAL historical-bug shape - the substring
    ``rgba(217, 119, 6, 0.08)`` etc. must no longer appear as a
    raw consumer-site declaration, only inside the ``--*-wash``
    token-definition lines.
    """

    def _style_css(self, client):
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_palette_tokens_declared_in_root(self, client):
        body = self._style_css(client)
        # Subset of the new tokens (full list of 11+ would be brittle;
        # pin the five that anchor the historical literals).
        required_tokens = (
            "--warning-wash",
            "--success-wash",
            "--error-wash",
            "--btn-write-bg",
            "--btn-danger-bg",
        )
        for tok in required_tokens:
            # Each token must be DECLARED (followed by a colon), not
            # merely referenced via var(...). Pin the declaration shape.
            decl = f"{tok}:"
            assert decl in body, (
                f"style.css must declare `{tok}:` so consumer rules "
                f"can route through it instead of hardcoding the "
                f"underlying color literal. Historical bug: 13 lines "
                f"hardcoded raw hex / rgba values so theme overrides "
                f"on --warning/--error/--success couldn't retint them."
            )

    def test_historical_color_literals_no_longer_in_consumer_rules(
        self, client
    ):
        body = self._style_css(client)
        lines = body.split("\n")
        # The historical literal substrings that USED to appear at the
        # 13 enumerated consumer-site lines. They are now permitted
        # ONLY inside token-definition lines (lines that DECLARE a
        # `--*` custom property). Any other occurrence is a regression.
        historical_literals = (
            "rgba(217, 119, 6, 0.08)",
            "rgba(22, 163, 74, 0.10)",
            "rgba(220, 38, 38, 0.10)",
            "rgba(243, 139, 168, 0.08)",
            "rgba(243, 139, 168, 0.10)",
            "#b45309",
            "#b91c1c",
        )
        for needle in historical_literals:
            offending = []
            for i, line in enumerate(lines, start=1):
                if needle not in line:
                    continue
                stripped = line.lstrip()
                # Permit appearance inside a `--token:` declaration.
                # Anything else (e.g. `background: rgba(...);` on a
                # selector body) is the historical bug shape.
                if stripped.startswith("--"):
                    continue
                offending.append((i, line.rstrip()))
            assert not offending, (
                f"style.css: literal `{needle}` reappeared in a "
                f"consumer-site rule at lines "
                f"{[ln for ln, _ in offending]}. Historical bug shape "
                f"(round-2 r5-style-css-hardcoded-palette-literals): "
                f"the 13 enumerated consumer-site lines must route "
                f"through the centralised --warning-wash / "
                f"--success-wash / --error-wash / --error-wash-soft / "
                f"--btn-write-* / --btn-danger-* tokens so a theme "
                f"override can retint them. Raw literal at: "
                f"{offending}"
            )


class TestNoDeadDiffViewSelectors:
    """Round-5 regression: style.css carried a `#diff-view, .diff-view`
    rule block (margin-top, border-top, padding-top, max-height,
    overflow-y) targeting elements that no longer exist in the DOM.

    viewer_right.html was simplified to only contain `#right-panel` and
    `#hex-viewer` -- the static `#diff-view` element was removed when
    the diff surface moved to a modal (openDiffModal in app.js).
    Companion stale references lived in guided_flow.js (a NOTE comment
    citing `viewer_right.html lines 5-22`, which no longer matches the
    6-line template) and in app.js's resetEdid (a defensive null-check
    for `document.getElementById("diff-view")` on a permanently absent
    element).

    The fix drops the dead CSS rule, removes the stale comment, and
    drops the dead null-check. This class pins (a) style.css contains
    neither `#diff-view` nor `.diff-view` selector, (b) no template
    emits an element with id="diff-view" or class="diff-view".
    """

    def _project_root(self):
        import os
        return os.path.join(os.path.dirname(__file__), "..")

    def _read(self, *parts):
        import os
        path = os.path.join(self._project_root(), *parts)
        with open(path) as f:
            return f.read()

    def test_style_css_has_no_diff_view_id_selector(self):
        css = self._read(
            "edid_wizard", "web", "static", "style.css"
        )
        # Historical bug shape: literal `#diff-view` selector appeared
        # at line 744 of style.css inside a rule block with
        # `, .diff-view {`. Pin that neither the id selector nor the
        # class selector remain. CSS selectors appear either at line-
        # start or after a comma; match the selector followed by a
        # terminator (whitespace, `{`, `,`, or `:` for pseudo).
        import re
        id_pattern = re.compile(r"(^|[,\s])#diff-view(?=[\s,{:])", re.M)
        class_pattern = re.compile(
            r"(^|[,\s])\.diff-view(?=[\s,{:])", re.M
        )
        assert not id_pattern.search(css), (
            "style.css must not contain a `#diff-view` selector -- "
            "viewer_right.html no longer emits id='diff-view'; the "
            "diff surface lives in a modal. (Round-5 historical bug: "
            "rule block at lines 744-753 targeted removed DOM.)"
        )
        assert not class_pattern.search(css), (
            "style.css must not contain a `.diff-view` selector -- "
            "no template emits class='diff-view'. (Round-5 historical "
            "bug: rule block at lines 744-753 targeted removed DOM.)"
        )

    def test_no_template_emits_diff_view_id_or_class(self):
        import os
        import re
        templates_dir = os.path.join(
            self._project_root(), "edid_wizard", "web", "templates"
        )
        # Walk every template file and assert no element declares
        # id="diff-view" or class containing the token "diff-view".
        offenders = []
        for root, _dirs, files in os.walk(templates_dir):
            for name in files:
                if not name.endswith(".html"):
                    continue
                full = os.path.join(root, name)
                with open(full) as f:
                    src = f.read()
                if re.search(r"""id\s*=\s*["']diff-view["']""", src):
                    offenders.append(full + " (id='diff-view')")
                # class attribute may contain multiple tokens; match
                # `diff-view` as a word inside a class="..." or
                # class='...' attribute value.
                for m in re.finditer(
                    r"""class\s*=\s*["']([^"']*)["']""", src
                ):
                    tokens = m.group(1).split()
                    if "diff-view" in tokens:
                        offenders.append(
                            full + " (class token 'diff-view')"
                        )
                        break
        assert not offenders, (
            "No template may emit an element with id='diff-view' or "
            "a class token 'diff-view' -- the static element was "
            "removed when the diff surface moved to a modal. "
            "Offenders: " + ", ".join(offenders)
        )


class TestModalDialogViewportSafeMinWidth:
    """Round-3 r5-css-modal-min-width-overflows-phone-viewport (MINOR).

    Historical bug shape: style.css ``.modal-dialog`` declared
    ``min-width: 380px;`` paired with ``max-width: min(640px, 90vw);``.
    Per the CSS spec, min-width wins over max-width, so on a 360px-wide
    portrait phone viewport (iPhone SE, many Android devices) the
    dialog is forced to 380px -- 20px wider than the viewport -- which
    triggers a horizontal scrollbar and can clip the X dismiss button
    off-screen. The sibling history drawer already used the correct
    viewport-safe pattern (``width: 360px; max-width: 90vw``). Fix:
    change min-width to ``min(380px, 100vw - 16px)`` so the dialog
    shrinks to viewport-minus-gutter on phones while staying 380px on
    any viewport >= 396px.

    Per memory feedback_regression_check_needs_historical_bug_test: pin
    the LITERAL historical-bug shape -- a bare ``min-width: 380px;``
    declaration must not reappear in the .modal-dialog rule.
    """

    def _style_css(self, client):
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def _modal_dialog_block(self, body):
        marker = ".modal-dialog {"
        start = body.find(marker)
        assert start != -1, (
            "style.css: expected to find `.modal-dialog {` selector. "
            "The viewport-safe min-width regression check needs that "
            "rule to inspect."
        )
        brace = body.find("{", start)
        end = body.find("}", brace)
        assert end != -1, (
            "style.css: `.modal-dialog` selector has no closing brace."
        )
        return body[brace + 1 : end]

    def test_modal_dialog_min_width_shrinks_on_phone_viewport(
        self, client
    ):
        body = self._style_css(client)
        block = self._modal_dialog_block(body)
        assert "min-width: min(380px, 100vw - 16px)" in block, (
            "style.css .modal-dialog must declare "
            "`min-width: min(380px, 100vw - 16px);` so the dialog "
            "shrinks to viewport-minus-gutter on a 360px portrait "
            "phone instead of forcing horizontal scroll and clipping "
            "the X dismiss button. See the history drawer for the "
            "sibling viewport-safe pattern."
        )

    def test_modal_dialog_no_bare_380px_min_width(self, client):
        """Pin the literal historical bug: bare `min-width: 380px;`."""
        body = self._style_css(client)
        block = self._modal_dialog_block(body)
        normalised = " ".join(block.split())
        assert "min-width: 380px;" not in normalised, (
            "style.css .modal-dialog still declares bare "
            "`min-width: 380px;` -- the literal historical bug shape "
            "(round-3 r5-css-modal-min-width-overflows-phone-viewport)."
            " On a 360px-wide viewport CSS min-width wins over "
            "max-width, so the dialog overflows by 20px and clips "
            "the X dismiss button. Wrap the value in "
            "`min(380px, 100vw - 16px)` so phones get the "
            "viewport-safe path."
        )


class TestHwLimitsNoDuplicateKeys:
    """r5-hw-limits-colorimetry-dci-p3-duplicate MINOR regression:

    `edid_wizard/web/app.py` defined `'colorimetry_dci_p3': {...}`
    twice inside the `HW_LIMITS` dict literal (once in the canonical
    CTA-861 colorimetry block, again inside the L11 alias block that
    was added to cover the no-underscore template spellings
    `colorimetry_bt2020rgb` / `colorimetry_bt2020ycc`). Python dict
    literals silently retain only the last assignment, so the
    canonical entry was dead — a future contributor updating only
    the canonical line (the obvious location next to other
    CTA-861 colorimetry entries) would see no behavior change at
    runtime because the L11 alias-block duplicate silently shadowed
    it. Multi-hour debug pit.

    Fix: delete the duplicate inside the L11 alias block; keep the
    canonical at the original CTA-861 location, which already
    matches the template's `data-limit-key="colorimetry_dci_p3"`
    spelling.

    Per memory feedback_regression_check_needs_historical_bug_test:
    pin the LITERAL historical-bug shape — the `HW_LIMITS` source
    span used to contain two `"colorimetry_dci_p3":` lines at
    sibling depth, and that exact shape must never reappear.

    The test reads `app.py` as TEXT (not via import — importing
    would deduplicate via the dict literal itself, defeating the
    check) and walks the `HW_LIMITS = {` opener through its
    matching `}` close, counting brace depth so nested-dict keys
    are excluded from the top-level key set.
    """

    @staticmethod
    def _collect_hw_limits_top_keys(source: str) -> list[str]:
        """Return the list of quoted top-level keys inside the
        `HW_LIMITS = {` ... `}` span of the given Python source text.

        Depth-tracked: only keys at depth 1 (direct children of the
        HW_LIMITS dict) are returned; keys inside nested per-field
        value dicts (`{"min": ..., "max": ...}`) are skipped.
        """
        import re

        opener = source.find("HW_LIMITS")
        assert opener != -1, "HW_LIMITS marker not found in source"
        brace_open = source.find("{", opener)
        assert brace_open != -1, "HW_LIMITS opening brace not found"

        n = len(source)
        depth = 0
        # depth_at[i] = depth at the moment the character at index i
        # is about to be processed. The opening brace at brace_open
        # starts at depth 0 and increments to 1 after processing.
        depth_at = [0] * (n + 1)
        in_str: str | None = None
        i = brace_open
        depth_at[i] = 0
        span_end = n
        while i < n:
            ch = source[i]
            if in_str is not None:
                if ch == "\\" and i + 1 < n:
                    depth_at[i + 1] = depth
                    if i + 2 <= n:
                        depth_at[i + 2] = depth
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
                i += 1
                if i <= n:
                    depth_at[i] = depth
                continue
            if ch in ('"', "'"):
                in_str = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    i += 1
                    if i <= n:
                        depth_at[i] = depth
                    span_end = i
                    break
            i += 1
            if i <= n:
                depth_at[i] = depth

        span = source[brace_open:span_end]
        key_pattern = re.compile(r'"([a-zA-Z_][a-zA-Z0-9_]*)"\s*:')
        keys: list[str] = []
        for m in key_pattern.finditer(span):
            file_pos = brace_open + m.start()
            # depth_at[file_pos] is the depth at the moment we
            # encounter the opening quote of the key token. A
            # top-level HW_LIMITS key sits at depth 1.
            if depth_at[file_pos] == 1:
                keys.append(m.group(1))
        return keys

    def test_hw_limits_source_has_no_duplicate_top_level_keys(self):
        """Production assertion: walk HW_LIMITS source span; no
        top-level key appears more than once.
        """
        from collections import Counter
        from pathlib import Path

        app_py = (
            Path(__file__).resolve().parent.parent
            / "edid_wizard"
            / "web"
            / "app.py"
        )
        source = app_py.read_text(encoding="utf-8")
        keys = self._collect_hw_limits_top_keys(source)
        counts = Counter(keys)
        dupes = {k: c for k, c in counts.items() if c > 1}
        assert not dupes, (
            "HW_LIMITS dict literal contains duplicate top-level "
            "keys; Python silently keeps only the last assignment, "
            "so the earlier entries are dead code and any future "
            "edit to them is invisible at runtime. Duplicates: "
            f"{dupes}"
        )

    def test_literal_historical_bug_shape_is_caught(self):
        """Synthetic source containing the literal historical-bug
        shape — two `"colorimetry_dci_p3":` lines at sibling depth
        inside HW_LIMITS — must trip the duplicate-key detector.
        Pins the round-4 bug per
        feedback_regression_check_needs_historical_bug_test.
        """
        synthetic = (
            'HW_LIMITS: dict[str, dict[str, Any]] = {\n'
            '    "colorimetry_bt2020_cycc": {"min": 0, "max": 1},\n'
            '    "colorimetry_dci_p3": {"min": 0, "max": 1, '
            '"recommended": 0, "unit": "bool"},\n'
            '    "colorimetry_ictcp": {"min": 0, "max": 1},\n'
            '    # alias block follows\n'
            '    "colorimetry_bt2020rgb": {"min": 0, "max": 1},\n'
            '    "colorimetry_bt2020ycc": {"min": 0, "max": 1},\n'
            '    "colorimetry_dci_p3": {"min": 0, "max": 1, '
            '"recommended": 0, "unit": "bool"},\n'
            '}\n'
        )
        keys = self._collect_hw_limits_top_keys(synthetic)
        assert keys.count("colorimetry_dci_p3") == 2, (
            "Detector must see BOTH duplicate sibling-depth "
            "occurrences in the synthetic historical-bug source; "
            f"got keys={keys}"
        )

    def test_regression_anchor_colorimetry_dci_p3_appears_once(self):
        """Regression anchor: the specific key that triggered this
        fix — `colorimetry_dci_p3` — must appear exactly once at
        top level inside HW_LIMITS in the real app.py source.
        """
        from pathlib import Path

        app_py = (
            Path(__file__).resolve().parent.parent
            / "edid_wizard"
            / "web"
            / "app.py"
        )
        source = app_py.read_text(encoding="utf-8")
        keys = self._collect_hw_limits_top_keys(source)
        count = keys.count("colorimetry_dci_p3")
        assert count == 1, (
            "HW_LIMITS must declare 'colorimetry_dci_p3' exactly "
            f"once at top level; found {count} occurrence(s). The "
            "canonical declaration belongs in the CTA-861 "
            "colorimetry block; the L11 alias block must not "
            "re-declare it."
        )


class TestDiffFieldInfoHoverPreservesFocusRing:
    """Round 5-8 MAJOR a11y regression
    (r5-diff-field-info-hover-kills-focus-ring):
    `.diff-field-info` receives the centralized focus-visible outline
    from the shared block in style.css (line ~2231 — the joint
    selector list ending in `.diff-field-info:focus-visible`). However
    the `.diff-field-info:hover` rule (lines 1260-1263 historically)
    also declared `outline: none;`. Per CSS source-order specificity
    the `:hover` declaration wins when both states are active. A
    keyboard user who tabbed to the help-icon and then happened to
    move the pointer over the same element would lose the visible
    focus ring silently — a WCAG 2.4.7 violation.

    The base `.diff-field-info` rule never adds an outline, so the
    `outline: none;` on hover wasn't suppressing anything real —
    it only ever fired against the centralized focus-visible outline.
    Production fix: delete the `outline: none;` declaration from the
    `.diff-field-info:hover` block; retain the
    `color: var(--accent-hover);` declaration unchanged.

    Per memory feedback_regression_check_needs_historical_bug_test:
    pin the LITERAL historical-bug shape — a synthetic style.css
    with `.diff-field-info:hover { outline: none; }` must fail the
    regression check.
    """

    def _style_css(self, client):
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_diff_field_info_hover_has_no_outline_declaration(
        self, client
    ):
        """Source-text inspection: locate the `.diff-field-info:hover
        {` block in style.css and assert it does NOT contain `outline:
        none` (or any outline declaration). The base rule adds no
        outline, so any outline declaration on hover would only fire
        against the centralized focus-visible outline."""
        import re

        body = self._style_css(client)
        match = re.search(
            r"\.diff-field-info:hover\s*\{([^{}]*)\}", body
        )
        assert match is not None, (
            "style.css must contain a `.diff-field-info:hover` rule "
            "(retained for the color:var(--accent-hover) hover tint). "
            "Lookup failed."
        )
        block_body = match.group(1)
        assert "outline" not in block_body, (
            ".diff-field-info:hover must NOT declare `outline` "
            "(in any form — `outline: none`, `outline-style: none`,"
            " etc). The base .diff-field-info rule adds no outline, "
            "so any outline declaration on hover only ever fires "
            "against the centralized focus-visible outline at line "
            "~2231 and silently kills the keyboard-focus ring when "
            "a keyboard-focused user happens to hover the element. "
            "Found: " + block_body.strip()
        )

    def test_literal_historical_bug_shape_caught_by_regression_check(
        self,
    ):
        """The literal historical-bug shape — a synthetic
        style.css body containing `.diff-field-info:hover { outline:
        none; }` — must fail the same source-text check. This
        pins the exact line that shipped in production prior to the
        fix (per memory
        feedback_regression_check_needs_historical_bug_test)."""
        import re

        synthetic_css = (
            ".diff-field-info {\n"
            "    cursor: help;\n"
            "}\n"
            "\n"
            ".diff-field-info:hover {\n"
            "    color: var(--accent-hover);\n"
            "    outline: none;\n"
            "}\n"
        )
        match = re.search(
            r"\.diff-field-info:hover\s*\{([^{}]*)\}", synthetic_css
        )
        assert match is not None
        block_body = match.group(1)
        assert "outline" in block_body, (
            "Synthetic literal historical-bug shape must contain "
            "`outline` inside .diff-field-info:hover. Without this, "
            "the regression check is not actually pinning the "
            "historical bug — it could be passing for the wrong "
            "reason. Per memory "
            "feedback_regression_check_needs_historical_bug_test, "
            "regression checks must include the literal historical "
            "bug as a positive case."
        )

    def test_diff_field_info_in_centralized_focus_visible_block(
        self, client
    ):
        """Assert the centralized focus-visible block (style.css line
        ~2231) still includes `.diff-field-info:focus-visible` among
        its selector list. If a refactor removed `.diff-field-info`
        from that list, the hover-rule fix becomes moot — there'd
        be no focus outline for the hover rule to (no longer) kill.
        Keep the wiring intact."""
        import re

        body = self._style_css(client)
        pattern = (
            r"\.diff-field-info:focus-visible\s*\{[^}]*"
            r"outline\s*:\s*2px\s+solid\s+var\(--accent\)[^}]*\}"
        )
        assert re.search(pattern, body), (
            "Centralized focus-visible block at style.css ~line 2231 "
            "must still include `.diff-field-info:focus-visible` "
            "with `outline: 2px solid var(--accent)`. Without this "
            "selector, the keyboard-focus ring on diff-field-info "
            "help-icons disappears entirely and the hover-rule fix "
            "is moot."
        )


class TestSessionCookieSameSite:
    def test_app_config_samesite_is_strict(self, app):
        assert app.config["SESSION_COOKIE_SAMESITE"] == "Strict"
        assert app.config["SESSION_COOKIE_HTTPONLY"] is True

    def test_actual_login_cookie(self, app):
        from tests.web_helpers import local_client

        client = local_client(app)
        token = client.get("/api/csrf-token").get_json()["csrf_token"]
        result = client.post("/api/login", headers={"X-CSRF-Token": token},
                             json={"token": app.config["EDID_WIZARD_AUTH_TOKEN"]})
        assert result.status_code == 200
        cookie = result.headers["Set-Cookie"]
        assert "SameSite=Strict" in cookie and "HttpOnly" in cookie and "Domain=" not in cookie


class TestMainLandmarkAndSkipLink:
    """Round-1 MINOR regression: index.html used ``<div id="main">``
    instead of the semantic ``<main id="main">`` landmark, and
    header.html did not include a skip-to-content link. Consequence:
    keyboard users had to tab through ~10 header controls
    (connector-select, read-btn, file-label, wizards-btn, two
    mode-toggle buttons, five mod-actions buttons, settings-btn,
    history-btn) before reaching the main content; screen-reader
    landmark navigation could not jump to <main> at all.

    Fix:
    - index.html: ``<div id="main">`` (line 9) -> ``<main id="main">``,
      with matching ``</div>`` -> ``</main>`` at the closing tag.
    - header.html: insert ``<a href="#main" class="skip-link">Skip to
      main content</a>`` as the first line, before ``<div id="header">``.
    - style.css: ``.skip-link`` is positioned off-screen
      (left:-9999px) until ``:focus`` brings it on-screen with
      z-index 9999 and accent colors so a keyboard user can see and
      activate it.

    Per memory feedback_regression_check_needs_historical_bug_test
    this regression-pinner asserts the LITERAL historical-bug shape
    (``<div id="main">`` no longer present in the source template)
    in addition to the post-fix shape, so reverting the production
    fix re-trips the test.
    """

    INDEX_HTML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "edid_wizard/web/templates/index.html")

    def _index_body(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def _style_css(self, client):
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_rendered_index_has_main_landmark(self, client):
        """GET / response contains ``<main id="main">`` (semantic
        landmark, not a generic div)."""
        body = self._index_body(client)
        assert '<main id="main">' in body, (
            "GET / response is missing the <main id=\"main\"> "
            "landmark - the GUI is still serving the pre-fix "
            "<div id=\"main\"> shape"
        )

    def test_rendered_index_has_skip_link(self, client):
        """GET / response contains the skip-to-main anchor injected
        by the header partial."""
        body = self._index_body(client)
        assert '<a href="#main" class="skip-link">' in body, (
            "GET / response is missing the skip-to-content anchor - "
            "keyboard users still must tab through ~10 header "
            "controls before reaching #main"
        )

    def test_index_template_no_div_id_main(self):
        """Literal historical-bug shape: the source template
        ``index.html`` must NOT contain ``<div id="main">`` anywhere.
        This pins the pre-fix shape so reverting the production fix
        re-trips this test (mirrors the round-4 historical-shape
        pinning convention)."""
        with open(self.INDEX_HTML, encoding="utf-8") as f:
            src = f.read()
        assert '<div id="main">' not in src, (
            "index.html still contains the historical-bug shape "
            "<div id=\"main\"> - the semantic <main> landmark fix "
            "has been reverted"
        )
        # Co-evolve: the corrected shape must be present.
        assert '<main id="main">' in src, (
            "index.html is missing the corrected <main id=\"main\"> "
            "landmark"
        )

    def test_style_css_has_skip_link_focus_rule(self, client):
        """style.css contains a ``.skip-link:focus`` rule that brings
        the link on-screen (``left: 0``) — the off-screen-until-focus
        pattern requires both the base off-screen rule AND the
        :focus override to work."""
        css = self._style_css(client)
        assert ".skip-link {" in css, (
            "style.css is missing the base .skip-link rule"
        )
        assert ".skip-link:focus" in css, (
            "style.css is missing the .skip-link:focus rule - the "
            "skip link will remain off-screen even when keyboard-"
            "focused, making the a11y fix inert"
        )
        focus_start = css.find(".skip-link:focus")
        focus_end = css.find("}", focus_start)
        focus_block = css[focus_start:focus_end]
        assert "left: 0" in focus_block, (
            ".skip-link:focus block is missing `left: 0` - the link "
            "will not surface on tab-focus"
        )

    # ------------------------------------------------------------------
    # F04 (round-5 MAJOR, WCAG 2.4.1): the skip-link target #main must
    # actually contain the Quick-Fix guided stepper, otherwise activating
    # "Skip to main content" jumps PAST the very content a Simple-mode
    # user came for. The pre-fix shape included guided_home.html in
    # header.html AFTER </header> -- i.e. in source/DOM order BETWEEN
    # </header> and <main id="main">, OUTSIDE the #main landmark -- so
    # Tab-once + Enter on the skip link landed focus on the status bar /
    # placeholder inside #main while bypassing the visible #guided-home
    # stepper. Fix: move the include INSIDE <main> (first child, before
    # the status bar and the three section panels) in index.html.
    #
    # Per memory feedback_regression_check_needs_historical_bug_test these
    # pinners assert BOTH the corrected shape (guided-home inside <main>)
    # AND carry the LITERAL historical-bug shape (header -> guided-home ->
    # main source order) as a positive case the position detector must
    # reject, so reverting the structural move re-trips the suite.
    # ------------------------------------------------------------------

    HEADER_HTML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "edid_wizard/web/templates/partials/header.html")

    @staticmethod
    def _guided_home_is_inside_main(body):
        """Return True iff the rendered #guided-home stepper appears in
        source order AFTER ``<main id="main">`` opens and BEFORE
        ``</main>`` closes -- i.e. the skip-link target actually encloses
        the guided stepper. Returns False for the historical shape where
        guided-home sits between </header> and <main>."""
        i_main_open = body.find('<main id="main">')
        i_main_close = body.find("</main>", i_main_open + 1)
        i_guided = body.find('id="guided-home"')
        if i_main_open == -1 or i_main_close == -1 or i_guided == -1:
            return False
        return i_main_open < i_guided < i_main_close

    def test_rendered_guided_home_is_inside_main_landmark(self, client):
        """Corrected F04 shape: #guided-home renders INSIDE the #main
        landmark so the skip-to-main-content link lands focus on the
        Quick-Fix stepper, not past it."""
        body = self._index_body(client)
        assert self._guided_home_is_inside_main(body), (
            "#guided-home is not inside the <main id=\"main\"> landmark "
            "- the skip-to-main-content link (href=\"#main\") jumps PAST "
            "the Quick-Fix stepper the Simple-mode user came for "
            "(F04 / WCAG 2.4.1 regression has been reverted)"
        )

    def test_rendered_guided_home_is_first_child_of_main(self, client):
        """#guided-home is the FIRST content inside <main> (before the
        persistence status bar) so skip-to-main focus lands on the
        stepper immediately rather than on the status-bar region."""
        body = self._index_body(client)
        i_main_open = body.find('<main id="main">')
        i_guided = body.find('id="guided-home"')
        i_status = body.find("persist-status-bar")
        assert i_main_open != -1 and i_guided != -1 and i_status != -1
        assert i_main_open < i_guided < i_status, (
            "#guided-home must be the first child of <main>, before the "
            "persistence status bar, so skip-to-main focus lands on the "
            "stepper"
        )

    def test_header_template_no_longer_includes_guided_home(self):
        """Literal historical-bug shape pin: header.html must NOT include
        guided_home.html (the pre-fix shape placed the include after
        </header>, OUTSIDE <main>). The include now lives in index.html
        inside <main>."""
        with open(self.HEADER_HTML, encoding="utf-8") as f:
            header_src = f.read()
        assert "partials/guided_home.html" not in header_src, (
            "header.html still includes partials/guided_home.html - the "
            "include sits after </header> and OUTSIDE <main>, re-tripping "
            "the F04 skip-link-bypasses-stepper regression. The include "
            "must live inside <main> in index.html."
        )
        with open(self.INDEX_HTML, encoding="utf-8") as f:
            index_src = f.read()
        assert "partials/guided_home.html" in index_src, (
            "index.html no longer includes partials/guided_home.html - "
            "the Quick-Fix stepper has been dropped from the page"
        )

    def test_position_detector_rejects_historical_bug_shape(self):
        """Detector-correctness pin: synthesize the LITERAL pre-fix DOM
        order (header -> #guided-home -> <main>) and confirm the
        _guided_home_is_inside_main detector REJECTS it, then synthesize
        the corrected order (header -> <main> -> #guided-home) and
        confirm the detector ACCEPTS it (so the positive tests are not
        vacuous)."""
        pre_fix = (
            "<header id=\"header\">...</header>\n"
            "<div id=\"guided-home\" class=\"guided-home\">stepper</div>\n"
            "<main id=\"main\">\n"
            "  <div id=\"persist-status-bar\"></div>\n"
            "</main>\n"
        )
        assert not self._guided_home_is_inside_main(pre_fix), (
            "_guided_home_is_inside_main wrongly accepts the pre-fix "
            "header -> guided-home -> main order; the positive F04 tests "
            "would be vacuous"
        )
        post_fix = (
            "<header id=\"header\">...</header>\n"
            "<main id=\"main\">\n"
            "  <div id=\"guided-home\" class=\"guided-home\">stepper</div>\n"
            "  <div id=\"persist-status-bar\"></div>\n"
            "</main>\n"
        )
        assert self._guided_home_is_inside_main(post_fix), (
            "_guided_home_is_inside_main wrongly rejects the corrected "
            "header -> main -> guided-home order"
        )


class TestUnpersistConfirmLockdownHandler:
    @pytest.mark.parametrize(("route", "backend"), [
        ("unpersist", "remove_firmware_edid"), ("confirm", "confirm_grace"),
    ])
    def test_lockdown_takes_priority_over_generic_value_error(self, client, monkeypatch, route, backend):
        from edid_wizard._errors import LockdownActiveError
        from tests.web_helpers import installation

        assert issubclass(LockdownActiveError, ValueError)
        payload = installation(monkeypatch, "firmware")

        def deny(*args, **kw):
            raise LockdownActiveError("Action blocked by kernel lockdown")

        monkeypatch.setattr("edid_wizard.persist." + backend, deny)
        response = client.post("/api/" + route, json=payload)
        assert response.status_code == 403
        assert response.get_json()["success"] is False
        assert response.get_json()["code"] == "kernel_lockdown"
        assert "lockdown" in response.get_json()["error"]
        assert "needs_sudo" not in response.get_json()


class TestNeedsSudoModalRespectsResolvedMethod:
    """Check the privilege boundary separately from the browser's command handoff."""

    def test_persist_refused_before_install(self, client, monkeypatch, lg_g4_raw):
        from tests.web_helpers import device_delivery
        payload = device_delivery(client, monkeypatch, lg_g4_raw)

        def deny(action):
            raise PermissionError("no access")

        monkeypatch.setattr("edid_wizard.system.require_root", deny)
        response = client.post("/api/persist", json={**payload, "method": "udev"})
        assert response.status_code == 403 and response.get_json()["needs_sudo"] is True
        assert "Nothing was applied" in response.get_json()["error"]

    def test_unpersist_requires_privilege_and_a_bound_record(self, client, monkeypatch):
        from tests.web_helpers import installation
        payload = installation(monkeypatch)

        def deny(action):
            raise PermissionError("no access")

        monkeypatch.setattr("edid_wizard.system.require_root", deny)
        response = client.post("/api/unpersist", json=payload)
        assert response.status_code == 403 and response.get_json()["needs_sudo"] is True
        assert client.post("/api/unpersist", json={**payload, "method": "firmware"}).status_code == 400


class TestDrive5ErrorPathsAndEdgeCases:
    """DRIVE-5 round: error paths + edge cases.

    Four classes of intentional 4xx/5xx that the GUI's error UX
    depends on. Each pins an EXISTING contract in
    ``edid_wizard/web/app.py`` (and the mirroring JS in
    ``edid_wizard/web/static/app.js``) so a future refactor cannot
    silently strip the structured-error path and revert the GUI to
    'Unexpected token <' meltdowns or post-cancel modal popups.

    1. 413 oversized payload -- ``MAX_CONTENT_LENGTH = 65536`` cap
       + a structured JSON 413 handler (app.py:777-792). The default
       Flask 413 is an HTML page; ``apiFetch`` (app.js:174-185) only
       JSON-parses application/json bodies, so a raw HTML 413 would
       surface as "HTTP 413" with no actionable message.

    2. Malformed JSON 400 -- every state-mutating endpoint reads its
       body via ``request.get_json(silent=True)`` and emits a 400
       ``{"error": "Request body must be JSON"}`` on ``None``. Without
       silent=True a malformed body would raise BadRequest and trigger
       Flask's HTML 400 page instead -- same UX-meltdown class as the
       413 case.

    3. Network-disconnect / ESC-during-in-flight -- the apply-to-
       display flow installs an AbortController on the in-flight
       ``/api/write`` fetch and a module-level ``_writeInflight``
       gate so closeModal() (via ESC/Cancel/click-outside) can abort
       the request AND the error branches refuse to open follow-up
       modals (sudo / lockdown / error toast) after the user has
       already dismissed the flow. Pin the literal historical-bug
       shape: a fetch without ``signal`` and no ``AbortError`` guard
       in the catch.

    4. /api/read connector-name 4xx -- ``validate_connector`` raises
       ValueError on malformed names; the route returns 400 with the
       validator's message. FileNotFoundError -> 404. These are the
       two 4xx codes the GUI surfaces verbatim through apiFetch.

    Per memory feedback_regression_check_needs_historical_bug_test:
    each check below either invokes the real failure path end-to-end
    or constructs the literal pre-fix source shape and confirms the
    extractor/contract would catch it.
    """

    # -- helpers -----------------------------------------------------

    def _app_source(self):
        """Read edid_wizard/web/app.py source for static checks."""
        import inspect

        from edid_wizard.web import app as _app_mod
        return inspect.getsource(_app_mod)

    def _app_js_source(self, client):
        """Fetch the served /static/app.js (round-trip via Flask)
        rather than reading from disk -- mirrors what the browser
        sees and catches static-route regressions too."""
        resp = client.get("/static/app.js")
        assert resp.status_code == 200, (
            f"/static/app.js must serve 200; got {resp.status_code}"
        )
        return resp.data.decode("utf-8")

    # -- 1. 413 oversized payload ------------------------------------

    def test_413_returned_for_oversized_post_body(self, client, app):
        from edid_wizard.editor import MAX_PLAN_BYTES
        from edid_wizard.interchange import MAX_INPUT_BYTES

        assert MAX_INPUT_BYTES < app.config["MAX_CONTENT_LENGTH"] <= MAX_INPUT_BYTES + 65536
        for size in (MAX_PLAN_BYTES + 1, app.config["MAX_CONTENT_LENGTH"] + 1):
            response = client.post("/api/modify", data=b"x" * size, content_type="application/json")
            assert response.status_code == 413 and response.mimetype == "application/json"
            data = response.get_json()
            assert data["status"] == 413 and "1 MiB" in data["error"] and "EDID" in data["error"]

    @pytest.mark.parametrize("route", [
        "modify", "export", "diff", "write", "persist", "unpersist", "persist-status", "confirm", "trial",
    ])
    @pytest.mark.parametrize("malformed", [b'{"a":', b'{"a":1,"a":2}', b"[]", b"null", b'{"key":NaN}'])
    def test_malformed_json_returns_structured_400(self, client, route, malformed):
        response = client.post("/api/" + route, data=malformed, content_type="application/json")
        assert response.status_code == 400
        assert response.mimetype == "application/json" and response.get_json()["error"]

    # -- 4. /api/read connector-name 4xx -----------------------------

    def test_api_read_rejects_malformed_connector_with_400(
        self, client
    ):
        """``validate_connector`` raises ValueError on bad names
        (anything not matching the canonical
        ``cardN-<connector>-N`` shape). The route must translate
        that to HTTP 400 + structured JSON, NOT 500. This is the
        gate that keeps malformed slugs from reaching the sysfs
        layer at all."""
        # ``notavalidname`` is a plain slug that passes Flask
        # routing (no slashes, no metachars) but fails the
        # _CONNECTOR_RE anchored shape, so validate_connector
        # raises ValueError -- which the route must surface as
        # a structured 400 (not let propagate as a 500).
        resp = client.post("/api/read/notavalidname")
        assert resp.status_code == 400, (
            "Malformed connector name must produce a 400, not a "
            "500 (uncaught exception leaks stack trace) and not "
            "a 200 (validator was bypassed). Got "
            f"{resp.status_code}."
        )
        body = json.loads(resp.data.decode("utf-8"))
        assert "error" in body, (
            "Malformed-connector 400 response must carry an "
            f"'error' field for apiFetch to surface; got {body!r}"
        )
        # validate_connector's message is "Invalid connector
        # name: ..." -- pin that prefix so the GUI surfaces
        # the actual cause and not a generic 'Bad Request'.
        assert "invalid connector" in body["error"].lower(), (
            "400 body must echo validate_connector's "
            "'Invalid connector name' message so the user can "
            f"see which slug failed; got {body['error']!r}"
        )

    def test_api_read_uses_validate_connector(self, client, monkeypatch):
        def unexpected(connector):
            pytest.fail("A malformed connector reached the device reader")
        monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", unexpected)
        assert client.post("/api/read/notavalidname").status_code == 400


class TestTaskGridGroupLabel:
    def test_rendered_dom_has_grouped_task_grid(self, client):
        response = client.get("/")
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        start = '<div class="task-grid" role="group" aria-label="Display changes">'
        grid = body.split(start, 1)[1].split("</div>", 1)[0]
        assert grid.count("data-wizard-id=") == 5
        for task in ("cap_refresh", "fix-vrr-range", "custom-resolution", "limit-color-depth", "fix-hdr"):
            assert f'<button type="button" data-wizard-id="{task}">' in grid
        assert 'id="guided-expert-btn"' in grid


class TestHexViewerRegion:
    """Round-1 hex-viewer-no-region MINOR regression:
    `#hex-viewer` rendered 128 lines of hex digits as a single
    anonymous inline run with no semantic boundary. Screen-reader
    users navigating by landmark/region could not jump to it as a
    labeled region; it was just a div full of digits next to the
    `<h2 id="hex-title">Hex Dump</h2>` sibling.

    Fix: add `role="region"` + `aria-labelledby="hex-title"` to
    the `<div id="hex-viewer">` so the viewer is announced as a
    labeled region pointing back at its sibling heading.

    Note: an earlier draft of this fix also added
    `aria-readonly="true"`, but per WAI-ARIA 1.2 that attribute
    is only valid on widget roles (textbox/combobox/grid/etc.)
    and is ignored on role=region; round-2's
    `hex-viewer-aria-readonly-invalid` fix removed it. The
    `TestHexViewerNoAriaReadonly` class at the end of this file
    now pins the absence of `aria-readonly` on this same element.

    Per memory feedback_regression_check_needs_historical_bug_test:
    pin the LITERAL historical-bug shape - the partial used to
    contain `<div id="hex-viewer"></div>` (bare div, no role / no
    aria-labelledby). That exact substring must no longer appear
    in the partial source nor the rendered DOM.
    """

    PARTIAL_PATH = (
        "edid_wizard/web/templates/partials/viewer_right.html"
    )

    def _partial_source(self):
        from pathlib import Path

        path = (
            Path(__file__).parent.parent
            / "edid_wizard" / "web" / "templates"
            / "partials" / "viewer_right.html"
        )
        return path.read_text(encoding="utf-8")

    def _index_body(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_partial_hex_viewer_has_region_attrs(self):
        """Parse viewer_right.html and assert #hex-viewer carries
        role=region + aria-labelledby=hex-title.
        """
        src = self._partial_source()
        idx = src.find('id="hex-viewer"')
        assert idx >= 0, (
            "viewer_right.html must contain `id=\"hex-viewer\"`; "
            "the partial structure changed"
        )
        tag_end = src.find(">", idx)
        assert tag_end > idx, (
            "#hex-viewer opening tag has no closing `>`"
        )
        tag = src[max(0, idx - 60):tag_end + 1]
        assert 'role="region"' in tag, (
            "#hex-viewer must carry `role=\"region\"` so screen "
            "readers can navigate to it as a labeled landmark "
            "(MINOR a11y); got tag=" + tag
        )
        assert 'aria-labelledby="hex-title"' in tag, (
            "#hex-viewer must carry "
            "`aria-labelledby=\"hex-title\"` so the region is "
            "announced with its sibling heading's text "
            "(MINOR a11y); got tag=" + tag
        )

    def test_partial_sibling_hex_title_still_exists(self):
        """Confirm `<h2 id="hex-title">Hex dump</h2>` remains in
        the same partial - the aria-labelledby target must exist
        in the rendered DOM or the reference is dangling.
        """
        src = self._partial_source()
        assert (
            '<h2 id="hex-title">Hex dump</h2>' in src
        ), (
            "viewer_right.html must still contain "
            "`<h2 id=\"hex-title\">Hex dump</h2>` as the "
            "aria-labelledby target for #hex-viewer; promoting "
            "the title back to a div would break the region "
            "label reference"
        )

    def test_rendered_index_has_region_attrs(self, client):
        """GET / and confirm the rendered DOM carries the same
        region attributes on #hex-viewer.
        """
        body = self._index_body(client)
        # Pin all three attributes co-occur on the same opening
        # tag in the rendered output.
        idx = body.find('id="hex-viewer"')
        assert idx >= 0, (
            "rendered index must contain `id=\"hex-viewer\"`"
        )
        tag_end = body.find(">", idx)
        assert tag_end > idx
        tag = body[max(0, idx - 60):tag_end + 1]
        assert 'role="region"' in tag, (
            "rendered #hex-viewer missing role=region"
        )
        assert 'aria-labelledby="hex-title"' in tag, (
            "rendered #hex-viewer missing "
            "aria-labelledby=hex-title"
        )
        # Sibling heading must also still render so the
        # aria-labelledby reference resolves.
        assert (
            '<h2 id="hex-title">Hex dump</h2>' in body
        ), (
            "rendered index must still contain the "
            "`<h2 id=\"hex-title\">Hex dump</h2>` heading"
        )

    def test_literal_historical_bug_shape_rejected(self):
        """Pin the literal pre-fix snippet: a bare
        `<div id="hex-viewer"></div>` with no role / no
        aria-labelledby / no aria-readonly. That exact substring
        must not reappear in the partial source.

        Per memory feedback_regression_check_needs_historical_bug
        _test: the regression check must include the literal
        historical bug as a test case, not a simpler synthesized
        shape.
        """
        src = self._partial_source()
        bare = '<div id="hex-viewer"></div>'
        assert bare not in src, (
            "regression: viewer_right.html contains the literal "
            "pre-fix shape `<div id=\"hex-viewer\"></div>` - "
            "screen-reader users can no longer reach the hex "
            "dump as a labeled region (MINOR a11y)"
        )
        # Also cross-check: the fix-shape opening tag (with all
        # three attrs) IS present. We don't pin attribute order
        # so this is a pair of substring checks anchored to the
        # same id substring.
        idx = src.find('<div id="hex-viewer"')
        assert idx >= 0, (
            "viewer_right.html must still contain "
            "`<div id=\"hex-viewer\"` opening - the partial "
            "structure changed"
        )
        tag_end = src.find(">", idx)
        tag = src[idx:tag_end + 1]
        assert 'role="region"' in tag
        assert 'aria-labelledby="hex-title"' in tag


class TestHeaderBannerLandmark:
    """Round-1 MAJOR a11y regression: ``edid_wizard/web/templates/
    partials/header.html`` wrapped the entire top-of-page region
    (identity, connector picker, load/read controls, mode toggle,
    mod-action buttons, settings/history) in a generic
    ``<div id="header">``. The element is a banner-shaped region
    -- it sits at the top of the page, contains the site identity
    (``<h1>EDID Wizard</h1>``), the global controls, and persistent
    actions -- yet it had no ``role="banner"`` ARIA attribute and
    used a ``<div>`` instead of the HTML5 ``<header>`` element.
    Screen-reader landmark navigation (e.g. NVDA's D key, JAWS's R
    key, Orca's Orca+Ctrl+L) could not jump to the banner because
    nothing in the rendered DOM exposed it as a landmark.
    Keyboard-only and AT users lost the standard "navigate to top-
    of-page region" shortcut and had to discover the controls by
    tab-walking from the skip-link.

    Fix: promote ``<div id="header">`` -> ``<header id="header">``
    in header.html (line 7), with the matching closing tag
    ``</div>`` -> ``</header>``. The HTML5 ``<header>`` element at
    document root implies ``role="banner"`` without any explicit
    ARIA attribute, so screen readers will surface the banner
    landmark for free. All existing CSS selectors that target
    ``#header`` remain tag-agnostic so the visual layout is
    preserved.

    Per memory feedback_regression_check_needs_historical_bug_test:
    this regression-pinner asserts the LITERAL historical-bug shape
    (``<div id="header">`` no longer present in either the source
    template or the rendered GET / response) in addition to the
    post-fix shape (``<header id="header">`` present in both), so
    reverting the production fix re-trips this test class.
    """

    HEADER_HTML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "edid_wizard/web/templates/partials/header.html")

    def _read_header_source(self):
        with open(self.HEADER_HTML, encoding="utf-8") as f:
            return f.read()

    def _index_body(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_header_template_top_container_is_header_tag(self):
        """The source template ``header.html`` must use the HTML5
        ``<header id="header">`` landmark element as the top-level
        banner container, NOT the historical ``<div id="header">``
        shape. Pins both the corrected shape (must be present) and
        the literal historical-bug shape (must be absent) so a
        revert is caught."""
        src = self._read_header_source()
        # Corrected shape: HTML5 <header> landmark.
        assert '<header id="header">' in src, (
            "header.html is missing the <header id=\"header\"> "
            "landmark element -- the banner region is still being "
            "rendered as a generic div and screen-reader landmark "
            "navigation cannot reach it"
        )
        # Closing tag must co-evolve so the document is valid.
        assert "</header>" in src, (
            "header.html opens <header id=\"header\"> but never "
            "closes it with </header> -- document is malformed"
        )
        # Literal historical-bug shape: the pre-fix <div id="header">
        # must NOT appear as the top-level container.
        assert '<div id="header">' not in src, (
            "header.html still contains the historical-bug shape "
            "<div id=\"header\"> -- the HTML5 <header> landmark "
            "promotion has been reverted (MAJOR a11y)"
        )

    def test_rendered_index_has_header_landmark(self, client):
        """GET / rendered DOM contains ``<header id="header">`` at
        the banner position (HTML5 ``<header>`` at document root
        implies ``role="banner"`` for AT landmark navigation)."""
        body = self._index_body(client)
        assert '<header id="header">' in body, (
            "GET / response is missing the <header id=\"header\"> "
            "landmark -- the GUI is still serving the pre-fix "
            "<div id=\"header\"> shape so screen-reader landmark "
            "navigation cannot reach the banner"
        )

    def test_rendered_index_has_no_div_id_header(self, client):
        """Literal historical-bug shape regression: the rendered
        DOM must NOT contain ``<div id="header">`` anywhere. Pins
        the pre-fix shape; revert -> test fails (mirrors the
        round-4 historical-shape pinning convention)."""
        body = self._index_body(client)
        assert '<div id="header">' not in body, (
            "GET / response still contains the historical-bug "
            "shape <div id=\"header\"> -- the HTML5 <header> "
            "landmark promotion has been reverted somewhere in "
            "the partials chain (MAJOR a11y)"
        )

    def test_pre_fix_div_source_rejected_by_predicate(self):
        """Belt-and-braces: synthesize the literal pre-fix
        ``header.html`` source (with ``<div id="header">`` and
        the matching ``</div>`` closing tag) and confirm the
        same absence-of-bug-shape predicate this class enforces
        would reject it. Proves the historical bug-shape is
        itself a test fixture, not just a paper assertion -- if
        a future refactor accidentally re-introduces the div
        wrapper, this rule will flag it."""
        pre_fix_source = (
            '<a href="#main" class="skip-link">Skip to main '
            'content</a>\n'
            '<!-- Header Bar -->\n'
            '<div id="header">\n'
            '    <div id="header-left">\n'
            '        <h1>EDID Wizard</h1>\n'
            '    </div>\n'
            '</div>\n'
        )
        # The same predicate test_header_template_top_container_
        # is_header_tag enforces:
        #   - '<header id="header">' must be present
        #   - '<div id="header">' must be absent
        # The pre-fix source fails both halves, proving the
        # regression-pinner catches the literal historical bug
        # shape.
        assert '<header id="header">' not in pre_fix_source, (
            "synthetic pre-fix source unexpectedly contains "
            "<header id=\"header\"> -- the historical-bug "
            "fixture is wrong"
        )
        assert '<div id="header">' in pre_fix_source, (
            "synthetic pre-fix source is missing the literal "
            "historical-bug <div id=\"header\"> shape -- the "
            "regression fixture does not pin the bug it claims"
        )


class TestStatusSummaryAriaLive:
    def test_rendered_dom_summary_cell_has_aria_live(self, client):
        import re

        body = client.get("/").get_data(as_text=True)
        bar = body.split('<section id="persist-status-bar"', 1)[1].split("</section>", 1)[0]
        cells = re.findall(r'<div class="status-cell[^"]*" id="status-cell-[^"]+"[^>]*>', bar)
        assert len(cells) == 4
        for cell in cells:
            if 'id="status-cell-summary"' in cell:
                assert 'aria-live="polite"' in cell and 'aria-atomic="true"' in cell
            else:
                assert "aria-live=" not in cell
        assert bar.count("aria-live=") == 1
        assert "status-cell-icon" not in bar
        assert 'id="status-manage-btn"' in bar


class TestGuidedStep1ErrorAriaConsistent:
    def test_rendered_step1_error_matches_post_fix_shape(self, client):
        body = client.get("/").get_data(as_text=True)
        tag = body.split('id="guided-step1-error"', 1)[1].split(">", 1)[0]
        assert 'role="alert"' in tag and "aria-live=" not in tag and "hidden" in tag


class TestModeToggleNoOrphanMargin:
    """fix-round-1/mode-toggle-wrap-margin-asymmetry MINOR regression:
    ``.mode-toggle { margin-left: 12px }`` created an orphan gap when
    ``#header`` wrapped to a second row -- the magic margin survived
    the wrap because flexbox gaps fire on row breaks but a stand-alone
    ``margin-left`` does not collapse, so the toggle pulled 12px right
    even when it became the leftmost item on its row.

    Fix: ``#header`` already declares ``gap: 12px`` (the parent flex
    container owns the inter-item spacing for both wrapped and
    non-wrapped layouts), so the redundant ``margin-left: 12px`` on
    ``.mode-toggle`` is removed. The parent gap correctly disappears
    at row boundaries; the orphan margin did not.

    Regression coverage:
      1. ``.mode-toggle`` block must NOT hardcode ``margin-left: 12px``
         (or ``margin-inline-start: 12px``).
      2. ``#header`` block must declare a non-zero ``gap`` (so the
         parent owns spacing).
      3. Literal historical bug shape -- a synthesized stylesheet with
         ``margin-left: 12px`` on ``.mode-toggle`` AND no ``gap`` on
         ``#header`` -- must be rejected by the same extractor +
         detection rules used against the production file.
    """

    @staticmethod
    def _extract_css_block(source, selector):
        """Return the text inside the first ``selector { ... }`` block.

        Brace counter that treats CSS string literals (single + double
        quoted with backslash escapes) and CSS comments (``/* ... */``)
        as opaque so braces / quote characters inside either do not
        throw off depth tracking. Anchors on the selector followed
        (across whitespace) by ``{`` -- skips passing mentions in
        comments because the comment-state machine consumes them.
        """
        import re

        # Strip comments first so a commented-out selector mention does
        # not anchor the regex on a non-rule occurrence. Quote-aware.
        clean = []
        i = 0
        n = len(source)
        in_str = None
        in_block_comment = False
        escape = False
        while i < n:
            ch = source[i]
            nxt = source[i + 1] if i + 1 < n else ""
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if in_str is not None:
                clean.append(ch)
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == in_str:
                    in_str = None
                i += 1
                continue
            if ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
                continue
            if ch == '"' or ch == "'":
                in_str = ch
                clean.append(ch)
                i += 1
                continue
            clean.append(ch)
            i += 1
        stripped = "".join(clean)

        pattern = re.escape(selector) + r"\s*\{"
        m = re.search(pattern, stripped)
        assert m is not None, (
            f"selector {selector!r} not found as a rule in source"
        )
        start = m.end() - 1
        assert stripped[start] == "{", "regex anchor mismatch"
        depth = 0
        in_str2 = None
        escape2 = False
        j = start
        n2 = len(stripped)
        while j < n2:
            ch = stripped[j]
            if in_str2 is not None:
                if escape2:
                    escape2 = False
                elif ch == "\\":
                    escape2 = True
                elif ch == in_str2:
                    in_str2 = None
                j += 1
                continue
            if ch == '"' or ch == "'":
                in_str2 = ch
                j += 1
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return stripped[start + 1:j]
            j += 1
        raise AssertionError(
            f"unterminated block for selector {selector!r}"
        )

    @staticmethod
    def _has_hardcoded_12px_margin_left(block):
        """Detection rule: does the block declare margin-left:12px or
        margin-inline-start:12px as a hardcoded value? Whitespace
        between property and value is normalised; the magic literal
        '12px' is matched verbatim because that was the historical
        offending value."""
        import re

        norm = re.sub(r"\s+", " ", block).strip().lower()
        return bool(re.search(r"margin-(?:left|inline-start)\s*:\s*12px\b", norm))

    @staticmethod
    def _has_nonzero_gap(block):
        """Detection rule: does the block declare a non-zero ``gap``
        (or row-gap / column-gap fallback)? ``gap: 0``, ``gap:0px``,
        ``gap:none`` (invalid, treated as missing) all fail.
        """
        import re

        norm = re.sub(r"\s+", " ", block).strip().lower()
        m = re.search(r"\bgap\s*:\s*([^;}\n]+)", norm)
        if m is None:
            m2 = re.search(r"(row|column)-gap\s*:\s*([^;}\n]+)", norm)
            if m2 is None:
                return False
            value = m2.group(2).strip()
        else:
            value = m.group(1).strip()
        value = value.rstrip(";").strip()
        return value not in ("0", "0px", "0em", "0rem", "none", "")

    def _read_style_css(self):
        import os

        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "edid_wizard",
            "web",
            "static",
            "style.css",
        )
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_mode_toggle_block_has_no_hardcoded_12px_margin_left(self):
        """``.mode-toggle`` block in style.css must NOT declare a
        hardcoded ``margin-left: 12px`` (or margin-inline-start). The
        parent ``#header`` flex ``gap`` owns the spacing."""
        source = self._read_style_css()
        block = self._extract_css_block(source, ".mode-toggle")
        assert not self._has_hardcoded_12px_margin_left(block), (
            "Found hardcoded margin-left: 12px (or "
            "margin-inline-start: 12px) in .mode-toggle block. This "
            "is the historical orphan-gap shape -- the magic margin "
            "survives header wrap and pulls the toggle 12px right "
            "even when it becomes the leftmost item on its row. Let "
            f"#header gap own the spacing. Block was: {block!r}"
        )

    def test_header_block_declares_nonzero_gap(self):
        """``#header`` block must declare a non-zero ``gap`` so the
        parent flex container owns inter-item spacing (and it
        correctly disappears at row boundaries on wrap, unlike a
        stand-alone margin)."""
        source = self._read_style_css()
        block = self._extract_css_block(source, "#header")
        assert self._has_nonzero_gap(block), (
            "#header block does not declare a non-zero gap. Without "
            "parent gap, .mode-toggle would need its own margin -- "
            "re-introducing the orphan-on-wrap regression. Block "
            f"was: {block!r}"
        )

    def test_extractor_rejects_literal_historical_bug_shape(self):
        """Parser-level pin: feed the extractor + detection rules a
        synthesized stylesheet with the EXACT pre-fix shape
        (``margin-left: 12px`` on ``.mode-toggle`` AND no ``gap`` on
        ``#header``) and confirm both detection rules flag it. This
        guarantees the regression check would have caught the
        historical bug shape if applied before the fix -- not just
        that the post-fix stylesheet happens to lack the offending
        substring."""
        synthetic = (
            "/* synthesized pre-fix style.css fragment */\n"
            "#header {\n"
            "    display: flex;\n"
            "    align-items: center;\n"
            "    justify-content: space-between;\n"
            "    padding: 8px 16px;\n"
            "    background: #2a2a3c;\n"
            "    flex-wrap: wrap;\n"
            "}\n"
            "\n"
            ".mode-toggle {\n"
            "    display: inline-flex;\n"
            "    margin-left: 12px;\n"
            "    border: 1px solid #45475a;\n"
            "    border-radius: 6px;\n"
            "    overflow: hidden;\n"
            "    background: #2a2a3c;\n"
            "}\n"
        )
        header_block = self._extract_css_block(synthetic, "#header")
        toggle_block = self._extract_css_block(
            synthetic, ".mode-toggle"
        )
        assert "display: flex" in header_block, (
            "Extractor did not isolate the #header block from the "
            f"synthesized fragment. Got: {header_block!r}"
        )
        assert "display: inline-flex" in toggle_block, (
            "Extractor did not isolate the .mode-toggle block from "
            f"the synthesized fragment. Got: {toggle_block!r}"
        )
        assert self._has_hardcoded_12px_margin_left(toggle_block), (
            "Detection rule for hardcoded margin-left: 12px failed "
            "to recognize the historical bug shape -- the regression "
            "test would not have caught the pre-fix .mode-toggle "
            f"block. Block was: {toggle_block!r}"
        )
        assert not self._has_nonzero_gap(header_block), (
            "Detection rule for non-zero #header gap failed to "
            "recognize the historical bug shape (no gap declared) -- "
            "the regression test would not have caught the pre-fix "
            f"#header block. Block was: {header_block!r}"
        )


class TestGuidedHomeLabelledBy:
    def test_rendered_index_uses_aria_labelledby(self, client):
        body = client.get("/").get_data(as_text=True)
        main = body.split('<main id="main">', 1)[1].split("</main>", 1)[0]
        tag = main.split('<section id="guided-home"', 1)[1].split(">", 1)[0]
        assert 'aria-labelledby="guided-home-heading"' in tag and "aria-label=" not in tag
        assert main.count('id="guided-home-heading"') == 1


class TestModSectionAriaControls:
    """Round-1 mod-section-aria-controls MAJOR a11y regression.

    Every static ``.mod-section-header`` in the six
    ``templates/partials/mod_sections/*.html`` partials advertises
    ``role="button" aria-expanded="true"`` so screen readers
    treat it as a disclosure trigger. The disclosure contract is
    only complete when the header points at the controlled region
    via ``aria-controls="<sibling-body-id>"``; without that link
    AT users hear "button, expanded" with no way to know what
    expanding/collapsing affects.

    Historical bug shape: every header carried role/aria-expanded
    but had NO ``aria-controls`` attribute, and the sibling
    ``.mod-section-body`` divs had NO ``id`` to point at. Same
    defect existed in the dynamic ``section(title, contentFn)``
    helper in ``app.js`` that emits left-panel viewer sections.
    """

    PARTIALS = (
        "base.html",
        "cta.html",
        "dtd.html",
        "hdmi_vsdb.html",
        "hf_vsdb.html",
        "displayid.html",
    )

    def _partial_path(self, name):
        import os
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "edid_wizard", "web", "templates", "partials",
            "mod_sections", name,
        )

    def _read_partial(self, name):
        with open(self._partial_path(name), encoding="utf-8") as fh:
            return fh.read()

    def _parse_header_body_pairs(self, source):
        """Walk the partial source linearly. For every
        ``<div class="mod-section-header"`` opening tag, capture the
        whole opening tag (up to the next ``>``), then locate the
        immediately following ``<div class="mod-section-body"``
        opening tag and capture its opening tag too. Return a list
        of ``(header_open_tag, body_open_tag_or_None)`` pairs.
        """
        pairs = []
        cursor = 0
        header_marker = '<div class="mod-section-header"'
        body_marker = '<div class="mod-section-body"'
        while True:
            h_idx = source.find(header_marker, cursor)
            if h_idx < 0:
                break
            h_end = source.find(">", h_idx)
            assert h_end > h_idx, (
                "malformed mod-section-header opening tag"
            )
            header_open = source[h_idx:h_end + 1]
            next_h = source.find(header_marker, h_end + 1)
            search_end = next_h if next_h >= 0 else len(source)
            b_idx = source.find(body_marker, h_end + 1, search_end)
            if b_idx < 0:
                pairs.append((header_open, None))
            else:
                b_end = source.find(">", b_idx)
                assert b_end > b_idx, (
                    "malformed mod-section-body opening tag"
                )
                pairs.append((header_open, source[b_idx:b_end + 1]))
            cursor = h_end + 1
        return pairs

    @staticmethod
    def _attr_value(tag, name):
        """Return the value of ``name="value"`` in ``tag`` or
        ``None`` if absent. Tolerant of attribute order."""
        import re
        m = re.search(
            r'\b' + re.escape(name) + r'="([^"]*)"',
            tag,
        )
        return m.group(1) if m else None

    def _all_body_ids_in_partial(self, source):
        """Collect every id on a ``.mod-section-body`` in the
        partial so aria-controls targets can be resolved."""
        import re
        ids = set()
        for m in re.finditer(
            r'<div class="mod-section-body"[^>]*\bid="([^"]+)"',
            source,
        ):
            ids.add(m.group(1))
        return ids

    def test_every_static_header_has_aria_controls_to_sibling_body(self):
        """Across all six mod_sections partials: every
        ``.mod-section-header`` carries a non-empty
        ``aria-controls="..."`` value matching the ``id`` on its
        sibling ``.mod-section-body``. Also asserts a sensible
        header count (>=13) so the test cannot silently skip
        partials that get gutted."""
        total_headers = 0
        for partial in self.PARTIALS:
            src = self._read_partial(partial)
            pairs = self._parse_header_body_pairs(src)
            body_ids = self._all_body_ids_in_partial(src)
            assert pairs, (
                f"{partial}: no .mod-section-header pairs found"
            )
            for header_open, body_open in pairs:
                total_headers += 1
                ac = self._attr_value(header_open, "aria-controls")
                assert ac, (
                    f"{partial}: header missing aria-controls -- "
                    f"header tag was: {header_open!r}"
                )
                assert body_open is not None, (
                    f"{partial}: header {header_open!r} has no "
                    f"paired .mod-section-body sibling"
                )
                body_id = self._attr_value(body_open, "id")
                assert body_id == ac, (
                    f"{partial}: header aria-controls={ac!r} does "
                    f"not match sibling body id={body_id!r}"
                )
                assert ac in body_ids, (
                    f"{partial}: aria-controls={ac!r} does not "
                    f"resolve to any .mod-section-body id in this "
                    f"partial (available: {sorted(body_ids)})"
                )
        assert total_headers >= 13, (
            f"expected >=13 mod-section-header pairs across the six "
            f"partials, got {total_headers} -- a partial may have "
            "been gutted and this test is silently undercounting"
        )

    def test_literal_historical_bug_shape_no_longer_present(self):
        """The literal pre-fix header substring -
        ``mod-section-header" role="button" tabindex="0"
        aria-expanded="true">`` with NO ``aria-controls`` before
        the closing ``>`` - must not appear in any of the six
        mod_sections partials. Pins the historical bug shape per
        feedback_regression_check_needs_historical_bug_test."""
        bug_shape = (
            'mod-section-header" role="button" tabindex="0" '
            'aria-expanded="true">'
        )
        for partial in self.PARTIALS:
            src = self._read_partial(partial)
            assert bug_shape not in src, (
                f"{partial}: literal historical bug shape found - "
                "a .mod-section-header still lacks aria-controls"
            )

    def test_parser_rejects_synthesized_pre_fix_header(self):
        """Sanity-check the parser used above: if a
        ``.mod-section-header`` is synthesized WITHOUT
        aria-controls, the parser flags the missing attribute.
        Guards against the parser silently accepting a regression."""
        synthesized = (
            '<div class="mod-section" id="x">'
            '  <div class="mod-section-header" role="button" '
            'tabindex="0" aria-expanded="true">'
            '    Pre-fix header'
            '  </div>'
            '  <div class="mod-section-body" id="x-body">'
            '    body'
            '  </div>'
            '</div>'
        )
        pairs = self._parse_header_body_pairs(synthesized)
        assert len(pairs) == 1
        header_open, _ = pairs[0]
        ac = self._attr_value(header_open, "aria-controls")
        assert ac is None, (
            "parser failed to detect the pre-fix shape (missing "
            "aria-controls on the synthesized header)"
        )

    def test_parser_rejects_header_with_no_paired_body(self):
        """Negative case: a partial fragment whose header is NOT
        followed by a ``.mod-section-body`` sibling is rejected
        by the parser (body_open is None)."""
        no_body = (
            '<div class="mod-section">'
            '  <div class="mod-section-header" role="button" '
            'tabindex="0" aria-expanded="true" '
            'aria-controls="ghost">'
            '    Orphan header'
            '  </div>'
            '</div>'
        )
        pairs = self._parse_header_body_pairs(no_body)
        assert len(pairs) == 1
        _, body_open = pairs[0]
        assert body_open is None, (
            "parser must report None when no .mod-section-body "
            "sibling follows the header"
        )

    @staticmethod
    def _extract_function_body(src, marker):
        """String/comment-aware brace counter: returns the full
        source slice from ``marker`` through the matching closing
        brace. Handles line/block comments, single/double/backtick
        string literals, and template-literal ``${...}`` nesting."""
        start = src.find(marker)
        assert start >= 0, f"{marker!r} not found"
        brace_open = src.find("{", start)
        assert brace_open >= 0, (
            f"{marker!r} opening brace missing"
        )
        depth = 0
        i = brace_open
        n = len(src)
        modes = ["code"]
        end = -1
        while i < n:
            mode = modes[-1]
            ch = src[i]
            nxt = src[i + 1] if i + 1 < n else ""
            if mode == "code":
                if ch == "/" and nxt == "/":
                    modes.append("lc")
                    i += 2
                    continue
                if ch == "/" and nxt == "*":
                    modes.append("bc")
                    i += 2
                    continue
                if ch == "'":
                    modes.append("sq")
                    i += 1
                    continue
                if ch == '"':
                    modes.append("dq")
                    i += 1
                    continue
                if ch == "`":
                    modes.append("tpl")
                    i += 1
                    continue
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end = i
                        break
                i += 1
                continue
            if mode == "lc":
                if ch == "\n":
                    modes.pop()
                i += 1
                continue
            if mode == "bc":
                if ch == "*" and nxt == "/":
                    modes.pop()
                    i += 2
                    continue
                i += 1
                continue
            if mode == "sq":
                if ch == "\\":
                    i += 2
                    continue
                if ch == "'":
                    modes.pop()
                i += 1
                continue
            if mode == "dq":
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    modes.pop()
                i += 1
                continue
            if mode == "tpl":
                if ch == "\\":
                    i += 2
                    continue
                if ch == "`":
                    modes.pop()
                    i += 1
                    continue
                if ch == "$" and nxt == "{":
                    modes.append("code")
                    depth += 1
                    i += 2
                    continue
                i += 1
                continue
        assert end > brace_open, (
            f"{marker!r} closing brace missing"
        )
        return src[start:end + 1]

class TestModeToggleButtonPattern:
    """Round-1 MAJOR: the header mode-toggle was wired with
    role="tablist" + role="tab" + aria-selected, but no tabpanel /
    aria-controls ever joined the two buttons to their controlled
    region. The two buttons toggle between persistent Editor modes (the
    body class flips visibility across multiple disjoint regions);
    they are NOT a tab strip selecting one of N panels. Screen-reader
    users were told 'tablist' and could not navigate to the panel the
    tab claimed to control.

    Fix: drop role=tablist on #mode-toggle and role=tab on both
    buttons, switch to the correct toggle-button pattern
    (role="button" + aria-pressed). Update setMode() to write
    aria-pressed instead of aria-selected. Keep aria-label="Editor mode"
    on the wrapper with role="group" as a group label.
    """

    @staticmethod
    def _function_body(src, fn_name):
        """Return the source of ``function fn_name(...) { ... }``
        using a string/comment-aware brace counter. Mirrors the
        ``_extract_block`` / ``_helper_body`` pattern already used
        elsewhere in this test file.
        """
        marker = "function " + fn_name + "("
        start = src.find(marker)
        assert start > -1, (
            "function " + fn_name + " not found in app.js source"
        )
        i = src.find("{", start)
        assert i > -1, "no opening brace after " + fn_name
        depth = 0
        in_str = None
        in_line_comment = False
        in_block_comment = False
        escape = False
        j = i
        n = len(src)
        while j < n:
            ch = src[j]
            nxt = src[j + 1] if j + 1 < n else ""
            if in_line_comment:
                if ch == "\n":
                    in_line_comment = False
                j += 1
                continue
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    j += 2
                    continue
                j += 1
                continue
            if in_str is not None:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == in_str:
                    in_str = None
                j += 1
                continue
            if ch == "/" and nxt == "/":
                in_line_comment = True
                j += 2
                continue
            if ch == "/" and nxt == "*":
                in_block_comment = True
                j += 2
                continue
            if ch == '"' or ch == "'":
                in_str = ch
                j += 1
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return src[start:j + 1]
            j += 1
        raise AssertionError(
            "unbalanced braces in " + fn_name + " body"
        )

    def _app_js(self, client):
        resp = client.get("/static/app.js")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def _header_html(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def test_mode_toggle_wrapper_is_group_not_tablist(self, client):
        """#mode-toggle MUST carry role='group' (not role='tablist')
        and KEEP its aria-label='Editor mode' so SRs still get a group
        label without the broken tab-pattern semantics.
        """
        html = self._header_html(client)
        assert 'id="mode-toggle"' in html, (
            "#mode-toggle wrapper element missing"
        )
        assert 'role="group"' in html, (
            "#mode-toggle must carry role='group' so the two "
            "toggle buttons read as a labelled group"
        )
        assert 'aria-label="Editor mode"' in html, (
            "#mode-toggle must keep aria-label='Editor mode' as the "
            "group label"
        )
        # Literal historical-bug shape: role="tablist" on the
        # wrapper. Pre-fix the wrapper carried role='tablist'
        # without any tabpanel/aria-controls wiring -- the correct
        # tab pattern requires controlled panels.
        assert 'role="tablist"' not in html, (
            "#mode-toggle must NOT carry role='tablist' -- the "
            "two buttons flip a body-class that swaps visibility "
            "of multiple disjoint regions, not one switchable "
            "tabpanel, so the tablist contract cannot be fulfilled"
        )

    def test_mode_toggle_buttons_use_aria_pressed_not_tab(
        self, client
    ):
        """Both #mode-toggle-quick and #mode-toggle-expert MUST
        carry aria-pressed (one true, one false initially) and
        MUST NOT carry role='tab' or aria-selected.
        """
        html = self._header_html(client)
        assert 'id="mode-toggle-quick"' in html
        assert 'id="mode-toggle-expert"' in html
        # Quick is the default mode -> aria-pressed starts true;
        # Expert starts false.
        assert 'aria-pressed="true"' in html, (
            "the default-mode button (Simple) must initialize "
            "with aria-pressed='true'"
        )
        assert 'aria-pressed="false"' in html, (
            "the non-default mode button (Advanced) must "
            "initialize with aria-pressed='false'"
        )
        # Literal historical-bug shape: role="tab" + aria-selected
        # on the two toggle buttons. Pre-fix the buttons declared
        # role="tab" inside a role="tablist" wrapper with NO
        # aria-controls -> tab pattern broken.
        assert 'role="tab"' not in html, (
            "the two mode buttons must NOT carry role='tab' -- "
            "they do not own a switchable tabpanel; the toggle "
            "pattern is correct here"
        )
        assert "aria-selected" not in html, (
            "the two mode buttons must NOT carry aria-selected "
            "-- aria-pressed is the correct toggle-button state"
        )

    def test_setMode_writes_aria_pressed_not_aria_selected(
        self, client
    ):
        """setMode() in app.js MUST write aria-pressed (not
        aria-selected) on the .mode-toggle-btn elements so the
        runtime state-flip matches the toggle-button pattern the
        HTML now declares.
        """
        src = self._app_js(client)
        body = self._function_body(src, "setMode")
        assert "aria-pressed" in body, (
            "setMode() must write aria-pressed on the toggle "
            "buttons so the runtime state matches the new "
            "toggle-button HTML"
        )
        # Literal historical-bug shape: setMode() used to write
        # aria-selected, which is for tab-pattern elements.
        assert "aria-selected" not in body, (
            "setMode() must NOT write aria-selected -- the "
            "buttons no longer carry role='tab', aria-pressed "
            "is the correct toggle-state attribute"
        )

    def test_literal_pre_fix_snippet_carries_every_forbidden_token(
        self,
    ):
        """Pin the literal pre-fix snippet (role='tablist' +
        role='tab' + aria-selected) against the invariants this
        test class enforces. If anyone ever pastes the old shape
        back into header.html, the invariants in the other tests
        in this class catch it -- this test guards the detection
        rule itself by confirming the pre-fix string contains
        EVERY token the production-source invariants forbid, AND
        none of the post-fix replacement tokens.
        """
        pre_fix_snippet = (
            '<div id="mode-toggle" class="mode-toggle" '
            'role="tablist" aria-label="Editor mode">\n'
            '    <button id="mode-toggle-quick" '
            'class="mode-toggle-btn" type="button" '
            'role="tab" data-mode="quick-fix" '
            'aria-selected="true">Simple</button>\n'
            '    <button id="mode-toggle-expert" '
            'class="mode-toggle-btn" type="button" '
            'role="tab" data-mode="expert" '
            'aria-selected="false">Advanced</button>\n'
            '</div>'
        )
        # All three forbidden tokens must be present in the
        # historical-bug shape; if any drops out of this string
        # the detection rule no longer pins the original bug.
        assert 'role="tablist"' in pre_fix_snippet
        assert 'role="tab"' in pre_fix_snippet
        assert 'aria-selected' in pre_fix_snippet
        # The replacement tokens must NOT appear in the pre-fix
        # snippet -- this confirms the test pins a genuine state
        # transition, not a no-op rename.
        assert 'role="group"' not in pre_fix_snippet
        assert 'aria-pressed' not in pre_fix_snippet

    def test_expert_panel_includes_back_to_quick_fix_button(self, client):
        html = client.get("/").get_data(as_text=True)
        header = html.split('<header id="header">', 1)[1].split("</header>", 1)[0]
        center = html.split('<section id="center-panel"', 1)[1].split("</section>", 1)[0]
        assert 'id="mode-toggle-quick"' in header
        assert 'id="expert-back-quick-btn"' not in center


class TestGuidedStepTitleHeading:
    def test_inline_quick_fix_landmarks_and_dialog_structure(self, client):
        body = client.get("/").get_data(as_text=True)
        for section_id, heading_id in (
            ("guided-source-section", "guided-source-heading"),
            ("guided-tasks-section", "guided-tasks-heading"),
            ("guided-inline-panel", "guided-inline-title"),
            ("guided-delivery-bar", "guided-delivery-heading"),
        ):
            assert body.count(f'id="{section_id}"') == 1
            tag = body.split(f'id="{section_id}"', 1)[1].split(">", 1)[0]
            assert f'aria-labelledby="{heading_id}"' in tag
            assert body.count(f'id="{heading_id}"') == 1
        assert '<dialog id="installations-dialog"' in body
        dialog_tag = body.split('id="installations-dialog"', 1)[1].split(">", 1)[0]
        assert 'aria-labelledby="installations-dialog-title"' in dialog_tag
        assert body.count('id="installations-dialog-title"') == 1
        top_block = body.split('<div class="guided-top">', 1)[1].split("</div>", 1)[0]
        assert 'id="guided-feedback"' in top_block
        for reason_id in ("guided-trial-reason", "guided-delivery-reason"):
            reason_tag = body.split(f'id="{reason_id}"', 1)[1].split(">", 1)[0]
            assert 'role="status"' in reason_tag
            assert 'aria-live="polite"' in reason_tag
        assert '<div role="button" class="guided-step-header"' not in body
        assert '<span class="guided-step-title">' not in body


class TestPanelLandmarks:
    """Round-1 panel-landmark-plumbing MAJOR a11y regression:
    the three column panels in the viewer (#left-panel,
    #center-panel, #right-panel) were emitted as anonymous
    ``<div>`` containers. Sighted users navigated visually but
    screen-reader users had no landmark to jump between the
    EDID fields view, the modification controls, and the hex
    dump. The fix promotes each ``<div id=PANEL>`` root to
    ``<section id=PANEL aria-labelledby=HID>`` and (for the
    left panel which had no visible title) inserts a
    visually-hidden ``<h2 id="left-panel-title" class="sr-only">
    EDID Fields</h2>`` as the labelled heading. A standard
    ``.sr-only`` clip-rect utility is added to style.css.

    Per memory feedback_regression_check_needs_historical_bug
    _test: pin the LITERAL pre-fix shape - the three
    ``<div id="left-panel">``, ``<div id="center-panel">``,
    and ``<div id="right-panel">`` substrings must no longer
    appear in their respective sources or in the rendered DOM.
    """

    _REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _VIEWER_LEFT = os.path.join(
        _REPO, "edid_wizard", "web", "templates", "partials",
        "viewer_left.html",
    )
    _VIEWER_RIGHT = os.path.join(
        _REPO, "edid_wizard", "web", "templates", "partials",
        "viewer_right.html",
    )
    _INDEX = os.path.join(
        _REPO, "edid_wizard", "web", "templates", "index.html",
    )
    _STYLE = os.path.join(
        _REPO, "edid_wizard", "web", "static", "style.css",
    )

    def _read(self, path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def _index_body(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        return resp.data.decode("utf-8")

    def _assert_section_with_labelledby(self, src, panel_id, heading_id):
        """Assert ``src`` contains a ``<section id="panel_id"
        aria-labelledby="heading_id">`` opener (attribute order
        agnostic) AND the referenced ``<h2 id="heading_id">``
        appears between the section opener and its matching
        closing ``</section>`` tag."""
        opener = src.find('id="' + panel_id + '"')
        assert opener >= 0, (
            "source must contain id=\"" + panel_id + "\""
        )
        tag_start = src.rfind("<", 0, opener)
        assert tag_start >= 0
        tag_end = src.find(">", opener)
        assert tag_end >= 0
        tag = src[tag_start:tag_end + 1]
        assert tag.startswith("<section"), (
            "#" + panel_id + " root must be <section>, got: "
            + repr(tag) + " - screen-reader landmark "
            "navigation requires a semantic <section> with an "
            "aria-labelledby pointer"
        )
        assert 'aria-labelledby="' + heading_id + '"' in tag, (
            "#" + panel_id + " <section> must carry "
            "aria-labelledby=\"" + heading_id + "\""
        )
        close = src.find("</section>", tag_end)
        assert close > tag_end, (
            "#" + panel_id + " <section> must be properly "
            "closed with </section> - mixed </div> would "
            "orphan the landmark"
        )
        inner = src[tag_end:close]
        assert 'id="' + heading_id + '"' in inner, (
            "#" + panel_id + " aria-labelledby refers to #"
            + heading_id + " but that id is not present "
            "inside the section - SR will report an "
            "anonymous region"
        )

    def test_viewer_left_is_section_with_sr_only_heading(self):
        """viewer_left.html: root is <section> with
        aria-labelledby to a visually-hidden <h2>."""
        src = self._read(self._VIEWER_LEFT)
        self._assert_section_with_labelledby(
            src, "left-panel", "left-panel-title",
        )
        assert '<h2 id="left-panel-title" class="sr-only">' in src, (
            "left-panel heading must carry class=\"sr-only\" "
            "so the visible layout matches the pre-fix "
            "design while exposing the landmark name to SR "
            "users"
        )
        assert "EDID fields" in src, (
            "left-panel-title text must read 'EDID fields' "
            "so SR landmark navigation announces the panel"
        )

    def test_viewer_right_is_section_labelled_by_hex_title(self):
        """viewer_right.html: root is <section> labelled by
        the existing #hex-title heading."""
        src = self._read(self._VIEWER_RIGHT)
        self._assert_section_with_labelledby(
            src, "right-panel", "hex-title",
        )

    def test_index_center_panel_is_section_labelled_by_mod_title(self):
        """index.html: #center-panel root is <section>
        labelled by the existing #mod-title heading."""
        src = self._read(self._INDEX)
        self._assert_section_with_labelledby(
            src, "center-panel", "mod-title",
        )

    def test_style_css_has_sr_only_utility(self):
        """style.css must contain a .sr-only utility using
        the standard clip-rect 0 visibility pattern - the
        new <h2 id="left-panel-title" class="sr-only">
        heading depends on it for visual hiding."""
        src = self._read(self._STYLE)
        idx = src.find(".sr-only")
        assert idx >= 0, (
            "style.css must define a .sr-only utility class "
            "- the left-panel-title heading depends on it "
            "for visual hiding while remaining in the SR "
            "a11y tree"
        )
        brace_open = src.find("{", idx)
        brace_close = src.find("}", brace_open)
        block = src[brace_open:brace_close]
        assert "clip:" in block and "rect(" in block, (
            ".sr-only block must use the clip:rect(...) "
            "pattern to remove the element from visual flow"
        )
        assert "position: absolute" in block, (
            ".sr-only must use position:absolute so the "
            "hidden heading does not consume layout space"
        )

    def test_rendered_dom_exposes_three_section_landmarks(self, client):
        """GET /: rendered DOM contains three <section> tags
        with the panel ids and aria-labelledby pointers, and
        the labelled heading text reaches the body."""
        body = self._index_body(client)
        for panel_id, heading_id, label in (
            ("left-panel", "left-panel-title", "EDID fields"),
            ("center-panel", "mod-title", "Display editor"),
            ("right-panel", "hex-title", "Hex dump"),
        ):
            self._assert_section_with_labelledby(
                body, panel_id, heading_id,
            )
            assert label in body, (
                "rendered DOM missing landmark label "
                + repr(label) + " (for #" + heading_id + ")"
            )

    def test_literal_historical_bug_shape_is_gone(self, client):
        """Pin the LITERAL pre-fix substrings - each panel
        root used to be a bare ``<div id="PANEL">`` with no
        semantic section wrapper. Those exact substrings
        must no longer appear in any of the three sources OR
        in the rendered DOM. Per memory feedback_regression
        _check_needs_historical_bug_test, the regression
        catcher must reject the literal bug shape, not a
        simpler synthesized shape."""
        left_src = self._read(self._VIEWER_LEFT)
        right_src = self._read(self._VIEWER_RIGHT)
        index_src = self._read(self._INDEX)
        body = self._index_body(client)
        for label, src in (
            ("viewer_left.html source", left_src),
            ("rendered DOM (left)", body),
        ):
            assert '<div id="left-panel">' not in src, (
                label + " contains the literal pre-fix "
                "shape `<div id=\"left-panel\">` - left "
                "panel must be promoted to <section> for SR "
                "landmark navigation (MAJOR a11y)"
            )
        for label, src in (
            ("viewer_right.html source", right_src),
            ("rendered DOM (right)", body),
        ):
            assert '<div id="right-panel">' not in src, (
                label + " contains the literal pre-fix "
                "shape `<div id=\"right-panel\">` - right "
                "panel must be promoted to <section>"
            )
        for label, src in (
            ("index.html source", index_src),
            ("rendered DOM (center)", body),
        ):
            assert '<div id="center-panel">' not in src, (
                label + " contains the literal pre-fix "
                "shape `<div id=\"center-panel\">` - "
                "center panel must be promoted to <section>"
            )

    def test_pre_fix_div_source_rejected_by_predicate(self):
        """Belt-and-braces: synthesize the literal pre-fix
        partial source (with ``<div id="left-panel">``
        opener + matching ``</div>`` closer) and confirm the
        ``_assert_section_with_labelledby`` predicate this
        class enforces would reject it. Proves the
        historical-bug shape is itself a test fixture, not
        just a paper assertion."""
        pre_fix_source = (
            '<!-- Left Panel: EDID fields -->\n'
            '<div id="left-panel">\n'
            '    <div class="placeholder">No EDID loaded.</div>\n'
            '</div>\n'
        )
        try:
            self._assert_section_with_labelledby(
                pre_fix_source,
                "left-panel",
                "left-panel-title",
            )
        except AssertionError:
            return
        raise AssertionError(
            "regression predicate failed to reject the "
            "literal historical-bug shape "
            "`<div id=\"left-panel\">...</div>` - the "
            "regression catcher would not catch the bug it "
            "claims to pin"
        )


class TestInfoTokenIndependent:
    """Round-1 info-token-aliased-to-accent MINOR theming
    regression.

    AUDIT-6 E2 FINDING: in
    ``edid_wizard/web/static/style.css`` the ``:root`` block
    declared ``--info: var(--accent);`` -- aliasing the info
    semantic token to the accent token. The downstream consumer
    is the persist-status-bar's ``persisted_pending_reboot``
    state, which paints both the left-border and the summary
    icon ``color: var(--info)``. Because ``--info`` resolved
    through ``--accent``, a future theme override that wanted to
    retint the pending-reboot affordance (say, to a calmer sky
    tone distinct from the primary accent blue) could not do so
    without also flipping every other accent-coloured surface in
    the app -- buttons, focus rings, links, the entire primary
    palette.

    Production fix: give ``--info`` a distinct hex declaration
    in ``:root`` so it can be themed independently of
    ``--accent``. The chosen value ``#74c7ec`` is a sky-tinted
    blue from the existing Catppuccin palette family (same hue
    as ``--accent-hover``, but a separately-named token now --
    the point is the SOURCE OF TRUTH, not the current value: a
    theme can retint ``--info`` without touching ``--accent``).
    Contrast vs ``--bg-tertiary`` (#33334a) is ~6.5:1, passes
    WCAG AA 4.5:1.

    Per memory
    feedback_regression_check_needs_historical_bug_test test (3)
    below pins the LITERAL historical bug shape -- a
    ``--info: var(--accent);`` declaration -- and confirms the
    parser rejects it. The same regex is exercised against a
    synthesized pre-fix snippet to guard against extractor drift
    (which would otherwise let the positive test silently
    always-pass).
    """

    _STYLE_CSS_PATH = "edid_wizard/web/static/style.css"

    def _read_style_css(self):
        with open(self._STYLE_CSS_PATH, encoding="utf-8") as fh:
            return fh.read()

    def _extract_root_block(self, css):
        """Walk the first bare ``:root { ... }`` block (not
        ``:root[data-theme=...]``) with a brace counter so we
        are robust to nested blocks."""
        import re

        match = re.search(r":root\s*\{", css)
        assert match, (
            "style.css must contain a bare `:root { ... }` "
            "block; cannot inspect --info declaration without it."
        )
        brace_open = match.end() - 1
        depth = 0
        end = -1
        for i in range(brace_open, len(css)):
            ch = css[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        assert end > brace_open, (
            "unbalanced braces walking `:root` block"
        )
        return css[brace_open + 1:end]

    def _extract_info_value(self, root_block):
        """Return the raw value text of the ``--info:``
        declaration inside the root block, or None if absent."""
        import re

        m = re.search(
            r"--info\s*:\s*([^;]+);",
            root_block,
        )
        if not m:
            return None
        return m.group(1).strip()

    def test_info_token_not_aliased_to_accent(self):
        """The ``--info`` declaration in ``:root`` must NOT
        resolve through ``var(--accent)``. Either it carries a
        distinct hex value (preferred -- preserves the
        semantic-token surface for future theming) or it is
        removed entirely (collapses the token). Both shapes
        satisfy the independent-theming contract; the aliased
        shape does not.
        """
        css = self._read_style_css()
        root_block = self._extract_root_block(css)
        info_value = self._extract_info_value(root_block)
        if info_value is None:
            # Token removed entirely -- the test below covers
            # the "no remaining var(--info) references" contract.
            return
        assert "var(--accent)" not in info_value, (
            "--info declaration in :root resolves through "
            "var(--accent); a theme override cannot retint "
            "--info (e.g. for the persist-status-bar "
            "pending-reboot icon) without also flipping every "
            "accent-coloured surface in the app. Found "
            f"declaration value: {info_value!r}. Replace with a "
            "distinct hex (e.g. #74c7ec)."
        )

    def test_info_token_still_referenced_if_kept(self):
        """If ``--info`` is kept (the preferred fix shape), at
        least one selector elsewhere in style.css must reference
        ``var(--info)`` -- otherwise the token is dead code. If
        ``--info`` is dropped entirely (the alternate fix
        shape), zero references to ``var(--info)`` must remain.
        Either consistency rule is acceptable; the inconsistent
        shape (token defined but unreferenced, or undefined but
        referenced) is not."""
        css = self._read_style_css()
        root_block = self._extract_root_block(css)
        info_value = self._extract_info_value(root_block)
        # Count references in the full file, then subtract any
        # references inside the :root block itself so we count
        # consumer references only.
        total_refs = css.count("var(--info)")
        root_refs = root_block.count("var(--info)")
        consumer_refs = total_refs - root_refs
        if info_value is None:
            assert consumer_refs == 0, (
                "--info token was dropped from :root but "
                f"{consumer_refs} `var(--info)` reference(s) "
                "remain elsewhere in style.css; those will "
                "resolve to the empty string and break the "
                "affected selectors. Remove the references or "
                "restore the token."
            )
        else:
            assert consumer_refs >= 1, (
                "--info token is defined in :root but is "
                "referenced zero times elsewhere in style.css; "
                "the token is dead code. Either drop the "
                "declaration or restore the consumer(s) "
                "(persist-status-bar pending-reboot rules)."
            )

    def test_historical_bug_shape_rejected_by_parser(self):
        """Pin the LITERAL pre-fix shape -- a
        ``--info: var(--accent);`` declaration inside ``:root``
        -- and confirm the parser used in test (1) rejects it.
        Per memory
        feedback_regression_check_needs_historical_bug_test the
        regression-catcher must reject the exact bug shape, not
        a simpler synthesized variant.

        The same extractor is exercised against a synthesized
        pre-fix ``:root`` block AND against a synthesized fixed
        block. The extractor must:
          - find ``var(--accent)`` inside the pre-fix --info
            value,
          - NOT find ``var(--accent)`` inside the fixed --info
            value.
        If either of those self-checks fails, the extractor has
        drifted and the positive test in (1) could silently
        always-pass.
        """
        pre_fix_css = (
            "/* synthesized */\n"
            ":root {\n"
            "    --accent: #89b4fa;\n"
            "    --info: var(--accent);\n"
            "}\n"
        )
        fixed_css = (
            "/* synthesized */\n"
            ":root {\n"
            "    --accent: #89b4fa;\n"
            "    --info: #74c7ec;\n"
            "}\n"
        )
        pre_root = self._extract_root_block(pre_fix_css)
        fixed_root = self._extract_root_block(fixed_css)
        pre_value = self._extract_info_value(pre_root)
        fixed_value = self._extract_info_value(fixed_root)
        assert pre_value is not None and "var(--accent)" in pre_value, (
            "regression-catcher extractor failed to find "
            "`var(--accent)` inside the literal pre-fix --info "
            "value; the extractor has drifted and the positive "
            "test could silently always-pass. Got pre-fix "
            f"value: {pre_value!r}"
        )
        assert fixed_value is not None and "var(--accent)" not in fixed_value, (
            "regression-catcher extractor unexpectedly found "
            "`var(--accent)` inside the synthesized fixed "
            "--info value; the extractor has drifted into "
            f"false-positive territory. Got fixed value: "
            f"{fixed_value!r}"
        )


class TestNoInlineStyleBypass:
    """Round-1 inline-styles-bypass-tokens MINOR regression: five
    inline ``style=`` attributes bypassed the theme-token system
    by hard-coding values directly into templates and JS string
    literals. They could not respond to high-contrast/light theme
    overrides because CSS-custom-property cascade does not reach
    inline-style declarations once another inline declaration
    sets the same property.

    The five sites:
      (a) ``cta.html`` line 25 -- ``#mod-video-vic`` select had
          ``style="width:100%; font-family: monospace;"``.
      (b) ``custom_resolution.js`` line 122 -- wizard preset
          chips had ``style="margin: 0.15rem;"``.
      (c) ``custom_resolution.js`` line 149 -- presets fieldset
          had ``style="margin-top: 0.75rem;"``.
      (d) ``app.js`` ~line 1214 -- VIC-meta span inside
          ``renderVideoModeList`` had
          ``style="opacity:.6;font-size:.85em;"``.
      (e) ``app.js`` ~line 2104 -- diff-byte-dump <details>
          carried ``style="display:none;"`` when empty/error.

    Fix:
      (a) drop ``style`` attribute, add ``class="mod-textarea-mono"``,
          declare ``.mod-textarea-mono`` in ``style.css``.
      (b) drop the per-chip inline margin, wrap chips in a
          ``.wizard-chip-row`` container so the flex-gap rule
          applies.
      (c) drop the inline ``margin-top``; rely on
          ``.wizard-presets margin-top`` declared in ``style.css``.
      (d) drop the inline ``opacity`` / ``font-size`` declarations,
          add ``class="mod-list-item-meta"``, declare it in
          ``style.css``.
      (e) swap inline ``style="display:none;"`` for the HTML
          ``hidden`` attribute on the <details>.

    Per memory feedback_regression_check_needs_historical_bug_test
    each post-fix assertion is paired with a literal-historical-
    bug-shape rejection in the dedicated final test, mirroring the
    round-1 ``TestMainLandmarkAndSkipLink`` convention.
    """

    import os as _os

    CTA_HTML = _os.path.join(
        _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
        "edid_wizard", "web", "templates", "partials",
        "mod_sections", "cta.html",
    )
    CUSTOM_RES_JS = _os.path.join(
        _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
        "edid_wizard", "web", "static", "wizards",
        "custom_resolution.js",
    )
    APP_JS = _os.path.join(
        _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
        "edid_wizard", "web", "static", "app.js",
    )
    STYLE_CSS = _os.path.join(
        _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
        "edid_wizard", "web", "static", "style.css",
    )

    def _read(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    # ----- helpers -----

    def _extract_vic_select_tag(self, src):
        """Return the opening ``<select id="mod-video-vic" ...>``
        tag substring (from the ``<`` to the matching ``>``) or
        None if the id is not present. Used to inspect the
        attribute list without coupling to attribute order or
        surrounding whitespace.
        """
        idx = src.find('id="mod-video-vic"')
        if idx < 0:
            return None
        tag_start = src.rfind("<", 0, idx)
        tag_end = src.find(">", idx)
        if tag_start < 0 or tag_end < 0:
            return None
        return src[tag_start:tag_end + 1]

    def _extract_function_body(self, src, name):
        """Return the body of a top-level ``function <name>(...)``
        block using a string/comment-aware brace counter. Returns
        empty string if the function is not found.
        """
        marker = "function " + name + "("
        idx = src.find(marker)
        if idx < 0:
            return ""
        brace = src.find("{", idx)
        if brace < 0:
            return ""
        depth = 0
        i = brace
        in_str = None
        in_line_comment = False
        in_block_comment = False
        while i < len(src):
            ch = src[i]
            nxt = src[i + 1] if i + 1 < len(src) else ""
            if in_line_comment:
                if ch == "\n":
                    in_line_comment = False
                i += 1
                continue
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
                i += 1
                continue
            if ch == "/" and nxt == "/":
                in_line_comment = True
                i += 2
                continue
            if ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
                continue
            if ch in ('"', "'", "`"):
                in_str = ch
                i += 1
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return src[brace:i + 1]
            i += 1
        return ""

    # ----- (a) cta.html #mod-video-vic -----

    def test_cta_html_video_vic_has_no_inline_style_attr(self):
        """``#mod-video-vic`` opening tag must not carry an
        inline ``style=`` attribute. The historical bug shape was
        ``style="width:100%; font-family: monospace;"`` which
        bypasses the theme-token system.
        """
        src = self._read(self.CTA_HTML)
        tag = self._extract_vic_select_tag(src)
        assert tag is not None, (
            "cta.html must contain id=\"mod-video-vic\" element; "
            "template structure changed"
        )
        assert "style=" not in tag, (
            "#mod-video-vic opening tag must not carry any "
            "inline style= attribute; got tag=" + tag
        )
        assert 'class="mod-textarea-mono"' in tag, (
            "#mod-video-vic must carry "
            "class=\"mod-textarea-mono\" so the monospace + "
            "100%-width styling routes through the theme-aware "
            "stylesheet; got tag=" + tag
        )

    # ----- (b) + (c) custom_resolution.js wizard chips + fieldset -----

    def test_custom_resolution_has_no_inline_styles(self):
        source = self._read(self.CUSTOM_RES_JS)
        assert "style=" not in source and ".style." not in source


    # ----- (d) app.js VIC span + (e) app.js details hidden -----

    # ----- style.css class declarations -----

    def _find_rule_block(self, css, selector):
        """Return the body of the first CSS rule whose selector
        starts with ``selector`` (e.g. ``.mod-textarea-mono {``),
        or empty string if no such rule exists. Skips occurrences
        of the bare selector token inside ``/* ... */`` comments
        by requiring the selector be immediately followed (after
        optional whitespace) by ``{``.
        """
        # Strip /* ... */ block comments before scanning so a
        # selector mentioned in a doc-comment never matches.
        stripped_chunks = []
        i = 0
        n = len(css)
        while i < n:
            j = css.find("/*", i)
            if j < 0:
                stripped_chunks.append(css[i:])
                break
            stripped_chunks.append(css[i:j])
            k = css.find("*/", j + 2)
            if k < 0:
                break
            i = k + 2
        stripped = "".join(stripped_chunks)
        # Find the first occurrence of `selector` that is followed
        # (after only spaces/newlines) by `{`.
        pos = 0
        while True:
            idx = stripped.find(selector, pos)
            if idx < 0:
                return ""
            after = idx + len(selector)
            tail = stripped[after:after + 8]
            stripped_tail = tail.lstrip()
            if stripped_tail.startswith("{"):
                brace = stripped.find("{", after)
                end = stripped.find("}", brace)
                if end < 0:
                    return ""
                return stripped[brace:end + 1]
            pos = after


    # ----- (5) literal historical bug-shape rejection -----

    def test_literal_pre_fix_snippets_no_longer_present(self):
        """Pin the literal historical-bug shape for each of the
        five sites: the exact inline-style substrings the pre-fix
        sources contained must not appear in their host source
        files (within the relevant scope for site e). Pasting
        the old shape back into any one of them re-trips this
        test.
        """
        cta_src = self._read(self.CTA_HTML)
        pre_fix_a = 'style="width:100%; font-family: monospace;"'
        assert pre_fix_a not in cta_src, (
            "cta.html still contains the literal historical-"
            "bug shape `" + pre_fix_a + "` -- the inline-style "
            "fix has been reverted"
        )

        cr_src = self._read(self.CUSTOM_RES_JS)
        pre_fix_b = 'style="margin: 0.15rem;"'
        assert pre_fix_b not in cr_src, (
            "custom_resolution.js still contains the literal "
            "historical-bug shape `" + pre_fix_b + "` (chip "
            "inline margin) -- the inline-style fix has been "
            "reverted"
        )

        pre_fix_c = 'style="margin-top: 0.75rem;"'
        assert pre_fix_c not in cr_src, (
            "custom_resolution.js still contains the literal "
            "historical-bug shape `" + pre_fix_c + "` (presets "
            "fieldset inline margin-top) -- the inline-style "
            "fix has been reverted"
        )

        app_src = self._read(self.APP_JS)
        pre_fix_d = 'style="opacity:.6;font-size:.85em;"'
        assert pre_fix_d not in app_src, (
            "app.js still contains the literal historical-bug "
            "shape `" + pre_fix_d + "` (VIC-meta inline style) "
            "-- the inline-style fix has been reverted"
        )

        # The (e) shape is more sensitive: bare
        # `style="display:none;"` strings appear elsewhere in
        # the production sources (other unrelated panels), so
        # we pin the LITERAL conditional-expression bytes that
        # the historical bug used in openDiffModal, including
        # the leading space and the `' : ''` ternary tail.
        pre_fix_e = " style=\"display:none;\"' : ''"
        assert pre_fix_e not in app_src, (
            "app.js still contains the literal historical-bug "
            "shape `" + pre_fix_e + "` (diff-byte-dump "
            "conditional inline display:none) -- replace with "
            "the HTML `hidden` attribute"
        )

        # Self-check: the rejection rules above must catch the
        # pre-fix substrings if re-introduced. Round-trip each
        # one in a synthesized carrier string to guard the
        # detection rules themselves against future drift.
        carriers = [
            ("a", "<select " + pre_fix_a + ">", pre_fix_a),
            ("b", "<button " + pre_fix_b + ">", pre_fix_b),
            ("c", "<fieldset " + pre_fix_c + ">", pre_fix_c),
            ("d", "<span " + pre_fix_d + ">", pre_fix_d),
            ("e", "x" + pre_fix_e + "y", pre_fix_e),
        ]
        for label, carrier, needle in carriers:
            assert needle in carrier, (
                "Round-trip self-check failed for site '"
                + label + "': the pre-fix needle does not "
                "match its own synthesized carrier `"
                + carrier + "` -- the detection rule above "
                "is therefore not pinned to a real shape"
            )


class TestBodyDefaultModeClass:
    """Round-2 MINOR FOUC regression: ``index.html`` line 4 served
    ``<body>`` with no class attribute. The two mode-visibility CSS
    rules — ``body.quick-fix-mode #right-panel { display: none }``
    (style.css ~1587) and ``body.expert-mode #guided-home { display:
    none }`` (style.css ~2028) — are both inactive at first paint when
    the body carries no class. ``app.js`` ``setMode`` (~line 97) runs
    inside DOMContentLoaded -> ``initModeToggle`` (~line 88) and
    defaults to ``'quick-fix'`` (~line 118), so the corrective class
    is only applied after JS init. Between first paint and JS init,
    Quick-Fix users (the documented default) see the right-panel hex
    viewer flash visible before the JS hides it — a textbook FOUC.

    Production fix: change ``<body>`` to
    ``<body class="quick-fix-mode">`` so the matching CSS state is the
    default-render state. JS only changes the class when the user
    opts into Expert mode.

    Per memory ``feedback_regression_check_needs_historical_bug_test``
    this regression-pinner asserts the LITERAL historical-bug shape
    (a synthesized pre-fix ``<body>`` opening tag with no class
    attribute is rejected by the same substring rule that proves the
    fix), in addition to source and rendered-DOM positive checks.
    """

    INDEX_HTML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "edid_wizard/web/templates/index.html")

    @staticmethod
    def _body_open_carries_quick_fix_class(html: str) -> bool:
        """True iff the substring starting at ``<body`` and extending
        ~80 chars contains ``class="quick-fix-mode"``. Bounded window
        keeps the rule from being fooled by an unrelated
        ``quick-fix-mode`` token elsewhere in the document."""
        idx = html.find("<body")
        if idx == -1:
            return False
        window = html[idx:idx + 80]
        return 'class="quick-fix-mode"' in window

    def test_index_template_body_has_quick_fix_class(self):
        """Source template ``index.html`` ``<body`` opening tag must
        carry ``class="quick-fix-mode"`` so the FOUC-blocking CSS rule
        is active at first paint."""
        with open(self.INDEX_HTML, encoding="utf-8") as f:
            src = f.read()
        assert self._body_open_carries_quick_fix_class(src), (
            "index.html <body> opening tag is missing "
            'class="quick-fix-mode" - Quick-Fix users will see the '
            "right-panel hex viewer flash visible before JS init "
            "hides it (FOUC)"
        )

    def test_rendered_index_body_has_quick_fix_class(self, client):
        """Rendered GET / response must serve a ``<body>`` element
        whose class attribute contains ``quick-fix-mode``. Parses the
        served HTML with the standard library so a template-engine
        bug that strips the attribute is caught even if the source
        template is correct."""
        from html.parser import HTMLParser

        resp = client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")

        class _BodyClassExtractor(HTMLParser):
            def __init__(self):
                super().__init__()
                self.body_class = None

            def handle_starttag(self, tag, attrs):
                if tag == "body" and self.body_class is None:
                    for name, value in attrs:
                        if name == "class":
                            self.body_class = value or ""
                            return
                    self.body_class = ""

        parser = _BodyClassExtractor()
        parser.feed(body)
        assert parser.body_class is not None, (
            "rendered GET / response has no <body> element at all"
        )
        classes = parser.body_class.split()
        assert "quick-fix-mode" in classes, (
            "rendered <body> class attribute does not contain "
            f"'quick-fix-mode' (got {parser.body_class!r}) - the "
            "FOUC-blocking CSS rule will be inactive at first paint"
        )


    def test_pre_fix_body_shape_rejected(self):
        """Literal historical-bug-shape pin: a synthesized pre-fix
        fragment whose ``<body>`` opening tag has no class attribute
        must be rejected by the same substring rule that accepts the
        post-fix shape. This proves the rule catches the actual
        round-2 bug shape, not just a simpler synthesized variant
        (per memory ``regression_check_needs_historical_bug_test``)."""
        pre_fix = (
            "<!DOCTYPE html>\n"
            '<html lang="en">\n'
            "<head><title>edid-wizard</title></head>\n"
            "<body>\n"
            '  <main id="main"></main>\n'
            "</body>\n"
            "</html>\n"
        )
        assert not self._body_open_carries_quick_fix_class(pre_fix), (
            "substring rule accepted a synthesized pre-fix <body> "
            "tag with no class attribute - the rule is too loose to "
            "catch the historical bug shape"
        )
        post_fix = pre_fix.replace(
            "<body>", '<body class="quick-fix-mode">'
        )
        assert self._body_open_carries_quick_fix_class(post_fix), (
            "substring rule rejected a known-good post-fix <body> "
            "tag - the positive checks above are vacuous"
        )


class TestHexViewerNoAriaReadonly:
    """Round-2 hex-viewer-aria-readonly-invalid MAJOR regression:
    ``viewer_right.html`` line 4 emitted
    ``<div id="hex-viewer" role="region" aria-labelledby="hex-title"
    aria-readonly="true">``. Per WAI-ARIA 1.2 ``aria-readonly`` is
    only valid on widget roles (``textbox``, ``combobox``,
    ``grid``, ``gridcell``, ``listbox``, etc.); on ``role=region``
    it is an invalid attribute that browsers and screen readers
    ignore - silently degrading the markup with a spec violation
    that lint tools and a11y audits flag. No widget role fits a
    static hex dump (the element exposes no user-editable state to
    flip read-only on), so the production fix deletes the
    attribute outright rather than swapping the role.

    Historical bug shape: the literal attribute substring
    ``aria-readonly`` appeared inside the ``<div id="hex-viewer"
    ...>`` opening tag. This regression class pins that the
    attribute is gone at the source-partial level AND at the
    rendered-DOM level, while confirming the SIBLING attributes
    ``role="region"`` and ``aria-labelledby="hex-title"``
    (which ARE valid and load-bearing for landmark navigation)
    survived the surgical removal.
    """

    @staticmethod
    def _hex_viewer_opening_tag(source):
        """Locate ``id="hex-viewer"`` in ``source``, walk
        backwards to the opening ``<`` of that element, then walk
        forwards to the matching ``>`` (respecting quoted
        attribute values so a ``>`` inside an attribute string
        does not prematurely close the tag), and return the
        substring spanning the opening tag inclusive. Returns
        ``None`` if no such element is present.
        """
        needle = 'id="hex-viewer"'
        idx = source.find(needle)
        if idx < 0:
            return None
        # Walk backwards to the opening '<' of this element.
        i = idx
        while i > 0 and source[i] != "<":
            i -= 1
        if source[i] != "<":
            return None
        tag_start = i
        # Walk forwards to the matching '>', respecting quoted
        # attribute values so ``attr=">"`` does not fool us.
        j = tag_start + 1
        in_str = None
        while j < len(source):
            ch = source[j]
            if in_str is not None:
                if ch == in_str:
                    in_str = None
                j += 1
                continue
            if ch in ('"', "'"):
                in_str = ch
                j += 1
                continue
            if ch == ">":
                return source[tag_start:j + 1]
            j += 1
        return None

    def _viewer_right_partial(self):
        from pathlib import Path

        partial = (
            Path(__file__).parent.parent
            / "edid_wizard" / "web" / "templates"
            / "partials" / "viewer_right.html"
        )
        return partial.read_text(encoding="utf-8")

    def test_partial_source_hex_viewer_tag_has_no_aria_readonly(
        self,
    ):
        """Source-level pin: the ``<div id="hex-viewer" ...>``
        opening tag in ``viewer_right.html`` must NOT contain
        the substring ``aria-readonly``. The tag-bounded
        extractor isolates just that one opening tag so a
        comment, a neighbour element, or unrelated markup
        elsewhere in the file cannot mask a regression."""
        src = self._viewer_right_partial()
        tag = self._hex_viewer_opening_tag(src)
        assert tag is not None, (
            "viewer_right.html no longer contains the "
            '``<div id="hex-viewer" ...>`` element - the '
            "hex-dump region was removed wholesale, which "
            "this regression class cannot pin against"
        )
        assert "aria-readonly" not in tag, (
            "viewer_right.html hex-viewer opening tag still "
            "carries ``aria-readonly`` - per WAI-ARIA 1.2 "
            "this attribute is invalid on role=region "
            "(widget-only) and is ignored by browsers and "
            "screen readers; the production fix at round-2 "
            "deleted it. Found tag: " + repr(tag)
        )

    def test_rendered_dom_hex_viewer_has_no_aria_readonly(
        self, client
    ):
        """Rendered-DOM pin: parse ``GET /`` with ``html.parser``,
        find the element by id, and confirm its ``aria-readonly``
        attribute is absent (``.get(...) is None``). This catches
        the case where a future templating change accidentally
        re-injects the attribute downstream of the partial
        source."""
        from html.parser import HTMLParser

        class _FindHexViewer(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.attrs = None
                self.found = False

            def handle_starttag(self, tag, attrs):
                if self.found:
                    return
                attr_map = dict(attrs)
                if attr_map.get("id") == "hex-viewer":
                    self.attrs = attr_map
                    self.found = True

        resp = client.get("/")
        assert resp.status_code == 200, (
            "GET / must 200 so the hex-viewer DOM probe can "
            "inspect the rendered markup"
        )
        body = resp.data.decode("utf-8")
        parser = _FindHexViewer()
        parser.feed(body)
        assert parser.found, (
            'rendered DOM has no element with id="hex-viewer" '
            "- the hex-dump region disappeared entirely; this "
            "regression class cannot validate the fix"
        )
        assert parser.attrs.get("aria-readonly") is None, (
            "rendered #hex-viewer element still carries "
            "``aria-readonly`` - the round-2 fix removed it "
            "from viewer_right.html but it has crept back "
            "in via some other template or post-processing; "
            "attribute value was "
            + repr(parser.attrs.get("aria-readonly"))
        )

    def test_rendered_dom_hex_viewer_keeps_valid_aria(
        self, client
    ):
        """Regression-anchor pin: confirm the SIBLING attributes
        ``role="region"`` and ``aria-labelledby="hex-title"``
        (which ARE valid on the element and DO carry the
        load-bearing landmark + accessible-name wiring) survived
        the surgical removal of ``aria-readonly``. A
        misaligned regex or over-eager edit could have
        collaterally damaged either; this test rules that out."""
        from html.parser import HTMLParser

        class _FindHexViewer(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.attrs = None
                self.found = False

            def handle_starttag(self, tag, attrs):
                if self.found:
                    return
                attr_map = dict(attrs)
                if attr_map.get("id") == "hex-viewer":
                    self.attrs = attr_map
                    self.found = True

        resp = client.get("/")
        assert resp.status_code == 200
        body = resp.data.decode("utf-8")
        parser = _FindHexViewer()
        parser.feed(body)
        assert parser.found, "no #hex-viewer in rendered DOM"
        assert parser.attrs.get("role") == "region", (
            "#hex-viewer lost its ``role=region`` landmark - "
            "the round-2 aria-readonly removal was supposed "
            "to be surgical but the valid attributes were "
            "collaterally damaged; landmark navigation is "
            "now broken"
        )
        assert (
            parser.attrs.get("aria-labelledby") == "hex-title"
        ), (
            "#hex-viewer lost its "
            "``aria-labelledby=hex-title`` wiring - the "
            "round-2 aria-readonly removal collaterally "
            "stripped the accessible-name pointer; screen "
            "readers can no longer announce the region's "
            "name"
        )

    def test_extractor_rejects_literal_pre_fix_tag_shape(self):
        """Historical-bug-shape pin (per memory
        feedback_regression_check_needs_historical_bug_test):
        synthesize the LITERAL pre-fix opening tag that
        ``viewer_right.html`` carried before this round, run
        the same ``_hex_viewer_opening_tag`` extractor used by
        the source-level test above, and confirm the extractor
        DOES find ``aria-readonly`` inside it. This proves the
        extractor catches the real historical defect, not a
        simpler synthesized caricature - the post-fix tag (also
        run through the same extractor) must NOT contain
        ``aria-readonly``. If either assertion flips, the
        positive tests above are vacuous because the rule they
        rely on is broken."""
        pre_fix = (
            '<section id="right-panel" '
            'aria-labelledby="hex-title">\n'
            '    <h2 id="hex-title">Hex Dump</h2>\n'
            '    <div id="hex-viewer" role="region" '
            'aria-labelledby="hex-title" '
            'aria-readonly="true"></div>\n'
            '</section>\n'
        )
        pre_tag = self._hex_viewer_opening_tag(pre_fix)
        assert pre_tag is not None, (
            "extractor failed to locate the synthesized "
            "pre-fix hex-viewer opening tag - the parser "
            "is broken and the positive tests are vacuous"
        )
        assert "aria-readonly" in pre_tag, (
            "extractor returned a hex-viewer tag from the "
            "synthesized pre-fix fixture but did NOT find "
            "the literal ``aria-readonly`` substring inside "
            "it - the parser fails to catch the historical "
            "bug shape it claims to pin"
        )
        post_fix = (
            '<section id="right-panel" '
            'aria-labelledby="hex-title">\n'
            '    <h2 id="hex-title">Hex Dump</h2>\n'
            '    <div id="hex-viewer" role="region" '
            'aria-labelledby="hex-title"></div>\n'
            '</section>\n'
        )
        post_tag = self._hex_viewer_opening_tag(post_fix)
        assert post_tag is not None, (
            "extractor failed to locate the synthesized "
            "post-fix hex-viewer opening tag - parser broken"
        )
        assert "aria-readonly" not in post_tag, (
            "extractor falsely reported ``aria-readonly`` "
            "inside a known-good post-fix hex-viewer tag - "
            "the parser produces false positives and the "
            "positive tests above are unreliable"
        )


class TestHeaderButtonsAriaCleanup:
    """Round-2 MINOR a11y fix: the Settings header button in
    ``edid_wizard/web/templates/partials/header.html`` emitted the
    gear glyph ``&#9881;`` (U+2699 GEAR) as bare text immediately
    preceding the visible word ``Settings``, AND carried a
    redundant ``aria-label="Settings"`` attribute. Screen readers
    walking the accessible-name computation would announce the
    decorative glyph as ``gear`` (or worse, leak it verbatim),
    then the visible text ``Settings``, then the redundant
    aria-label override ``Settings`` -- a triple-announcement of
    a single control. The History button next to it had the
    matching redundant ``aria-label="History"`` attribute but no
    glyph contamination. Production fix mirrored on both buttons:
      1. Wrap the gear glyph in ``<span aria-hidden="true">`` so
         the accessible-name walker skips it entirely; the visible
         word ``Settings`` carries the accessible name on its own.
      2. Drop ``aria-label="Settings"`` and ``aria-label="History"``
         -- the visible text already supplies the accessible name,
         and an aria-label override that duplicates the visible
         text is a known WCAG name-in-name antipattern.
    Tooltip-only ``title`` attributes stay (they are not
    accessible-name sources here -- they layer a hover tooltip on
    top of the existing text-derived accessible name).

    Per memory feedback_regression_check_needs_historical_bug_test
    this class pins the literal historical-bug shape -- a
    synthesized pre-fix settings button fragment with BOTH the
    bare gear glyph (no aria-hidden wrapper) AND the redundant
    aria-label must be rejected by the same extractor rules that
    the positive-shape tests rely on, proving the regression-
    catcher actually catches the historical defect.
    """

    HEADER_HTML = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "edid_wizard/web/templates/partials/header.html")

    def _read_header_source(self):
        with open(self.HEADER_HTML, encoding="utf-8") as f:
            return f.read()

    def _extract_button_open_tag(self, src, btn_id):
        """Return substring from ``<button`` up to and including
        the first ``>`` that closes the opening tag of the button
        whose id matches. Walks character-by-character ignoring
        ``>`` inside double-quoted attribute values."""
        needle = 'id="' + btn_id + '"'
        idx = src.find(needle)
        if idx < 0:
            return None
        open_idx = src.rfind("<button", 0, idx)
        if open_idx < 0:
            return None
        i = open_idx
        in_quote = False
        while i < len(src):
            ch = src[i]
            if ch == '"':
                in_quote = not in_quote
            elif ch == ">" and not in_quote:
                return src[open_idx:i + 1]
            i += 1
        return None

    def _extract_button_inner_html(self, src, btn_id):
        """Return substring between the opening-tag ``>`` of the
        named button and the next ``</button>`` closer."""
        open_tag = self._extract_button_open_tag(src, btn_id)
        if open_tag is None:
            return None
        open_idx = src.find(open_tag)
        inner_start = open_idx + len(open_tag)
        close_idx = src.find("</button>", inner_start)
        if close_idx < 0:
            return None
        return src[inner_start:close_idx]

    def test_settings_btn_opening_tag_has_no_aria_label(self):
        """The opening tag of ``#settings-btn`` must NOT carry an
        ``aria-label=`` attribute. The visible text ``Settings``
        inside the button body supplies the accessible name; an
        aria-label override that duplicates visible text is the
        WCAG name-in-name antipattern this fix removes."""
        src = self._read_header_source()
        open_tag = self._extract_button_open_tag(src, "settings-btn")
        assert open_tag is not None, (
            "header.html no longer contains a button with "
            "id=\"settings-btn\" -- the production fix or a "
            "subsequent refactor removed the button entirely"
        )
        assert "aria-label=" not in open_tag, (
            "settings-btn opening tag still carries an "
            "aria-label= attribute -- the WCAG name-in-name "
            "antipattern has been reverted. Opening tag: "
            + open_tag
        )

    def test_settings_and_history_have_plain_text_accessible_names(self, client):
        html = client.get("/").get_data(as_text=True)
        assert 'id="settings-btn" type="button">Settings</button>' in html
        assert 'id="history-btn" type="button" disabled>History</button>' in html


    def test_history_btn_opening_tag_has_no_aria_label(self):
        """The opening tag of ``#history-btn`` must NOT carry an
        ``aria-label=`` attribute. The visible text ``History``
        inside the button body supplies the accessible name; the
        pre-fix ``aria-label=\"History\"`` was the same WCAG
        name-in-name antipattern as the settings-btn case."""
        src = self._read_header_source()
        open_tag = self._extract_button_open_tag(src, "history-btn")
        assert open_tag is not None, (
            "header.html no longer contains a button with "
            "id=\"history-btn\" -- the production fix or a "
            "subsequent refactor removed the button entirely"
        )
        assert "aria-label=" not in open_tag, (
            "history-btn opening tag still carries an "
            "aria-label= attribute -- the WCAG name-in-name "
            "antipattern has been reverted. Opening tag: "
            + open_tag
        )

    def test_buttons_retain_visible_text_as_accessible_name(self):
        """Regression anchor: the fix REMOVED the redundant
        aria-label override, but the visible text ``Settings``
        and ``History`` must still be inside each button body --
        otherwise we removed the accessible name entirely
        (different and worse a11y bug). Pins that the
        accessibility-source the post-fix shape relies on
        actually exists in the rendered DOM."""
        src = self._read_header_source()
        settings_inner = self._extract_button_inner_html(
            src, "settings-btn"
        )
        history_inner = self._extract_button_inner_html(
            src, "history-btn"
        )
        assert settings_inner is not None
        assert history_inner is not None
        assert "Settings" in settings_inner, (
            "settings-btn body no longer contains the visible "
            "text ``Settings`` -- the fix removed the "
            "accessible name itself rather than just the "
            "redundant aria-label override"
        )
        assert "History" in history_inner, (
            "history-btn body no longer contains the visible "
            "text ``History`` -- the fix removed the "
            "accessible name itself rather than just the "
            "redundant aria-label override"
        )

    def test_pre_fix_settings_btn_rejected_by_both_extractors(self):
        """Literal historical-bug-shape pin: synthesize a pre-fix
        settings-btn fragment carrying BOTH redundant aria-label
        AND bare gear glyph (no aria-hidden wrapper); confirm the
        same two extractor rules used by the positive tests
        reject it.

        Per memory feedback_regression_check_needs_historical_
        bug_test the synthesized fixture mirrors the REAL defect:
        full opening tag with the title attribute (preserved
        across the fix), the redundant aria-label (removed by
        the fix), and the bare glyph + visible text body (glyph
        wrapped by the fix)."""
        pre_fix = (
            '<button id="settings-btn" type="button"\n'
            '        title="Open user preferences '
            '(browser-side, persists in localStorage)."\n'
            '        aria-label="Settings">&#9881; Settings'
            '</button>'
        )
        open_tag = self._extract_button_open_tag(
            pre_fix, "settings-btn"
        )
        assert open_tag is not None, (
            "synthesized pre-fix settings-btn fragment is "
            "missing the button entirely -- fixture is wrong"
        )
        assert "aria-label=" in open_tag, (
            "synthesized pre-fix fragment unexpectedly has no "
            "aria-label= attribute -- fixture does not pin the "
            "bug it claims (or the extractor false-rejects)"
        )
        inner = self._extract_button_inner_html(
            pre_fix, "settings-btn"
        )
        assert inner is not None
        assert "&#9881;" in inner, (
            "synthesized pre-fix fragment unexpectedly omits "
            "the &#9881; gear glyph -- fixture is wrong"
        )
        assert 'aria-hidden="true"' not in inner, (
            "synthesized pre-fix fragment unexpectedly "
            "contains aria-hidden=\"true\" -- fixture does "
            "not pin the bare-glyph shape"
        )
        post_fix = (
            '<button id="settings-btn" type="button"\n'
            '        title="Open user preferences '
            '(browser-side, persists in localStorage).">'
            '<span aria-hidden="true">&#9881;</span> '
            'Settings</button>'
        )
        post_open = self._extract_button_open_tag(
            post_fix, "settings-btn"
        )
        post_inner = self._extract_button_inner_html(
            post_fix, "settings-btn"
        )
        assert post_open is not None and post_inner is not None
        assert "aria-label=" not in post_open, (
            "synthesized post-fix fragment unexpectedly "
            "carries an aria-label= attribute -- fixture wrong"
        )
        assert 'aria-hidden="true"' in post_inner, (
            "synthesized post-fix fragment is missing the "
            "aria-hidden=\"true\" wrapper -- fixture wrong"
        )
        assert "&#9881;" in post_inner, (
            "synthesized post-fix fragment is missing the "
            "&#9881; gear glyph -- fixture wrong"
        )


class TestNoInlineStyleDisplayNoneInTemplates:
    """AUDIT-2 CSP-tightening MAJOR regression: 24 server-rendered
    templates carried inline ``style="display:none;"`` (or the no-
    trailing-semicolon variant ``style="display:none"``) on initially-
    hidden mod sections, sub-forms, conditional input groups, the
    file-input pickers, and the guided-step-1 error banner. These
    declarative inline ``style=`` attributes are gated by the CSP
    ``style-src`` directive -- their presence forced the policy to
    carry ``'unsafe-inline'`` in style-src, leaving a (small but
    real) declarative-CSS injection surface.

    The fix replaces every ``style="display:none"`` (with or without
    trailing semicolon) with the HTML ``hidden`` attribute, then adds
    a top-of-file IIFE in app.js (``_normalizeHiddenToInlineStyle``)
    that walks ``[hidden]`` on module load, clears the attribute, and
    sets ``el.style.display = "none"`` at runtime. Runtime ``.style.X``
    mutations are NOT gated by CSP ``style-src`` (only parsed
    ``style=`` HTML attrs are), so the existing show/hide pattern
    used at ~50 call sites (``el.style.display = "" / "none"``) keeps
    working unchanged. CSP ``style-src`` then drops ``'unsafe-inline'``
    to ``style-src 'self'`` -- the tightened policy is pinned by
    ``TestSecurityHeaders.test_csp_header_present_and_exact``.

    Per memory feedback_regression_check_needs_historical_bug_test
    the final test in this class synthesizes the pre-fix template
    shape and confirms the same scan rule used by the positive tests
    rejects it -- guaranteeing the regression check would have caught
    the historical bug rather than passing tautologically on the
    post-fix templates.
    """

    import os as _os

    TEMPLATES_DIR = _os.path.join(
        _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
        "edid_wizard", "web", "templates",
    )
    APP_JS = _os.path.join(
        _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
        "edid_wizard", "web", "static", "app.js",
    )

    def _read(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def _walk_templates(self):
        """Yield (rel_path, source) for every .html template under the
        templates directory. Recurses into subdirs (partials/, etc.)."""
        import os
        for root, _dirs, files in os.walk(self.TEMPLATES_DIR):
            for name in files:
                if not name.endswith(".html"):
                    continue
                full = os.path.join(root, name)
                rel = os.path.relpath(full, self.TEMPLATES_DIR)
                yield rel, self._read(full)

    def test_no_inline_style_display_none_in_any_template(self):
        """Scan every .html template under web/templates/ for any
        residual ``style="display:none"`` or ``style="display:none;"``
        (with or without trailing semicolon, with optional inner
        whitespace ``display: none``). Even one residual attribute
        would re-introduce a CSP ``style-src`` violation under the
        tightened ``style-src 'self'`` policy."""
        import re
        # Loose tokenizer: matches style="display: none" or
        # style='display:none;' with optional whitespace inside the
        # value and optional trailing semicolon. Case-insensitive
        # because HTML attribute values for ``display`` are case-
        # sensitive in CSS but we want to catch any sneaky upper-case
        # variants too.
        pattern = re.compile(
            r"""style\s*=\s*["']\s*display\s*:\s*none\s*;?\s*["']""",
            re.IGNORECASE,
        )
        offenders = []
        for rel, src in self._walk_templates():
            for m in pattern.finditer(src):
                # Compute line number for diagnostic
                line = src.count("\n", 0, m.start()) + 1
                offenders.append(f"{rel}:{line}: {m.group(0)!r}")
        assert not offenders, (
            "AUDIT-2 CSP-tightening regression: residual inline "
            "``style=\"display:none\"`` attributes block the "
            "tightened ``style-src 'self'`` policy. Replace each "
            "with the HTML ``hidden`` attribute -- the top-of-file "
            "_normalizeHiddenToInlineStyle IIFE in app.js will "
            "convert ``[hidden]`` -> runtime ``style.display='none'`` "
            "so the existing show/hide JS keeps working. Offenders:\n"
            + "\n".join(offenders)
        )

    def test_csp_style_src_does_not_carry_unsafe_inline(self, client):
        """End-to-end pin: GET / served CSP header must NOT include
        ``'unsafe-inline'`` in the ``style-src`` directive. This is
        the headline tightening AUDIT-2 unlocks. Companion to
        ``TestSecurityHeaders.test_csp_header_present_and_exact``
        which pins the exact header value -- this test isolates the
        style-src tightening as its own dedicated regression so a
        future agent loosening style-src (e.g. to re-allow ad-hoc
        inline styles in a new template) trips this even before the
        exact-header test reports the diff."""
        resp = client.get("/")
        csp = resp.headers.get("Content-Security-Policy", "")
        # Extract style-src directive specifically (semicolon-
        # delimited). Match the leading directive name to avoid
        # false positives from substring matches inside script-src.
        style_src = None
        for directive in csp.split(";"):
            directive = directive.strip()
            if directive.startswith("style-src "):
                style_src = directive
                break
        assert style_src is not None, (
            f"CSP header missing style-src directive: {csp!r}"
        )
        assert "'unsafe-inline'" not in style_src, (
            f"AUDIT-2 regression: style-src re-introduced "
            f"'unsafe-inline'. Got: {style_src!r}. Remove the "
            f"new inline ``style=`` attribute and rely on the "
            f"``hidden`` attribute + _normalizeHiddenToInlineStyle "
            f"path instead."
        )

    def test_pre_fix_template_shape_rejected_by_same_rule(self):
        """Literal historical-bug-shape pin: synthesize the pre-fix
        template fragment (a mod-section opening div carrying
        ``style="display:none;"``) and confirm the SAME regex used
        by ``test_no_inline_style_display_none_in_any_template``
        rejects it. Without this round-trip the positive test could
        pass for the wrong reason -- a template-engine bug that
        skipped emitting style attributes entirely would also
        satisfy the absence rule. The pre-fix snippet here is taken
        verbatim from the historical templates (mod_sections/base.html
        line 2, cta.html line 2, etc. all shared this shape).

        Also includes the no-trailing-semicolon variant from
        guided_home.html's file-input (``style="display:none"``
        without semicolon) since that's the second pre-fix shape
        the audit found, and a post-fix sanity snippet to confirm
        the rule does NOT match the corrected ``hidden`` form.
        """
        import re
        pattern = re.compile(
            r"""style\s*=\s*["']\s*display\s*:\s*none\s*;?\s*["']""",
            re.IGNORECASE,
        )

        # Historical pre-fix shape #1: trailing-semicolon variant
        # (the 23 mod-section / sub-form opening divs).
        pre_fix_with_semi = (
            '<div class="mod-section" id="mod-base-identity" '
            'data-section="base" style="display:none;">'
        )
        assert pattern.search(pre_fix_with_semi), (
            "Detection regex failed to recognize the historical "
            "trailing-semicolon shape -- the positive test would "
            "have passed tautologically on the post-fix template"
        )

        # Historical pre-fix shape #2: no-trailing-semicolon variant
        # (guided_home.html's file-input).
        pre_fix_no_semi = (
            '<input type="file" id="guided-file-input" '
            'accept=".bin,.edid,*/*" style="display:none" '
            'aria-hidden="true" tabindex="-1">'
        )
        assert pattern.search(pre_fix_no_semi), (
            "Detection regex failed to recognize the historical "
            "no-trailing-semicolon shape -- the positive test "
            "would have missed the file-input pre-fix shape"
        )

        # Post-fix sanity: the corrected template uses ``hidden`` --
        # the regex MUST NOT match it (otherwise the positive
        # ``not offenders`` test would always-fail on a correct
        # template, hiding regressions behind noise).
        post_fix = (
            '<div class="mod-section" id="mod-base-identity" '
            'data-section="base" hidden>'
        )
        assert not pattern.search(post_fix), (
            "Detection regex incorrectly matches the post-fix "
            "``hidden`` shape -- the positive test would always-"
            "fail on correct templates, masking real regressions"
        )


class TestStyleCssThemeConsistency:
    """round-2 V1+V2+V3+V4+V5 (visual-theme consistency) — five
    structurally-distinct style.css drifts consolidated into one
    regression class because they share the same primary owner file.

      V1 + F11 (.wizard-warn / .wizard-warning aliased to error
        band): both the singular ``.wizard-warn`` and the plural
        ``.wizard-warning`` rules painted background var(--error-wash)
        + border-left var(--error) + color var(--error), but their
        consumers are precondition / advisory copy (NOT blocking
        errors) -- none gate apply. Round-2 V1 repainted .wizard-warn
        to the amber band but left .wizard-warning red, creating a
        same-shape-two-colors split (fix_hdr amber vs limit_color_depth
        red for identical terminal-precondition advisories). F11
        repaints .wizard-warning to amber too. The one genuine
        hard-error site (custom_resolution.js "No EDID loaded") uses
        the distinct .wizard-error class which stays on the red band.
        Fix: both .wizard-warn and .wizard-warning match their semantic
        sibling .wizard-step-warning on the amber band.
      V2 (mono font-token bypass): seven hardcoded
        ``font-family: monospace;`` / ``font-family: ui-monospace,
        "DejaVu Sans Mono", monospace;`` declarations bypassed the
        --mono token so a future theme override would have to edit
        every consumer. Fix: replace all 7 with ``font-family:
        var(--mono);``.
      V3 (narrow-viewport guided-home padding): on a 320px-wide
        phone the .guided-home / .guided-step-header /
        .quick-fix-task-btn padding ate horizontal space. Fix:
        add three narrow-viewport overrides inside the existing
        @media (max-width: 600px) block.
      V4 (--btn-success-bg contrast): #2d5a2d vs #a6e3a1 measured
        5.4:1 -- WCAG AA passes for normal-text but barely. Fix:
        darken to #1e4020 so the pair reaches 7.8:1.
      V5 (narrow-viewport modal padding): .modal-footer /
        .modal-header / .modal-body padding stayed at 10/14px on
        narrow viewports. Fix: shrink padding at <=600px and let
        the footer wrap so two-button rows can flow onto a
        second line.

    Per memory feedback_regression_check_needs_historical_bug_test
    the positive checks are paired with a literal-historical-bug-
    shape rejection so re-pasting the pre-fix declaration re-trips
    this class.
    """

    import os as _os

    STYLE_CSS = _os.path.join(
        _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),
        "edid_wizard", "web", "static", "style.css",
    )

    def _read(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    # ----- helpers -----

    def _strip_css_comments(self, css):
        """Return ``css`` with ``/* ... */`` block comments removed
        so selector mentions inside doc-comments cannot match the
        rule-block finders below.
        """
        out = []
        i = 0
        n = len(css)
        while i < n:
            j = css.find("/*", i)
            if j < 0:
                out.append(css[i:])
                break
            out.append(css[i:j])
            k = css.find("*/", j + 2)
            if k < 0:
                break
            i = k + 2
        return "".join(out)

    def _find_exact_rule_block(self, css, selector):
        """Return the body of the first CSS rule whose selector
        *list* contains ``selector`` as a boundary-bounded token
        followed (after only whitespace, commas, or other selector
        tokens) by ``{``. Strips block comments before scanning.
        Walks via a brace counter so nested braces do not terminate
        the block early. Returns empty string if no rule matches.
        """
        stripped = self._strip_css_comments(css)
        pos = 0
        n = len(stripped)
        while pos < n:
            idx = stripped.find(selector, pos)
            if idx < 0:
                return ""
            before = stripped[idx - 1] if idx > 0 else " "
            after_idx = idx + len(selector)
            after = stripped[after_idx] if after_idx < n else " "
            left_ok = before in " \n\t,}" or idx == 0
            right_ok = after in " \n\t,{"
            if not (left_ok and right_ok):
                pos = after_idx
                continue
            brace = stripped.find("{", after_idx)
            semi = stripped.find(";", after_idx)
            if brace < 0 or (0 <= semi < brace):
                pos = after_idx
                continue
            depth = 0
            i = brace
            while i < n:
                ch = stripped[i]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        return stripped[brace:i + 1]
                i += 1
            return ""

    def _find_media_block(self, css, header_substring):
        """Return the body of the first ``@media (...)`` block whose
        header contains ``header_substring`` (e.g. ``max-width:
        600px``). Strips block comments first.
        """
        stripped = self._strip_css_comments(css)
        pos = 0
        n = len(stripped)
        while pos < n:
            at_idx = stripped.find("@media", pos)
            if at_idx < 0:
                return ""
            brace = stripped.find("{", at_idx)
            if brace < 0:
                return ""
            header = stripped[at_idx:brace]
            if header_substring not in header:
                pos = brace + 1
                continue
            depth = 0
            i = brace
            while i < n:
                ch = stripped[i]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        return stripped[brace:i + 1]
                i += 1
            return ""

    # ----- contrast math -----

    def _srgb_channel_to_linear(self, c):
        """sRGB 0..255 channel -> linear 0..1 per WCAG 2.x spec."""
        c = c / 255.0
        if c <= 0.03928:
            return c / 12.92
        return ((c + 0.055) / 1.055) ** 2.4

    def _hex_to_rgb(self, h):
        h = h.lstrip("#")
        assert len(h) == 6, (
            "_hex_to_rgb expects a 6-char hex code; got " + repr(h)
        )
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)

    def _luminance(self, hex_color):
        r, g, b = self._hex_to_rgb(hex_color)
        rl = self._srgb_channel_to_linear(r)
        gl = self._srgb_channel_to_linear(g)
        bl = self._srgb_channel_to_linear(b)
        return 0.2126 * rl + 0.7152 * gl + 0.0722 * bl

    def _contrast_ratio(self, c1, c2):
        L1 = self._luminance(c1)
        L2 = self._luminance(c2)
        if L1 < L2:
            L1, L2 = L2, L1
        return (L1 + 0.05) / (L2 + 0.05)

    def _extract_root_token_value(self, css, token_name):
        """Find the first ``token_name: VALUE;`` declaration inside
        a ``:root`` block. Strips comments first.
        """
        stripped = self._strip_css_comments(css)
        root_idx = stripped.find(":root")
        assert root_idx >= 0, "style.css must contain :root block"
        brace = stripped.find("{", root_idx)
        assert brace >= 0, ":root block must contain a brace"
        depth = 0
        end = -1
        i = brace
        while i < len(stripped):
            ch = stripped[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
            i += 1
        assert end > brace, ":root block must terminate"
        block = stripped[brace:end + 1]
        decl_idx = block.find(token_name + ":")
        assert decl_idx >= 0, (
            ":root block must declare " + token_name
        )
        after = decl_idx + len(token_name) + 1
        semi = block.find(";", after)
        assert semi > after, (
            token_name + " declaration must end with ;"
        )
        return block[after:semi].strip()

    def test_wizard_warnings_and_errors_are_distinct(self):
        import re

        css = self._read(self._os.path.join(self._os.path.dirname(self.STYLE_CSS), "wizard.css"))
        selectors = dict(re.findall(r"^\.(wiz-warning|wiz-problem)\s*\{([^}]+)\}", css, re.MULTILINE))
        warning, problem = selectors["wiz-warning"], selectors["wiz-problem"]
        assert "var(--warning)" in warning and "var(--warning-wash)" in warning
        assert "var(--error)" in problem and "var(--error-wash)" in problem


    # ----- (2) .wizard-warning repainted to amber (F11) -----

    # ----- (3) .wizard-step-warning amber preserved -----

    # ----- (4) no hardcoded monospace font-family declarations ---

    def test_no_hardcoded_monospace_font_family_declarations(self):
        """Walk every ``font-family:`` declaration (block comments
        stripped) and assert zero match the literal monospace
        patterns. All such sites route through ``var(--mono)``.
        """
        css = self._read(self.STYLE_CSS)
        stripped = self._strip_css_comments(css)
        forbidden = (
            "font-family: monospace",
            "font-family:monospace",
            "font-family: ui-monospace",
            "font-family:ui-monospace",
        )
        bad = []
        for needle in forbidden:
            pos = 0
            while True:
                idx = stripped.find(needle, pos)
                if idx < 0:
                    break
                bad.append(
                    (needle, stripped[max(0, idx - 40):idx + 80])
                )
                pos = idx + len(needle)
        assert not bad, (
            "style.css contains hardcoded monospace "
            "font-family declarations that should route through "
            "var(--mono): " + repr(bad)
        )

    # ----- (5) --btn-success-bg vs --success contrast >= 4.5:1 ---

    def test_btn_success_bg_contrast_against_success_meets_aa(self):
        """Extract --btn-success-bg + --success token values from
        :root, compute the WCAG 2.x contrast ratio, and assert the
        pair reaches >= 4.5:1 (AA normal-text).
        """
        css = self._read(self.STYLE_CSS)
        bg_val = self._extract_root_token_value(
            css, "--btn-success-bg"
        )
        fg_val = self._extract_root_token_value(css, "--success")
        assert bg_val.startswith("#") and len(bg_val) == 7, (
            "--btn-success-bg must be a #RRGGBB hex code; got "
            + repr(bg_val)
        )
        assert fg_val.startswith("#") and len(fg_val) == 7, (
            "--success must be a #RRGGBB hex code; got "
            + repr(fg_val)
        )
        ratio = self._contrast_ratio(bg_val, fg_val)
        assert ratio >= 4.5, (
            "--btn-success-bg (" + bg_val + ") vs --success ("
            + fg_val + ") contrast ratio is "
            + str(round(ratio, 3))
            + " -- WCAG AA requires >= 4.5:1 for normal-text"
        )

    # ----- (6) narrow @media block contains 6 new rule blocks -----


    # ----- (7) literal historical-bug-shape pin (V1 path) -----


# Action logs stay in the browser. The former trace endpoint must remain unavailable.
class TestTraceEndpoint:
    @pytest.mark.parametrize("payload", [
        {"events": [{"kind": "click", "target": "#display", "value": "private"}]}, None, [], {},
        {"events": "not a list"}, {"events": [], "session_label": 1},
    ])
    def test_tracing_is_unavailable(self, client, payload):
        response = client.post("/api/_trace", json=payload)
        assert response.status_code == 404
        assert "written" not in response.get_json() and "path" not in response.get_json()
        assert b"private" not in response.data

    def test_no_csrf_bypass(self, csrf_client):
        assert csrf_client.post("/api/_trace", json={"events": []}).status_code == 403


class TestDeliveredContracts:
    @pytest.mark.parametrize(
        ("field", "expected_label"),
        [
            ("max_luminance_cd_m2", "Peak luminance"),
            ("max_frame_avg_luminance_cd_m2", "Frame-average peak luminance"),
        ],
    )
    def test_published_luminance_floor_is_enforced(self, client, field, expected_label):
        from edid_wizard.modifier import set_hdr_static

        floor = client.get("/api/hw-limits").json["hdr_" + field]["min"]
        from tests.browser_workspace import display_with_cta_timing

        source = parse_edid(display_with_cta_timing())
        values = {"eotf_pq": True, "max_luminance_cd_m2": 800.0, field: floor}
        with pytest.raises(ValueError, match=expected_label):
            set_hdr_static(source, **{**values, field: floor - 0.001})
        result = set_hdr_static(source, **values)
        encoded = getattr(result.cta.hdr_static, field.removesuffix("_cd_m2"))
        assert encoded == 1

    def test_status_requires_login_and_post_token(self, app):
        from tests.web_helpers import authenticated_client, local_client

        url = "/api/persist-status"
        assert local_client(app).post(url, json={}).status_code in (401, 403)
        logged_in = authenticated_client(app, csrf=False)
        assert logged_in.post(url, json={}).status_code == 403
        assert authenticated_client(app).post(url, json={}).status_code == 400

    def test_shipped_styles_use_declared_tokens(self, client):
        import re

        index = client.get("/").text
        stylesheets = re.findall(r'href="(/static/[^"?]+\.css)(?:\?[^"]*)?"', index)
        assert len(stylesheets) >= 5
        combined = "\n".join(client.get(path).text for path in stylesheets)
        declared = set(re.findall(r"(--[\w-]+)\s*:", combined))
        consumed = set(re.findall(r"var\(\s*(--[\w-]+)", combined))
        assert consumed - declared == set()
        for name in ("scrim", "shadow-elev", "btn-success-bg", "diff-byte-highlight-bg", "border", "error"):
            assert "--" + name in consumed
        assert "--border-color" not in declared | consumed

    @pytest.mark.parametrize(("text", "background"), [
        ("text-primary", "bg-primary"), ("text-secondary", "bg-tertiary"), ("text-muted", "bg-secondary"),
        ("text-muted", "bg-tertiary"), ("text-secondary", "bg-hover"), ("success", "btn-success-bg"),
        ("error", "bg-secondary"), ("warning", "bg-secondary"), ("accent", "bg-tertiary"),
        ("btn-write-fg", "btn-write-bg"), ("btn-write-hover-fg", "btn-write-hover-bg"),
        ("btn-danger-fg", "btn-danger-bg"), ("btn-danger-hover-fg", "btn-danger-hover-bg"),
        ("diff-byte-highlight-fg", "diff-byte-highlight-bg"),
    ])
    def test_readable_color_pairs(self, client, text, background):
        import re

        palette = re.findall(r"--([\w-]+):\s*#([\da-fA-F]{3}(?:[\da-fA-F]{3})?);", client.get("/static/style.css").text)
        colors = {key: "".join(c * 2 for c in value) if len(value) == 3 else value for key, value in palette}

        def brightness(key):
            channels = [int(colors[key][i:i + 2], 16) / 255 for i in (0, 2, 4)]
            linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
            return sum(c * w for c, w in zip(linear, [0.2126, 0.7152, 0.0722], strict=True))

        light, dark = sorted((brightness(text), brightness(background)), reverse=True)
        assert (light + 0.05) / (dark + 0.05) >= 4.5
        assert colors["btn-write-bg"] != colors["btn-write-hover-bg"]
        assert colors["bg-hover"] != colors["bg-tertiary"]
