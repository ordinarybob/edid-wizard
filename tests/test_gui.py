"""Tests for edid_wizard.gui — pure helper functions and basic smoke tests.

All tests work without a display server by testing the pure data-formatting
functions extracted from the GUI module.
"""


from edid_wizard import modifier
from edid_wizard.gui import (
    compute_diff,
    format_all_fields,
    format_audio_block,
    format_base_block,
    format_base_dtds,
    format_base_features,
    format_colorimetry,
    format_cta_block,
    format_displayid,
    format_hdmi_vsdb,
    format_hdr,
    format_hex_dump,
    format_hf_vsdb,
    format_speaker_allocation,
    format_video_modes,
    format_warnings,
    launch_gui,
    validate_modification_params,
)

# ---------------------------------------------------------------------------
# Smoke test: launch_gui is callable (no longer raises NotImplementedError)
# ---------------------------------------------------------------------------

class TestLaunchGui:
    def test_launch_gui_is_callable(self):
        """launch_gui should be a callable function, not a stub."""
        assert callable(launch_gui)

    def test_launch_gui_does_not_raise_not_implemented(self):
        """launch_gui must not raise NotImplementedError (the old stub)."""
        # We can't actually call it (no display server), but we can verify
        # it doesn't *immediately* raise NotImplementedError by inspecting it.
        import inspect
        source = inspect.getsource(launch_gui)
        assert "NotImplementedError" not in source


# ---------------------------------------------------------------------------
# format_base_block
# ---------------------------------------------------------------------------

class TestFormatBaseBlock:
    def test_returns_dict(self, lg_g4):
        result = format_base_block(lg_g4)
        assert isinstance(result, dict)

    def test_has_manufacturer_id(self, lg_g4):
        result = format_base_block(lg_g4)
        assert "Manufacturer ID" in result
        assert result["Manufacturer ID"] == lg_g4.base.manufacturer_id

    def test_has_model_code(self, lg_g4):
        result = format_base_block(lg_g4)
        assert "Model Code" in result
        assert str(lg_g4.base.model_code) in result["Model Code"]

    def test_has_edid_version(self, lg_g4):
        result = format_base_block(lg_g4)
        assert "EDID Version" in result
        expected = f"{lg_g4.base.edid_version}.{lg_g4.base.edid_revision}"
        assert result["EDID Version"] == expected

    def test_has_extension_count(self, lg_g4):
        result = format_base_block(lg_g4)
        assert "Extension Count" in result
        assert result["Extension Count"] == str(lg_g4.base.extension_count)

    def test_has_checksum(self, lg_g4):
        result = format_base_block(lg_g4)
        assert "Checksum" in result


# ---------------------------------------------------------------------------
# format_cta_block
# ---------------------------------------------------------------------------

class TestFormatCtaBlock:
    def test_returns_dict_with_revision(self, lg_g4):
        result = format_cta_block(lg_g4)
        assert "CTA Revision" in result
        assert result["CTA Revision"] == str(lg_g4.cta.revision)

    def test_empty_when_no_cta(self, lg_g4_raw):
        """With only the base block, format_cta_block returns empty dict."""
        from edid_wizard.parser import EdidData, parse_edid
        # Build a minimal EdidData with no CTA
        parse_edid(lg_g4_raw[:128] + lg_g4_raw[:128])
        # The second block won't parse as CTA if it's a base block header
        # Instead, just construct one manually
        edid_no_cta = EdidData(
            raw=lg_g4_raw[:128],
            base=parse_edid(lg_g4_raw).base,
            cta=None,
            extra_blocks=[],
            parse_warnings=[],
        )
        assert format_cta_block(edid_no_cta) == {}


# ---------------------------------------------------------------------------
# format_hf_vsdb
# ---------------------------------------------------------------------------

class TestFormatHfVsdb:
    def test_returns_frl_rate(self, lg_g4):
        result = format_hf_vsdb(lg_g4)
        assert "Max FRL Rate" in result

    def test_returns_vrr_fields(self, lg_g4):
        result = format_hf_vsdb(lg_g4)
        assert "VRR Min (Hz)" in result
        assert "VRR Max (Hz)" in result

    def test_returns_dsc(self, lg_g4):
        result = format_hf_vsdb(lg_g4)
        assert "DSC 1.2" in result

    def test_returns_tmds(self, lg_g4):
        result = format_hf_vsdb(lg_g4)
        assert "Max TMDS Char Rate (MHz)" in result

    def test_returns_scdc(self, lg_g4):
        result = format_hf_vsdb(lg_g4)
        assert "SCDC Present" in result

    def test_empty_when_no_hf_vsdb(self):
        from edid_wizard.parser import BaseBlock, CtaBlock, EdidData
        edid = EdidData(
            raw=b"\x00" * 128,
            base=BaseBlock(
                raw=b"\x00" * 128,
                manufacturer_id="TST",
                model_code=0,
                serial_number=0,
                edid_version=1,
                edid_revision=4,
                extension_count=0,
                checksum=0,
            ),
            cta=CtaBlock(raw=b"\x00" * 128, revision=3, hf_vsdb=None),
            extra_blocks=[],
            parse_warnings=[],
        )
        assert format_hf_vsdb(edid) == {}


