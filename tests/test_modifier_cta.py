"""Tests for CTA data block modifier functions (audio, video capability)."""

import pytest

from edid_wizard.modifier import (
    add_audio_format,
    remove_audio_format,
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
            sample_rates_khz=[32, 44, 48],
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
            sample_rates_khz=[32, 44, 48],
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
        all_rates = [32, 44, 48, 88, 96, 176, 192]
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
        with pytest.raises(ValueError, match="No room"):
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
        with pytest.raises(ValueError, match="SAD index.*out of range"):
            remove_audio_format(lg_g4, 6)

    def test_negative_index(self, lg_g4):
        with pytest.raises(ValueError, match="SAD index.*out of range"):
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
