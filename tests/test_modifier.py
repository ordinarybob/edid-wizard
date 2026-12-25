"""Tests for edid_wizard.modifier — FRL rate modification, serialization."""

import pytest

from edid_wizard.modifier import (
    add_video_mode,
    insert_cta_block,
    remove_video_mode,
    serialize,
    set_allm,
    set_colorimetry,
    set_dsc_1p2,
    set_hdr_static,
    set_manufacturer_id,
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_model_code,
    set_monitor_name,
    set_serial_number,
    set_speaker_allocation,
    set_vrr_range,
    validate_frl_rate,
)
from edid_wizard.parser import BLOCK_SIZE, EDID_HEADER, OUI_HDMI, compute_checksum, parse_edid, validate_checksum


class TestModifier:
    def test_round_trip(self, lg_g4):
        assert serialize(lg_g4) == lg_g4.raw

    def test_set_frl_rate(self, lg_g4):
        modified = set_max_frl_rate(lg_g4, 3)
        assert modified.cta.hf_vsdb.max_frl_rate == 3

    def test_set_frl_rate_zero(self, lg_g4):
        modified = set_max_frl_rate(lg_g4, 0)
        assert modified.cta.hf_vsdb.max_frl_rate == 0

    def test_set_frl_rate_six(self, lg_g4):
        modified = set_max_frl_rate(lg_g4, 6)
        assert modified.cta.hf_vsdb.max_frl_rate == 6

    @pytest.mark.parametrize("rate", [7, 8, 9])
    def test_hdmi_22_frl_rate(self, lg_g4, rate):
        from edid_wizard.validation import validate_candidate, validate_export

        # The rate is meaningful only relative to a particular receiver.
        assert any(f"FRL rate {rate} exceeds" in message for message in validate_frl_rate(lg_g4, rate))
        modified = set_max_frl_rate(lg_g4, rate)
        reparsed = parse_edid(serialize(modified))
        assert reparsed.cta.hf_vsdb.max_frl_rate == rate
        assert modified.parse_warnings == reparsed.parse_warnings
        for check in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match=rf"FRL rate exceeds.*requested code {rate}, original code 5"):
                check(lg_g4.raw, modified.raw)

    @pytest.mark.parametrize("rate", range(10, 16))
    def test_frl_rate_too_high(self, lg_g4, rate):
        with pytest.raises(ValueError, match="0-9"):
            set_max_frl_rate(lg_g4, rate)

    def test_frl_rate_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-9"):
            set_max_frl_rate(lg_g4, -1)

    def test_checksum_valid_after_modify(self, lg_g4):
        modified = set_max_frl_rate(lg_g4, 2)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"

    def test_other_fields_preserved(self, lg_g4):
        modified = set_max_frl_rate(lg_g4, 3)
        assert modified.base.manufacturer_id == "GSM"
        assert modified.base.model_code == 33485
        assert modified.cta.hf_vsdb.vrr_min_hz == 40
        assert modified.cta.hf_vsdb.vrr_max_hz == 144
        assert modified.cta.hf_vsdb.dsc_1p2 is True

    def test_modify_write_roundtrip(self, lg_g4):
        """Modify, serialize, re-parse, verify."""
        modified = set_max_frl_rate(lg_g4, 4)
        raw = serialize(modified)
        reparsed = parse_edid(raw)
        assert reparsed.cta.hf_vsdb.max_frl_rate == 4

    def test_block_size_preserved(self, lg_g4):
        modified = set_max_frl_rate(lg_g4, 1)
        assert len(modified.raw) == len(lg_g4.raw)
        assert len(modified.raw) % BLOCK_SIZE == 0