# ---------------------------------------------------------------------------
# format_hdmi_vsdb
# ---------------------------------------------------------------------------

class TestFormatHdmiVsdb:
    def test_returns_max_tmds_clock(self, lg_g4):
        result = format_hdmi_vsdb(lg_g4)
        assert "HDMI Max TMDS Clock (MHz)" in result

    def test_empty_when_no_hdmi_vsdb(self):
        from edid_wizard.parser import BaseBlock, EdidData
        edid = EdidData(
            raw=b"\x00" * 128,
            base=BaseBlock(
                raw=b"\x00" * 128,
                manufacturer_id="TST",
                model_code=0,
                serial_number=0,
                edid_version=1,
                edid_revision=4,
                extension_count=0,
                checksum=0,
            ),
            cta=None,
            extra_blocks=[],
            parse_warnings=[],
        )
        assert format_hdmi_vsdb(edid) == {}


# ---------------------------------------------------------------------------
# format_warnings
# ---------------------------------------------------------------------------

class TestFormatWarnings:
    def test_returns_list(self, lg_g4):
        result = format_warnings(lg_g4)
        assert isinstance(result, list)

    def test_items_are_strings(self, lg_g4):
        for w in format_warnings(lg_g4):
            assert isinstance(w, str)


# ---------------------------------------------------------------------------
# format_all_fields
# ---------------------------------------------------------------------------

class TestFormatAllFields:
    def test_returns_list_of_tuples(self, lg_g4):
        result = format_all_fields(lg_g4)
        assert isinstance(result, list)
        for item in result:
            assert isinstance(item, tuple)
            assert len(item) == 2

    def test_includes_base_block_fields(self, lg_g4):
        labels = [label for label, _ in format_all_fields(lg_g4)]
        assert "Manufacturer ID" in labels
        assert "EDID Version" in labels

    def test_includes_hf_vsdb_fields(self, lg_g4):
        labels = [label for label, _ in format_all_fields(lg_g4)]
        assert "Max FRL Rate" in labels


# ---------------------------------------------------------------------------
# compute_diff
# ---------------------------------------------------------------------------

class TestComputeDiff:
    def test_no_diff_same_edid(self, lg_g4):
        changes = compute_diff(lg_g4, lg_g4)
        assert changes == []

    def test_detects_frl_change(self, lg_g4):
        original_frl = lg_g4.cta.hf_vsdb.max_frl_rate
        new_rate = (original_frl + 1) if original_frl < 6 else (original_frl - 1)
        modified = modifier.set_max_frl_rate(lg_g4, new_rate)
        changes = compute_diff(lg_g4, modified)
        fields_changed = [field for field, _, _ in changes]
        assert "Max FRL Rate" in fields_changed

    def test_diff_returns_old_and_new(self, lg_g4):
        modified = modifier.set_vrr_range(lg_g4, 24, 120)
        changes = compute_diff(lg_g4, modified)
        for _field, old_val, new_val in changes:
            assert isinstance(old_val, str)
            assert isinstance(new_val, str)


# ---------------------------------------------------------------------------
# validate_modification_params
# ---------------------------------------------------------------------------

