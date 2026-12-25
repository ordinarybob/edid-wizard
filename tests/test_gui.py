"""Tests for edid_wizard.format — pure formatter helpers.

These were originally in edid_wizard.gui (a tkinter UI that was deleted);
the helpers now live in edid_wizard.format and are shared by the CLI and
web UI. All tests work without a display server.
"""

from edid_wizard import modifier
from edid_wizard.format import (
    _format_dtd,
    format_all_fields,
    format_audio_block,
    format_base_block,
    format_base_dtds,
    format_base_features,
    format_colorimetry,
    format_cta_block,
    format_cta_dtds,
    format_displayid,
    format_hdmi_vsdb,
    format_hdr,
    format_hf_vsdb,
    format_speaker_allocation,
    format_video_modes,
    format_warnings,
)
from edid_wizard.parser import BaseBlock, CtaBlock, EdidData
from edid_wizard.parser.models import (
    BaseBlockFeatures,
    ColorimetryData,
    DetailedTiming,
    DisplayIdBlock,
    DisplayIdDisplayParams,
    DisplayIdProductIdentity,
    DisplayIdTiming,
    HdrDynamicMetadata,
    HdrStaticMetadata,
    ShortVideoDescriptor,
    SpeakerAllocation,
    VideoInputDefinition,
)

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


# ---------------------------------------------------------------------------
# Branch coverage for gui.py — synthetic EdidData construction targeting
# code paths the LG G4 fixture doesn't exercise (analog input, missing
# gamma, DPMS flags, unknown VIC, native flag, HDR luminance fields,
# HDR dynamic metadata, empty colorimetry, DisplayID display_params,
# CTA detailed timings, _format_dtd zero-denominator guard, etc.).
# ---------------------------------------------------------------------------


def _make_features(
    *,
    is_digital: bool = True,
    bit_depth: int | None = 10,
    interface: str | None = "HDMI",
    gamma: float | None = 2.2,
    dpms_standby: bool = False,
    dpms_suspend: bool = False,
    dpms_active_off: bool = False,
) -> BaseBlockFeatures:
    return BaseBlockFeatures(
        video_input=VideoInputDefinition(
            is_digital=is_digital, bit_depth=bit_depth, interface=interface,
        ),
        screen_width_cm=96,
        screen_height_cm=54,
        gamma=gamma,
        dpms_standby=dpms_standby,
        dpms_suspend=dpms_suspend,
        dpms_active_off=dpms_active_off,
        color_type="RGB 4:4:4",
        srgb_default=False,
        preferred_timing_native=True,
        continuous_frequency=False,
        manufacture_week=10,
        manufacture_year=2024,
    )


def _make_base(features: BaseBlockFeatures | None = None) -> BaseBlock:
    return BaseBlock(
        raw=b"\x00" * 128,
        manufacturer_id="TST",
        model_code=0,
        serial_number=0,
        edid_version=1,
        edid_revision=4,
        extension_count=0,
        checksum=0,
        features=features,
    )


def _make_edid(
    *,
    base: BaseBlock | None = None,
    cta: CtaBlock | None = None,
    displayid: DisplayIdBlock | None = None,
) -> EdidData:
    return EdidData(
        raw=b"\x00" * 128,
        base=base if base is not None else _make_base(),
        cta=cta,
        extra_blocks=[],
        parse_warnings=[],
        displayid=displayid,
    )


# --- format_base_features branch coverage ---------------------------------

