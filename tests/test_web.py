"""Tests for the EDID Wizard web UI (Flask app)."""

from __future__ import annotations

import io
import json
import os

import pytest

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
    """Flask test client."""
    return app.test_client()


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


class TestConnectorsEndpoint:
    def test_connectors_returns_json(self, client, monkeypatch):
        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: ["card0-HDMI-A-1", "card0-DP-1"],
        )
        resp = client.get("/api/connectors")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["connectors"] == ["card0-HDMI-A-1", "card0-DP-1"]

    def test_connectors_empty(self, client, monkeypatch):
        monkeypatch.setattr(
            "edid_wizard.web.app.list_drm_connectors",
            lambda: [],
        )
        resp = client.get("/api/connectors")
        data = resp.get_json()
        assert data["connectors"] == []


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


class TestHexDump:
    def test_hex_dump_structure(self, lg_g4):
        from edid_wizard.web.app import _hex_dump

        lines = _hex_dump(lg_g4.raw)
        assert len(lines) > 0
        assert lines[0]["offset"] == "0000"
        assert len(lines[0]["hex"].split()) <= 16

    def test_hex_dump_empty(self):
        from edid_wizard.web.app import _hex_dump

        lines = _hex_dump(b"")
        assert lines == []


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
        assert "edid_hex" in resp.get_json()["error"].lower()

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


# ---------------------------------------------------------------------------
# Export endpoint tests
# ---------------------------------------------------------------------------


class TestExportEndpoint:
    def test_export_returns_binary(self, client, lg_g4_hex, lg_g4_raw):
        resp = client.post(
            "/api/export",
            data=json.dumps({"edid_hex": lg_g4_hex}),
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


class TestTooltipsInHtml:
    def test_html_has_tooltips(self, client):
        """Verify that the HTML contains title attributes on modification controls."""
        resp = client.get("/")
        html = resp.data.decode("utf-8")

        # Check for specific tooltip texts
        tooltip_phrases = [
            "3-letter manufacturer code",
            "16-bit product code",
            "Human-readable monitor name",
            "Physical screen width",
            "Display gamma value",
            "Minimum vertical refresh rate",
            "Maximum pixel clock",
            "Fixed Rate Link maximum lane rate",
            "Variable Refresh Rate minimum frequency",
            "Auto Low Latency Mode",
            "Fixed Audio Packet Alignment",
            "Display Stream Compression",
            "HDMI Source Physical Address",
            "30-bit",
            "Deep Color YCbCr",
            "Maximum TMDS clock rate",
            "Graphics content type",
            "Front Left and Front Right speakers",
            "Low Frequency Effects speaker",
            "Front Center speaker",
            "SDR (Standard Dynamic Range)",
            "PQ (Perceptual Quantizer)",
            "HLG (Hybrid Log-Gamma)",
            "BT.2020 RGB colorimetry",
            "DCI-P3 colorimetry",
            "RGB Quantization Selectable",
        ]
        for phrase in tooltip_phrases:
            assert phrase in html, f"Missing tooltip: {phrase!r}"

    def test_title_attribute_count(self, client):
        """Verify that a reasonable number of title attributes exist."""
        resp = client.get("/")
        html = resp.data.decode("utf-8")
        title_count = html.count('title="')
        # We expect at least 50 title attributes across all controls
        assert title_count >= 50, f"Only {title_count} title attributes found"


# ---------------------------------------------------------------------------
# Compute diff helper tests
# ---------------------------------------------------------------------------


class TestComputeDiff:
    def test_identical_dicts(self):
        from edid_wizard.web.app import _compute_diff

        d = {"a": 1, "b": "hello"}
        result = _compute_diff(d, d)
        assert result == []

    def test_changed_value(self):
        from edid_wizard.web.app import _compute_diff

        orig = {"a": 1, "b": "hello"}
        mod = {"a": 2, "b": "hello"}
        result = _compute_diff(orig, mod)
        assert len(result) == 1
        assert result[0]["field"] == "a"
        assert result[0]["original"] == 1
        assert result[0]["modified"] == 2

    def test_nested_diff(self):
        from edid_wizard.web.app import _compute_diff

        orig = {"outer": {"inner": 1}}
        mod = {"outer": {"inner": 2}}
        result = _compute_diff(orig, mod)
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