class TestValidateModificationParams:
    def test_valid_params_no_errors(self):
        errors = validate_modification_params(
            frl_rate=3, vrr_min=24, vrr_max=120, tmds_rate=600
        )
        assert errors == []

    def test_frl_too_high(self):
        errors = validate_modification_params(
            frl_rate=7, vrr_min=0, vrr_max=0, tmds_rate=0
        )
        assert any("FRL" in e for e in errors)

    def test_frl_negative(self):
        errors = validate_modification_params(
            frl_rate=-1, vrr_min=0, vrr_max=0, tmds_rate=0
        )
        assert any("FRL" in e for e in errors)

    def test_vrr_min_too_high(self):
        errors = validate_modification_params(
            frl_rate=0, vrr_min=64, vrr_max=120, tmds_rate=0
        )
        assert any("VRR min" in e for e in errors)

    def test_vrr_max_too_high(self):
        errors = validate_modification_params(
            frl_rate=0, vrr_min=0, vrr_max=1024, tmds_rate=0
        )
        assert any("VRR max" in e for e in errors)

    def test_vrr_min_exceeds_max(self):
        errors = validate_modification_params(
            frl_rate=0, vrr_min=60, vrr_max=30, tmds_rate=0
        )
        assert any("must not exceed" in e for e in errors)

    def test_vrr_min_exceeds_max_zero_ok(self):
        """When either min or max is 0, no range error should occur."""
        errors = validate_modification_params(
            frl_rate=0, vrr_min=30, vrr_max=0, tmds_rate=0
        )
        assert not any("must not exceed" in e for e in errors)

    def test_tmds_not_multiple_of_5(self):
        errors = validate_modification_params(
            frl_rate=0, vrr_min=0, vrr_max=0, tmds_rate=601
        )
        assert any("multiple of 5" in e for e in errors)

    def test_tmds_out_of_range(self):
        errors = validate_modification_params(
            frl_rate=0, vrr_min=0, vrr_max=0, tmds_rate=1280
        )
        assert any("1275" in e for e in errors)

    def test_multiple_errors(self):
        errors = validate_modification_params(
            frl_rate=10, vrr_min=100, vrr_max=2000, tmds_rate=7
        )
        assert len(errors) >= 3

    def test_all_zeros_valid(self):
        errors = validate_modification_params(
            frl_rate=0, vrr_min=0, vrr_max=0, tmds_rate=0
        )
        assert errors == []

    def test_max_valid_values(self):
        errors = validate_modification_params(
            frl_rate=6, vrr_min=63, vrr_max=1023, tmds_rate=1275
        )
        assert errors == []


# ---------------------------------------------------------------------------
# format_base_features
# ---------------------------------------------------------------------------

class TestFormatBaseFeatures:
    def test_digital_input(self, lg_g4):
        result = format_base_features(lg_g4)
        assert "digital" in result.get("Video Input", "")

    def test_screen_size(self, lg_g4):
        result = format_base_features(lg_g4)
        assert "cm" in result.get("Screen Size", "")

    def test_gamma(self, lg_g4):
        result = format_base_features(lg_g4)
        assert "2.2" in result.get("Gamma", "")

    def test_manufacture_date(self, lg_g4):
        result = format_base_features(lg_g4)
        assert "year" in result.get("Manufacture Date", "")

    def test_color_type(self, lg_g4):
        result = format_base_features(lg_g4)
        assert "Color Type" in result


# ---------------------------------------------------------------------------
# format_base_dtds
# ---------------------------------------------------------------------------

class TestFormatBaseDtds:
    def test_returns_dtds(self, lg_g4):
        result = format_base_dtds(lg_g4)
        assert len(result) > 0

    def test_dtd_format(self, lg_g4):
        result = format_base_dtds(lg_g4)
        first = list(result.values())[0]
        assert "x" in first and "Hz" in first


# ---------------------------------------------------------------------------
# format_video_modes
# ---------------------------------------------------------------------------

class TestFormatVideoModes:
    def test_has_modes(self, lg_g4):
        result = format_video_modes(lg_g4)
        assert len(result) > 0

    def test_vic_key_format(self, lg_g4):
        result = format_video_modes(lg_g4)
        assert any(k.startswith("VIC ") for k in result)

    def test_known_vic_resolved(self, lg_g4):
        result = format_video_modes(lg_g4)
        # VIC 97 = 3840x2160@60
        if "VIC 97" in result:
            assert "3840x2160" in result["VIC 97"]


# ---------------------------------------------------------------------------
# format_audio_block
# ---------------------------------------------------------------------------

class TestFormatAudioBlock:
    def test_has_audio(self, lg_g4):
        result = format_audio_block(lg_g4)
        assert len(result) > 0

    def test_audio_format_name(self, lg_g4):
        result = format_audio_block(lg_g4)
        first = list(result.values())[0]
        assert "ch," in first and "kHz" in first


# ---------------------------------------------------------------------------
# format_speaker_allocation
# ---------------------------------------------------------------------------

class TestFormatSpeakerAllocation:
    def test_has_speakers(self, lg_g4):
        result = format_speaker_allocation(lg_g4)
        assert "Speakers" in result

    def test_fl_fr_present(self, lg_g4):
        result = format_speaker_allocation(lg_g4)
        assert "FL/FR" in result.get("Speakers", "")


# ---------------------------------------------------------------------------
# format_hdr
# ---------------------------------------------------------------------------

class TestFormatHdr:
    def test_hdr_static(self, lg_g4):
        result = format_hdr(lg_g4)
        assert "HDR Static EOTF" in result

    def test_pq_support(self, lg_g4):
        result = format_hdr(lg_g4)
        assert "PQ" in result.get("HDR Static EOTF", "")


# ---------------------------------------------------------------------------
# format_colorimetry
# ---------------------------------------------------------------------------