class TestFormatBaseFeaturesBranches:
    def test_no_features_returns_empty(self):
        edid = _make_edid(base=_make_base(features=None))
        from edid_wizard.format import format_base_features
        assert format_base_features(edid) == {}

    def test_analog_input(self):
        from edid_wizard.format import format_base_features
        feats = _make_features(is_digital=False, bit_depth=None, interface=None)
        edid = _make_edid(base=_make_base(features=feats))
        result = format_base_features(edid)
        assert result["Video Input"] == "analog"

    def test_digital_unspecified_depth_and_interface(self):
        from edid_wizard.format import format_base_features
        feats = _make_features(is_digital=True, bit_depth=None, interface=None)
        edid = _make_edid(base=_make_base(features=feats))
        result = format_base_features(edid)
        assert "unspecified depth" in result["Video Input"]
        assert "unspecified" in result["Video Input"]

    def test_gamma_none_requires_extension_data(self):
        from edid_wizard.format import format_base_features
        feats = _make_features(gamma=None)
        edid = _make_edid(base=_make_base(features=feats))
        result = format_base_features(edid)
        assert result["Gamma"] == "extension data required"

    def test_dpms_flags_joined(self):
        from edid_wizard.format import format_base_features
        feats = _make_features(
            dpms_standby=True, dpms_suspend=True, dpms_active_off=True,
        )
        edid = _make_edid(base=_make_base(features=feats))
        result = format_base_features(edid)
        assert "standby" in result["DPMS"]
        assert "suspend" in result["DPMS"]
        assert "active-off" in result["DPMS"]

    def test_no_dpms_key_when_all_false(self):
        from edid_wizard.format import format_base_features
        feats = _make_features()  # all dpms False
        edid = _make_edid(base=_make_base(features=feats))
        result = format_base_features(edid)
        assert "DPMS" not in result


# --- format_video_modes branch coverage -----------------------------------

class TestFormatVideoModesBranches:
    def test_unknown_vic(self):
        from edid_wizard.format import format_video_modes
        # VIC 255 is reserved and won't resolve via resolve_vic
        cta = CtaBlock(
            raw=b"\x00" * 128,
            revision=3,
            video_data_block=[ShortVideoDescriptor(vic=255, native=False)],
        )
        edid = _make_edid(cta=cta)
        result = format_video_modes(edid)
        assert result["VIC 255"] == "unknown"

    def test_native_suffix(self):
        from edid_wizard.format import format_video_modes
        # VIC 16 = 1920x1080@60
        cta = CtaBlock(
            raw=b"\x00" * 128,
            revision=3,
            video_data_block=[ShortVideoDescriptor(vic=16, native=True)],
        )
        edid = _make_edid(cta=cta)
        result = format_video_modes(edid)
        assert "(native)" in result["VIC 16"]


# --- Missing and empty speaker allocation --------------------------------

class TestFormatSpeakerAllocationBranches:
    def test_zero_mask_is_distinct_from_absent_allocation(self):
        from edid_wizard.format import format_speaker_allocation
        sa = SpeakerAllocation(
            raw_payload=b"\x00\x00\x00",
            fl_fr=False, lfe=False, fc=False,
            bl_br=False, bc=False, flc_frc=False, rlc_rrc=False,
        )
        cta = CtaBlock(raw=b"\x00" * 128, revision=3, speaker_allocation=sa)
        edid = _make_edid(cta=cta)
        assert format_speaker_allocation(edid) == {"Speakers": "No named positions (mask 0x000000)"}
        missing = _make_edid(cta=CtaBlock(raw=bytes(128), revision=3))
        assert format_speaker_allocation(missing) == {}


# --- format_hdr branch coverage -------------------------------------------

class TestFormatHdrBranches:
    def test_no_cta_returns_empty(self):
        from edid_wizard.format import format_hdr
        edid = _make_edid(cta=None)
        assert format_hdr(edid) == {}

    def test_all_eotf_flags_false_shows_none(self):
        from edid_wizard.format import format_hdr
        hs = HdrStaticMetadata(
            eotf_sdr=False, eotf_hdr=False, eotf_pq=False, eotf_hlg=False,
            static_metadata_type1=True,
        )
        cta = CtaBlock(raw=b"\x00" * 128, revision=3, hdr_static=hs)
        edid = _make_edid(cta=cta)
        result = format_hdr(edid)
        assert result["HDR Static EOTF"] == "none"

    def test_luminance_fields_emitted(self):
        from edid_wizard.format import format_hdr
        hs = HdrStaticMetadata(
            eotf_sdr=False, eotf_hdr=False, eotf_pq=True, eotf_hlg=False,
            static_metadata_type1=True,
            max_luminance=200, max_frame_avg_luminance=180, min_luminance=5,
        )
        cta = CtaBlock(raw=b"\x00" * 128, revision=3, hdr_static=hs)
        edid = _make_edid(cta=cta)
        result = format_hdr(edid)
        assert result["Max Luminance Code"] == "200"
        assert result["Max Frame Avg Luminance Code"] == "180"
        assert result["Min Luminance Code"] == "5"

    def test_hdr_dynamic_types(self):
        from edid_wizard.format import format_hdr
        hd = HdrDynamicMetadata(supported_types=[1, 4], raw_payload=b"\x00")
        cta = CtaBlock(raw=b"\x00" * 128, revision=3, hdr_dynamic=hd)
        edid = _make_edid(cta=cta)
        result = format_hdr(edid)
        assert "1" in result["HDR Dynamic Types"]
        assert "4" in result["HDR Dynamic Types"]