class TestValidateFrlRate:
    def test_within_range(self, lg_g4):
        warnings = validate_frl_rate(lg_g4, 3)
        assert warnings == []

    def test_equal_to_current(self, lg_g4):
        warnings = validate_frl_rate(lg_g4, 5)
        assert warnings == []

    def test_exceeds_current(self, lg_g4):
        warnings = validate_frl_rate(lg_g4, 6)
        assert len(warnings) == 1
        assert "exceeds display's current max (5)" in warnings[0]
        assert "Display Protection" in warnings[0]

    @pytest.mark.parametrize("scdb", [False, True])
    def test_unknown_forum_version_cannot_supply_an_frl_limit(self, scdb):
        from tests.test_hdmi_scrambling import _forum_v2, _sink

        supported = _sink(scdb=scdb, frl=3)
        unknown = _forum_v2(supported)
        assert validate_frl_rate(supported, 3) == []
        assert "exceeds display's current max (3)" in validate_frl_rate(supported, 5)[0]
        for proposed in (3, 5):
            assert validate_frl_rate(unknown, proposed) == ["Unsupported HDMI Forum version 2"]

    def test_no_gap_warning_at_340(self, lg_g4):
        warnings = validate_frl_rate(lg_g4, 3)
        assert not any("legacy HDMI TMDS clock" in w for w in warnings)

    def test_tmds_gap_does_not_imply_an_hdmi_version(self, lg_g4_raw):
        # Patch HDMI VSDB max TMDS clock to 165 MHz (below 340)
        raw = bytearray(lg_g4_raw)
        cta_start = 2 * BLOCK_SIZE
        cta_block = bytes(raw[cta_start:cta_start + BLOCK_SIZE])
        oui_pos = cta_block.find(OUI_HDMI)
        assert oui_pos > 0
        tmds_abs = cta_start + oui_pos + 6
        raw[tmds_abs] = 33  # 33 * 5 = 165 MHz
        cta_ba = bytearray(raw[cta_start:cta_start + BLOCK_SIZE])
        cta_ba[127] = compute_checksum(bytes(cta_ba))
        raw[cta_start:cta_start + BLOCK_SIZE] = cta_ba

        patched = parse_edid(bytes(raw))
        assert patched.cta.hdmi_vsdb.max_tmds_clock_mhz == 165
        warnings = validate_frl_rate(patched, 3)
        assert any("165 MHz" in w and "340 Mcsc" in w for w in warnings)
        assert not any("HDMI 1.4" in w for w in warnings)
        assert validate_frl_rate(patched, 0) == []


class TestSetFrlRateWarnings:
    def test_proposal_warnings_do_not_follow_edits(self, lg_g4):
        from edid_wizard.validation import validate_export

        edited = lg_g4
        for rate in (6, 5, 6, 5):
            edited = set_max_frl_rate(edited, rate)
            assert edited.cta.hf_vsdb.max_frl_rate == rate
            assert edited.parse_warnings == parse_edid(edited.raw).parse_warnings
            if rate == 6:
                with pytest.raises(ValueError, match="FRL rate exceeds.*requested code 6, original code 5"):
                    validate_export(lg_g4.raw, edited.raw)
            else:
                assert edited.raw == lg_g4.raw
                validate_export(lg_g4.raw, edited.raw)

    def test_no_warnings_when_lowering(self, lg_g4):
        modified = set_max_frl_rate(lg_g4, 3)
        assert modified.cta.hf_vsdb.max_frl_rate == 3
        # Only parse warnings from parser (like unrecognized VSDB), no validation warnings
        assert not any("Proposed FRL" in w for w in modified.parse_warnings)
        assert any("DSC FRL rate exceeds" in w for w in modified.parse_warnings)


