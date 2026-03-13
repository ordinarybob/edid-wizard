"""Tests for edid_wizard.modifier.dtd — DTD modifier functions."""

from __future__ import annotations

import pytest

from edid_wizard.modifier._common import (
    compute_checksum,
    recalculate_checksum,
)
from edid_wizard.modifier.dtd import (
    _encode_dtd,
    _find_empty_base_slot,
    add_detailed_timing,
    add_resolution_preset,
    remove_detailed_timing,
    set_detailed_timing,
)
from edid_wizard.parser import parse_edid, validate_checksum
from edid_wizard.parser.base import _parse_detailed_timing


def _make_cta_with_room(edid):
    """
    Return an EdidData whose CTA block has dtd_offset lowered to leave room
    for DTDs.  Works by moving dtd_offset to a position that leaves at least
    36 bytes (2 DTD slots) before byte 127.
    """
    from edid_wizard.modifier._common import (
        find_cta_block_index,
        rebuild_cta_edid,
    )
    cta_idx = find_cta_block_index(edid)
    if cta_idx is None:
        raise ValueError("No CTA block")
    cta = bytearray(edid.cta.raw)
    # Set dtd_offset to 90 — that gives bytes 90..126 = 37 bytes for 2 DTDs
    # Zero out the data between the new dtd_offset and byte 126
    new_dtd_offset = 90
    cta[2] = new_dtd_offset
    for i in range(new_dtd_offset, 127):
        cta[i] = 0
    cta[127] = compute_checksum(bytes(cta))
    return rebuild_cta_edid(edid, cta_idx, bytes(cta))


# ---------------------------------------------------------------------------
# _encode_dtd unit tests
# ---------------------------------------------------------------------------

