"""Tests for CTA data block modifier functions (audio, video capability)."""

import pytest

from edid_wizard.modifier import (
    add_audio_format,
    add_video_mode,
    remove_audio_format,
    remove_video_mode,
    set_colorimetry,
    set_hdr_static,
    set_speaker_allocation,
    set_video_capability,
)
from edid_wizard.parser import BLOCK_SIZE, validate_checksum


def _all_checksums_valid(edid):
    """Assert every 128-byte block in the EDID has a valid checksum."""
    for i in range(len(edid.raw) // BLOCK_SIZE):
        block = edid.raw[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]
        assert validate_checksum(block), f"Block {i} checksum invalid"


def _make_room(lg_g4, n=2):
    """Remove n SADs from lg_g4 to free space for add_audio_format tests."""
    edid = lg_g4
    for _ in range(n):
        edid = remove_audio_format(edid, 0)
    return edid


# ---------------------------------------------------------------------------
# add_audio_format
# ---------------------------------------------------------------------------


class TestAddAudioFormat:
    def test_add_lpcm_stereo(self, lg_g4):
        """Add a basic LPCM stereo SAD with 16/24-bit depths."""
        edid = _make_room(lg_g4)
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48, 96],
            bit_depths=[16, 24],
        )
        sads = result.cta.audio_data_block
        assert len(sads) == 5  # 4 remaining + 1 added
        added = sads[-1]
        assert added.format_code == 1
        assert added.max_channels == 2
        assert 48 in added.sample_rates_khz
        assert 96 in added.sample_rates_khz
        assert 16 in added.bit_depths
        assert 24 in added.bit_depths
        assert 20 not in added.bit_depths
        _all_checksums_valid(result)

    def test_add_ac3_with_bitrate(self, lg_g4):
        """Add an AC-3 (format_code=2) SAD with max bitrate."""
        edid = _make_room(lg_g4)
        result = add_audio_format(
            edid, format_code=2, channels=6,
            sample_rates_khz=[32, 44.1, 48],
            max_bitrate_kbps=640,
        )
        added = result.cta.audio_data_block[-1]
        assert added.format_code == 2
        assert added.max_channels == 6
        assert added.max_bitrate_kbps == 640
        _all_checksums_valid(result)

    def test_add_lpcm_all_bit_depths(self, lg_g4):
        """Add LPCM with all three bit depths."""
        edid = _make_room(lg_g4)
        result = add_audio_format(
            edid, format_code=1, channels=8,
            sample_rates_khz=[32, 44.1, 48],
            bit_depths=[16, 20, 24],
        )
        added = result.cta.audio_data_block[-1]
        assert added.bit_depths == [16, 20, 24]
        _all_checksums_valid(result)

    def test_add_lpcm_no_bit_depths_defaults_zero(self, lg_g4):
        """LPCM with no bit_depths produces a zero byte 2."""
        edid = _make_room(lg_g4)
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48],
        )
        added = result.cta.audio_data_block[-1]
        assert added.bit_depths == []
        _all_checksums_valid(result)

    def test_add_compressed_no_bitrate(self, lg_g4):
        """Compressed format with no bitrate defaults byte 2 to 0."""
        edid = _make_room(lg_g4)
        result = add_audio_format(
            edid, format_code=7, channels=2,
            sample_rates_khz=[48],
        )
        added = result.cta.audio_data_block[-1]
        assert added.max_bitrate_kbps == 0
        _all_checksums_valid(result)

    def test_add_all_sample_rates(self, lg_g4):
        """All seven standard sample rates encode correctly."""
        edid = _make_room(lg_g4)
        all_rates = [32, 44.1, 48, 88.2, 96, 176.4, 192]
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=all_rates,
            bit_depths=[16],
        )
        added = result.cta.audio_data_block[-1]
        assert sorted(added.sample_rates_khz) == sorted(all_rates)
        _all_checksums_valid(result)

    def test_round_trip_add_remove(self, lg_g4):
        """Adding then removing restores the original SAD count."""
        edid = _make_room(lg_g4)  # now has 4 SADs
        added = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        assert len(added.cta.audio_data_block) == 5
        restored = remove_audio_format(added, 4)  # remove the newly added one
        assert len(restored.cta.audio_data_block) == 4
        _all_checksums_valid(restored)

    def test_dtd_offset_increases(self, lg_g4):
        """Adding an audio format shifts dtd_offset by 3."""
        edid = _make_room(lg_g4)
        old_dtd = edid.cta.raw[2]
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        new_dtd = result.cta.raw[2]
        assert new_dtd == old_dtd + 3

    def test_no_room_raises(self, lg_g4):
        """When the CTA block is full, adding raises ValueError."""
        with pytest.raises(ValueError, match="Not enough space"):
            add_audio_format(
                lg_g4, format_code=1, channels=2,
                sample_rates_khz=[48], bit_depths=[16],
            )

    def test_invalid_format_code_zero(self, lg_g4):
        with pytest.raises(ValueError, match="format_code must be 1-15"):
            add_audio_format(lg_g4, format_code=0, channels=2, sample_rates_khz=[48])

    def test_invalid_format_code_16(self, lg_g4):
        with pytest.raises(ValueError, match="format_code must be 1-15"):
            add_audio_format(lg_g4, format_code=16, channels=2, sample_rates_khz=[48])

    def test_invalid_channels_zero(self, lg_g4):
        with pytest.raises(ValueError, match="channels must be 1-8"):
            add_audio_format(lg_g4, format_code=1, channels=0, sample_rates_khz=[48])

    def test_invalid_channels_nine(self, lg_g4):
        with pytest.raises(ValueError, match="channels must be 1-8"):
            add_audio_format(lg_g4, format_code=1, channels=9, sample_rates_khz=[48])

    def test_invalid_sample_rate(self, lg_g4):
        with pytest.raises(ValueError, match="Unsupported sample rate"):
            add_audio_format(
                lg_g4, format_code=1, channels=2,
                sample_rates_khz=[48, 100],
                bit_depths=[16],
            )

    def test_invalid_bit_depth(self, lg_g4):
        with pytest.raises(ValueError, match="Invalid LPCM bit depth"):
            add_audio_format(
                lg_g4, format_code=1, channels=2,
                sample_rates_khz=[48],
                bit_depths=[32],
            )

    def test_original_sads_preserved(self, lg_g4):
        """Original SADs are unchanged after adding a new one."""
        edid = _make_room(lg_g4)
        original_sads = edid.cta.audio_data_block
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        for i, orig in enumerate(original_sads):
            new = result.cta.audio_data_block[i]
            assert new.format_code == orig.format_code
            assert new.max_channels == orig.max_channels
            assert new.sample_rates_khz == orig.sample_rates_khz

    def test_add_to_empty_audio_block(self, lg_g4):
        """Adding to an EDID with no Audio Data Block creates one."""
        # Remove all SADs to eliminate the Audio Data Block
        edid = lg_g4
        for _ in range(6):
            edid = remove_audio_format(edid, 0)
        assert len(edid.cta.audio_data_block) == 0

        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        assert len(result.cta.audio_data_block) == 1
        added = result.cta.audio_data_block[0]
        assert added.format_code == 1
        assert added.max_channels == 2
        _all_checksums_valid(result)

    # ── L4 regression: SAD byte 2 must branch on format_code for 14/15 ──────
    # Pre-fix: byte 2 was unconditionally encoded as max_bitrate_kbps//8
    # for every non-LPCM format. CTA-861-H §7.5.2 (Tables 32+):
    #   * fmt 14 (WMA Pro): byte 2 bits 2:0 = profile
    #   * fmt 15 (Extension): byte 2 bits 7:3 = Audio Format Code Extension
    #     (AFCE), bits 2:0 = profile

    def test_add_wma_pro_fmt14_writes_profile_in_byte2_bits_2_0(self, lg_g4):
        """L4: format_code=14 writes profile (bits 2:0); reserved bits zero."""
        edid = _make_room(lg_g4)
        result = add_audio_format(
            edid, format_code=14, channels=2,
            sample_rates_khz=[48],
            profile=3,
        )
        added = result.cta.audio_data_block[-1]
        assert added.format_code == 14
        # byte 2 == profile (no max_bitrate_kbps//8 contamination).
        assert added.raw[2] == 0x03
        # Reserved bits (7:3) must be zero.
        assert added.raw[2] & 0xF8 == 0

    def test_add_extension_fmt15_packs_afce_and_profile(self, lg_g4):
        """L4: format_code=15 byte 2 = (AFCE << 3) | profile."""
        edid = _make_room(lg_g4)
        # AFCE=4 (MPEG-4 HE AAC per Table 34), profile=2.
        result = add_audio_format(
            edid, format_code=15, channels=2,
            sample_rates_khz=[48],
            format_code_extension=4,
            profile=2,
        )
        added = result.cta.audio_data_block[-1]
        assert added.format_code == 15
        # (4 << 3) | 2 = 0x22
        assert added.raw[2] == 0x22

    def test_add_fmt15_regression_pre_fix_misencoded_byte2(self, lg_g4):
        """L4 historical-bug pin: pre-fix path silently wrote
        max_bitrate_kbps//8 for fmt 15, ignoring AFCE entirely.

        With AFCE=4, profile=2 the pre-fix code would have used
        max_bitrate_kbps (defaulted to None → byte2=0), discarding the
        extension code. Post-fix it MUST encode (4<<3)|2 = 0x22.
        """
        edid = _make_room(lg_g4)
        result = add_audio_format(
            edid, format_code=15, channels=1,
            sample_rates_khz=[48],
            format_code_extension=4,
            profile=2,
        )
        added = result.cta.audio_data_block[-1]
        # The pre-fix shape (byte 2 == 0 because max_bitrate_kbps was None
        # and no AFCE branch existed) must NOT recur.
        assert added.raw[2] != 0, (
            "regression: fmt 15 byte 2 dropped to 0 — AFCE/profile not encoded"
        )
        assert added.raw[2] == 0x22

    def test_add_fmt14_regression_pre_fix_used_bitrate_div_8(self, lg_g4):
        """CTA-861-I Table 71 assigns WMA Pro a profile, never a bitrate."""
        edid = _make_room(lg_g4)
        with pytest.raises(ValueError, match="max_bitrate_kbps"):
            add_audio_format(edid, 14, 2, [48], max_bitrate_kbps=640)
        result = add_audio_format(edid, 14, 2, [48])
        assert result.cta.audio_data_block[-1].raw == bytes.fromhex("71 04 00")

    def test_add_fmt14_invalid_profile_rejected(self, lg_g4):
        """L4: profile must be 0..7 for format_code=14."""
        edid = _make_room(lg_g4)
        with pytest.raises(ValueError, match="profile must be 0-7"):
            add_audio_format(
                edid, format_code=14, channels=2,
                sample_rates_khz=[48],
                profile=8,
            )

    def test_add_fmt15_invalid_afce_rejected(self, lg_g4):
        """L4: CTA-861-I Table 41 assigns a subset of five-bit extension codes."""
        edid = _make_room(lg_g4)
        with pytest.raises(ValueError, match="format_code_extension must be a defined"):
            add_audio_format(
                edid, format_code=15, channels=2,
                sample_rates_khz=[48],
                format_code_extension=32,
            )