class TestSetVrrRange:
    def test_set_vrr_range(self, lg_g4):
        modified = set_vrr_range(lg_g4, 48, 120)
        assert modified.cta.hf_vsdb.vrr_min_hz == 48
        assert modified.cta.hf_vsdb.vrr_max_hz == 120

    def test_set_vrr_range_zero_zero(self, lg_g4):
        modified = set_vrr_range(lg_g4, 0, 0)
        assert modified.cta.hf_vsdb.vrr_min_hz == 0
        assert modified.cta.hf_vsdb.vrr_max_hz == 0

    def test_set_vrr_range_min_too_high(self, lg_g4):
        with pytest.raises(ValueError, match="0-48"):
            set_vrr_range(lg_g4, 64, 120)

    def test_set_vrr_range_max_too_high(self, lg_g4):
        with pytest.raises(ValueError, match="0-1023"):
            set_vrr_range(lg_g4, 40, 1024)

    def test_set_vrr_range_min_exceeds_max(self, lg_g4):
        with pytest.raises(ValueError, match="must not exceed"):
            set_vrr_range(lg_g4, 50, 30)

    def test_set_vrr_range_checksum_valid(self, lg_g4):
        modified = set_vrr_range(lg_g4, 48, 120)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestSetDsc:
    def test_set_dsc_disable(self, lg_g4):
        modified = set_dsc_1p2(lg_g4, False)
        assert modified.cta.hf_vsdb.dsc_1p2 is False

    def test_set_dsc_enable(self, lg_g4):
        disabled = set_dsc_1p2(lg_g4, False)
        assert disabled.cta.hf_vsdb.dsc_1p2 is False
        re_enabled = set_dsc_1p2(disabled, True)
        assert re_enabled.cta.hf_vsdb.dsc_1p2 is True


class TestSetTmdsRate:
    def test_set_tmds_rate(self, lg_g4):
        modified = set_max_tmds_character_rate(lg_g4, 500)
        assert modified.cta.hf_vsdb.max_tmds_character_rate_mhz == 500

    def test_set_tmds_rate_not_multiple_of_5(self, lg_g4):
        with pytest.raises(ValueError, match="multiple of 5"):
            set_max_tmds_character_rate(lg_g4, 301)

    def test_set_tmds_rate_too_high(self, lg_g4):
        with pytest.raises(ValueError, match="0-600"):
            set_max_tmds_character_rate(lg_g4, 605)

    def test_set_tmds_rate_checksum_valid(self, lg_g4):
        modified = set_max_tmds_character_rate(lg_g4, 500)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


# ---------------------------------------------------------------------------
# Base block modifier tests
# ---------------------------------------------------------------------------


