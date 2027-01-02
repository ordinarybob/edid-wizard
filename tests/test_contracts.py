"""Contract tests verifying API boundaries between modules (M7)."""

import dataclasses
from io import BytesIO

import pytest

import edid_wizard.modifier as mod
from edid_wizard.cli import build_parser
from edid_wizard.parser.cta import resolve_vic
from edid_wizard.parser.models import (
    BaseBlock,
    CtaBlock,
    DetailedTiming,
    DisplayIdBlock,
    DisplayIdProductIdentity,
    DisplayIdTiming,
    DisplayRangeLimits,
    EdidData,
    HdmiVsdb,
    HfVsdb,
    StandardTiming,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_valid_edid() -> bytes:
    """Build a minimal valid 128-byte EDID."""
    ba = bytearray(128)
    ba[0:8] = [0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00]
    ba[8:10] = [0x22, 0xF0]  # manufacturer "HWP"
    ba[18] = 0x01  # EDID version 1
    ba[19] = 0x03  # EDID revision 3
    ba[127] = (256 - sum(ba[:127]) % 256) % 256
    return bytes(ba)


def _make_valid_edid_with_cta() -> bytes:
    """Build 256-byte EDID with base + CTA block."""
    from edid_wizard.modifier import insert_cta_block, serialize
    from edid_wizard.parser import parse_edid

    edid = parse_edid(_make_valid_edid())
    edid = insert_cta_block(edid)
    return serialize(edid)


# ===========================================================================
# 1. Parser dataclass schema tests
# ===========================================================================

class TestEdidDataFields:
    def test_edid_data_fields(self):
        fields = {f.name for f in dataclasses.fields(EdidData)}
        assert fields == {
            "raw", "base", "cta", "displayid", "extra_blocks", "parse_warnings",
            "extensions", "cta_index", "displayid_index", "cta_collection_index",
        }

    def test_base_block_critical_fields(self):
        fields = {f.name for f in dataclasses.fields(BaseBlock)}
        expected = {
            "raw", "manufacturer_id", "model_code", "serial_number",
            "extension_count", "checksum", "detailed_timings",
            "monitor_name", "monitor_serial", "display_range_limits",
            "other_descriptors", "edid_version", "edid_revision",
            "features", "established_timings", "standard_timings",
            "chromaticity", "descriptors", "additional_standard_timings",
            "established_timings_iii", "cvt_timings", "parse_warnings",
        }
        for field in expected:
            assert field in fields, f"Missing field: {field}"

    def test_cta_block_critical_fields(self):
        fields = {f.name for f in dataclasses.fields(CtaBlock)}
        expected = {
            "raw", "revision", "hdmi_vsdb", "hf_vsdb",
            "video_data_block", "audio_data_block",
            "speaker_allocation", "video_capability",
            "hdr_static", "colorimetry", "detailed_timings",
            "parse_warnings",
        }
        for field in expected:
            assert field in fields, f"Missing field: {field}"

    def test_detailed_timing_fields(self):
        fields = {f.name for f in dataclasses.fields(DetailedTiming)}
        expected = {
            "pixel_clock_khz", "h_active", "h_blanking",
            "v_active", "v_blanking", "h_front_porch", "h_sync_width",
            "v_front_porch", "v_sync_width", "h_image_size_mm",
            "v_image_size_mm", "h_sync_positive", "v_sync_positive",
            "interlaced", "h_border", "v_border", "sync_type", "stereo_mode",
            "serrated", "sync_on_green",
        }
        assert fields == expected

    def test_hf_vsdb_critical_fields(self):
        fields = {f.name for f in dataclasses.fields(HfVsdb)}
        expected = {
            "raw_payload", "version", "max_tmds_character_rate_mhz",
            "max_frl_rate", "vrr_min_hz", "vrr_max_hz", "vrr_enabled",
            "dsc_1p2", "scdc_present", "allm", "fapa",
            "dsc_max_slices", "dsc_max_chunk_bytes", "dsc_frl_rate",
        }
        for field in expected:
            assert field in fields, f"Missing field: {field}"

    def test_hdmi_vsdb_critical_fields(self):
        fields = {f.name for f in dataclasses.fields(HdmiVsdb)}
        expected = {
            "raw_payload", "max_tmds_clock_mhz", "source_physical_address",
            "dc_30bit", "dc_36bit", "dc_48bit", "dc_y444",
        }
        for field in expected:
            assert field in fields, f"Missing field: {field}"

    def test_standard_timing_fields(self):
        fields = {f.name for f in dataclasses.fields(StandardTiming)}
        assert fields == {"h_active", "aspect_ratio", "refresh_rate", "offset"}
        assert StandardTiming.__match_args__ == ("h_active", "aspect_ratio", "refresh_rate")
        timing = StandardTiming(1280, "16:9", 60)
        assert timing.offset is None
        placed = dataclasses.replace(timing, offset=44)
        assert placed.offset == 44 and placed == timing and repr(placed) == repr(timing)

    def test_display_range_limits_fields(self):
        fields = {f.name for f in dataclasses.fields(DisplayRangeLimits)}
        assert fields == {
            "min_v_rate_hz", "max_v_rate_hz", "min_h_rate_khz",
            "max_h_rate_khz", "max_pixel_clock_mhz", "timing_support", "formula_data",
        }

    def test_displayid_timing_fields(self):
        fields = {f.name for f in dataclasses.fields(DisplayIdTiming)}
        expected = {
            "pixel_clock_khz", "h_active", "h_blank",
            "h_front_porch", "h_sync_width", "h_sync_positive",
            "v_active", "v_blank", "v_front_porch", "v_sync_width",
            "v_sync_positive", "interlaced", "preferred", "timing_type",
            "aspect_code", "stereo", "ycbcr420", "dsc_passthrough", "revision",
            "record_index", "slot", "offset", "extra",
        }
        assert fields == expected

    def test_displayid_block_critical_fields(self):
        fields = {f.name for f in dataclasses.fields(DisplayIdBlock)}
        expected = {
            "version_major", "version_minor", "length", "product_type",
            "extension_count", "data_blocks", "timings", "raw",
            "product_identity",
        }
        for field in expected:
            assert field in fields, f"Missing field: {field}"

    def test_displayid_product_identity_fields(self):
        fields = {f.name for f in dataclasses.fields(DisplayIdProductIdentity)}
        assert fields == {
            "manufacturer", "product_code", "serial_number",
            "model_year", "model_string", "week",
        }


# ===========================================================================
# 2. resolve_vic boundary tests
# ===========================================================================

class TestResolveVic:
    def test_resolve_vic_valid(self):
        r = resolve_vic(16)  # 1080p60
        assert r is not None
        assert r.width == 1920
        assert r.height == 1080

    def test_resolve_vic_zero(self):
        assert resolve_vic(0) is None

    def test_resolve_vic_negative(self):
        assert resolve_vic(-1) is None

    def test_resolve_vic_too_large(self):
        assert resolve_vic(999) is None

    def test_resolve_vic_all_defined_return_resolution(self):
        """Every defined VIC must return a VicResolution with positive dimensions."""
        for vic in range(1, 256):
            r = resolve_vic(vic)
            if r is not None:
                assert r.width > 0, f"VIC {vic} width <= 0"
                assert r.height > 0, f"VIC {vic} height <= 0"
                assert r.refresh_hz > 0, f"VIC {vic} refresh_hz <= 0"

    def test_resolve_vic_common_modes(self):
        """Spot-check common VIC codes."""
        # VIC 1 = 640x480@60
        r = resolve_vic(1)
        assert r is not None
        assert r.width == 640 and r.height == 480

        # VIC 4 = 1280x720@60
        r = resolve_vic(4)
        assert r is not None
        assert r.width == 1280 and r.height == 720

        # VIC 97 = 3840x2160@60
        r = resolve_vic(97)
        assert r is not None
        assert r.width == 3840 and r.height == 2160


# ===========================================================================
# 3. Modifier re-export completeness
# ===========================================================================

class TestModifierExports:
    """Behavioral export check pivoted to MODIFIER_REGISTRY (W3).

    Pre-W3 this maintained a hand-curated EXPECTED_FUNCTIONS list parallel to
    cmd_modify / _apply_modification, which is exactly the duplication the
    dispatch module collapsed.  The behavioral pin now asserts that
    (a) the registry is non-empty, and (b) every registered setter still
    resolves on the modifier package — the property callers actually rely
    on when wiring a CLI flag or web mod_type.
    """

    def test_registry_non_empty(self):
        from edid_wizard.modifier.dispatch import MODIFIER_REGISTRY
        assert len(MODIFIER_REGISTRY) > 0

    def test_registry_setters_resolve_on_modifier_package(self):
        from edid_wizard.modifier.dispatch import MODIFIER_REGISTRY
        for name, spec in MODIFIER_REGISTRY.items():
            assert callable(spec.setter_fn), (
                f"{name}: setter_fn is not callable"
            )
            # The dispatch keys match historical web mod_type / CLI naming;
            # for the ``set_*`` / ``add_*`` / ``remove_*`` family the setter
            # must also be re-exported on the modifier package root so
            # external callers (tests, plugins) keep working.
            assert hasattr(mod, spec.setter_fn.__name__), (
                f"{name}: setter {spec.setter_fn.__name__} not re-exported"
            )

    def test_insert_cta_block_still_exported(self):
        """insert_cta_block is the only zero-param op kept outside the registry."""
        assert hasattr(mod, "insert_cta_block")
        assert callable(mod.insert_cta_block)

    def test_serialize_still_exported(self):
        """serialize is the round-trip primitive every caller needs."""
        assert hasattr(mod, "serialize")
        assert callable(mod.serialize)

    def test_validate_frl_rate_still_exported(self):
        """validate_frl_rate is a public guard used outside the dispatch path."""
        assert hasattr(mod, "validate_frl_rate")
        assert callable(mod.validate_frl_rate)

    def test_recalculate_checksum_exported(self):
        """recalculate_checksum is a key internal utility that must remain accessible."""
        assert hasattr(mod, "recalculate_checksum")
        assert callable(mod.recalculate_checksum)

    def test_probe_modifier_catalog_enums_and_error_labels(self):
        """Probing modifiers expose Literal enum choices in catalog and formatted error labels (B2.17)."""
        from edid_wizard.editor import editor_catalog
        from edid_wizard.modifier.dispatch import MODIFIER_REGISTRY

        operations = editor_catalog()["operations"]

        unlock_bpc = operations["unlock_color_depth"]["params"]["target_bpc"]
        assert unlock_bpc["type"] == "enum"
        assert unlock_bpc["choices"] == [8, 10, 12]

        vendor_kind = operations["remove_hdr_vendor_block"]["params"]["kind"]
        assert vendor_kind["type"] == "enum"
        assert vendor_kind["choices"] == ["dolby_vision", "hdr10_plus"]

        assert MODIFIER_REGISTRY["force_rgb_444"].error_label == "Force RGB 4:4:4"


# ===========================================================================
# 4. Web API response format contracts
# ===========================================================================

@pytest.fixture
def client():
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client
    app = create_app()
    app.config["TESTING"] = True
    with authenticated_client(app) as c:
        yield c


class TestWebApiParseContract:
    def test_parse_response_shape(self, client):
        """POST /api/parse with valid EDID returns expected keys."""
        edid = _make_valid_edid()
        data = {"file": (BytesIO(edid), "test.bin")}
        resp = client.post("/api/parse", data=data, content_type="multipart/form-data")
        assert resp.status_code == 200
        j = resp.get_json()
        assert "parsed" in j
        assert "hex_dump" in j
        assert "warnings" in j
        assert "size_bytes" in j
        assert "block_count" in j
        assert "field_byte_ranges" in j

    def test_parse_no_file_returns_400(self, client):
        """POST /api/parse without a file returns 400."""
        resp = client.post("/api/parse", content_type="multipart/form-data")
        assert resp.status_code == 400
        assert "error" in resp.get_json()

    def test_parse_empty_file_returns_400(self, client):
        """POST /api/parse with empty file returns 400."""
        data = {"file": (BytesIO(b""), "empty.bin")}
        resp = client.post("/api/parse", data=data, content_type="multipart/form-data")
        assert resp.status_code == 400


class TestWebApiModifyContract:
    def test_modify_response_shape(self, client):
        """POST /api/modify returns expected keys on success."""
        edid = _make_valid_edid_with_cta()
        resp = client.post("/api/modify", json={
            "edid_hex": edid.hex(),
            "modifications": [{"type": "set_manufacturer_id", "params": {"manufacturer_id": "SAM"}}],
        })
        assert resp.status_code == 200
        j = resp.get_json()
        assert "parsed" in j
        assert "edid_hex" in j
        assert "applied" in j

    def test_modify_unknown_type_rejected(self, client):
        """Unknown modification type returns 400."""
        edid = _make_valid_edid()
        resp = client.post("/api/modify", json={
            "edid_hex": edid.hex(),
            "modifications": [{"type": "hack_the_planet", "params": {}}],
        })
        assert resp.status_code == 400
        assert "Unknown" in resp.get_json()["error"]

    def test_modify_no_json_returns_400(self, client):
        """POST /api/modify without JSON returns 400."""
        resp = client.post("/api/modify", data="not json", content_type="text/plain")
        assert resp.status_code == 400

    def test_modify_missing_edid_hex_returns_400(self, client):
        """POST /api/modify without edid_hex returns 400."""
        resp = client.post("/api/modify", json={"modifications": []})
        assert resp.status_code == 400


class TestWebApiDiffContract:
    def test_diff_response_shape(self, client):
        """POST /api/diff returns expected keys."""
        edid = _make_valid_edid()
        resp = client.post("/api/diff", json={
            "original_hex": edid.hex(),
            "modified_hex": edid.hex(),
        })
        assert resp.status_code == 200
        j = resp.get_json()
        assert "field_diffs" in j
        assert "byte_changes" in j
        assert "total_field_changes" in j
        assert "total_byte_changes" in j

    def test_diff_identical_no_changes(self, client):
        """Diffing identical EDIDs returns zero changes."""
        edid = _make_valid_edid()
        resp = client.post("/api/diff", json={
            "original_hex": edid.hex(),
            "modified_hex": edid.hex(),
        })
        assert resp.status_code == 200
        j = resp.get_json()
        assert j["total_byte_changes"] == 0

    def test_diff_missing_hex_returns_400(self, client):
        """POST /api/diff without both hex strings returns 400."""
        resp = client.post("/api/diff", json={"original_hex": "aa"})
        assert resp.status_code == 400


# ===========================================================================
# 5. CLI subcommand existence contract
# ===========================================================================

class TestCliSubcommandContract:
    def test_all_subcommands_registered(self):
        p = build_parser()
        subparsers_actions = [
            a for a in p._subparsers._actions if hasattr(a, "_parser_class")
        ]
        subcommand_names = set()
        for action in subparsers_actions:
            subcommand_names.update(action.choices.keys())

        # Filter out private/hidden subcommands (underscore prefix
        # convention — e.g. W8.B's `_grace-confirm` boot-TTY helper).
        public = {n for n in subcommand_names if not n.startswith("_")}

        expected = {
            "inspect", "modify", "read", "write", "write-group", "restore", "list",
            "read-all", "status", "signal", "diagnose", "diff", "validate", "gui", "catalog",
            "convert", "repair", "rehearse-recovery", "backups", "list-backups",
            "override-status", "clear-override", "restore-override", "reprobe",
            "persist", "persist-group", "unpersist", "unpersist-group", "reset-all", "persist-status",
            "export-model", "persist-model", "unpersist-model", "retry-service-reload", "verify",
            "confirm",  # W8.F: confirm a pending --grace persist
            "grace-revert",  # R-S25-1: backend-routed grace revert (replaces POSIX script)
            "install-polkit", "uninstall-polkit",
        }
        assert expected == public

    def test_inspect_has_format_option(self):
        """inspect subcommand accepts --format flag."""
        p = build_parser()
        args = p.parse_args(["inspect", "test.bin", "--format", "json"])
        assert args.format == "json"

    def test_persist_subcommand_accepts_method(self):
        """persist subcommand accepts --method flag."""
        p = build_parser()
        args = p.parse_args([
            "persist", "card0-HDMI-A-1", "test.bin", "--method", "firmware",
        ])
        assert args.method == "firmware"
        assert args.connector == "card0-HDMI-A-1"
        assert args.edid_file == "test.bin"