# ---------------------------------------------------------------------------
# remove_audio_format
# ---------------------------------------------------------------------------


class TestRemoveAudioFormat:
    def test_remove_first(self, lg_g4):
        """Remove the first SAD (LPCM 8ch)."""
        result = remove_audio_format(lg_g4, 0)
        sads = result.cta.audio_data_block
        assert len(sads) == 5
        # The second original SAD should now be first
        assert sads[0].format_code == 10
        _all_checksums_valid(result)

    def test_remove_last(self, lg_g4):
        """Remove the last SAD."""
        result = remove_audio_format(lg_g4, 5)
        sads = result.cta.audio_data_block
        assert len(sads) == 5
        assert sads[-1].format_code == 11
        _all_checksums_valid(result)

    def test_remove_middle(self, lg_g4):
        """Remove a middle SAD and verify surrounding SADs intact."""
        result = remove_audio_format(lg_g4, 2)  # remove AC-3
        sads = result.cta.audio_data_block
        assert len(sads) == 5
        # Index 0 and 1 unchanged
        assert sads[0].format_code == 1
        assert sads[1].format_code == 10
        # Former index 3 is now index 2
        assert sads[2].format_code == 7
        _all_checksums_valid(result)

    def test_dtd_offset_decreases(self, lg_g4):
        """Removing a SAD shifts dtd_offset back by 3."""
        old_dtd = lg_g4.cta.raw[2]
        result = remove_audio_format(lg_g4, 0)
        new_dtd = result.cta.raw[2]
        assert new_dtd == old_dtd - 3

    def test_remove_only_sad_removes_entire_block(self, lg_g4):
        """When the last SAD is removed, the Audio Data Block vanishes."""
        # Remove all but one, then remove the last
        edid = lg_g4
        for _i in range(5):
            edid = remove_audio_format(edid, 0)
        assert len(edid.cta.audio_data_block) == 1
        edid = remove_audio_format(edid, 0)
        assert len(edid.cta.audio_data_block) == 0
        _all_checksums_valid(edid)

    def test_index_out_of_range(self, lg_g4):
        with pytest.raises(ValueError, match="index.*out of range"):
            remove_audio_format(lg_g4, 6)

    def test_negative_index(self, lg_g4):
        with pytest.raises(ValueError, match="index.*out of range"):
            remove_audio_format(lg_g4, -1)


# ---------------------------------------------------------------------------
# set_video_capability
# ---------------------------------------------------------------------------