class TestSetManufacturerId:
    def test_valid_change(self, lg_g4):
        modified = set_manufacturer_id(lg_g4, "SAM")
        assert modified.base.manufacturer_id == "SAM"

    def test_round_trip_preserves_other_fields(self, lg_g4):
        modified = set_manufacturer_id(lg_g4, "DEL")
        assert modified.base.manufacturer_id == "DEL"
        assert modified.base.model_code == lg_g4.base.model_code
        assert modified.base.serial_number == lg_g4.base.serial_number

    def test_round_trip_back_to_original(self, lg_g4):
        original_id = lg_g4.base.manufacturer_id
        modified = set_manufacturer_id(lg_g4, "ABC")
        restored = set_manufacturer_id(modified, original_id)
        assert restored.base.manufacturer_id == original_id

    def test_invalid_too_short(self, lg_g4):
        with pytest.raises(ValueError, match="3 uppercase ASCII"):
            set_manufacturer_id(lg_g4, "AB")

    def test_invalid_lowercase(self, lg_g4):
        with pytest.raises(ValueError, match="3 uppercase ASCII"):
            set_manufacturer_id(lg_g4, "abc")

    def test_invalid_non_alpha(self, lg_g4):
        with pytest.raises(ValueError, match="3 uppercase ASCII"):
            set_manufacturer_id(lg_g4, "A1B")

    def test_checksum_valid(self, lg_g4):
        modified = set_manufacturer_id(lg_g4, "SAM")
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestSetModelCode:
    def test_valid_change(self, lg_g4):
        modified = set_model_code(lg_g4, 0x1234)
        assert modified.base.model_code == 0x1234

    def test_zero(self, lg_g4):
        modified = set_model_code(lg_g4, 0)
        assert modified.base.model_code == 0

    def test_max(self, lg_g4):
        modified = set_model_code(lg_g4, 0xFFFF)
        assert modified.base.model_code == 0xFFFF

    def test_invalid_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-65535"):
            set_model_code(lg_g4, -1)

    def test_invalid_too_large(self, lg_g4):
        with pytest.raises(ValueError, match="0-65535"):
            set_model_code(lg_g4, 0x10000)

    def test_checksum_valid(self, lg_g4):
        modified = set_model_code(lg_g4, 0x1234)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestSetSerialNumber:
    def test_valid_change(self, lg_g4):
        modified = set_serial_number(lg_g4, 123456)
        assert modified.base.serial_number == 123456

    def test_zero(self, lg_g4):
        modified = set_serial_number(lg_g4, 0)
        assert modified.base.serial_number == 0

    def test_max(self, lg_g4):
        modified = set_serial_number(lg_g4, 0xFFFFFFFF)
        assert modified.base.serial_number == 0xFFFFFFFF

    def test_invalid_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-4294967295"):
            set_serial_number(lg_g4, -1)

    def test_invalid_too_large(self, lg_g4):
        with pytest.raises(ValueError, match="0-4294967295"):
            set_serial_number(lg_g4, 0x100000000)

    def test_checksum_valid(self, lg_g4):
        modified = set_serial_number(lg_g4, 999999)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestSetMonitorName:
    def test_valid_change(self, lg_g4):
        modified = set_monitor_name(lg_g4, "My Monitor")
        assert modified.base.monitor_name == "My Monitor"

    def test_max_length_name(self, lg_g4):
        modified = set_monitor_name(lg_g4, "1234567890123")
        assert modified.base.monitor_name == "1234567890123"

    def test_single_char_name(self, lg_g4):
        modified = set_monitor_name(lg_g4, "X")
        assert modified.base.monitor_name == "X"

    def test_name_too_long(self, lg_g4):
        with pytest.raises(ValueError, match="1-13 characters"):
            set_monitor_name(lg_g4, "12345678901234")

    def test_empty_name(self, lg_g4):
        with pytest.raises(ValueError, match="1-13 characters"):
            set_monitor_name(lg_g4, "")

    def test_no_descriptor_found(self):
        """Base-only EDID with no 0xFC descriptor should raise."""
        base_edid = parse_edid(_make_base_only_edid())
        with pytest.raises(ValueError, match="No monitor name descriptor"):
            set_monitor_name(base_edid, "Test")

    def test_checksum_valid(self, lg_g4):
        modified = set_monitor_name(lg_g4, "NewName")
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


# ---------------------------------------------------------------------------
# Helper: base-only EDID fixture (128 bytes, no extensions)
# ---------------------------------------------------------------------------

def _make_base_only_edid() -> bytes:
    """Create a minimal valid 128-byte base-only EDID (no extensions)."""
    ba = bytearray(BLOCK_SIZE)
    # EDID header
    ba[0:8] = EDID_HEADER
    # Manufacturer ID "TST" = ((T-@)<<10 | (S-@)<<5 | (T-@)) = (20<<10 | 19<<5 | 20)
    mfr = (20 << 10) | (19 << 5) | 20
    ba[8] = (mfr >> 8) & 0xFF
    ba[9] = mfr & 0xFF
    # Product code
    ba[10] = 0x01
    ba[11] = 0x00
    # Serial
    ba[12:16] = b'\x01\x00\x00\x00'
    # Manufacture week/year
    ba[16] = 1   # week 1
    ba[17] = 30  # year 2020 (1990+30)
    # EDID version 1.4
    ba[18] = 1
    ba[19] = 4
    # Digital input
    ba[20] = 0xA5  # digital, 8-bit, DisplayPort
    # Screen size
    ba[21] = 60   # cm width
    ba[22] = 34   # cm height
    # Gamma
    ba[23] = 120  # gamma 2.20
    # Feature support
    ba[24] = 0x06
    # Extension count = 0
    ba[126] = 0
    # Checksum
    ba[127] = compute_checksum(bytes(ba))
    return bytes(ba)