class TestEncodeDtd:
    """Tests for the low-level DTD encoder."""

    def test_round_trip_simple(self):
        """Encode then decode should produce identical values."""
        params = dict(
            pixel_clock_khz=148500 * 10 // 10,  # 148500 kHz = 14.85 MHz * 10
            h_active=1920,
            h_blanking=280,
            h_front_porch=88,
            h_sync_width=44,
            v_active=1080,
            v_blanking=45,
            v_front_porch=4,
            v_sync_width=5,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
            h_image_size_mm=530,
            v_image_size_mm=300,
        )
        encoded = _encode_dtd(**params)
        assert len(encoded) == 18
        dt = _parse_detailed_timing(encoded)
        assert dt.pixel_clock_khz == params["pixel_clock_khz"]
        assert dt.h_active == params["h_active"]
        assert dt.h_blanking == params["h_blanking"]
        assert dt.h_front_porch == params["h_front_porch"]
        assert dt.h_sync_width == params["h_sync_width"]
        assert dt.v_active == params["v_active"]
        assert dt.v_blanking == params["v_blanking"]
        assert dt.v_front_porch == params["v_front_porch"]
        assert dt.v_sync_width == params["v_sync_width"]
        assert dt.h_sync_positive == params["h_sync_positive"]
        assert dt.v_sync_positive == params["v_sync_positive"]
        assert dt.interlaced == params["interlaced"]
        assert dt.h_image_size_mm == params["h_image_size_mm"]
        assert dt.v_image_size_mm == params["v_image_size_mm"]

    def test_round_trip_4k(self):
        """Encode a 4K timing and verify round-trip."""
        params = dict(
            pixel_clock_khz=594000,
            h_active=3840,
            h_blanking=560,
            h_front_porch=176,
            h_sync_width=88,
            v_active=2160,
            v_blanking=90,
            v_front_porch=8,
            v_sync_width=10,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
            h_image_size_mm=800,
            v_image_size_mm=450,
        )
        encoded = _encode_dtd(**params)
        dt = _parse_detailed_timing(encoded)
        assert dt.pixel_clock_khz == 594000
        assert dt.h_active == 3840
        assert dt.v_active == 2160

    def test_round_trip_interlaced(self):
        """Interlaced flag encodes and decodes correctly."""
        encoded = _encode_dtd(
            pixel_clock_khz=74250,
            h_active=1920,
            h_blanking=280,
            h_front_porch=88,
            h_sync_width=44,
            v_active=540,
            v_blanking=22,
            v_front_porch=2,
            v_sync_width=5,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=True,
        )
        dt = _parse_detailed_timing(encoded)
        assert dt.interlaced is True

    def test_sync_polarity_negative(self):
        """Negative sync polarity encodes correctly."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920,
            h_blanking=280,
            h_front_porch=88,
            h_sync_width=44,
            v_active=1080,
            v_blanking=45,
            v_front_porch=4,
            v_sync_width=5,
            h_sync_positive=False,
            v_sync_positive=False,
            interlaced=False,
        )
        dt = _parse_detailed_timing(encoded)
        assert dt.h_sync_positive is False
        assert dt.v_sync_positive is False

    def test_invalid_pixel_clock_not_multiple_of_10(self):
        with pytest.raises(ValueError, match="multiple of 10"):
            _encode_dtd(
                pixel_clock_khz=148501,
                h_active=1920, h_blanking=280,
                h_front_porch=88, h_sync_width=44,
                v_active=1080, v_blanking=45,
                v_front_porch=4, v_sync_width=5,
                h_sync_positive=True, v_sync_positive=True,
                interlaced=False,
            )

    def test_invalid_pixel_clock_zero(self):
        with pytest.raises(ValueError, match="positive multiple"):
            _encode_dtd(
                pixel_clock_khz=0,
                h_active=1920, h_blanking=280,
                h_front_porch=88, h_sync_width=44,
                v_active=1080, v_blanking=45,
                v_front_porch=4, v_sync_width=5,
                h_sync_positive=True, v_sync_positive=True,
                interlaced=False,
            )

    def test_invalid_h_active_too_large(self):
        with pytest.raises(ValueError, match="h_active"):
            _encode_dtd(
                pixel_clock_khz=148500,
                h_active=5000, h_blanking=280,
                h_front_porch=88, h_sync_width=44,
                v_active=1080, v_blanking=45,
                v_front_porch=4, v_sync_width=5,
                h_sync_positive=True, v_sync_positive=True,
                interlaced=False,
            )

    def test_invalid_v_front_porch_too_large(self):
        with pytest.raises(ValueError, match="v_front_porch"):
            _encode_dtd(
                pixel_clock_khz=148500,
                h_active=1920, h_blanking=280,
                h_front_porch=88, h_sync_width=44,
                v_active=1080, v_blanking=45,
                v_front_porch=100, v_sync_width=5,
                h_sync_positive=True, v_sync_positive=True,
                interlaced=False,
            )

    def test_pixel_clock_max(self):
        """Maximum pixel clock (655350 kHz) should encode."""
        encoded = _encode_dtd(
            pixel_clock_khz=655350,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        dt = _parse_detailed_timing(encoded)
        assert dt.pixel_clock_khz == 655350

    def test_pixel_clock_exceeds_max(self):
        with pytest.raises(ValueError, match="exceeds maximum"):
            _encode_dtd(
                pixel_clock_khz=655360,
                h_active=1920, h_blanking=280,
                h_front_porch=88, h_sync_width=44,
                v_active=1080, v_blanking=45,
                v_front_porch=4, v_sync_width=5,
                h_sync_positive=True, v_sync_positive=True,
                interlaced=False,
            )


# ---------------------------------------------------------------------------
# set_detailed_timing tests (using LG G4 fixture)
# ---------------------------------------------------------------------------

class TestSetDetailedTiming:
    """Tests for set_detailed_timing on base block DTDs."""

    def test_set_dtd0_and_round_trip(self, lg_g4):
        """Modify DTD 0 and verify the values read back correctly."""
        result = set_detailed_timing(
            lg_g4, 0,
            pixel_clock_khz=148500,
            h_active=1920,
            h_blanking=280,
            h_front_porch=88,
            h_sync_width=44,
            v_active=1080,
            v_blanking=45,
            v_front_porch=4,
            v_sync_width=5,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
        )
        dt = result.base.detailed_timings[0]
        assert dt.pixel_clock_khz == 148500
        assert dt.h_active == 1920
        assert dt.v_active == 1080
        assert dt.h_blanking == 280
        assert dt.h_front_porch == 88
        assert dt.h_sync_width == 44
        assert dt.v_blanking == 45
        assert dt.v_front_porch == 4
        assert dt.v_sync_width == 5
        assert dt.h_sync_positive is True
        assert dt.v_sync_positive is True
        assert dt.interlaced is False

    def test_checksum_valid_after_set(self, lg_g4):
        """Checksum must be valid after modifying a DTD."""
        result = set_detailed_timing(
            lg_g4, 0,
            pixel_clock_khz=148500,
            h_active=1920,
            h_blanking=280,
            h_front_porch=88,
            h_sync_width=44,
            v_active=1080,
            v_blanking=45,
            v_front_porch=4,
            v_sync_width=5,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
        )
        assert validate_checksum(result.base.raw)

    def test_preserves_image_size_when_none(self, lg_g4):
        """When h/v_image_size_mm is None, existing values are preserved."""
        original_dt = lg_g4.base.detailed_timings[0]
        result = set_detailed_timing(
            lg_g4, 0,
            pixel_clock_khz=original_dt.pixel_clock_khz,
            h_active=original_dt.h_active,
            h_blanking=original_dt.h_blanking,
            h_front_porch=original_dt.h_front_porch,
            h_sync_width=original_dt.h_sync_width,
            v_active=original_dt.v_active,
            v_blanking=original_dt.v_blanking,
            v_front_porch=original_dt.v_front_porch,
            v_sync_width=original_dt.v_sync_width,
            h_sync_positive=original_dt.h_sync_positive,
            v_sync_positive=original_dt.v_sync_positive,
            interlaced=original_dt.interlaced,
            h_image_size_mm=None,
            v_image_size_mm=None,
        )
        new_dt = result.base.detailed_timings[0]
        assert new_dt.h_image_size_mm == original_dt.h_image_size_mm
        assert new_dt.v_image_size_mm == original_dt.v_image_size_mm

    def test_set_image_size_explicitly(self, lg_g4):
        """When image size values are provided, they are written."""
        result = set_detailed_timing(
            lg_g4, 0,
            pixel_clock_khz=148500,
            h_active=1920,
            h_blanking=280,
            h_front_porch=88,
            h_sync_width=44,
            v_active=1080,
            v_blanking=45,
            v_front_porch=4,
            v_sync_width=5,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
            h_image_size_mm=700,
            v_image_size_mm=400,
        )
        dt = result.base.detailed_timings[0]
        assert dt.h_image_size_mm == 700
        assert dt.v_image_size_mm == 400

    def test_invalid_index_negative(self, lg_g4):
        with pytest.raises(ValueError, match="out of range"):
            set_detailed_timing(
                lg_g4, -1,
                pixel_clock_khz=148500,
                h_active=1920, h_blanking=280,
                h_front_porch=88, h_sync_width=44,
                v_active=1080, v_blanking=45,
                v_front_porch=4, v_sync_width=5,
                h_sync_positive=True, v_sync_positive=True,
                interlaced=False,
            )

    def test_invalid_index_too_high(self, lg_g4):
        num_dtds = len(lg_g4.base.detailed_timings)
        with pytest.raises(ValueError, match="out of range"):
            set_detailed_timing(
                lg_g4, num_dtds,
                pixel_clock_khz=148500,
                h_active=1920, h_blanking=280,
                h_front_porch=88, h_sync_width=44,
                v_active=1080, v_blanking=45,
                v_front_porch=4, v_sync_width=5,
                h_sync_positive=True, v_sync_positive=True,
                interlaced=False,
            )

    def test_other_descriptors_untouched(self, lg_g4):
        """Modifying DTD 0 should not affect monitor name or other descriptors."""
        result = set_detailed_timing(
            lg_g4, 0,
            pixel_clock_khz=148500,
            h_active=1920,
            h_blanking=280,
            h_front_porch=88,
            h_sync_width=44,
            v_active=1080,
            v_blanking=45,
            v_front_porch=4,
            v_sync_width=5,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
        )
        assert result.base.monitor_name == lg_g4.base.monitor_name

    def test_raw_length_unchanged(self, lg_g4):
        """Raw EDID length must not change."""
        result = set_detailed_timing(
            lg_g4, 0,
            pixel_clock_khz=148500,
            h_active=1920,
            h_blanking=280,
            h_front_porch=88,
            h_sync_width=44,
            v_active=1080,
            v_blanking=45,
            v_front_porch=4,
            v_sync_width=5,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
        )
        assert len(result.raw) == len(lg_g4.raw)


# ---------------------------------------------------------------------------
# add_detailed_timing tests
# ---------------------------------------------------------------------------

class TestAddDetailedTiming:
    """Tests for add_detailed_timing."""

    _1080p_params = dict(
        pixel_clock_khz=148500,
        h_active=1920,
        h_blanking=280,
        h_front_porch=88,
        h_sync_width=44,
        v_active=1080,
        v_blanking=45,
        v_front_porch=4,
        v_sync_width=5,
        h_sync_positive=True,
        v_sync_positive=True,
        interlaced=False,
    )

    def test_add_to_base_empty_slot(self, lg_g4):
        """If the base block has an empty slot, the DTD is placed there."""
        # First remove a DTD to make room
        removed = remove_detailed_timing(lg_g4, 0, target="base")
        original_dtd_count = len(removed.base.detailed_timings)
        result = add_detailed_timing(removed, **self._1080p_params, target="base")
        assert len(result.base.detailed_timings) == original_dtd_count + 1
        assert validate_checksum(result.base.raw)

    def test_add_to_base_no_room(self, lg_g4):
        """Raise ValueError if all base descriptor slots are occupied."""
        # The LG G4 has 1 DTD + 3 display descriptors = 4 full slots
        # All slots are occupied (non-empty); so adding should fail
        # unless there's an empty one. Let's verify.
        base_raw = lg_g4.base.raw
        for i in range(4):
            off = 54 + i * 18
            if base_raw[off] == 0 and base_raw[off + 1] == 0:
                # Check if it's a display descriptor (bytes 0-1 zero but byte 3 has tag)
                if base_raw[off + 3] != 0:
                    continue  # display descriptor, slot is occupied
                break

        # Try to fill all empty slots then add one more
        edid = lg_g4
        while True:
            slot = _find_empty_base_slot(edid.base.raw)
            if slot is None:
                break
            edid = add_detailed_timing(edid, **self._1080p_params, target="base")

        with pytest.raises(ValueError, match="No empty descriptor slot"):
            add_detailed_timing(edid, **self._1080p_params, target="base")

    def test_add_to_cta(self, lg_g4):
        """Add a DTD to the CTA block (with room created)."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block in fixture")
        edid = _make_cta_with_room(lg_g4)
        original_count = len(edid.cta.detailed_timings)
        result = add_detailed_timing(edid, **self._1080p_params, target="cta")
        assert len(result.cta.detailed_timings) == original_count + 1
        assert validate_checksum(result.cta.raw)

    def test_add_to_cta_round_trip(self, lg_g4):
        """Added CTA DTD values round-trip correctly."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block in fixture")
        edid = _make_cta_with_room(lg_g4)
        result = add_detailed_timing(edid, **self._1080p_params, target="cta")
        # The new DTD should be the last one
        dt = result.cta.detailed_timings[-1]
        assert dt.pixel_clock_khz == 148500
        assert dt.h_active == 1920
        assert dt.v_active == 1080

    def test_invalid_target(self, lg_g4):
        with pytest.raises(ValueError, match="Invalid target"):
            add_detailed_timing(lg_g4, **self._1080p_params, target="invalid")

    def test_add_to_cta_no_cta_block(self, lg_g4_raw):
        """Raise ValueError when adding to CTA but no CTA block exists."""
        # Create an EDID with only a base block (truncate to 128 bytes)
        base_only = lg_g4_raw[:128]
        # Fix extension count to 0
        ba = bytearray(base_only)
        ba[126] = 0
        # Recalculate checksum
        fixed = recalculate_checksum(bytes(ba))
        edid = parse_edid(fixed)
        with pytest.raises(ValueError, match="No CTA"):
            add_detailed_timing(edid, **self._1080p_params, target="cta")

    def test_raw_length_unchanged_base(self, lg_g4):
        """Raw EDID length must not change after adding to base."""
        removed = remove_detailed_timing(lg_g4, 0, target="base")
        result = add_detailed_timing(removed, **self._1080p_params, target="base")
        assert len(result.raw) == len(lg_g4.raw)

    def test_add_to_cta_no_room(self, lg_g4):
        """Raise ValueError when CTA block is full (dtd_offset near end)."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        # LG G4 CTA has dtd_offset=126, so no room
        with pytest.raises(ValueError, match="No room"):
            add_detailed_timing(lg_g4, **self._1080p_params, target="cta")

    def test_raw_length_unchanged_cta(self, lg_g4):
        """Raw EDID length must not change after adding to CTA."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        result = add_detailed_timing(edid, **self._1080p_params, target="cta")
        assert len(result.raw) == len(lg_g4.raw)


# ---------------------------------------------------------------------------
# remove_detailed_timing tests
# ---------------------------------------------------------------------------

class TestRemoveDetailedTiming:
    """Tests for remove_detailed_timing."""

    def test_remove_base_dtd0(self, lg_g4):
        """Remove DTD index 0 from the base block."""
        original_count = len(lg_g4.base.detailed_timings)
        assert original_count >= 1
        result = remove_detailed_timing(lg_g4, 0, target="base")
        assert len(result.base.detailed_timings) == original_count - 1
        assert validate_checksum(result.base.raw)

    def test_remove_base_invalid_index(self, lg_g4):
        with pytest.raises(ValueError, match="out of range"):
            remove_detailed_timing(lg_g4, 99, target="base")

    def test_remove_base_negative_index(self, lg_g4):
        with pytest.raises(ValueError, match="out of range"):
            remove_detailed_timing(lg_g4, -1, target="base")

    def test_remove_cta_dtd(self, lg_g4):
        """Remove a DTD from the CTA block."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block in fixture")
        # First add a DTD to the CTA so we have one to remove
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(
            edid,
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
            target="cta",
        )
        original_count = len(edid.cta.detailed_timings)
        assert original_count >= 1
        result = remove_detailed_timing(edid, 0, target="cta")
        assert len(result.cta.detailed_timings) == original_count - 1
        assert validate_checksum(result.cta.raw)

    def test_remove_cta_invalid_index(self, lg_g4):
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        # CTA has 0 DTDs in LG G4, so any index is out of range
        with pytest.raises(ValueError, match="out of range"):
            remove_detailed_timing(lg_g4, 0, target="cta")

    def test_remove_invalid_target(self, lg_g4):
        with pytest.raises(ValueError, match="Invalid target"):
            remove_detailed_timing(lg_g4, 0, target="foo")

    def test_remove_then_add_base(self, lg_g4):
        """Remove a base DTD then add a new one — slot reuse."""
        removed = remove_detailed_timing(lg_g4, 0, target="base")
        result = add_detailed_timing(
            removed,
            pixel_clock_khz=74250,
            h_active=1280,
            h_blanking=370,
            h_front_porch=110,
            h_sync_width=40,
            v_active=720,
            v_blanking=30,
            v_front_porch=5,
            v_sync_width=5,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
            target="base",
        )
        # Should have the new 720p DTD
        found = any(
            dt.h_active == 1280 and dt.v_active == 720
            for dt in result.base.detailed_timings
        )
        assert found

    def test_raw_length_unchanged(self, lg_g4):
        result = remove_detailed_timing(lg_g4, 0, target="base")
        assert len(result.raw) == len(lg_g4.raw)