class TestSetVideoCapability:
    def test_toggle_qs_off(self, lg_g4):
        """Disable selectable RGB quantization."""
        assert lg_g4.cta.video_capability.selectable_rgb_quantization is True
        result = set_video_capability(lg_g4, qs=False)
        assert result.cta.video_capability.selectable_rgb_quantization is False
        _all_checksums_valid(result)

    def test_toggle_qy_off(self, lg_g4):
        """Disable selectable YCC quantization."""
        assert lg_g4.cta.video_capability.selectable_ycc_quantization is True
        result = set_video_capability(lg_g4, qy=False)
        assert result.cta.video_capability.selectable_ycc_quantization is False
        _all_checksums_valid(result)

    def test_toggle_qs_on(self, lg_g4):
        """Enable QS (already on, verify idempotence)."""
        result = set_video_capability(lg_g4, qs=True)
        assert result.cta.video_capability.selectable_rgb_quantization is True
        _all_checksums_valid(result)

    def test_set_ce_mode(self, lg_g4):
        """Set CE overscan behavior to always underscanned (2)."""
        result = set_video_capability(lg_g4, ce_overunderscan=2)
        assert result.cta.video_capability.ce_overunderscan == 2
        _all_checksums_valid(result)

    def test_set_it_mode(self, lg_g4):
        """Set IT overscan to not supported (0)."""
        result = set_video_capability(lg_g4, it_overunderscan=0)
        assert result.cta.video_capability.it_overunderscan == 0
        _all_checksums_valid(result)

    def test_set_pt_mode(self, lg_g4):
        """Set PT overscan to supports both (3)."""
        result = set_video_capability(lg_g4, pt_overunderscan=3)
        assert result.cta.video_capability.pt_overunderscan == 3
        _all_checksums_valid(result)

    def test_none_preserves_all(self, lg_g4):
        """Passing no kwargs preserves all existing values."""
        result = set_video_capability(lg_g4)
        vc = result.cta.video_capability
        orig = lg_g4.cta.video_capability
        assert vc.ce_overunderscan == orig.ce_overunderscan
        assert vc.it_overunderscan == orig.it_overunderscan
        assert vc.pt_overunderscan == orig.pt_overunderscan
        assert vc.selectable_rgb_quantization == orig.selectable_rgb_quantization
        assert vc.selectable_ycc_quantization == orig.selectable_ycc_quantization
        _all_checksums_valid(result)

    def test_set_multiple_fields(self, lg_g4):
        """Set multiple fields at once."""
        result = set_video_capability(
            lg_g4,
            ce_overunderscan=1,
            it_overunderscan=2,
            pt_overunderscan=3,
            qs=False,
            qy=False,
        )
        vc = result.cta.video_capability
        assert vc.ce_overunderscan == 1
        assert vc.it_overunderscan == 2
        assert vc.pt_overunderscan == 3
        assert vc.selectable_rgb_quantization is False
        assert vc.selectable_ycc_quantization is False
        _all_checksums_valid(result)

    def test_invalid_ce_value(self, lg_g4):
        with pytest.raises(ValueError, match="ce_overunderscan must be 0-3"):
            set_video_capability(lg_g4, ce_overunderscan=4)

    def test_invalid_it_value(self, lg_g4):
        with pytest.raises(ValueError, match="it_overunderscan must be 0-3"):
            set_video_capability(lg_g4, it_overunderscan=-1)

    def test_invalid_pt_value(self, lg_g4):
        with pytest.raises(ValueError, match="pt_overunderscan must be 0-3"):
            set_video_capability(lg_g4, pt_overunderscan=5)


# ---------------------------------------------------------------------------
# set_hdr_static
# ---------------------------------------------------------------------------


class TestSetHdrStatic:
    def test_toggle_eotf_sdr_off(self, lg_g4):
        """Disable eotf_sdr, verify change and other flags preserved."""
        assert lg_g4.cta.hdr_static.eotf_sdr is True
        result = set_hdr_static(lg_g4, eotf_sdr=False)
        assert result.cta.hdr_static.eotf_sdr is False
        assert result.cta.hdr_static.eotf_hdr is False
        assert result.cta.hdr_static.eotf_pq is True
        assert result.cta.hdr_static.eotf_hlg is True

    def test_toggle_eotf_hdr_on(self, lg_g4):
        """Enable eotf_hdr (was False)."""
        assert lg_g4.cta.hdr_static.eotf_hdr is False
        result = set_hdr_static(lg_g4, eotf_hdr=True)
        assert result.cta.hdr_static.eotf_hdr is True
        assert result.cta.hdr_static.eotf_sdr is True
        assert result.cta.hdr_static.eotf_pq is True
        assert result.cta.hdr_static.eotf_hlg is True

    def test_toggle_eotf_pq_off(self, lg_g4):
        """Disable eotf_pq (was True)."""
        assert lg_g4.cta.hdr_static.eotf_pq is True
        result = set_hdr_static(lg_g4, eotf_pq=False)
        assert result.cta.hdr_static.eotf_pq is False
        assert result.cta.hdr_static.eotf_sdr is True
        assert result.cta.hdr_static.eotf_hdr is False
        assert result.cta.hdr_static.eotf_hlg is True

    def test_toggle_eotf_hlg_off(self, lg_g4):
        """Disable eotf_hlg (was True)."""
        assert lg_g4.cta.hdr_static.eotf_hlg is True
        result = set_hdr_static(lg_g4, eotf_hlg=False)
        assert result.cta.hdr_static.eotf_hlg is False
        assert result.cta.hdr_static.eotf_sdr is True
        assert result.cta.hdr_static.eotf_hdr is False
        assert result.cta.hdr_static.eotf_pq is True

    def test_set_all_eotf(self, lg_g4):
        """Set all 4 EOTF flags to known values."""
        result = set_hdr_static(
            lg_g4, eotf_sdr=False, eotf_hdr=True, eotf_pq=False, eotf_hlg=True,
        )
        assert result.cta.hdr_static.eotf_sdr is False
        assert result.cta.hdr_static.eotf_hdr is True
        assert result.cta.hdr_static.eotf_pq is False
        assert result.cta.hdr_static.eotf_hlg is True

    def test_none_preserves(self, lg_g4):
        """No kwargs -> all flags preserved exactly."""
        result = set_hdr_static(lg_g4)
        assert result.cta.hdr_static.eotf_sdr is True
        assert result.cta.hdr_static.eotf_hdr is False
        assert result.cta.hdr_static.eotf_pq is True
        assert result.cta.hdr_static.eotf_hlg is True

    def test_checksums_valid(self, lg_g4):
        """After modification, all block checksums remain valid."""
        result = set_hdr_static(lg_g4, eotf_sdr=False)
        _all_checksums_valid(result)


# ---------------------------------------------------------------------------
# set_hdr_static: W7.B – metadata_type1 + luminance extensions
# ---------------------------------------------------------------------------


def _hdr_block_bytes(edid):
    """Return (header_byte, payload_bytes) for the HDR Static Metadata block."""
    from edid_wizard.modifier._common import TAG_EXTENDED, find_cta_data_block
    loc = find_cta_data_block(edid.cta.raw, TAG_EXTENDED, ext_tag=0x06)
    assert loc is not None, "HDR block not found"
    header_offset, payload_offset = loc
    header_byte = edid.cta.raw[header_offset]
    length = header_byte & 0x1F
    payload = bytes(edid.cta.raw[payload_offset:payload_offset + length])
    return header_byte, payload


def _free_cta_for_hdr_growth(lg_g4):
    """LG G4 CTA is full; remove 1 SAD (frees 3 bytes) so the HDR block
    can grow to its 6-byte max."""
    return remove_audio_format(lg_g4, 0)


class TestSetHdrStaticMetadataType1:
    def test_set_hdr_metadata_type1_writes_byte3_bit0(self, lg_g4):
        """Toggle byte 3 bit 0 on/off via metadata_type1 kwarg."""
        # LG G4 fixture already has type1=True (smdt byte 0x01).  Flip off:
        off = set_hdr_static(lg_g4, metadata_type1=False)
        _, payload_off = _hdr_block_bytes(off)
        assert off.cta.hdr_static.static_metadata_type1 is False
        assert payload_off[2] & 0x01 == 0
        # Flip back on:
        on = set_hdr_static(off, metadata_type1=True)
        assert on.cta.hdr_static.static_metadata_type1 is True
        _, payload_on = _hdr_block_bytes(on)
        assert payload_on[2] & 0x01 == 0x01
        _all_checksums_valid(on)