# ---------------------------------------------------------------------------
# CTA data block modifier tests
# ---------------------------------------------------------------------------


class TestSetHdrStatic:
    def test_modify_eotf_pq(self, lg_g4):
        modified = set_hdr_static(lg_g4, eotf_pq=False)
        assert modified.cta.hdr_static.eotf_pq is False

    def test_modify_eotf_hlg(self, lg_g4):
        modified = set_hdr_static(lg_g4, eotf_hlg=True)
        assert modified.cta.hdr_static.eotf_hlg is True

    def test_none_kwargs_preserve(self, lg_g4):
        orig = lg_g4.cta.hdr_static
        modified = set_hdr_static(lg_g4, eotf_sdr=orig.eotf_sdr)
        assert modified.cta.hdr_static.eotf_hdr == orig.eotf_hdr
        assert modified.cta.hdr_static.eotf_pq == orig.eotf_pq
        assert modified.cta.hdr_static.eotf_hlg == orig.eotf_hlg

    def test_round_trip(self, lg_g4):
        modified = set_hdr_static(lg_g4, eotf_pq=False)
        raw = serialize(modified)
        reparsed = parse_edid(raw)
        assert reparsed.cta.hdr_static.eotf_pq is False

    def test_missing_block_raises(self):
        base_edid = parse_edid(_make_base_only_edid())
        with pytest.raises(ValueError, match="No CTA-861 block"):
            set_hdr_static(base_edid, eotf_pq=True)

    def test_create_missing_hdr_static(self):
        base_edid = parse_edid(_make_base_only_edid())
        with_cta = insert_cta_block(base_edid)
        out = set_hdr_static(with_cta, eotf_pq=True)
        assert out.cta.raw[2:8] == bytes.fromhex("08 00 e3 06 04 00")
        assert parse_edid(out.raw).cta.hdr_static.eotf_pq is True
        assert sum(out.cta.raw) % 256 == 0
        assert with_cta.cta.raw[2] == 4

    def test_checksum_valid(self, lg_g4):
        modified = set_hdr_static(lg_g4, eotf_pq=False)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestSetColorimetry:
    def test_modify_bt2020_rgb(self, lg_g4):
        modified = set_colorimetry(lg_g4, bt2020_rgb=False)
        assert modified.cta.colorimetry.bt2020_rgb is False

    def test_modify_dci_p3(self, lg_g4):
        modified = set_colorimetry(lg_g4, dci_p3=True)
        assert modified.cta.colorimetry.dci_p3 is True

    def test_none_kwargs_preserve(self, lg_g4):
        orig = lg_g4.cta.colorimetry
        modified = set_colorimetry(lg_g4, bt2020_rgb=orig.bt2020_rgb)
        assert modified.cta.colorimetry.bt2020_ycc == orig.bt2020_ycc
        assert modified.cta.colorimetry.dci_p3 == orig.dci_p3

    def test_round_trip(self, lg_g4):
        modified = set_colorimetry(lg_g4, bt2020_rgb=False)
        raw = serialize(modified)
        reparsed = parse_edid(raw)
        assert reparsed.cta.colorimetry.bt2020_rgb is False

    def test_missing_block_raises(self):
        base_edid = parse_edid(_make_base_only_edid())
        with pytest.raises(ValueError, match="No CTA-861 block"):
            set_colorimetry(base_edid, bt2020_rgb=True)

    def test_create_missing_colorimetry(self):
        base_edid = parse_edid(_make_base_only_edid())
        with_cta = insert_cta_block(base_edid)
        out = set_colorimetry(with_cta, bt2020_rgb=True)
        assert out.cta.raw[2:8] == bytes.fromhex("08 00 e3 05 80 00")
        assert parse_edid(out.raw).cta.colorimetry.bt2020_rgb is True
        assert sum(out.cta.raw) % 256 == 0
        assert with_cta.cta.raw[2] == 4

    def test_checksum_valid(self, lg_g4):
        modified = set_colorimetry(lg_g4, dci_p3=True)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestSetSpeakerAllocation:
    def test_modify_fl_fr(self, lg_g4):
        modified = set_speaker_allocation(lg_g4, fl_fr=False)
        assert modified.cta.speaker_allocation.fl_fr is False

    def test_modify_lfe(self, lg_g4):
        modified = set_speaker_allocation(lg_g4, lfe=True)
        assert modified.cta.speaker_allocation.lfe is True

    def test_none_kwargs_preserve(self, lg_g4):
        orig = lg_g4.cta.speaker_allocation
        modified = set_speaker_allocation(lg_g4, fl_fr=orig.fl_fr)
        assert modified.cta.speaker_allocation.lfe == orig.lfe
        assert modified.cta.speaker_allocation.fc == orig.fc
        assert modified.cta.speaker_allocation.bl_br == orig.bl_br

    def test_round_trip(self, lg_g4):
        modified = set_speaker_allocation(lg_g4, fc=True, bl_br=True)
        raw = serialize(modified)
        reparsed = parse_edid(raw)
        assert reparsed.cta.speaker_allocation.fc is True
        assert reparsed.cta.speaker_allocation.bl_br is True

    def test_missing_block_raises(self):
        base_edid = parse_edid(_make_base_only_edid())
        with pytest.raises(ValueError, match="No CTA-861 block"):
            set_speaker_allocation(base_edid, fl_fr=True)

    def test_create_missing_speaker(self):
        base_edid = parse_edid(_make_base_only_edid())
        with_cta = insert_cta_block(base_edid)
        out = set_speaker_allocation(with_cta, fl_fr=True)
        assert out.cta.raw[2:8] == bytes.fromhex("08 40 83 01 00 00")
        assert parse_edid(out.raw).cta.speaker_allocation.fl_fr is True
        assert sum(out.cta.raw) % 256 == 0
        assert with_cta.cta.raw[2] == 4

    def test_checksum_valid(self, lg_g4):
        modified = set_speaker_allocation(lg_g4, fl_fr=True, lfe=True)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestSetAllm:
    def test_disable_allm(self, lg_g4):
        modified = set_allm(lg_g4, False)
        assert modified.cta.hf_vsdb.allm is False

    def test_enable_allm(self, lg_g4):
        disabled = set_allm(lg_g4, False)
        assert disabled.cta.hf_vsdb.allm is False
        re_enabled = set_allm(disabled, True)
        assert re_enabled.cta.hf_vsdb.allm is True

    def test_round_trip(self, lg_g4):
        modified = set_allm(lg_g4, False)
        raw = serialize(modified)
        reparsed = parse_edid(raw)
        assert reparsed.cta.hf_vsdb.allm is False

    def test_missing_block_raises(self):
        base_edid = parse_edid(_make_base_only_edid())
        with pytest.raises(ValueError, match="No CTA-861 block"):
            set_allm(base_edid, True)

    def test_missing_hf_vsdb_raises(self):
        base_edid = parse_edid(_make_base_only_edid())
        with_cta = insert_cta_block(base_edid)
        with pytest.raises(ValueError, match="No HF-VSDB"):
            set_allm(with_cta, True)

    def test_checksum_valid(self, lg_g4):
        modified = set_allm(lg_g4, True)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestInsertCtaBlock:
    def test_insert_cta_produces_valid_256_byte_edid(self):
        base_edid = parse_edid(_make_base_only_edid())
        assert base_edid.cta is None
        result = insert_cta_block(base_edid)
        assert len(result.raw) == 256
        assert result.cta is not None
        assert result.cta.revision == 3

    def test_insert_cta_already_has_cta(self, lg_g4):
        with pytest.raises(ValueError, match="already has a CTA block"):
            insert_cta_block(lg_g4)

    def test_insert_cta_then_set_frl_rate(self):
        from edid_wizard.modifier.hdmi import add_hdmi_forum, add_hdmi_support

        base_edid = parse_edid(_make_base_only_edid())
        with_cta = insert_cta_block(base_edid)
        assert with_cta.cta is not None
        with pytest.raises(ValueError, match="No HF-VSDB"):
            set_max_frl_rate(with_cta, 3)
        with_hdmi = add_hdmi_forum(add_hdmi_support(with_cta))
        assert set_max_frl_rate(with_hdmi, 3).cta.hf_vsdb.max_frl_rate == 3

    def test_extension_count_updated(self):
        base_edid = parse_edid(_make_base_only_edid())
        assert base_edid.base.extension_count == 0
        result = insert_cta_block(base_edid)
        assert result.base.extension_count == 1

    def test_checksums_valid_after_insertion(self):
        base_edid = parse_edid(_make_base_only_edid())
        result = insert_cta_block(base_edid)
        for i in range(len(result.raw) // BLOCK_SIZE):
            block = result.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


# ---------------------------------------------------------------------------
# Video mode (VIC) add/remove modifier tests
# ---------------------------------------------------------------------------


class TestAddVideoMode:
    def _make_room(self, lg_g4):
        """Remove a VIC to make room in the CTA block for add tests."""
        existing_vics = [svd.vic for svd in lg_g4.cta.video_data_block]
        # Remove VIC 64 (last in list) to free one byte
        victim = existing_vics[-1]
        trimmed = remove_video_mode(lg_g4, victim)
        return trimmed, victim

    def test_add_vic(self, lg_g4):
        """Remove a VIC to make room, then add a new one and verify it appears."""
        trimmed, removed_vic = self._make_room(lg_g4)
        orig_count = len(trimmed.cta.video_data_block)
        # Add a VIC that is not present
        test_vic = 1  # 640x480@60 — unlikely to be in the fixture
        existing = [svd.vic for svd in trimmed.cta.video_data_block]
        if test_vic in existing:
            test_vic = 8
        modified = add_video_mode(trimmed, test_vic)
        new_vics = [svd.vic for svd in modified.cta.video_data_block]
        assert test_vic in new_vics
        assert len(new_vics) == orig_count + 1

    def test_add_with_native_flag(self, lg_g4):
        """Add VIC with native=True and verify the native flag is set."""
        trimmed, removed_vic = self._make_room(lg_g4)
        test_vic = 1
        existing = [svd.vic for svd in trimmed.cta.video_data_block]
        if test_vic in existing:
            test_vic = 8
        modified = add_video_mode(trimmed, test_vic, native=True)
        added = [svd for svd in modified.cta.video_data_block if svd.vic == test_vic]
        assert len(added) == 1
        assert added[0].native is True

    def test_duplicate_vic_raises(self, lg_g4):
        """Adding a VIC that already exists should raise ValueError."""
        existing_vics = [svd.vic for svd in lg_g4.cta.video_data_block]
        assert len(existing_vics) > 0, "Fixture has no VICs"
        with pytest.raises(ValueError, match="already present"):
            add_video_mode(lg_g4, existing_vics[0])

    def test_invalid_vic_zero(self, lg_g4):
        with pytest.raises(ValueError, match="1-127 or 193-219"):
            add_video_mode(lg_g4, 0)

    def test_invalid_vic_256(self, lg_g4):
        with pytest.raises(ValueError, match="1-127 or 193-219"):
            add_video_mode(lg_g4, 256)

    def test_no_room_raises(self, lg_g4):
        """Post-P3.1 (commit 9fd764d): the LG G4 fixture has dtd_offset=126
        which the corrected ``_can_fit_in_cta_strict`` now treats as having
        room for exactly one more SVD (end + needed == 127 is permitted; the
        previous legacy ``can_fit_in_cta`` wrongly rejected it).  To reproduce
        the no-room condition we first fill the CTA region by adding one VIC
        — that pushes ``end`` to 127, after which the next add must raise."""
        existing = [svd.vic for svd in lg_g4.cta.video_data_block]
        # Pick two distinct VICs in 1..127 that aren't already present.
        first_vic = next(v for v in range(1, 128) if v not in existing)
        filled = add_video_mode(lg_g4, first_vic)
        existing_after = [svd.vic for svd in filled.cta.video_data_block]
        second_vic = next(v for v in range(1, 128) if v not in existing_after)
        # CTA is now exactly full (end == 127); the next insertion must raise.
        with pytest.raises(ValueError, match="Not enough space"):
            add_video_mode(filled, second_vic)

    def test_checksum_valid_after_add(self, lg_g4):
        trimmed, _ = self._make_room(lg_g4)
        test_vic = 1
        existing = [svd.vic for svd in trimmed.cta.video_data_block]
        if test_vic in existing:
            test_vic = 8
        modified = add_video_mode(trimmed, test_vic)
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestRemoveVideoMode:
    def test_remove_existing_vic(self, lg_g4):
        """Remove an existing VIC and verify it's gone."""
        existing_vics = [svd.vic for svd in lg_g4.cta.video_data_block]
        assert len(existing_vics) > 0, "Fixture has no VICs"
        target = existing_vics[0]
        modified = remove_video_mode(lg_g4, target)
        new_vics = [svd.vic for svd in modified.cta.video_data_block]
        assert target not in new_vics
        assert len(new_vics) == len(existing_vics) - 1

    def test_remove_nonexistent_vic_raises(self, lg_g4):
        """Removing a VIC not in the VDB should raise ValueError."""
        existing_vics = [svd.vic for svd in lg_g4.cta.video_data_block]
        # Find a VIC not present
        missing_vic = 200
        while missing_vic in existing_vics:
            missing_vic -= 1
        with pytest.raises(ValueError, match="not found"):
            remove_video_mode(lg_g4, missing_vic)

    def test_invalid_vic_zero(self, lg_g4):
        with pytest.raises(ValueError, match="1-127 or 193-219"):
            remove_video_mode(lg_g4, 0)

    def test_invalid_vic_256(self, lg_g4):
        with pytest.raises(ValueError, match="1-127 or 193-219"):
            remove_video_mode(lg_g4, 256)

    def test_checksum_valid_after_remove(self, lg_g4):
        existing_vics = [svd.vic for svd in lg_g4.cta.video_data_block]
        assert len(existing_vics) > 0
        modified = remove_video_mode(lg_g4, existing_vics[0])
        for i in range(len(modified.raw) // BLOCK_SIZE):
            block = modified.raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block), f"Block {i} checksum invalid"


class TestVideoModeRoundTrip:
    def test_add_then_remove_preserves_vic_count(self, lg_g4):
        """Remove a VIC to make room, add a new one, remove it; count restored."""
        # First remove one to make room
        existing_vics = [svd.vic for svd in lg_g4.cta.video_data_block]
        trimmed = remove_video_mode(lg_g4, existing_vics[-1])
        trimmed_vics = [svd.vic for svd in trimmed.cta.video_data_block]
        test_vic = 1 if 1 not in trimmed_vics else 8
        added = add_video_mode(trimmed, test_vic)
        restored = remove_video_mode(added, test_vic)
        restored_vics = [svd.vic for svd in restored.cta.video_data_block]
        assert len(restored_vics) == len(trimmed_vics)