class TestFormatColorimetry:
    def test_has_colorimetry(self, lg_g4):
        result = format_colorimetry(lg_g4)
        assert "Colorimetry" in result

    def test_bt2020(self, lg_g4):
        result = format_colorimetry(lg_g4)
        assert "BT.2020" in result.get("Colorimetry", "")


# ---------------------------------------------------------------------------
# format_displayid
# ---------------------------------------------------------------------------

class TestFormatDisplayid:
    def test_has_version(self, lg_g4):
        result = format_displayid(lg_g4)
        assert "DisplayID Version" in result

    def test_has_timings(self, lg_g4):
        result = format_displayid(lg_g4)
        assert any(k.startswith("DID Timing") for k in result)


# ---------------------------------------------------------------------------
# format_all_fields — section headers
# ---------------------------------------------------------------------------

class TestFormatAllFieldsSections:
    def test_has_base_section(self, lg_g4):
        fields = format_all_fields(lg_g4)
        labels = [f for f, _ in fields]
        assert any("Base Block" in label for label in labels)

    def test_has_cta_section(self, lg_g4):
        fields = format_all_fields(lg_g4)
        labels = [f for f, _ in fields]
        assert any("CTA-861" in label for label in labels)

    def test_has_video_modes_section(self, lg_g4):
        fields = format_all_fields(lg_g4)
        labels = [f for f, _ in fields]
        assert any("Video Modes" in label for label in labels)

    def test_has_displayid_section(self, lg_g4):
        fields = format_all_fields(lg_g4)
        labels = [f for f, _ in fields]
        assert any("DisplayID" in label for label in labels)

    def test_field_count_increased(self, lg_g4):
        fields = format_all_fields(lg_g4)
        # Was 15 before, should be 50+ now
        assert len(fields) > 40


# ---------------------------------------------------------------------------
# New modifier functions importability
# ---------------------------------------------------------------------------

class TestNewModifierImports:
    def test_set_manufacturer_id_importable(self):
        assert callable(modifier.set_manufacturer_id)

    def test_set_model_code_importable(self):
        assert callable(modifier.set_model_code)

    def test_set_serial_number_importable(self):
        assert callable(modifier.set_serial_number)

    def test_set_monitor_name_importable(self):
        assert callable(modifier.set_monitor_name)

    def test_set_hdr_static_importable(self):
        assert callable(modifier.set_hdr_static)

    def test_set_colorimetry_importable(self):
        assert callable(modifier.set_colorimetry)

    def test_set_speaker_allocation_importable(self):
        assert callable(modifier.set_speaker_allocation)

    def test_set_allm_importable(self):
        assert callable(modifier.set_allm)


# ---------------------------------------------------------------------------
# format_hex_dump
# ---------------------------------------------------------------------------

class TestFormatHexDump:
    def test_empty_data(self):
        result = format_hex_dump(b"")
        assert result == ""

    def test_single_line(self):
        data = bytes(range(16))
        result = format_hex_dump(data)
        assert result.startswith("0000")
        assert "00 01 02" in result

    def test_partial_line(self):
        data = b"\x41\x42\x43"
        result = format_hex_dump(data)
        assert "0000" in result
        assert "41 42 43" in result
        assert "|ABC|" in result

    def test_ascii_sidebar_non_printable(self):
        data = b"\x00\x7F\x41"
        result = format_hex_dump(data)
        assert "|..A|" in result

    def test_multi_line(self):
        data = bytes(range(32))
        result = format_hex_dump(data)
        lines = result.split("\n")
        assert len(lines) == 2
        assert lines[0].startswith("0000")
        assert lines[1].startswith("0010")

    def test_edid_raw(self, lg_g4):
        result = format_hex_dump(lg_g4.raw)
        lines = result.split("\n")
        expected_lines = (len(lg_g4.raw) + 15) // 16
        assert len(lines) == expected_lines


# ---------------------------------------------------------------------------
# format_all_fields with new data still works
# ---------------------------------------------------------------------------

class TestFormatAllFieldsWithModifiedData:
    def test_after_set_manufacturer_id(self, lg_g4):
        modified = modifier.set_manufacturer_id(lg_g4, "ZZZ")
        fields = format_all_fields(modified)
        mfr = dict(fields).get("Manufacturer ID", "")
        assert mfr == "ZZZ"

    def test_after_set_allm(self, lg_g4):
        modified = modifier.set_allm(lg_g4, True)
        fields = format_all_fields(modified)
        assert len(fields) > 0

    def test_after_set_hdr_static(self, lg_g4):
        modified = modifier.set_hdr_static(lg_g4, eotf_pq=True)
        fields = format_all_fields(modified)
        hdr = dict(fields).get("HDR Static EOTF", "")
        assert "PQ" in hdr
