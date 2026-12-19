"""End-to-end integration tests exercising full parse -> modify -> serialize -> re-parse pipelines."""

import pytest

from edid_wizard.modifier import (
    add_audio_format,
    add_video_mode,
    program_timing,
    remove_audio_format,
    remove_video_mode,
    serialize,
    set_allm,
    set_dsc_1p2,
    set_fapa,
    set_hdr_static,
    set_manufacturer_id,
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_model_code,
    set_monitor_name,
    set_serial_number,
    set_vrr_range,
)
from edid_wizard.modifier.dtd import (
    add_resolution_preset,
    remove_detailed_timing,
)
from edid_wizard.parser import BLOCK_SIZE, parse_edid, validate_checksum
from edid_wizard.timing import (
    calculate_cvt,
    calculate_cvt_rb,
    calculate_cvt_rb2,
    calculate_gtf,
    calculate_timing,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _all_checksums_valid(edid_data) -> bool:
    """Verify every 128-byte block in the EDID has a valid checksum."""
    raw = edid_data.raw
    for i in range(len(raw) // BLOCK_SIZE):
        block = raw[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]
        if not validate_checksum(block):
            return False
    return True


def _round_trip(edid_data):
    """Serialize and re-parse, returning the re-parsed result."""
    raw = serialize(edid_data)
    return parse_edid(raw)


# ===========================================================================
# Workflow 1: Custom Resolution Addition
# ===========================================================================

class TestCustomResolutionAddition:
    """A 144 Hz CVT-RB timing fits a DTD. CVT-RB2 needs a larger vertical porch."""

    def test_rb2_at_144_hz_requires_displayid(self, lg_g4):
        prepped = self._lg_g4_with_free_slot(lg_g4)
        with pytest.raises(ValueError, match="v_front_porch.*63.*DisplayID"):
            add_resolution_preset(prepped, 2560, 1440, 144, method="cvt-rb2", target="base")
        result = program_timing(lg_g4, 2560, 1440, 144, method="cvt-rb2", target="displayid")
        restored = _round_trip(result)
        t = restored.displayid.timings[-1]
        assert (t.h_active, t.v_active, t.v_front_porch) == (2560, 1440, 89)
        assert t.pixel_clock_khz == 586590
        assert t.pixel_clock_khz * 1000 / ((t.h_active + t.h_blank) * (t.v_active + t.v_blank)) == pytest.approx(
            144, abs=0.002
        )
        assert _all_checksums_valid(restored) and restored.raw == result.raw

    def _lg_g4_with_free_slot(self, lg_g4):
        """LG G4 base + CTA both occupy every available slot. Remove
        a DTD from slot 1 of the base block to create a truly empty
        slot the add can target — this also exercises the post-fix
        path where _find_empty_base_slot correctly returns the
        cleared slot (and NOT the still-occupied Range Limits /
        Monitor Name slots at index 2 / 3)."""
        return remove_detailed_timing(lg_g4, index=1, target="base")

    def test_add_resolution_preset_creates_dtd(self, lg_g4):
        prepped = self._lg_g4_with_free_slot(lg_g4)
        modified = add_resolution_preset(
            prepped, 2560, 1440, 144.0, method="cvt-rb", target="base",
        )
        assert _all_checksums_valid(modified)

    def test_added_dtd_has_correct_active_resolution(self, lg_g4):
        prepped = self._lg_g4_with_free_slot(lg_g4)
        modified = add_resolution_preset(
            prepped, 2560, 1440, 144.0, method="cvt-rb", target="base",
        )
        all_dtds = list(modified.base.detailed_timings)
        if modified.cta is not None:
            all_dtds.extend(modified.cta.detailed_timings)
        matches = [d for d in all_dtds if d.h_active == 2560 and d.v_active == 1440]
        assert len(matches) >= 1, "Expected a 2560x1440 DTD after add_resolution_preset"

    def test_added_dtd_refresh_rate_close_to_target(self, lg_g4):
        prepped = self._lg_g4_with_free_slot(lg_g4)
        orig_dtd_count = len(prepped.base.detailed_timings)
        orig_cta_count = (
            len(prepped.cta.detailed_timings) if prepped.cta else 0
        )
        modified = add_resolution_preset(
            prepped, 2560, 1440, 144.0, method="cvt-rb", target="base",
        )
        new_dtds = modified.base.detailed_timings[orig_dtd_count:]
        if modified.cta is not None:
            new_dtds.extend(modified.cta.detailed_timings[orig_cta_count:])
        assert len(new_dtds) >= 1, "Expected at least one new DTD"
        match = new_dtds[0]
        h_total = match.h_active + match.h_blanking
        v_total = match.v_active + match.v_blanking
        actual_refresh = (match.pixel_clock_khz * 1000.0) / (h_total * v_total)
        assert abs(actual_refresh - 144.0) / 144.0 < 0.01

    def test_other_fields_unchanged_after_resolution_add(self, lg_g4):
        # REGRESSION FIXTURE for the slot-finder bug fixed in this
        # commit: pre-fix, _find_empty_base_slot mistook non-DTD
        # descriptors (Range Limits at slot 2, Monitor Name at slot
        # 3) for empty slots because it only checked bytes 0-1.
        # Adding a resolution then silently overwrote whichever
        # non-DTD descriptor came first in the slot order.
        #
        # This test pins the fixed behavior end-to-end: after
        # freeing slot 1 (the second DTD) and adding a new DTD into
        # the base block, the manufacturer_id, monitor_name (slot 3,
        # 0xFC), and model_code must all be preserved.
        prepped = self._lg_g4_with_free_slot(lg_g4)
        modified = add_resolution_preset(
            prepped, 2560, 1440, 144.0, method="cvt-rb", target="base",
        )
        assert modified.base.manufacturer_id == lg_g4.base.manufacturer_id
        assert modified.base.monitor_name == lg_g4.base.monitor_name
        assert modified.base.model_code == lg_g4.base.model_code

    def test_round_trip_after_resolution_add(self, lg_g4):
        prepped = self._lg_g4_with_free_slot(lg_g4)
        modified = add_resolution_preset(
            prepped, 2560, 1440, 144.0, method="cvt-rb", target="base",
        )
        rt = _round_trip(modified)
        assert rt.raw == modified.raw
        assert _all_checksums_valid(rt)

    def test_base_target_raises_when_no_truly_empty_slot(self, lg_g4):
        """REGRESSION PIN: with all 4 base slots occupied by DTD or
        monitor descriptors, target='base' must raise ValueError
        rather than silently overwrite a Range Limits / Monitor Name
        slot. This is the literal pre-fix bug shape that wiped the
        user's monitor_name in S25 GUI testing."""
        import pytest as _pytest
        with _pytest.raises(ValueError, match="No empty descriptor slot"):
            add_resolution_preset(
                lg_g4, 2560, 1440, 144.0, method="cvt-rb", target="base",
            )
        # And monitor_name must be unchanged by the failed attempt
        # (the ValueError fires before any mutation lands).
        assert lg_g4.base.monitor_name == "LG TV SSCR2"


# ===========================================================================
# Workflow 2: Full HDMI Modification
# ===========================================================================

class TestFullHdmiModification:
    """Chain HDMI modifications: FRL, VRR, ALLM, FAPA, TMDS, DSC."""

    def _apply_full_hdmi_chain(self, lg_g4):
        e = lg_g4
        e = set_max_frl_rate(e, 6)
        e = set_vrr_range(e, 48, 240)
        e = set_allm(e, True)
        e = set_fapa(e, True)
        e = set_max_tmds_character_rate(e, 600)
        e = set_dsc_1p2(e, True)
        return e

    def test_frl_rate_set(self, lg_g4):
        modified = self._apply_full_hdmi_chain(lg_g4)
        assert modified.cta.hf_vsdb.max_frl_rate == 6

    def test_vrr_range_set(self, lg_g4):
        modified = self._apply_full_hdmi_chain(lg_g4)
        assert modified.cta.hf_vsdb.vrr_min_hz == 48
        assert modified.cta.hf_vsdb.vrr_max_hz == 240

    def test_allm_enabled(self, lg_g4):
        modified = self._apply_full_hdmi_chain(lg_g4)
        assert modified.cta.hf_vsdb.allm is True

    def test_fapa_enabled(self, lg_g4):
        modified = self._apply_full_hdmi_chain(lg_g4)
        assert modified.cta.hf_vsdb.fapa is True

    def test_tmds_character_rate_set(self, lg_g4):
        modified = self._apply_full_hdmi_chain(lg_g4)
        assert modified.cta.hf_vsdb.max_tmds_character_rate_mhz == 600

    def test_dsc_enabled(self, lg_g4):
        modified = self._apply_full_hdmi_chain(lg_g4)
        assert modified.cta.hf_vsdb.dsc_1p2 is True

    def test_checksums_valid_after_chain(self, lg_g4):
        modified = self._apply_full_hdmi_chain(lg_g4)
        assert _all_checksums_valid(modified)

    def test_round_trip_after_chain(self, lg_g4):
        modified = self._apply_full_hdmi_chain(lg_g4)
        rt = _round_trip(modified)
        assert rt.cta.hf_vsdb.max_frl_rate == 6
        assert rt.cta.hf_vsdb.vrr_min_hz == 48
        assert rt.cta.hf_vsdb.vrr_max_hz == 240
        assert rt.cta.hf_vsdb.allm is True


# ===========================================================================
# Workflow 3: Audio Format Management
# ===========================================================================

class TestAudioFormatManagement:
    """Add and remove audio formats, verify counts."""

    @staticmethod
    def _make_room(edid):
        """Remove several video modes to free CTA space for audio tests."""
        # The LG G4 CTA block is fully packed (dtd_offset=126).
        # Remove 4 video modes to free 4 bytes (need 3 for a new SAD).
        vics_to_remove = [svd.vic for svd in edid.cta.video_data_block[:4]]
        for vic in vics_to_remove:
            edid = remove_video_mode(edid, vic)
        return edid

    def test_count_existing_audio_formats(self, lg_g4):
        assert lg_g4.cta is not None
        original_count = len(lg_g4.cta.audio_data_block)
        assert original_count > 0, "LG G4 fixture should have audio formats"

    def test_add_audio_format_increases_count(self, lg_g4):
        edid = self._make_room(lg_g4)
        original_count = len(edid.cta.audio_data_block)
        # Format code 6 (AAC), 6 channels, 48 kHz
        modified = add_audio_format(
            edid,
            format_code=6,
            channels=6,
            sample_rates_khz=[48],
            max_bitrate_kbps=512,
        )
        new_count = len(modified.cta.audio_data_block)
        assert new_count == original_count + 1

    def test_add_then_remove_audio_format_restores_count(self, lg_g4):
        edid = self._make_room(lg_g4)
        original_count = len(edid.cta.audio_data_block)
        modified = add_audio_format(
            edid,
            format_code=6,
            channels=6,
            sample_rates_khz=[48],
            max_bitrate_kbps=512,
        )
        last_index = len(modified.cta.audio_data_block) - 1
        restored = remove_audio_format(modified, last_index)
        assert len(restored.cta.audio_data_block) == original_count

    def test_checksums_valid_after_audio_changes(self, lg_g4):
        edid = self._make_room(lg_g4)
        modified = add_audio_format(
            edid,
            format_code=6,
            channels=6,
            sample_rates_khz=[48],
            max_bitrate_kbps=512,
        )
        assert _all_checksums_valid(modified)
        last_index = len(modified.cta.audio_data_block) - 1
        restored = remove_audio_format(modified, last_index)
        assert _all_checksums_valid(restored)


# ===========================================================================
# Workflow 4: Base Block Identity Change
# ===========================================================================

class TestBaseBlockIdentityChange:
    """Change manufacturer ID, model code, serial, monitor name."""

    def _apply_identity_change(self, lg_g4):
        e = lg_g4
        e = set_manufacturer_id(e, "TST")
        e = set_model_code(e, 0x1234)
        e = set_serial_number(e, 0xDEADBEEF)
        e = set_monitor_name(e, "TestMonitor")
        return e

    def test_manufacturer_id_updated(self, lg_g4):
        modified = self._apply_identity_change(lg_g4)
        assert modified.base.manufacturer_id == "TST"

    def test_model_code_updated(self, lg_g4):
        modified = self._apply_identity_change(lg_g4)
        assert modified.base.model_code == 0x1234

    def test_serial_number_updated(self, lg_g4):
        modified = self._apply_identity_change(lg_g4)
        assert modified.base.serial_number == 0xDEADBEEF

    def test_monitor_name_updated(self, lg_g4):
        modified = self._apply_identity_change(lg_g4)
        assert modified.base.monitor_name == "TestMonitor"

    def test_cta_block_unchanged(self, lg_g4):
        modified = self._apply_identity_change(lg_g4)
        # CTA block raw bytes should be identical (base-only changes)
        original_cta_raw = lg_g4.cta.raw
        modified_cta_raw = modified.cta.raw
        assert original_cta_raw == modified_cta_raw

    def test_round_trip_after_identity_change(self, lg_g4):
        modified = self._apply_identity_change(lg_g4)
        rt = _round_trip(modified)
        assert rt.base.manufacturer_id == "TST"
        assert rt.base.model_code == 0x1234
        assert rt.base.serial_number == 0xDEADBEEF
        assert rt.base.monitor_name == "TestMonitor"
        assert _all_checksums_valid(rt)


# ===========================================================================
# Workflow 5: Multi-modifier Chain
# ===========================================================================

class TestMultiModifierChain:
    """Apply modifications from every modifier submodule in sequence."""

    def _apply_full_chain(self, lg_g4):
        e = lg_g4
        # Free a base DTD slot so the add_resolution_preset call below
        # has somewhere truly empty to land. Pre-S25-slot-finder-fix
        # this wasn't needed because the buggy finder picked Range
        # Limits at slot 2 and silently overwrote it; post-fix the
        # finder correctly recognizes all 4 LG G4 slots as occupied
        # (2 DTD + Range Limits + Monitor Name) and would raise.
        e = remove_detailed_timing(e, index=1, target="base")
        # Base
        e = set_manufacturer_id(e, "WIZ")
        e = set_monitor_name(e, "WizardTest")
        # HDMI
        e = set_max_frl_rate(e, 4)
        e = set_allm(e, True)
        # CTA: HDR static + swap a video mode (remove VIC 2, add VIC 1)
        e = set_hdr_static(e, eotf_pq=True, eotf_hlg=True)
        e = remove_video_mode(e, 2)
        e = add_video_mode(e, 1)
        # DTD: add a resolution preset to the base block
        e = add_resolution_preset(e, 1920, 1080, 120.0, method="cvt-rb2")
        return e

    def test_all_modifications_present(self, lg_g4):
        modified = self._apply_full_chain(lg_g4)
        assert modified.base.manufacturer_id == "WIZ"
        assert modified.base.monitor_name == "WizardTest"
        assert modified.cta.hf_vsdb.max_frl_rate == 4
        assert modified.cta.hf_vsdb.allm is True
        assert modified.cta.hdr_static.eotf_pq is True
        assert modified.cta.hdr_static.eotf_hlg is True
        # VIC 1 should be in the video data block, VIC 2 should not
        vics = [svd.vic for svd in modified.cta.video_data_block]
        assert 1 in vics
        assert 2 not in vics

    def test_round_trip_full_chain(self, lg_g4):
        modified = self._apply_full_chain(lg_g4)
        rt = _round_trip(modified)
        assert rt.raw == modified.raw
        assert rt.base.manufacturer_id == "WIZ"
        assert rt.cta.hf_vsdb.max_frl_rate == 4
        assert _all_checksums_valid(rt)

    def test_all_checksums_valid_full_chain(self, lg_g4):
        modified = self._apply_full_chain(lg_g4)
        assert _all_checksums_valid(modified)


# ===========================================================================
# Workflow 6: Timing Formula Verification
# ===========================================================================

class TestTimingFormulaVerification:
    """Verify timing calculations for common resolutions across all methods."""

    @pytest.mark.parametrize("width,height,refresh", [
        (1920, 1080, 60.0),
        (2560, 1440, 120.0),
        (3840, 2160, 60.0),
    ])
    def test_cvt_refresh_within_tolerance(self, width, height, refresh):
        t = calculate_cvt(width, height, refresh)
        assert abs(t.refresh_rate - refresh) / refresh < 0.01

    @pytest.mark.parametrize("width,height,refresh", [
        (1920, 1080, 60.0),
        (2560, 1440, 120.0),
        (3840, 2160, 60.0),
    ])
    def test_cvt_rb_refresh_within_tolerance(self, width, height, refresh):
        t = calculate_cvt_rb(width, height, refresh)
        assert abs(t.refresh_rate - refresh) / refresh < 0.01

    @pytest.mark.parametrize("width,height,refresh", [
        (1920, 1080, 60.0),
        (2560, 1440, 144.0),
        (3840, 2160, 60.0),
    ])
    def test_cvt_rb2_refresh_within_tolerance(self, width, height, refresh):
        t = calculate_cvt_rb2(width, height, refresh)
        assert abs(t.refresh_rate - refresh) / refresh < 0.01

    @pytest.mark.parametrize("width,height,refresh", [
        (1920, 1080, 60.0),
        (2560, 1440, 75.0),
        (1280, 720, 60.0),
    ])
    def test_gtf_refresh_within_tolerance(self, width, height, refresh):
        t = calculate_gtf(width, height, refresh)
        assert abs(t.refresh_rate - refresh) / refresh < 0.01

    def test_pixel_clocks_reasonable(self):
        """Pixel clocks should be positive and within a sane range."""
        for method in ["cvt", "cvt-rb", "cvt-rb2", "gtf"]:
            t = calculate_timing(1920, 1080, 60.0, method=method)
            # 1080p@60 pixel clock should be roughly 100-200 MHz
            assert 100_000 < t.pixel_clock_khz < 250_000, (
                f"{method}: pixel clock {t.pixel_clock_khz} kHz out of sane range"
            )

    def test_blanking_decreases_cvt_to_rb_to_rb2(self):
        """CVT standard has more blanking than RB, which has more than RB2."""
        cvt = calculate_cvt(1920, 1080, 60.0)
        rb = calculate_cvt_rb(1920, 1080, 60.0)
        rb2 = calculate_cvt_rb2(1920, 1080, 60.0)
        assert cvt.h_blanking > rb.h_blanking > rb2.h_blanking

    def test_calculate_timing_dispatcher_matches_direct(self):
        """The calculate_timing dispatcher should produce identical results."""
        direct = calculate_cvt_rb2(2560, 1440, 144.0)
        dispatched = calculate_timing(2560, 1440, 144.0, method="cvt-rb2")
        assert direct == dispatched

    def test_unknown_timing_method_raises(self):
        with pytest.raises(ValueError, match="Unknown timing method"):
            calculate_timing(1920, 1080, 60.0, method="bogus")


# ===========================================================================
# Workflow 7: Error Recovery
# ===========================================================================

class TestErrorRecovery:
    """Verify that failed modifications leave the EDID unchanged."""

    def test_invalid_frl_rate_preserves_edid(self, lg_g4):
        original_raw = lg_g4.raw
        with pytest.raises(ValueError):
            set_max_frl_rate(lg_g4, 99)
        # The original object must be unchanged (immutable data model)
        assert lg_g4.raw == original_raw

    def test_invalid_manufacturer_id_preserves_edid(self, lg_g4):
        original_raw = lg_g4.raw
        with pytest.raises(ValueError):
            set_manufacturer_id(lg_g4, "toolong")
        assert lg_g4.raw == original_raw

    def test_invalid_monitor_name_preserves_edid(self, lg_g4):
        original_raw = lg_g4.raw
        with pytest.raises(ValueError):
            set_monitor_name(lg_g4, "This name is way too long for EDID")
        assert lg_g4.raw == original_raw

    def test_invalid_vrr_range_preserves_edid(self, lg_g4):
        original_raw = lg_g4.raw
        with pytest.raises(ValueError):
            set_vrr_range(lg_g4, 200, 100)  # min > max
        assert lg_g4.raw == original_raw

    def test_invalid_vic_preserves_edid(self, lg_g4):
        original_raw = lg_g4.raw
        with pytest.raises(ValueError):
            add_video_mode(lg_g4, 0)  # VIC 0 is invalid
        assert lg_g4.raw == original_raw

    def test_invalid_audio_format_code_preserves_edid(self, lg_g4):
        original_raw = lg_g4.raw
        with pytest.raises(ValueError):
            add_audio_format(lg_g4, format_code=0, channels=2, sample_rates_khz=[48])
        assert lg_g4.raw == original_raw

    def test_remove_nonexistent_audio_format_raises(self, lg_g4):
        with pytest.raises(ValueError):
            remove_audio_format(lg_g4, 999)

    def test_invalid_tmds_rate_preserves_edid(self, lg_g4):
        original_raw = lg_g4.raw
        with pytest.raises(ValueError):
            set_max_tmds_character_rate(lg_g4, 7)  # not a multiple of 5
        assert lg_g4.raw == original_raw