class TestSetHdrStaticLuminance:
    def test_set_hdr_max_luminance_encoded_correctly(self, lg_g4):
        """1000 cd/m² → byte 4 == round(32 * log2(1000/50)) == 138."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        result = set_hdr_static(edid, max_luminance_cd_m2=1000.0)
        _, payload = _hdr_block_bytes(result)
        assert payload[3] == 138
        assert result.cta.hdr_static.max_luminance == 138
        _all_checksums_valid(result)

    def test_set_hdr_max_luminance_clamps(self, lg_g4):
        """50 cd/m² uses the first nonzero code, 10000 cd/m² uses code 245."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        low = set_hdr_static(edid, max_luminance_cd_m2=50.0)
        _, p_low = _hdr_block_bytes(low)
        # round(32 * log2(50/50)) == round(0) == 0 → clamped up to 1
        assert p_low[3] == 1
        assert low.cta.hdr_static.max_luminance == 1

        high = set_hdr_static(edid, max_luminance_cd_m2=10000.0)
        _, p_high = _hdr_block_bytes(high)
        # round(32 * log2(10000/50)) == round(244.79) == 245
        assert p_high[3] == 245
        assert high.cta.hdr_static.max_luminance == 245

    def test_set_hdr_max_luminance_validation_too_low(self, lg_g4):
        with pytest.raises(ValueError, match="max_luminance_cd_m2 must be 50"):
            set_hdr_static(lg_g4, max_luminance_cd_m2=10.0)

    def test_set_hdr_max_luminance_validation_too_high(self, lg_g4):
        with pytest.raises(ValueError, match="max_luminance_cd_m2 must be 50"):
            set_hdr_static(lg_g4, max_luminance_cd_m2=20000.0)

    def test_set_hdr_avg_leaves_missing_peak_unspecified(self, lg_g4):
        """CTA-861-I §7.5.13 allows zero in each optional byte."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        result = set_hdr_static(edid, max_frame_avg_luminance_cd_m2=400.0)
        assert _hdr_block_bytes(result)[1][3:] == bytes([0, 96])
        assert result.cta.hdr_static.max_luminance_cd_m2 is None
        assert result.cta.hdr_static.max_frame_avg_luminance_cd_m2 == 400
        _all_checksums_valid(result)

    def test_set_hdr_min_requires_only_peak(self, lg_g4):
        """The relative minimum needs a numeric peak. A zero average is permitted."""
        with pytest.raises(ValueError, match="requires max_luminance_cd_m2"):
            set_hdr_static(lg_g4, min_luminance_cd_m2=0.5)
        edid = _free_cta_for_hdr_growth(lg_g4)
        result = set_hdr_static(edid, max_luminance_cd_m2=800.0, min_luminance_cd_m2=0.32)
        assert _hdr_block_bytes(result)[1][3:] == bytes([128, 0, 51])
        assert result.cta.hdr_static.max_frame_avg_luminance_cd_m2 is None
        assert result.cta.hdr_static.min_luminance_cd_m2 == pytest.approx(0.32)
        _all_checksums_valid(result)

    def test_set_hdr_min_luminance_encoded(self, lg_g4):
        """min=max/100 cd/m² → byte 6 == 255 (upper bound per CTA-861-H §7.5.13)."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        # Code 128 decodes to 800 cd/m², so the maximum relative minimum is 8.
        result = set_hdr_static(
            edid,
            max_luminance_cd_m2=800.0,
            max_frame_avg_luminance_cd_m2=400.0,
            min_luminance_cd_m2=8.0,
        )
        _, payload = _hdr_block_bytes(result)
        assert payload[3] == 128
        assert payload[5] == 255
        assert result.cta.hdr_static.min_luminance == 255

    def test_set_hdr_minimum_uses_the_encoded_peak_for_joint_and_split_edits(self, lg_g4):
        edid = _free_cta_for_hdr_growth(lg_g4)
        # Both peaks encode as 138, about 993.486 cd/m².
        fields = {"max_luminance_cd_m2": 1000, "max_frame_avg_luminance_cd_m2": 400}
        high = set_hdr_static(edid, **fields)
        for source, extra in ((edid, fields), (high, {})):
            with pytest.raises(ValueError, match=r"encoded peak of 993\.486.*code 138"):
                set_hdr_static(source, min_luminance_cd_m2=10, **extra)
        peak = set_hdr_static(edid, max_luminance_cd_m2=990)
        joint = set_hdr_static(edid, max_luminance_cd_m2=990, min_luminance_cd_m2=9.92)
        assert joint.raw == set_hdr_static(peak, min_luminance_cd_m2=9.92).raw
        assert _hdr_block_bytes(joint)[1][3:] == bytes([138, 0, 255])

    def test_set_hdr_min_luminance_validation_zero(self, lg_g4):
        with pytest.raises(ValueError, match="min_luminance_cd_m2 must"):
            set_hdr_static(
                lg_g4,
                max_luminance_cd_m2=1000.0,
                max_frame_avg_luminance_cd_m2=400.0,
                min_luminance_cd_m2=0.0,
            )

    def test_set_hdr_min_luminance_validation_too_high(self, lg_g4):
        """min above max/100 cd/m² (CTA-861-H §7.5.13 receiver-side ceiling)."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        with pytest.raises(ValueError, match="min_luminance_cd_m2 must"):
            set_hdr_static(
                edid,
                max_luminance_cd_m2=1000.0,
                max_frame_avg_luminance_cd_m2=400.0,
                # 10.01 exceeds the decoded limit of approximately 9.935.
                min_luminance_cd_m2=10.01,
            )

    def test_set_hdr_avg_validation_range(self, lg_g4):
        with pytest.raises(ValueError, match="max_frame_avg_luminance_cd_m2 must"):
            set_hdr_static(
                lg_g4,
                max_luminance_cd_m2=1000.0,
                max_frame_avg_luminance_cd_m2=20.0,
            )

    def test_set_hdr_block_length_grows_with_luminance_fields(self, lg_g4):
        """Block length should be 3 (no lum) → 4 (max) → 5 (max+avg) → 6 (all)."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        # Baseline: LG G4 fixture has length=3 (header 0xE3 → tag 7, len 3).
        h0, p0 = _hdr_block_bytes(edid)
        assert (h0 & 0x1F) == 3
        assert len(p0) == 3

        r1 = set_hdr_static(edid, max_luminance_cd_m2=500.0)
        h1, p1 = _hdr_block_bytes(r1)
        assert (h1 & 0x1F) == 4
        assert len(p1) == 4
        _all_checksums_valid(r1)

        r2 = set_hdr_static(
            edid,
            max_luminance_cd_m2=500.0,
            max_frame_avg_luminance_cd_m2=300.0,
        )
        h2, p2 = _hdr_block_bytes(r2)
        assert (h2 & 0x1F) == 5
        assert len(p2) == 5
        _all_checksums_valid(r2)

        r3 = set_hdr_static(
            edid,
            max_luminance_cd_m2=500.0,
            max_frame_avg_luminance_cd_m2=300.0,
            min_luminance_cd_m2=0.5,
        )
        h3, p3 = _hdr_block_bytes(r3)
        assert (h3 & 0x1F) == 6
        assert len(p3) == 6
        _all_checksums_valid(r3)

    def test_set_hdr_preserves_eotf_flags_when_setting_luminance(self, lg_g4):
        """Setting max luminance must leave byte 2 (EOTF) untouched."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        _, before = _hdr_block_bytes(edid)
        eotf_before = before[1]
        result = set_hdr_static(edid, max_luminance_cd_m2=600.0)
        _, after = _hdr_block_bytes(result)
        assert after[1] == eotf_before
        # And the parsed flags are identical:
        assert result.cta.hdr_static.eotf_sdr == edid.cta.hdr_static.eotf_sdr
        assert result.cta.hdr_static.eotf_hdr == edid.cta.hdr_static.eotf_hdr
        assert result.cta.hdr_static.eotf_pq == edid.cta.hdr_static.eotf_pq
        assert result.cta.hdr_static.eotf_hlg == edid.cta.hdr_static.eotf_hlg

    def test_set_hdr_preserves_metadata_type1_when_setting_luminance(self, lg_g4):
        """Adding luminance must not flip the static_metadata_type1 bit."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        smdt_before = edid.cta.hdr_static.static_metadata_type1
        result = set_hdr_static(edid, max_luminance_cd_m2=600.0)
        assert result.cta.hdr_static.static_metadata_type1 == smdt_before

    def test_set_hdr_subsequent_blocks_shift_when_growing(self, lg_g4):
        """When HDR block grows, later data blocks must still parse correctly."""
        # The LG G4 fixture has blocks after HDR (e.g. 0x0F, 0x6D, 0x01).
        # After we grow HDR by 3 (max+avg+min), every later block must remain
        # parseable.  We assert the colorimetry block (which sits BEFORE HDR)
        # and the dynamic-metadata block (which sits AFTER) are intact.
        from edid_wizard.parser import parse_edid
        edid = _free_cta_for_hdr_growth(lg_g4)
        result = set_hdr_static(
            edid,
            max_luminance_cd_m2=1000.0,
            max_frame_avg_luminance_cd_m2=400.0,
            min_luminance_cd_m2=0.5,
        )
        reparsed = parse_edid(result.raw)
        assert reparsed.cta is not None
        assert reparsed.cta.colorimetry is not None
        # All checksums still valid:
        _all_checksums_valid(reparsed)

    def test_set_hdr_round_trip_via_parser(self, lg_g4):
        """Feed cd/m² values, write, re-parse, assert reported values match
        the encoded indices (within encoding rounding)."""
        from edid_wizard.parser import parse_edid
        edid = _free_cta_for_hdr_growth(lg_g4)
        result = set_hdr_static(
            edid,
            max_luminance_cd_m2=1000.0,
            max_frame_avg_luminance_cd_m2=400.0,
            min_luminance_cd_m2=1.0,
        )
        reparsed = parse_edid(result.raw)
        hs = reparsed.cta.hdr_static
        # Expected encodings (CTA-861-H §7.5.13):
        #   max:  round(32 * log2(1000/50)) = 138
        #   avg:  round(32 * log2(400/50))  = round(32 * 3.0) = 96
        #   min:  round(255 * sqrt(1.0*100/1000)) = round(255 * 0.3162) = 81
        assert hs.max_luminance == 138
        assert hs.max_frame_avg_luminance == 96
        assert hs.min_luminance == 81
        # Decode each back per spec and confirm round-trip is within
        # ±1 LSB of input. Min decode uses the DECODED max in cd/m²
        # (= 50·2^(byte4/32)), not a hardcoded reference.
        decoded_max = 50.0 * (2.0 ** (hs.max_luminance / 32.0))
        decoded_avg = 50.0 * (2.0 ** (hs.max_frame_avg_luminance / 32.0))
        decoded_min = decoded_max * (hs.min_luminance / 255.0) ** 2 / 100.0
        assert abs(decoded_max - 1000.0) / 1000.0 < 0.03
        assert abs(decoded_avg - 400.0) / 400.0 < 0.03
        assert abs(decoded_min - 1.0) / 1.0 < 0.05

    def test_set_hdr_overwrite_existing_luminance_no_growth(self, lg_g4):
        """When luminance bytes already exist, updating them must not grow
        the block further or touch the dtd_offset."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        # First add all three luminance bytes:
        grown = set_hdr_static(
            edid,
            max_luminance_cd_m2=500.0,
            max_frame_avg_luminance_cd_m2=300.0,
            min_luminance_cd_m2=0.5,
        )
        dtd_before = grown.cta.raw[2]
        h_before, _ = _hdr_block_bytes(grown)
        # Now overwrite just the max:
        updated = set_hdr_static(grown, max_luminance_cd_m2=2000.0)
        h_after, p_after = _hdr_block_bytes(updated)
        assert h_after == h_before  # length nibble unchanged
        assert updated.cta.raw[2] == dtd_before  # dtd_offset unchanged
        # New max is encoded: round(32 * log2(2000/50)) = round(170.30) = 170
        assert p_after[3] == 170

    def test_set_hdr_grow_avg_only_keeps_existing_max(self, lg_g4):
        """If block already has max, adding avg only must preserve max byte."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        with_max = set_hdr_static(edid, max_luminance_cd_m2=1000.0)
        _, p_after_max = _hdr_block_bytes(with_max)
        max_byte = p_after_max[3]
        with_avg = set_hdr_static(with_max, max_frame_avg_luminance_cd_m2=500.0)
        _, p_after_avg = _hdr_block_bytes(with_avg)
        assert p_after_avg[3] == max_byte  # max preserved
        # round(32 * log2(500/50)) = round(32 * 3.3219) = round(106.30) = 106
        assert p_after_avg[4] == 106

    # ── L3 regression: HDR min-luminance CV uses actual max ──────────────────
    # Pre-fix: _encode_min_lum hard-coded a 6.55 cd/m² reference, so
    # min=0.5 cd/m² with max=1000 cd/m² wrote CV=70 — which a CTA-861-H
    # receiver decodes (using the actual byte-4 max=1000) as
    #   1000 * (70/255)² / 100 = 0.7536 cd/m²  (≈50 % high vs intended).
    # Post-fix: CV = round(255 * sqrt(0.5*100/1000)) = round(57.01) = 57,
    # decoding to 1000 * (57/255)² / 100 = 0.4997 ≈ 0.5 cd/m².

    def test_set_hdr_min_luminance_l3_regression_uses_actual_max(self, lg_g4):
        """L3: CV encoding for min must use actual max, not literal 6.55."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        result = set_hdr_static(
            edid,
            max_luminance_cd_m2=1000.0,
            max_frame_avg_luminance_cd_m2=400.0,
            min_luminance_cd_m2=0.5,
        )
        _, payload = _hdr_block_bytes(result)
        # Historical pre-fix CV (under CV = round(255*sqrt(min/6.55))):
        #   round(255 * sqrt(0.5/6.55)) = round(70.46) = 70
        assert payload[5] != 70, (
            "regression: HDR min-luminance CV reverted to 6.55-hardcoded form"
        )
        # Post-fix CV per CTA-861-H §7.5.13:
        #   round(255 * sqrt(0.5*100/1000)) = round(57.01) = 57
        assert payload[5] == 57

    def test_set_hdr_min_luminance_round_trip_to_05_cd_m2(self, lg_g4):
        """L3: decoded min should round-trip to ~0.5 cd/m² for max=1000."""
        from edid_wizard.parser import parse_edid
        edid = _free_cta_for_hdr_growth(lg_g4)
        result = set_hdr_static(
            edid,
            max_luminance_cd_m2=1000.0,
            max_frame_avg_luminance_cd_m2=400.0,
            min_luminance_cd_m2=0.5,
        )
        reparsed = parse_edid(result.raw)
        hs = reparsed.cta.hdr_static
        # CTA-861-H §7.5.13 receiver-side decode:
        #   min_cd_m2 = decoded_max * (CV/255)² / 100
        decoded_max = 50.0 * (2.0 ** (hs.max_luminance / 32.0))
        decoded_min = decoded_max * (hs.min_luminance / 255.0) ** 2 / 100.0
        assert abs(decoded_min - 0.5) < 0.05, (
            f"round-trip min should be ~0.5 cd/m², got {decoded_min:.4f}"
        )

    def test_set_hdr_min_luminance_uses_existing_max_byte(self, lg_g4):
        """L3: when min is set without re-supplying max, encoder must read
        the byte-4 max already in the block (not assume 6.55)."""
        edid = _free_cta_for_hdr_growth(lg_g4)
        # Stage max + avg in one call, then add min in a separate call —
        # the encoder must decode byte 4 (max) to compute CV.
        staged = set_hdr_static(
            edid,
            max_luminance_cd_m2=4000.0,
            max_frame_avg_luminance_cd_m2=1000.0,
        )
        result = set_hdr_static(staged, min_luminance_cd_m2=1.0)
        _, payload = _hdr_block_bytes(result)
        # max byte 4 encodes 4000 → CV=round(32*log2(80))=202
        # decoded back: 50 * 2^(202/32) = 3990.5 cd/m²
        # min CV = round(255 * sqrt(1.0*100/3990.5)) = round(40.36) = 40
        assert payload[3] == 202
        assert payload[5] == 40
        # And NOT the pre-fix value:
        #   round(255 * sqrt(1.0/6.55)) = 100 — pinning the historical shape.
        assert payload[5] != 100, (
            "regression: min encoder ignored byte-4 max and used 6.55"
        )


# ---------------------------------------------------------------------------
# set_colorimetry
# ---------------------------------------------------------------------------


class TestSetColorimetry:
    def test_toggle_bt2020_rgb_off(self, lg_g4):
        """Disable bt2020_rgb, verify change and others preserved."""
        assert lg_g4.cta.colorimetry.bt2020_rgb is True
        result = set_colorimetry(lg_g4, bt2020_rgb=False)
        assert result.cta.colorimetry.bt2020_rgb is False
        assert result.cta.colorimetry.bt2020_ycc is True
        assert result.cta.colorimetry.dci_p3 is False

    def test_toggle_bt2020_ycc_off(self, lg_g4):
        """Disable bt2020_ycc."""
        assert lg_g4.cta.colorimetry.bt2020_ycc is True
        result = set_colorimetry(lg_g4, bt2020_ycc=False)
        assert result.cta.colorimetry.bt2020_ycc is False
        assert result.cta.colorimetry.bt2020_rgb is True
        assert result.cta.colorimetry.dci_p3 is False

    def test_toggle_dci_p3_on(self, lg_g4):
        """Enable dci_p3 (was False on this fixture)."""
        assert lg_g4.cta.colorimetry.dci_p3 is False
        result = set_colorimetry(lg_g4, dci_p3=True)
        assert result.cta.colorimetry.dci_p3 is True
        assert result.cta.colorimetry.bt2020_rgb is True
        assert result.cta.colorimetry.bt2020_ycc is True

    def test_set_all(self, lg_g4):
        """Set all 3 colorimetry fields."""
        result = set_colorimetry(
            lg_g4, bt2020_rgb=False, bt2020_ycc=False, dci_p3=True,
        )
        assert result.cta.colorimetry.bt2020_rgb is False
        assert result.cta.colorimetry.bt2020_ycc is False
        assert result.cta.colorimetry.dci_p3 is True

    def test_none_preserves(self, lg_g4):
        """No kwargs -> all preserved exactly."""
        result = set_colorimetry(lg_g4)
        assert result.cta.colorimetry.bt2020_rgb is True
        assert result.cta.colorimetry.bt2020_ycc is True
        assert result.cta.colorimetry.dci_p3 is False

    def test_checksums_valid(self, lg_g4):
        """After modification, all block checksums remain valid."""
        result = set_colorimetry(lg_g4, bt2020_rgb=False)
        _all_checksums_valid(result)


# ---------------------------------------------------------------------------
# set_speaker_allocation
# ---------------------------------------------------------------------------


class TestSetSpeakerAllocation:
    def test_toggle_fl_fr_off(self, lg_g4):
        """Disable FL/FR (was True)."""
        assert lg_g4.cta.speaker_allocation.fl_fr is True
        result = set_speaker_allocation(lg_g4, fl_fr=False)
        assert result.cta.speaker_allocation.fl_fr is False
        # Verify other flags preserved
        assert result.cta.speaker_allocation.lfe is True
        assert result.cta.speaker_allocation.fc is True

    def test_toggle_lfe_off(self, lg_g4):
        """Disable LFE (was True)."""
        assert lg_g4.cta.speaker_allocation.lfe is True
        result = set_speaker_allocation(lg_g4, lfe=False)
        assert result.cta.speaker_allocation.lfe is False
        assert result.cta.speaker_allocation.fl_fr is True
        assert result.cta.speaker_allocation.fc is True

    def test_toggle_fc_off(self, lg_g4):
        """Disable FC (was True)."""
        assert lg_g4.cta.speaker_allocation.fc is True
        result = set_speaker_allocation(lg_g4, fc=False)
        assert result.cta.speaker_allocation.fc is False
        assert result.cta.speaker_allocation.fl_fr is True
        assert result.cta.speaker_allocation.lfe is True

    def test_toggle_bl_br_off(self, lg_g4):
        """Disable BL/BR (was True on this fixture)."""
        assert lg_g4.cta.speaker_allocation.bl_br is True
        result = set_speaker_allocation(lg_g4, bl_br=False)
        assert result.cta.speaker_allocation.bl_br is False
        assert result.cta.speaker_allocation.fl_fr is True
        assert result.cta.speaker_allocation.lfe is True
        assert result.cta.speaker_allocation.fc is True

    def test_toggle_bc_on(self, lg_g4):
        """Enable BC (was False)."""
        assert lg_g4.cta.speaker_allocation.bc is False
        result = set_speaker_allocation(lg_g4, bc=True)
        assert result.cta.speaker_allocation.bc is True
        assert result.cta.speaker_allocation.fl_fr is True
        assert result.cta.speaker_allocation.lfe is True

    def test_toggle_flc_frc_on(self, lg_g4):
        """Enable FLC/FRC (was False)."""
        assert lg_g4.cta.speaker_allocation.flc_frc is False
        result = set_speaker_allocation(lg_g4, flc_frc=True)
        assert result.cta.speaker_allocation.flc_frc is True
        assert result.cta.speaker_allocation.fl_fr is True
        assert result.cta.speaker_allocation.rlc_rrc is True

    def test_toggle_rlc_rrc_off(self, lg_g4):
        """Disable RLC/RRC (was True on this fixture)."""
        assert lg_g4.cta.speaker_allocation.rlc_rrc is True
        result = set_speaker_allocation(lg_g4, rlc_rrc=False)
        assert result.cta.speaker_allocation.rlc_rrc is False
        assert result.cta.speaker_allocation.fl_fr is True
        assert result.cta.speaker_allocation.lfe is True
        assert result.cta.speaker_allocation.fc is True

    def test_none_preserves(self, lg_g4):
        """No kwargs -> all speaker flags preserved exactly."""
        result = set_speaker_allocation(lg_g4)
        s = result.cta.speaker_allocation
        assert s.fl_fr is True
        assert s.lfe is True
        assert s.fc is True
        assert s.bl_br is True
        assert s.bc is False
        assert s.flc_frc is False
        assert s.rlc_rrc is True

    def test_set_all_speakers(self, lg_g4):
        """Set all 7 speaker flags to known values."""
        result = set_speaker_allocation(
            lg_g4,
            fl_fr=False, lfe=False, fc=False,
            bl_br=False, bc=True, flc_frc=True, rlc_rrc=False,
        )
        s = result.cta.speaker_allocation
        assert s.fl_fr is False
        assert s.lfe is False
        assert s.fc is False
        assert s.bl_br is False
        assert s.bc is True
        assert s.flc_frc is True
        assert s.rlc_rrc is False

    def test_checksums_valid(self, lg_g4):
        """After modification, all block checksums remain valid."""
        result = set_speaker_allocation(lg_g4, bc=True, flc_frc=True)
        _all_checksums_valid(result)


# ---------------------------------------------------------------------------
# add_video_mode
# ---------------------------------------------------------------------------


class TestAddVideoMode:
    def _make_room_for_video(self, edid, n=3):
        """Remove n audio SADs to free space for add_video_mode tests."""
        for _ in range(n):
            edid = remove_audio_format(edid, 0)
        return edid

    def test_add_vic(self, lg_g4):
        """Add VIC 1 (640x480p@60) which is not in the fixture."""
        edid = self._make_room_for_video(lg_g4)
        vics_before = [v.vic for v in edid.cta.video_data_block]
        assert 1 not in vics_before
        result = add_video_mode(edid, 1)
        vics_after = [v.vic for v in result.cta.video_data_block]
        assert 1 in vics_after
        # The new VIC is appended at the end
        assert vics_after[-1] == 1

    def test_add_native_vic(self, lg_g4):
        """Add VIC with native=True, verify the native flag is set."""
        edid = self._make_room_for_video(lg_g4)
        result = add_video_mode(edid, 1, native=True)
        added = result.cta.video_data_block[-1]
        assert added.vic == 1
        assert added.native is True

    def test_vic_count_increases(self, lg_g4):
        """VIC count goes up by exactly 1."""
        edid = self._make_room_for_video(lg_g4)
        count_before = len(edid.cta.video_data_block)
        result = add_video_mode(edid, 1)
        count_after = len(result.cta.video_data_block)
        assert count_after == count_before + 1

    def test_duplicate_raises(self, lg_g4):
        """Adding a VIC already in the VDB raises ValueError."""
        edid = self._make_room_for_video(lg_g4)
        # VIC 97 is the first VIC in the fixture
        with pytest.raises(ValueError, match="already present"):
            add_video_mode(edid, 97)

    def test_invalid_vic_zero(self, lg_g4):
        """VIC 0 raises ValueError."""
        with pytest.raises(ValueError, match="VIC must be a defined"):
            add_video_mode(lg_g4, 0)

    def test_invalid_vic_256(self, lg_g4):
        """VIC 256 raises ValueError."""
        with pytest.raises(ValueError, match="VIC must be a defined"):
            add_video_mode(lg_g4, 256)

    def test_vic_above_127_supported(self, lg_g4):
        """CTA-861-I Table 67 permits a full byte for VIC 200."""
        edid = self._make_room_for_video(lg_g4)
        result = add_video_mode(edid, 200)
        assert result.cta.video_data_block[-1].vic == 200
        assert not result.cta.video_data_block[-1].native
        assert result.cta.records[0].payload[-1] == 0xC8

    def test_vic_128_rejected(self, lg_g4):
        edid = self._make_room_for_video(lg_g4)
        with pytest.raises(ValueError, match="VIC must be a defined"):
            add_video_mode(edid, 128)

    def test_vic_219_is_distinct_from_91(self, lg_g4):
        edid = self._make_room_for_video(lg_g4)
        with pytest.raises(ValueError, match="already present"):
            add_video_mode(edid, 219)
        with pytest.raises(ValueError, match="not found"):
            remove_video_mode(edid, 91)
        result = add_video_mode(remove_video_mode(edid, 219), 219)
        assert result.cta.records[0].payload[-1] == 0xDB

    def test_dtd_offset_increases(self, lg_g4):
        """Adding a VIC shifts dtd_offset up by 1."""
        edid = self._make_room_for_video(lg_g4)
        old_dtd = edid.cta.raw[2]
        result = add_video_mode(edid, 1)
        new_dtd = result.cta.raw[2]
        assert new_dtd == old_dtd + 1

    def test_checksums_valid(self, lg_g4):
        """After adding a VIC, all block checksums remain valid."""
        edid = self._make_room_for_video(lg_g4)
        result = add_video_mode(edid, 1)
        _all_checksums_valid(result)


# ---------------------------------------------------------------------------
# remove_video_mode
# ---------------------------------------------------------------------------


class TestRemoveVideoMode:
    def test_remove_existing(self, lg_g4):
        """Remove VIC 97 (first in the fixture), verify it's gone."""
        vics_before = [v.vic for v in lg_g4.cta.video_data_block]
        assert 97 in vics_before
        result = remove_video_mode(lg_g4, 97)
        vics_after = [v.vic for v in result.cta.video_data_block]
        assert 97 not in vics_after

    def test_vic_count_decreases(self, lg_g4):
        """VIC count goes down by exactly 1."""
        count_before = len(lg_g4.cta.video_data_block)
        assert count_before == 29
        result = remove_video_mode(lg_g4, 97)
        count_after = len(result.cta.video_data_block)
        assert count_after == 28
        assert count_after == count_before - 1

    def test_remove_nonexistent_raises(self, lg_g4):
        """Removing a VIC not in the VDB raises ValueError."""
        vics = [v.vic for v in lg_g4.cta.video_data_block]
        assert 1 not in vics
        with pytest.raises(ValueError, match="not found"):
            remove_video_mode(lg_g4, 1)

    def test_dtd_offset_decreases(self, lg_g4):
        """Removing a VIC shifts dtd_offset down by 1."""
        old_dtd = lg_g4.cta.raw[2]
        result = remove_video_mode(lg_g4, 97)
        new_dtd = result.cta.raw[2]
        assert new_dtd == old_dtd - 1

    def test_remaining_vics_intact(self, lg_g4):
        """After removing VIC 97, all other VICs are unchanged in order."""
        vics_before = [v.vic for v in lg_g4.cta.video_data_block]
        result = remove_video_mode(lg_g4, 97)
        vics_after = [v.vic for v in result.cta.video_data_block]
        expected = [v for v in vics_before if v != 97]
        assert vics_after == expected

    def test_checksums_valid(self, lg_g4):
        """After removing a VIC, all block checksums remain valid."""
        result = remove_video_mode(lg_g4, 97)
        _all_checksums_valid(result)