# --- format_colorimetry branch coverage -----------------------------------

class TestFormatColorimetryBranches:
    def test_no_cta_returns_empty(self):
        from edid_wizard.format import format_colorimetry
        assert format_colorimetry(_make_edid(cta=None)) == {}

    def test_no_colorimetry_returns_empty(self):
        from edid_wizard.format import format_colorimetry
        cta = CtaBlock(raw=b"\x00" * 128, revision=3, colorimetry=None)
        assert format_colorimetry(_make_edid(cta=cta)) == {}

    def test_all_caps_false_returns_empty(self):
        from edid_wizard.format import format_colorimetry
        c = ColorimetryData(
            bt2020_rgb=False, bt2020_ycc=False, dci_p3=False, raw_payload=b"\x00",
        )
        cta = CtaBlock(raw=b"\x00" * 128, revision=3, colorimetry=c)
        assert format_colorimetry(_make_edid(cta=cta)) == {}


# --- format_cta_dtds branch coverage --------------------------------------

class TestFormatCtaDtdsBranches:
    def test_no_cta_returns_empty(self):
        assert format_cta_dtds(_make_edid(cta=None)) == {}

    def test_with_dtds(self):
        dt = DetailedTiming(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280, h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45, v_front_porch=4, v_sync_width=5,
            h_image_size_mm=600, v_image_size_mm=340,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        cta = CtaBlock(raw=b"\x00" * 128, revision=3, detailed_timings=[dt])
        edid = _make_edid(cta=cta)
        result = format_cta_dtds(edid)
        assert "CTA DTD 1" in result
        assert "1920x1080" in result["CTA DTD 1"]


# --- _format_dtd branch coverage ------------------------------------------

class TestFormatDtdHelper:
    def test_interlaced_suffix(self):
        dt = DetailedTiming(
            pixel_clock_khz=74250,
            h_active=1920, h_blanking=280, h_front_porch=88, h_sync_width=44,
            v_active=540, v_blanking=22, v_front_porch=2, v_sync_width=5,
            h_image_size_mm=600, v_image_size_mm=340,
            h_sync_positive=True, v_sync_positive=True, interlaced=True,
        )
        out = _format_dtd(dt)
        assert "1920x1080i" in out
        assert "60.00 Hz field rate" in out
        assert "30.00 frames/s" in out

    def test_zero_totals_guards_division(self):
        # Both totals zero — _format_dtd must not raise ZeroDivisionError.
        dt = DetailedTiming(
            pixel_clock_khz=0,
            h_active=0, h_blanking=0, h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=0, v_front_porch=0, v_sync_width=0,
            h_image_size_mm=0, v_image_size_mm=0,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        out = _format_dtd(dt)
        assert "0.00 Hz" in out


# --- format_displayid branch coverage -------------------------------------

class TestFormatDisplayidBranches:
    def test_no_displayid_returns_empty(self):
        from edid_wizard.format import format_displayid
        assert format_displayid(_make_edid(displayid=None)) == {}

    def test_with_product_identity(self):
        from edid_wizard.format import format_displayid
        pi = DisplayIdProductIdentity(
            manufacturer="TST",
            product_code=0x1234,
            serial_number=12345,
            model_year=2024,
            model_string="TestMon",
        )
        did = DisplayIdBlock(
            version_major=1, version_minor=2, length=0,
            product_type=0, extension_count=0,
            data_blocks=[], timings=[],
            raw=b"\x00" * 128,
            product_identity=pi,
        )
        edid = _make_edid(displayid=did)
        result = format_displayid(edid)
        assert result["DID Manufacturer"] == "TST"
        assert result["DID Product Code"] == "4660"
        assert result["DID Model"] == "TestMon"

    def test_with_display_params(self):
        from edid_wizard.format import format_displayid
        dp = DisplayIdDisplayParams(
            h_image_size_um=600_000, v_image_size_um=337_500,
            h_pixel_count=3840, v_pixel_count=2160,
            feature_bits=0, gamma=2.4, aspect_ratio=1.78, color_depth=10,
        )
        did = DisplayIdBlock(
            version_major=2, version_minor=0, length=0,
            product_type=0, extension_count=0,
            data_blocks=[], timings=[],
            raw=b"\x00" * 128,
            display_params=dp,
        )
        edid = _make_edid(displayid=did)
        result = format_displayid(edid)
        assert "600.0" in result["DID Image Size"]
        assert result["DID Pixels"] == "3840x2160"
        assert result["DID Gamma"] == "2.4"
        assert "10 bit" in result["DID Color Depth"]

    def test_display_params_gamma_none(self):
        from edid_wizard.format import format_displayid
        dp = DisplayIdDisplayParams(
            h_image_size_um=400_000, v_image_size_um=250_000,
            h_pixel_count=1920, v_pixel_count=1200,
            feature_bits=0, gamma=None, aspect_ratio=1.6, color_depth=8,
        )
        did = DisplayIdBlock(
            version_major=2, version_minor=0, length=0,
            product_type=0, extension_count=0,
            data_blocks=[], timings=[],
            raw=b"\x00" * 128,
            display_params=dp,
        )
        edid = _make_edid(displayid=did)
        result = format_displayid(edid)
        assert "DID Gamma" not in result

    def test_timing_zero_totals(self):
        from edid_wizard.format import format_displayid
        # Zero h_active/h_blank and v_active/v_blank — must not divide by zero.
        t = DisplayIdTiming(
            pixel_clock_khz=0,
            h_active=0, h_blank=0, h_front_porch=0, h_sync_width=0,
            h_sync_positive=False,
            v_active=0, v_blank=0, v_front_porch=0, v_sync_width=0,
            v_sync_positive=False,
            interlaced=False, preferred=False,
        )
        did = DisplayIdBlock(
            version_major=1, version_minor=2, length=0,
            product_type=0, extension_count=0,
            data_blocks=[], timings=[t],
            raw=b"\x00" * 128,
        )
        edid = _make_edid(displayid=did)
        result = format_displayid(edid)
        assert "DID Timing 1" in result
        assert "0.00 Hz" in result["DID Timing 1"]


# --- format_all_fields with synthetic structures --------------------------

class TestFormatAllFieldsBranches:
    def test_capabilities_section_only_when_present(self):
        # CTA with no speaker/hdr/colorimetry — section header omitted.
        cta = CtaBlock(raw=b"\x00" * 128, revision=3)
        edid = _make_edid(cta=cta)
        labels = [label for label, _ in format_all_fields(edid)]
        assert not any("Capabilities" in label for label in labels)

    def test_capabilities_section_present_when_speakers(self):
        sa = SpeakerAllocation(
            raw_payload=b"\x00\x00\x00",
            fl_fr=True, lfe=False, fc=False,
            bl_br=False, bc=False, flc_frc=False, rlc_rrc=False,
        )
        cta = CtaBlock(raw=b"\x00" * 128, revision=3, speaker_allocation=sa)
        edid = _make_edid(cta=cta)
        labels = [label for label, _ in format_all_fields(edid)]
        assert any("Capabilities" in label for label in labels)

    def test_no_cta_no_cta_section(self):
        edid = _make_edid(cta=None)
        labels = [label for label, _ in format_all_fields(edid)]
        assert not any("CTA-861" in label for label in labels)

    def test_no_displayid_no_section(self):
        edid = _make_edid(displayid=None)
        labels = [label for label, _ in format_all_fields(edid)]
        assert not any("DisplayID" in label for label in labels)

    def test_base_block_only_no_dtds(self):
        # No DTDs in base — base timings header should not appear.
        edid = _make_edid()
        labels = [label for label, _ in format_all_fields(edid)]
        assert not any("Base Timings" in label for label in labels)