# ---------------------------------------------------------------------------
# add_resolution_preset tests
# ---------------------------------------------------------------------------

class TestAddResolutionPreset:
    """Tests for the convenience add_resolution_preset wrapper."""

    def test_1080p60_cvt_rb2(self, lg_g4):
        """Add 1920x1080@60 using CVT-RB2."""
        removed = remove_detailed_timing(lg_g4, 0, target="base")
        result = add_resolution_preset(
            removed, 1920, 1080, 60.0,
            method="cvt-rb2", target="base",
        )
        # Find the added DTD
        found = [
            dt for dt in result.base.detailed_timings
            if dt.h_active == 1920 and dt.v_active == 1080
        ]
        assert len(found) >= 1
        dt = found[0]
        assert dt.h_sync_positive is True  # CVT-RB2: H positive
        assert dt.v_sync_positive is False  # CVT-RB2: V negative
        assert validate_checksum(result.base.raw)

    def test_4k60_cvt_rb2(self, lg_g4):
        """Add 3840x2160@60 using CVT-RB2 to CTA."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        result = add_resolution_preset(
            edid, 3840, 2160, 60.0,
            method="cvt-rb2", target="cta",
        )
        found = [
            dt for dt in result.cta.detailed_timings
            if dt.h_active == 3840 and dt.v_active == 2160
        ]
        assert len(found) >= 1

    def test_gtf_method(self, lg_g4):
        """GTF method should produce H-negative, V-positive sync."""
        removed = remove_detailed_timing(lg_g4, 0, target="base")
        result = add_resolution_preset(
            removed, 1024, 768, 60.0,
            method="gtf", target="base",
        )
        found = [
            dt for dt in result.base.detailed_timings
            if dt.h_active == 1024 and dt.v_active == 768
        ]
        assert len(found) >= 1
        dt = found[0]
        assert dt.h_sync_positive is False  # GTF: H negative
        assert dt.v_sync_positive is True  # GTF: V positive

    def test_invalid_method(self, lg_g4):
        with pytest.raises(ValueError, match="Unknown timing method"):
            add_resolution_preset(lg_g4, 1920, 1080, 60.0, method="bogus")

    def test_interlaced_preset(self, lg_g4):
        """Interlaced preset should set the interlaced flag."""
        removed = remove_detailed_timing(lg_g4, 0, target="base")
        result = add_resolution_preset(
            removed, 1920, 1080, 60.0,
            method="cvt-rb2", target="base", interlaced=True,
        )
        found = [
            dt for dt in result.base.detailed_timings
            if dt.h_active == 1920
        ]
        assert len(found) >= 1
        assert found[0].interlaced is True