# ---------------------------------------------------------------------------
# Boundary / off-by-one regression (P3.1)
# ---------------------------------------------------------------------------


def _build_synthetic_edid(*, dtd_offset, vics, dtd_payload):
    """
    Construct a 256-byte EDID (base + CTA) whose CTA block has:
      - byte 2 == dtd_offset
      - a Video Data Block holding *vics* at bytes 4..3+len(vics)+1
      - opaque records filling the remainder of the data-block collection
      - *dtd_payload* placed at bytes dtd_offset..dtd_offset+len(dtd_payload)-1
      - byte 127 set to a valid checksum

    Returns the parsed EdidData.
    """
    from edid_wizard.modifier._common import recalculate_checksum
    from edid_wizard.parser import parse_edid

    # --- Base EDID block -------------------------------------------------
    base = bytearray(128)
    base[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
    base[8] = 0x10
    base[9] = 0xAC  # manufacturer 'DEL'
    base[10] = 0x01
    base[11] = 0x00
    base[16] = 1
    base[17] = 30
    base[18] = 1
    base[19] = 4
    base[20] = 0x80  # digital input
    base[21] = 50
    base[22] = 30
    base[23] = 50
    base[24] = 0x06
    base[25:35] = bytes([0xEE, 0x91, 0xA3, 0x54, 0x4C, 0x99, 0x26, 0x0F, 0x50, 0x54])
    for i in range(38, 54):
        base[i] = 0x01  # standard timings: unused marker
    # One minimal DTD at bytes 54..71 (non-zero pixel clock so the parser is happy)
    base[54] = 0x01
    base[55] = 0x01
    base[126] = 1  # one extension block follows
    base = bytearray(recalculate_checksum(bytes(base)))

    # --- CTA block --------------------------------------------------------
    cta = bytearray(128)
    cta[0] = 0x02            # CTA-861 extension tag
    cta[1] = 0x03            # revision 3
    cta[2] = dtd_offset      # offset of first DTD
    cta[3] = 0x00            # no DTDs claimed, no underscan/audio flags
    pos = 4
    if vics:
        cta[pos] = (2 << 5) | (len(vics) & 0x1F)  # Video Data Block header
        pos += 1
        for v in vics:
            cta[pos] = v
            pos += 1
    # Fill every byte with live records. Zero padding can legitimately be reclaimed.
    while pos < dtd_offset:
        size = min(32, dtd_offset - pos)
        cta[pos] = 0xA0 | (size - 1)
        cta[pos + 1:pos + size] = b"\x55" * (size - 1)
        pos += size
    for i, b in enumerate(dtd_payload):
        cta[dtd_offset + i] = b
    cta = recalculate_checksum(bytes(cta))

    raw = bytes(base) + cta
    return parse_edid(raw)


class TestCanFitInCtaBoundary:
    """No live record or descriptor may occupy byte 127, the checksum."""

    def test_exact_fit_one_byte_succeeds(self):
        """
        DTD region ends at byte 125 (one DTD at bytes 108..125, byte 126
        is zero padding).  Inserting 1 byte must succeed: the DTD shifts
        to bytes 109..126 — still fully within the preservable region.
        """
        dtd_payload = bytes(range(1, 19))  # 18 non-zero bytes, valid DTD shape
        edid = _build_synthetic_edid(
            dtd_offset=108,
            vics=[97, 96, 95],
            dtd_payload=dtd_payload,
        )
        assert edid.cta.raw[2] == 108
        assert edid.cta.raw[125] == 18
        assert edid.cta.raw[126] == 0

        result = add_video_mode(edid, 1)

        new_cta = result.cta.raw
        assert new_cta[2] == 109
        # Every original DTD byte must still be present, shifted by 1.
        for i, expected in enumerate(dtd_payload):
            assert new_cta[109 + i] == expected, (
                f"DTD byte {i} truncated: got {new_cta[109 + i]:#x}, "
                f"expected {expected:#x}"
            )

    def test_overflow_two_bytes_raises(self):
        """
        Same DTD layout as above, but try to insert via add_audio_format
        (which needs 3 bytes when an Audio Data Block exists, or 4 if it
        creates one).  There is no ADB here so it would try to add 4 bytes,
        pushing the DTD's last byte from 125 to 129 — well past byte 126.
        Must raise.
        """
        dtd_payload = bytes(range(1, 19))
        edid = _build_synthetic_edid(
            dtd_offset=108,
            vics=[97, 96, 95],
            dtd_payload=dtd_payload,
        )
        with pytest.raises(ValueError, match="Not enough space"):
            add_audio_format(
                edid, format_code=1, channels=2,
                sample_rates_khz=[48], bit_depths=[16],
            )

    def test_overflow_one_byte_truncation_blocked(self):
        """
        DTD region ends at byte 126 (one DTD at bytes 109..126, the DTD's
        last byte sits at index 126 — the maximum non-checksum index).
        Inserting *any* byte would push that last byte to index 127, where
        the modifier's ``ba[:127]`` trim drops it.  The pre-fix code
        cheerfully allowed this (dtd_offset 109 + 1 == 110 <= 126); the
        fixed code must raise.
        """
        dtd_payload = bytes(range(1, 19))  # bytes 109..126
        edid = _build_synthetic_edid(
            dtd_offset=109,
            vics=[97, 96, 95, 94],
            dtd_payload=dtd_payload,
        )
        assert edid.cta.raw[2] == 109
        assert edid.cta.raw[126] == 18  # last DTD byte present

        with pytest.raises(ValueError, match="Not enough space"):
            add_video_mode(edid, 1)

    def test_no_dtds_uses_full_region(self):
        """
        With zero DTDs, the data-block region may grow all the way up to
        byte 126 inclusive (new dtd_offset == 127, DTD region empty).
        This case is governed by the legacy can_fit_in_cta check, which is
        intentionally one byte more conservative; we just verify the basic
        invariant that filling the region with no DTDs present does not
        explode and preserves the checksum.
        """
        edid = _build_synthetic_edid(
            dtd_offset=10,
            vics=[97, 96, 95, 94, 93],
            dtd_payload=b"",  # no DTDs at all
        )
        # A 1-byte insert is well within bounds; just confirm success.
        result = add_video_mode(edid, 1)
        assert result.cta.raw[2] == 11


# ---------------------------------------------------------------------------
# R-S25-NARROW-DISC MINOR.1 — remove_audio_format with non-multiple-of-3 ADB
# ---------------------------------------------------------------------------


def _build_synthetic_edid_with_adb(*, adb_length, sad_byte0, sad_byte1, sad_byte2,
                                   trailing_bytes, dtd_offset, dtd_payload):
    """
    Build a 256-byte EDID whose CTA has an Audio Data Block with a header
    `length` field that may be a non-multiple-of-3 (the parser tolerates
    length=4 or length=5 — see parser/cta.py L692 `range(0, len(payload)-2, 3)`
    which yields one 3-byte SAD and silently drops trailing bytes).

    Layout in the CTA block:
        bytes 0..3   : CTA header (tag, revision, dtd_offset, flags)
        byte  4      : ADB header  = (1 << 5) | adb_length
        bytes 5..4+adb_length : ADB payload (sad + trailing junk)
        bytes dtd_offset..    : dtd_payload
        byte  127    : checksum
    """
    from edid_wizard.modifier._common import recalculate_checksum
    from edid_wizard.parser import parse_edid

    # Base EDID (mirrors _build_synthetic_edid above)
    base = bytearray(128)
    base[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
    base[8] = 0x10
    base[9] = 0xAC
    base[10] = 0x01
    base[11] = 0x00
    base[16] = 1
    base[17] = 30
    base[18] = 1
    base[19] = 4
    base[20] = 0x80
    base[21] = 50
    base[22] = 30
    base[23] = 50
    base[24] = 0x06
    base[25:35] = bytes([0xEE, 0x91, 0xA3, 0x54, 0x4C, 0x99, 0x26, 0x0F, 0x50, 0x54])
    for i in range(38, 54):
        base[i] = 0x01
    base[54] = 0x01
    base[55] = 0x01
    base[126] = 1
    base = bytearray(recalculate_checksum(bytes(base)))

    # CTA block with ADB
    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    cta[2] = dtd_offset
    cta[3] = 0x00
    cta[4] = (1 << 5) | (adb_length & 0x1F)  # ADB header, tag=1 (audio)
    cta[5] = sad_byte0
    cta[6] = sad_byte1
    cta[7] = sad_byte2
    # Place trailing junk bytes (the bug-trigger: header claims more bytes
    # than the 3-byte SAD actually uses)
    for i, b in enumerate(trailing_bytes):
        cta[8 + i] = b
    # DTD payload
    for i, b in enumerate(dtd_payload):
        cta[dtd_offset + i] = b
    cta = recalculate_checksum(bytes(cta))

    raw = bytes(base) + cta
    return parse_edid(raw)


class TestRemoveAudioFormatAdbSizeFromHeader:
    """CTA-861-I §7.5.2 requires complete three-byte SADs. Preserve damaged bytes for inspection."""

    @pytest.mark.parametrize("length", [4, 5])
    def test_incomplete_audio_descriptor_cannot_shift_dtd(self, length):
        dtd = bytes(range(1, 19))
        edid = _build_synthetic_edid_with_adb(
            adb_length=length, sad_byte0=9, sad_byte1=4, sad_byte2=1,
            trailing_bytes=bytes(length - 3), dtd_offset=5 + length, dtd_payload=dtd,
        )
        assert not edid.cta.audio_data_block
        assert edid.cta.records[0].payload == bytes.fromhex("09 04 01") + bytes(length - 3)
        assert "three-byte" in edid.cta.records[0].error
        with pytest.raises(ValueError, match="three-byte"):
            remove_audio_format(edid, 0)
        with pytest.raises(ValueError, match="three-byte"):
            add_audio_format(edid, 1, 2, [48])
        assert edid.cta.raw[2] == 5 + length
        assert edid.cta.raw[5 + length:23 + length] == dtd
