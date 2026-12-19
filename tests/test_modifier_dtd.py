"""Tests for edid_wizard.modifier.dtd — DTD modifier functions."""

from __future__ import annotations

import pytest

from edid_wizard.modifier._common import (
    compute_checksum,
    find_cta_block_index,
    rebuild_cta_edid,
    recalculate_checksum,
)
from edid_wizard.modifier.dtd import (
    _DESC_SIZE,
    _DESC_START,
    _base_descriptor_offset,
    _count_base_dtds,
    _encode_dtd,
    _find_empty_base_slot,
    add_detailed_timing,
    add_resolution_preset,
    remove_detailed_timing,
    set_detailed_timing,
)
from edid_wizard.parser import parse_edid, validate_checksum
from edid_wizard.parser.base import _parse_detailed_timing


def test_sync_conversion_requires_the_flags_of_the_destination_format():
    from tests.test_cru_interchange_parity import _edid

    original = parse_edid(_edid())
    analog = set_detailed_timing(original, 0, sync_type=0, sync_on_green=True, serrated=True)
    assert analog.raw[71] == 4
    with pytest.raises(ValueError, match="Horizontal polarity"):
        set_detailed_timing(analog, 0, h_sync_positive=True)
    with pytest.raises(ValueError, match="Vertical polarity"):
        set_detailed_timing(analog, 0, v_sync_positive=True)
    with pytest.raises(ValueError, match="Sync on green"):
        set_detailed_timing(original, 0, sync_on_green=True)
    digital = set_detailed_timing(analog, 0, sync_type=3, h_sync_positive=True, v_sync_positive=True)
    assert digital.raw == original.raw


def test_copy_preserves_the_display_size_fitted_from_the_base_centimeters():
    from edid_wizard.modifier.dtd import move_detailed_timing
    from tests.test_cru_interchange_parity import _DUMMY, _cta, _edid

    doc = parse_edid(_edid(_cta(""), descriptors=_DUMMY * 3))
    source = set_detailed_timing(doc, 0, h_image_size_mm=0, v_image_size_mm=0)
    timing = {
        "pixel_clock_khz": 65000, "h_active": 1024, "h_blanking": 320, "h_front_porch": 24, "h_sync_width": 136,
        "v_active": 768, "v_blanking": 38, "v_front_porch": 3, "v_sync_width": 6,
        "h_sync_positive": False, "v_sync_positive": False, "interlaced": False,
    }
    with pytest.raises(ValueError, match="both image dimensions"):
        add_detailed_timing(source, target="cta", h_image_size_mm=480, **timing)
    added = add_detailed_timing(source, target="cta", **timing)
    # A 4:3 image within 64 by 36 cm uses 480 by 360 mm.
    assert added.cta.raw[16:19] == bytes.fromhex("e0 68 11")
    copied = move_detailed_timing(added, 0, 1, target="cta", destination_target="base", copy=True)
    assert copied.raw[72:90] == added.cta.raw[4:22]
    assert copied.cta.raw == added.cta.raw


def _make_cta_with_room(edid):
    """Keep complete CTA records, with capacity for two 18-byte descriptors."""
    from edid_wizard.layout import cta_records

    cta_idx = find_cta_block_index(edid)
    if cta_idx is None:
        raise ValueError("No CTA block")
    cta = bytearray(edid.cta.raw)
    cta[2] = 90
    stop = max((r.end for r in cta_records(edid.cta.raw) if r.end <= 90), default=4)
    cta[stop:127] = bytes(127 - stop)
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
# set_detailed_timing CTA target tests — R-S25-NARROW-DISC Wave C.6
# ---------------------------------------------------------------------------

class TestSetDetailedTimingCtaTarget:
    """R-S25-NARROW-DISC Wave C.6 regression — literal audit repro.

    Before Wave C.6, set_detailed_timing accepted no target= kwarg and
    only operated on base-block descriptor slots. The web frontend
    rendered CTA DTD rows into #mod-dtd-list with identical edit panels
    but collectModifications filtered to [data-target='base'] only, so
    user edits to CTA DTD fields were silently dropped at JS-collection
    time. The audit's minimal repro: load an EDID with a CTA DTD
    (LG OLED / any HDMI 2.x display), expand the [CTA] row, change
    Pixel Clock to 297000, click Apply — and observe the field revert
    to its original value with no error.

    These tests pin the literal bug shape by exercising the Python
    setter directly with target="cta" and asserting the CTA DTD bytes
    update and the base DTDs do not.
    """

    _1080p_params = dict(
        pixel_clock_khz=148500,
        h_active=1920, h_blanking=280,
        h_front_porch=88, h_sync_width=44,
        v_active=1080, v_blanking=45,
        v_front_porch=4, v_sync_width=5,
        h_sync_positive=True, v_sync_positive=True,
        interlaced=False,
    )

    def _seed_cta_with_dtd(self, lg_g4):
        """Build an EDID with one DTD in the CTA block so we can set it."""
        edid = _make_cta_with_room(lg_g4)
        return add_detailed_timing(edid, **self._1080p_params, target="cta")

    def test_set_cta_dtd_updates_pixel_clock(self, lg_g4):
        """Literal audit repro: change CTA DTD pixel clock to 297000."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block in fixture")
        seeded = self._seed_cta_with_dtd(lg_g4)
        # New params override pixel clock from 148500 -> 297000
        new_params = dict(self._1080p_params)
        new_params["pixel_clock_khz"] = 297000
        result = set_detailed_timing(seeded, 0, target="cta", **new_params)
        assert result.cta.detailed_timings[0].pixel_clock_khz == 297000
        # H/V active still match the new params we sent
        assert result.cta.detailed_timings[0].h_active == 1920
        assert result.cta.detailed_timings[0].v_active == 1080

    def test_set_cta_dtd_round_trip_all_fields(self, lg_g4):
        """All edited fields round-trip on a CTA-target set."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block in fixture")
        seeded = self._seed_cta_with_dtd(lg_g4)
        new_params = dict(
            pixel_clock_khz=297000,
            h_active=2560, h_blanking=160,
            h_front_porch=48, h_sync_width=32,
            v_active=1440, v_blanking=40,
            v_front_porch=3, v_sync_width=5,
            h_sync_positive=False, v_sync_positive=True,
            interlaced=False,
        )
        result = set_detailed_timing(seeded, 0, target="cta", **new_params)
        dt = result.cta.detailed_timings[0]
        assert dt.pixel_clock_khz == 297000
        assert dt.h_active == 2560
        assert dt.h_blanking == 160
        assert dt.h_front_porch == 48
        assert dt.h_sync_width == 32
        assert dt.v_active == 1440
        assert dt.v_blanking == 40
        assert dt.v_front_porch == 3
        assert dt.v_sync_width == 5
        assert dt.h_sync_positive is False
        assert dt.v_sync_positive is True
        assert dt.interlaced is False

    def test_set_cta_dtd_raw_bytes_at_dtd_offset(self, lg_g4):
        """The 18 raw bytes at cta_raw[dtd_offset..+18] reflect the new clock."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block in fixture")
        seeded = self._seed_cta_with_dtd(lg_g4)
        new_params = dict(self._1080p_params)
        new_params["pixel_clock_khz"] = 297000
        result = set_detailed_timing(seeded, 0, target="cta", **new_params)
        dtd_offset = result.cta.raw[2]
        # Pixel clock encoded LE as (pc_khz / 10)
        pc_val = 297000 // 10
        assert result.cta.raw[dtd_offset] == (pc_val & 0xFF)
        assert result.cta.raw[dtd_offset + 1] == ((pc_val >> 8) & 0xFF)

    def test_set_cta_dtd_does_not_touch_base_dtds(self, lg_g4):
        """Modifying a CTA DTD must leave base-block DTDs byte-identical."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block in fixture")
        seeded = self._seed_cta_with_dtd(lg_g4)
        original_base_raw = bytes(seeded.base.raw)
        new_params = dict(self._1080p_params)
        new_params["pixel_clock_khz"] = 297000
        result = set_detailed_timing(seeded, 0, target="cta", **new_params)
        assert bytes(result.base.raw) == original_base_raw

    def test_set_cta_dtd_checksum_valid(self, lg_g4):
        """CTA-block checksum must be valid after a CTA-target set."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block in fixture")
        seeded = self._seed_cta_with_dtd(lg_g4)
        new_params = dict(self._1080p_params)
        new_params["pixel_clock_khz"] = 297000
        result = set_detailed_timing(seeded, 0, target="cta", **new_params)
        assert validate_checksum(result.cta.raw)

    def test_set_target_default_base_backward_compat(self, lg_g4):
        """Omitting target= must still target the base block (backward-compat)."""
        # Call with NO target kwarg — must behave as before (base block).
        result = set_detailed_timing(
            lg_g4, 0,
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        # Base DTD updated
        assert result.base.detailed_timings[0].pixel_clock_khz == 148500
        # CTA bytes (if any) preserved
        if lg_g4.cta is not None:
            assert bytes(result.cta.raw) == bytes(lg_g4.cta.raw)

    def test_set_cta_invalid_target_raises(self, lg_g4):
        with pytest.raises(ValueError, match="Invalid target"):
            set_detailed_timing(
                lg_g4, 0, target="invalid",
                **self._1080p_params,
            )

    def test_set_cta_no_cta_block_raises(self, lg_g4_raw):
        """target='cta' with no CTA block raises ValueError."""
        from edid_wizard.modifier._common import recalculate_checksum
        base_only = bytearray(lg_g4_raw[:128])
        base_only[126] = 0
        fixed = recalculate_checksum(bytes(base_only))
        edid = parse_edid(fixed)
        with pytest.raises(ValueError, match="No CTA"):
            set_detailed_timing(
                edid, 0, target="cta",
                **self._1080p_params,
            )

    def test_set_cta_index_out_of_range_raises(self, lg_g4):
        """target='cta' with index past last CTA DTD raises ValueError."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block in fixture")
        seeded = self._seed_cta_with_dtd(lg_g4)
        # Only 1 CTA DTD seeded; index 99 is out of range
        with pytest.raises(ValueError, match="out of range"):
            set_detailed_timing(
                seeded, 99, target="cta",
                **self._1080p_params,
            )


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

    @pytest.mark.parametrize("method", ["cvt", "cvt-rb", "cvt-rb2", "gtf"])
    def test_unrepresentable_8k_rejected_for_all_methods(self, lg_g4, method):
        """CVT/GTF presets still must fit EDID DTD field limits."""
        removed = remove_detailed_timing(lg_g4, 0, target="base")
        with pytest.raises(ValueError, match="pixel_clock_khz.*655350|h_active"):
            add_resolution_preset(
                removed, 7680, 4320, 60.0,
                method=method, target="base",
            )

    def test_interlaced_preset_uses_field_geometry(self, lg_g4):
        removed = remove_detailed_timing(lg_g4, 0, target="base")
        result = add_resolution_preset(removed, 1920, 1080, 60, method="cvt-rb2", interlaced=True)
        t = result.base.detailed_timings[-1]
        assert (t.v_active, t.v_blanking, t.v_front_porch, t.v_sync_width) == (540, 16, 2, 8)
        assert (t.frame_v_active, t.frame_v_total, t.refresh_rate) == (1080, 1113, 60)


# ---------------------------------------------------------------------------
# _encode_dtd bit-precision tests (mutation-killing)
# ---------------------------------------------------------------------------

class TestEncodeDtdBitPrecision:
    """Direct byte-level inspection of _encode_dtd output to kill
    NumberReplacer and bit-operator mutations."""

    def test_pixel_clock_encoding(self):
        """Verify encoded bytes[0:2] match pixel_clock_khz // 10 as LE u16."""
        encoded = _encode_dtd(
            pixel_clock_khz=297000,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        pc_val = 297000 // 10  # 29700 = 0x7404
        assert encoded[0] == pc_val & 0xFF  # 0x04
        assert encoded[1] == (pc_val >> 8) & 0xFF  # 0x74
        assert encoded[0] == 0x04
        assert encoded[1] == 0x74

    def test_pixel_clock_encoding_small(self):
        """Pixel clock 25180 kHz -> pc_val = 2518 = 0x09D6."""
        encoded = _encode_dtd(
            pixel_clock_khz=25180,
            h_active=640, h_blanking=160,
            h_front_porch=16, h_sync_width=96,
            v_active=480, v_blanking=45,
            v_front_porch=10, v_sync_width=2,
            h_sync_positive=False, v_sync_positive=False,
            interlaced=False,
        )
        assert int.from_bytes(encoded[:2], 'little') == 25180 // 10
        assert encoded[0] == 0xD6
        assert encoded[1] == 0x09

    def test_h_active_split_bytes(self):
        """Verify h_active is split between bytes 2 (low 8) and 4 (high nibble)."""
        # h_active=3840 = 0xF00 -> low byte=0x00, high nibble=0xF
        encoded = _encode_dtd(
            pixel_clock_khz=594000,
            h_active=3840, h_blanking=560,
            h_front_porch=176, h_sync_width=88,
            v_active=2160, v_blanking=90,
            v_front_porch=8, v_sync_width=10,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        assert encoded[2] == 3840 & 0xFF  # 0x00
        assert (encoded[4] >> 4) & 0x0F == (3840 >> 8) & 0x0F  # 0xF

    def test_h_blanking_split_bytes(self):
        """Verify h_blanking is split between bytes 3 (low 8) and 4 (low nibble)."""
        # h_blanking=560 = 0x230 -> low byte=0x30, high nibble=0x2
        encoded = _encode_dtd(
            pixel_clock_khz=594000,
            h_active=3840, h_blanking=560,
            h_front_porch=176, h_sync_width=88,
            v_active=2160, v_blanking=90,
            v_front_porch=8, v_sync_width=10,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        assert encoded[3] == 560 & 0xFF  # 0x30
        assert encoded[4] & 0x0F == (560 >> 8) & 0x0F  # 0x2

    def test_v_active_split_bytes(self):
        """Verify v_active is split between bytes 5 (low 8) and 7 (high nibble)."""
        # v_active=2160 = 0x870 -> low byte=0x70, high nibble=0x8
        encoded = _encode_dtd(
            pixel_clock_khz=594000,
            h_active=3840, h_blanking=560,
            h_front_porch=176, h_sync_width=88,
            v_active=2160, v_blanking=90,
            v_front_porch=8, v_sync_width=10,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        assert encoded[5] == 2160 & 0xFF  # 0x70
        assert (encoded[7] >> 4) & 0x0F == (2160 >> 8) & 0x0F  # 0x8

    def test_v_blanking_split_bytes(self):
        """Verify v_blanking is split between bytes 6 (low 8) and 7 (low nibble)."""
        # v_blanking=90 = 0x5A -> low byte=0x5A, high nibble=0x0
        encoded = _encode_dtd(
            pixel_clock_khz=594000,
            h_active=3840, h_blanking=560,
            h_front_porch=176, h_sync_width=88,
            v_active=2160, v_blanking=90,
            v_front_porch=8, v_sync_width=10,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        assert encoded[6] == 90 & 0xFF  # 0x5A
        assert encoded[7] & 0x0F == (90 >> 8) & 0x0F  # 0x0

    def test_v_blanking_large_split_bytes(self):
        """v_blanking with non-zero high nibble: v_blanking=300=0x12C."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=300,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        assert encoded[6] == 300 & 0xFF  # 0x2C
        assert encoded[7] & 0x0F == (300 >> 8) & 0x0F  # 0x1

    def test_sync_bits_encoding_both_positive(self):
        """Verify sync polarity bits in byte 17 when both positive."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        # h_sync_positive -> bit 1 (0x02), v_sync_positive -> bit 2 (0x04)
        assert encoded[17] & 0x02 == 0x02  # h_sync_positive
        assert encoded[17] & 0x04 == 0x04  # v_sync_positive

    def test_sync_bits_encoding_both_negative(self):
        """Verify sync polarity bits in byte 17 when both negative."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=False, v_sync_positive=False,
            interlaced=False,
        )
        assert encoded[17] & 0x02 == 0x00  # h_sync_positive off
        assert encoded[17] & 0x04 == 0x00  # v_sync_positive off

    def test_sync_bits_encoding_h_only(self):
        """Only h_sync_positive set."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=False,
            interlaced=False,
        )
        assert encoded[17] & 0x02 == 0x02
        assert encoded[17] & 0x04 == 0x00

    def test_sync_bits_encoding_v_only(self):
        """Only v_sync_positive set."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=False, v_sync_positive=True,
            interlaced=False,
        )
        assert encoded[17] & 0x02 == 0x00
        assert encoded[17] & 0x04 == 0x04

    def test_interlaced_encoding_true(self):
        """Verify interlaced bit (bit 7, 0x80) in byte 17 when True."""
        encoded = _encode_dtd(
            pixel_clock_khz=74250,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=540, v_blanking=22,
            v_front_porch=2, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=True,
        )
        assert encoded[17] & 0x80 == 0x80

    def test_interlaced_encoding_false(self):
        """Verify interlaced bit (bit 7, 0x80) in byte 17 when False."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        assert encoded[17] & 0x80 == 0x00

    def test_digital_separate_sync_bits(self):
        """Byte 17 should always have digital separate sync bits (0x18) set."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=False, v_sync_positive=False,
            interlaced=False,
        )
        assert encoded[17] & 0x18 == 0x18

    def test_image_size_split_bytes(self):
        """Verify h/v image size split between bytes 12-14."""
        # h_image_size_mm=700=0x2BC, v_image_size_mm=400=0x190
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
            h_image_size_mm=700,
            v_image_size_mm=400,
        )
        assert encoded[12] == 700 & 0xFF  # 0xBC
        assert encoded[13] == 400 & 0xFF  # 0x90
        assert (encoded[14] >> 4) & 0x0F == (700 >> 8) & 0x0F  # 0x2
        assert encoded[14] & 0x0F == (400 >> 8) & 0x0F  # 0x1

    def test_image_size_zero(self):
        """Image size 0 should encode as all-zero bytes 12-14."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
            h_image_size_mm=0,
            v_image_size_mm=0,
        )
        assert encoded[12] == 0
        assert encoded[13] == 0
        assert encoded[14] == 0

    def test_h_front_porch_sync_width_upper_bits(self):
        """Verify byte 11 packs upper bits of h_front_porch, h_sync_width,
        v_front_porch, v_sync_width correctly."""
        # h_front_porch=300=0x12C -> upper 2 bits: (300>>8)&3 = 1
        # h_sync_width=300=0x12C -> upper 2 bits: (300>>8)&3 = 1
        # v_front_porch=20=0x14 -> upper 2 bits: (20>>4)&3 = 1
        # v_sync_width=20=0x14 -> upper 2 bits: (20>>4)&3 = 1
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=560,
            h_front_porch=300, h_sync_width=300,
            v_active=1080, v_blanking=90,
            v_front_porch=20, v_sync_width=20,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        byte11 = encoded[11]
        assert (byte11 >> 6) & 0x03 == (300 >> 8) & 0x03  # h_front_porch upper = 1
        assert (byte11 >> 4) & 0x03 == (300 >> 8) & 0x03  # h_sync_width upper = 1
        assert (byte11 >> 2) & 0x03 == (20 >> 4) & 0x03   # v_front_porch upper = 1
        assert byte11 & 0x03 == (20 >> 4) & 0x03           # v_sync_width upper = 1

    def test_v_front_porch_sync_width_byte10(self):
        """Verify byte 10 packs lower nibbles of v_front_porch and v_sync_width."""
        # v_front_porch=4 -> lower 4 bits = 4
        # v_sync_width=5 -> lower 4 bits = 5
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        assert (encoded[10] >> 4) & 0x0F == 4 & 0x0F  # v_front_porch lower
        assert encoded[10] & 0x0F == 5 & 0x0F          # v_sync_width lower

    def test_border_bytes_zero(self):
        """Bytes 15-16 (borders) should always be zero."""
        encoded = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        assert encoded[15] == 0
        assert encoded[16] == 0

    def test_full_byte_17_value(self):
        """Verify exact byte 17 value for a fully-specified timing.
        interlaced=True (0x80), digital separate (0x18),
        v_sync_positive=True (0x04), h_sync_positive=True (0x02)
        -> 0x80 | 0x18 | 0x04 | 0x02 = 0x9E"""
        encoded = _encode_dtd(
            pixel_clock_khz=74250,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=540, v_blanking=22,
            v_front_porch=2, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=True,
        )
        assert encoded[17] == 0x9E


# ---------------------------------------------------------------------------
# Add/Remove CTA DTD round-trip tests (mutation-killing)
# ---------------------------------------------------------------------------

class TestAddDtdCtaRoundTrip:
    """Tests that add DTDs to CTA and verify exact timing values."""

    _1080p = dict(
        pixel_clock_khz=148500,
        h_active=1920, h_blanking=280,
        h_front_porch=88, h_sync_width=44,
        v_active=1080, v_blanking=45,
        v_front_porch=4, v_sync_width=5,
        h_sync_positive=True, v_sync_positive=True,
        interlaced=False,
    )

    _720p = dict(
        pixel_clock_khz=74250,
        h_active=1280, h_blanking=370,
        h_front_porch=110, h_sync_width=40,
        v_active=720, v_blanking=30,
        v_front_porch=5, v_sync_width=5,
        h_sync_positive=True, v_sync_positive=True,
        interlaced=False,
    )

    def test_add_cta_dtd_count(self, lg_g4):
        """Add a DTD to CTA, verify count increases by exactly 1."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        original_count = len(edid.cta.detailed_timings)
        result = add_detailed_timing(edid, **self._1080p, target="cta")
        assert len(result.cta.detailed_timings) == original_count + 1

    def test_add_cta_dtd_values(self, lg_g4):
        """Add and reparse, verify ALL timing values match exactly."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        result = add_detailed_timing(edid, **self._1080p, target="cta")
        dt = result.cta.detailed_timings[-1]
        assert dt.pixel_clock_khz == 148500
        assert dt.h_active == 1920
        assert dt.h_blanking == 280
        assert dt.h_front_porch == 88
        assert dt.h_sync_width == 44
        assert dt.v_active == 1080
        assert dt.v_blanking == 45
        assert dt.v_front_porch == 4
        assert dt.v_sync_width == 5
        assert dt.h_sync_positive is True
        assert dt.v_sync_positive is True
        assert dt.interlaced is False

    def test_add_two_cta_dtds_values(self, lg_g4):
        """Add two DTDs to CTA and verify each has distinct exact values."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **self._1080p, target="cta")
        edid = add_detailed_timing(edid, **self._720p, target="cta")
        dtds = edid.cta.detailed_timings
        # The last two should be the ones we added
        dt_1080p = dtds[-2]
        dt_720p = dtds[-1]
        assert dt_1080p.pixel_clock_khz == 148500
        assert dt_1080p.h_active == 1920
        assert dt_1080p.v_active == 1080
        assert dt_720p.pixel_clock_khz == 74250
        assert dt_720p.h_active == 1280
        assert dt_720p.v_active == 720

    def test_add_cta_dtd_checksum(self, lg_g4):
        """CTA checksum must be valid after adding."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        result = add_detailed_timing(edid, **self._1080p, target="cta")
        assert validate_checksum(result.cta.raw)


class TestRemoveDtdCtaIntegrity:
    """Tests that remove CTA DTDs and verify integrity."""

    _1080p = dict(
        pixel_clock_khz=148500,
        h_active=1920, h_blanking=280,
        h_front_porch=88, h_sync_width=44,
        v_active=1080, v_blanking=45,
        v_front_porch=4, v_sync_width=5,
        h_sync_positive=True, v_sync_positive=True,
        interlaced=False,
    )

    _720p = dict(
        pixel_clock_khz=74250,
        h_active=1280, h_blanking=370,
        h_front_porch=110, h_sync_width=40,
        v_active=720, v_blanking=30,
        v_front_porch=5, v_sync_width=5,
        h_sync_positive=True, v_sync_positive=True,
        interlaced=False,
    )

    def test_remove_cta_dtd_count(self, lg_g4):
        """Remove a CTA DTD, verify count decreases by exactly 1."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **self._1080p, target="cta")
        count_before = len(edid.cta.detailed_timings)
        assert count_before >= 1
        result = remove_detailed_timing(edid, 0, target="cta")
        assert len(result.cta.detailed_timings) == count_before - 1

    def test_remaining_dtds_intact(self, lg_g4):
        """After removing DTD 0, the remaining DTD values are unchanged."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **self._1080p, target="cta")
        edid = add_detailed_timing(edid, **self._720p, target="cta")
        assert len(edid.cta.detailed_timings) >= 2

        # Remove the first CTA DTD (1080p)
        result = remove_detailed_timing(edid, 0, target="cta")

        # The remaining DTD should be the 720p one
        remaining = result.cta.detailed_timings
        assert len(remaining) == 1
        dt = remaining[0]
        assert dt.pixel_clock_khz == 74250
        assert dt.h_active == 1280
        assert dt.h_blanking == 370
        assert dt.h_front_porch == 110
        assert dt.h_sync_width == 40
        assert dt.v_active == 720
        assert dt.v_blanking == 30
        assert dt.v_front_porch == 5
        assert dt.v_sync_width == 5
        assert dt.h_sync_positive is True
        assert dt.v_sync_positive is True
        assert dt.interlaced is False

    def test_remove_cta_dtd_checksum(self, lg_g4):
        """CTA checksum must be valid after removing."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **self._1080p, target="cta")
        result = remove_detailed_timing(edid, 0, target="cta")
        assert validate_checksum(result.cta.raw)

    def test_remove_second_dtd_preserves_first(self, lg_g4):
        """Removing DTD 1 leaves DTD 0 with exact original values."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **self._1080p, target="cta")
        edid = add_detailed_timing(edid, **self._720p, target="cta")

        result = remove_detailed_timing(edid, 1, target="cta")
        remaining = result.cta.detailed_timings
        assert len(remaining) == 1
        dt = remaining[0]
        assert dt.pixel_clock_khz == 148500
        assert dt.h_active == 1920
        assert dt.v_active == 1080


# ---------------------------------------------------------------------------
# M2.C: Byte-level pins targeting modifier/dtd.py mutation survivors
# ---------------------------------------------------------------------------

_1080P_PARAMS = dict(
    pixel_clock_khz=148500,
    h_active=1920, h_blanking=280,
    h_front_porch=88, h_sync_width=44,
    v_active=1080, v_blanking=45,
    v_front_porch=4, v_sync_width=5,
    h_sync_positive=True, v_sync_positive=True,
    interlaced=False,
)

_720P_PARAMS = dict(
    pixel_clock_khz=74250,
    h_active=1280, h_blanking=370,
    h_front_porch=110, h_sync_width=40,
    v_active=720, v_blanking=30,
    v_front_porch=5, v_sync_width=5,
    h_sync_positive=True, v_sync_positive=True,
    interlaced=False,
)


def _slot_bytes(edid, slot):
    off = _base_descriptor_offset(slot)
    return bytes(edid.base.raw[off:off + _DESC_SIZE])


class TestSetDetailedTimingByteLevel:
    """Pin slot-level placement and byte layout of set_detailed_timing."""

    def test_set_dtd0_writes_to_slot0(self, lg_g4):
        """DTD index 0 maps to base block slot 0 (offset 54)."""
        result = set_detailed_timing(lg_g4, 0, **_1080P_PARAMS)
        slot0 = _slot_bytes(result, 0)
        expected = _encode_dtd(**_1080P_PARAMS,
                               h_image_size_mm=lg_g4.base.detailed_timings[0].h_image_size_mm,
                               v_image_size_mm=lg_g4.base.detailed_timings[0].v_image_size_mm)
        assert slot0 == expected

    def test_set_dtd1_writes_to_slot1(self, lg_g4):
        """DTD index 1 maps to base block slot 1 (offset 72)."""
        original_dt = lg_g4.base.detailed_timings[1]
        result = set_detailed_timing(lg_g4, 1, **_1080P_PARAMS)
        slot1 = _slot_bytes(result, 1)
        expected = _encode_dtd(**_1080P_PARAMS,
                               h_image_size_mm=original_dt.h_image_size_mm,
                               v_image_size_mm=original_dt.v_image_size_mm)
        assert slot1 == expected

    def test_set_dtd0_leaves_slot1_untouched(self, lg_g4):
        """Setting DTD 0 must NOT mutate slot 1 bytes."""
        before = _slot_bytes(lg_g4, 1)
        result = set_detailed_timing(lg_g4, 0, **_1080P_PARAMS)
        after = _slot_bytes(result, 1)
        assert before == after

    def test_set_dtd0_leaves_slot2_untouched(self, lg_g4):
        """Setting DTD 0 must not affect descriptor slot 2."""
        before = _slot_bytes(lg_g4, 2)
        result = set_detailed_timing(lg_g4, 0, **_1080P_PARAMS)
        after = _slot_bytes(result, 2)
        assert before == after

    def test_set_dtd0_leaves_slot3_untouched(self, lg_g4):
        """Setting DTD 0 must not affect descriptor slot 3."""
        before = _slot_bytes(lg_g4, 3)
        result = set_detailed_timing(lg_g4, 0, **_1080P_PARAMS)
        after = _slot_bytes(result, 3)
        assert before == after

    def test_set_dtd_preserves_header(self, lg_g4):
        """Bytes 0..53 (header) untouched by set_detailed_timing."""
        result = set_detailed_timing(lg_g4, 0, **_1080P_PARAMS)
        assert result.base.raw[:_DESC_START] == lg_g4.base.raw[:_DESC_START]

    def test_set_dtd_preserves_extension_count_byte(self, lg_g4):
        """Byte 126 (extension count) must remain unchanged."""
        result = set_detailed_timing(lg_g4, 0, **_1080P_PARAMS)
        assert result.base.raw[126] == lg_g4.base.raw[126]

    def test_set_dtd_updates_checksum_byte(self, lg_g4):
        """Byte 127 must equal compute_checksum result."""
        result = set_detailed_timing(lg_g4, 0, **_1080P_PARAMS)
        from edid_wizard.modifier._common import compute_checksum
        assert result.base.raw[127] == compute_checksum(result.base.raw)

    def test_set_dtd_index_equals_dtd_count_raises(self, lg_g4):
        """index == num_dtds is out of range (boundary)."""
        num = _count_base_dtds(lg_g4.base.raw)
        with pytest.raises(ValueError, match="out of range"):
            set_detailed_timing(lg_g4, num, **_1080P_PARAMS)

    def test_set_dtd_preserved_image_size_via_byte14_high_nibble(self, lg_g4):
        """When image size is None, byte 14 high nibble preserved from existing."""
        existing = _slot_bytes(lg_g4, 0)
        result = set_detailed_timing(
            lg_g4, 0,
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
            h_image_size_mm=None,
            v_image_size_mm=None,
        )
        new_slot = _slot_bytes(result, 0)
        # Bytes 12, 13, 14 reflect image size from existing
        assert new_slot[12] == existing[12]
        assert new_slot[13] == existing[13]
        assert new_slot[14] == existing[14]

    def test_set_dtd0_total_raw_length(self, lg_g4):
        """Modified base raw is exactly 128 bytes."""
        result = set_detailed_timing(lg_g4, 0, **_1080P_PARAMS)
        assert len(result.base.raw) == 128


class TestEncodeDtdByteLevel:
    """Exhaustive byte-level pins for the 18-byte DTD encoding."""

    def _encode(self, **overrides):
        params = dict(_1080P_PARAMS)
        params.update(overrides)
        return _encode_dtd(**params)

    # --- pixel clock bytes 0-1 (LE u16, units of 10 kHz) ---

    def test_pc_byte0_is_low_byte(self):
        # pc 148500 / 10 = 14850 = 0x3A02 -> low=0x02
        encoded = self._encode(pixel_clock_khz=148500)
        assert encoded[0] == 0x02

    def test_pc_byte1_is_high_byte(self):
        encoded = self._encode(pixel_clock_khz=148500)
        assert encoded[1] == 0x3A

    def test_pc_max_byte0(self):
        # 655350/10 = 65535 = 0xFFFF
        encoded = self._encode(pixel_clock_khz=655350)
        assert encoded[0] == 0xFF
        assert encoded[1] == 0xFF

    def test_pc_minimum_nonzero(self):
        # 10 / 10 = 1
        encoded = self._encode(pixel_clock_khz=10)
        assert encoded[0] == 0x01
        assert encoded[1] == 0x00

    # --- h_active bytes 2 + 4 hi nibble ---

    def test_h_active_byte2_low_only(self):
        # h_active=255 = 0xFF, all low byte, high nibble 0
        encoded = self._encode(h_active=255)
        assert encoded[2] == 0xFF
        assert (encoded[4] >> 4) & 0x0F == 0x0

    def test_h_active_byte4_hi_nibble_only(self):
        # h_active=0xF00 = 3840 -> low byte 0x00, hi nibble 0xF
        encoded = self._encode(h_active=3840)
        assert encoded[2] == 0x00
        assert (encoded[4] >> 4) & 0x0F == 0xF

    def test_h_active_max_4095(self):
        encoded = self._encode(h_active=0xFFF)
        assert encoded[2] == 0xFF
        assert (encoded[4] >> 4) & 0x0F == 0xF

    # --- h_blanking bytes 3 + 4 lo nibble ---

    def test_h_blanking_byte3_low_only(self):
        encoded = self._encode(h_blanking=0xFF)
        assert encoded[3] == 0xFF
        assert encoded[4] & 0x0F == 0x0

    def test_h_blanking_byte4_lo_nibble_only(self):
        # 0xF00 = 3840
        encoded = self._encode(h_blanking=3840, h_front_porch=88, h_sync_width=44)
        assert encoded[3] == 0x00
        assert encoded[4] & 0x0F == 0xF

    def test_h_blanking_max_4095(self):
        encoded = self._encode(h_blanking=0xFFF)
        assert encoded[3] == 0xFF
        assert encoded[4] & 0x0F == 0xF

    def test_byte4_packs_h_active_and_h_blanking(self):
        # h_active=0x500, h_blanking=0x300 -> byte4 = 0x53
        encoded = self._encode(h_active=0x500, h_blanking=0x300)
        assert encoded[4] == 0x53

    # --- v_active bytes 5 + 7 hi nibble ---

    def test_v_active_byte5_low_only(self):
        encoded = self._encode(v_active=0xFF)
        assert encoded[5] == 0xFF
        assert (encoded[7] >> 4) & 0x0F == 0x0

    def test_v_active_byte7_hi_nibble_only(self):
        encoded = self._encode(v_active=0xF00)
        assert encoded[5] == 0x00
        assert (encoded[7] >> 4) & 0x0F == 0xF

    def test_v_active_max_4095(self):
        encoded = self._encode(v_active=0xFFF)
        assert encoded[5] == 0xFF
        assert (encoded[7] >> 4) & 0x0F == 0xF

    # --- v_blanking bytes 6 + 7 lo nibble ---

    def test_v_blanking_byte6_low_only(self):
        encoded = self._encode(v_blanking=0xFF)
        assert encoded[6] == 0xFF
        assert encoded[7] & 0x0F == 0x0

    def test_v_blanking_byte7_lo_nibble_only(self):
        encoded = self._encode(v_blanking=0xF00)
        assert encoded[6] == 0x00
        assert encoded[7] & 0x0F == 0xF

    def test_byte7_packs_v_active_and_v_blanking(self):
        # v_active=0x500, v_blanking=0x300 -> byte7 = 0x53
        encoded = self._encode(v_active=0x500, v_blanking=0x300)
        assert encoded[7] == 0x53

    # --- h_front_porch bytes 8 + 11[7:6] ---

    def test_h_front_porch_byte8_low_only(self):
        encoded = self._encode(h_front_porch=0xFF)
        assert encoded[8] == 0xFF
        assert (encoded[11] >> 6) & 0x03 == 0x0

    def test_h_front_porch_byte11_top2_bits(self):
        # 0x300 = 768: low=0x00, top 2 bits = 0b11
        encoded = self._encode(h_front_porch=0x300)
        assert encoded[8] == 0x00
        assert (encoded[11] >> 6) & 0x03 == 0x3

    def test_h_front_porch_max_10bit(self):
        encoded = self._encode(h_front_porch=0x3FF)
        assert encoded[8] == 0xFF
        assert (encoded[11] >> 6) & 0x03 == 0x3

    # --- h_sync_width bytes 9 + 11[5:4] ---

    def test_h_sync_width_byte9_low_only(self):
        encoded = self._encode(h_sync_width=0xFF)
        assert encoded[9] == 0xFF
        assert (encoded[11] >> 4) & 0x03 == 0x0

    def test_h_sync_width_byte11_bits_5_4(self):
        encoded = self._encode(h_sync_width=0x300)
        assert encoded[9] == 0x00
        assert (encoded[11] >> 4) & 0x03 == 0x3

    def test_h_sync_width_max_10bit(self):
        encoded = self._encode(h_sync_width=0x3FF)
        assert encoded[9] == 0xFF
        assert (encoded[11] >> 4) & 0x03 == 0x3

    # --- v_front_porch byte 10[7:4] + 11[3:2] ---

    def test_v_front_porch_byte10_hi_nibble(self):
        encoded = self._encode(v_front_porch=0x0F)
        assert (encoded[10] >> 4) & 0x0F == 0xF
        assert (encoded[11] >> 2) & 0x03 == 0x0

    def test_v_front_porch_byte11_bits_3_2(self):
        # 0x30 = 48: low nibble=0, upper 2 bits = 3
        encoded = self._encode(v_front_porch=0x30)
        assert (encoded[10] >> 4) & 0x0F == 0x0
        assert (encoded[11] >> 2) & 0x03 == 0x3

    def test_v_front_porch_max_6bit(self):
        encoded = self._encode(v_front_porch=0x3F)
        assert (encoded[10] >> 4) & 0x0F == 0xF
        assert (encoded[11] >> 2) & 0x03 == 0x3

    # --- v_sync_width byte 10[3:0] + 11[1:0] ---

    def test_v_sync_width_byte10_lo_nibble(self):
        encoded = self._encode(v_sync_width=0x0F)
        assert encoded[10] & 0x0F == 0xF
        assert encoded[11] & 0x03 == 0x0

    def test_v_sync_width_byte11_bits_1_0(self):
        encoded = self._encode(v_sync_width=0x30)
        assert encoded[10] & 0x0F == 0x0
        assert encoded[11] & 0x03 == 0x3

    def test_v_sync_width_max_6bit(self):
        encoded = self._encode(v_sync_width=0x3F)
        assert encoded[10] & 0x0F == 0xF
        assert encoded[11] & 0x03 == 0x3

    def test_byte10_packs_v_fp_and_v_sw(self):
        # v_front_porch=0x0A, v_sync_width=0x05 -> byte10 = 0xA5
        encoded = self._encode(v_front_porch=0x0A, v_sync_width=0x05)
        assert encoded[10] == 0xA5

    def test_byte11_full_packing(self):
        # h_fp=0x300 (top 2b=3), h_sw=0x200 (top 2b=2),
        # v_fp=0x30 (bits=3), v_sw=0x20 (bits=2) -> (3<<6)|(2<<4)|(3<<2)|2 = 0xCE
        encoded = self._encode(
            h_front_porch=0x300, h_sync_width=0x200,
            v_front_porch=0x30, v_sync_width=0x20,
        )
        assert encoded[11] == (3 << 6) | (2 << 4) | (3 << 2) | 2

    # --- image sizes bytes 12-14 ---

    def test_image_size_byte12_h_low(self):
        encoded = self._encode(h_image_size_mm=0xAB, v_image_size_mm=0)
        assert encoded[12] == 0xAB

    def test_image_size_byte13_v_low(self):
        encoded = self._encode(h_image_size_mm=0, v_image_size_mm=0xCD)
        assert encoded[13] == 0xCD

    def test_image_size_byte14_h_hi_nibble(self):
        # h=0x500 -> byte14 hi nibble=5
        encoded = self._encode(h_image_size_mm=0x500, v_image_size_mm=0)
        assert (encoded[14] >> 4) & 0x0F == 0x5

    def test_image_size_byte14_v_lo_nibble(self):
        encoded = self._encode(h_image_size_mm=0, v_image_size_mm=0x300)
        assert encoded[14] & 0x0F == 0x3

    def test_image_size_byte14_combined(self):
        encoded = self._encode(h_image_size_mm=0x500, v_image_size_mm=0x300)
        assert encoded[14] == 0x53

    def test_image_size_max(self):
        encoded = self._encode(h_image_size_mm=0xFFF, v_image_size_mm=0xFFF)
        assert encoded[12] == 0xFF
        assert encoded[13] == 0xFF
        assert encoded[14] == 0xFF

    # --- borders bytes 15-16 always zero ---

    def test_border_byte15_zero_with_all_values(self):
        encoded = self._encode(h_image_size_mm=0xFFF, v_image_size_mm=0xFFF)
        assert encoded[15] == 0

    def test_border_byte16_zero_with_all_values(self):
        encoded = self._encode(h_image_size_mm=0xFFF, v_image_size_mm=0xFFF)
        assert encoded[16] == 0

    # --- flags byte 17 exact values ---

    def test_byte17_progressive_pos_pos(self):
        # interlaced=False, h=+ v=+ -> 0x18|0x04|0x02 = 0x1E
        encoded = self._encode(
            interlaced=False, h_sync_positive=True, v_sync_positive=True,
        )
        assert encoded[17] == 0x1E

    def test_byte17_progressive_neg_neg(self):
        # interlaced=False, h=- v=- -> 0x18 only
        encoded = self._encode(
            interlaced=False, h_sync_positive=False, v_sync_positive=False,
        )
        assert encoded[17] == 0x18

    def test_byte17_interlaced_neg_neg(self):
        # interlaced=True, h=- v=- -> 0x80 | 0x18 = 0x98
        encoded = self._encode(
            interlaced=True, h_sync_positive=False, v_sync_positive=False,
        )
        assert encoded[17] == 0x98

    def test_byte17_interlaced_pos_pos(self):
        encoded = self._encode(
            interlaced=True, h_sync_positive=True, v_sync_positive=True,
        )
        assert encoded[17] == 0x9E

    def test_byte17_progressive_h_pos_v_neg(self):
        # 0x18 | 0x02 = 0x1A
        encoded = self._encode(
            interlaced=False, h_sync_positive=True, v_sync_positive=False,
        )
        assert encoded[17] == 0x1A

    def test_byte17_progressive_h_neg_v_pos(self):
        # 0x18 | 0x04 = 0x1C
        encoded = self._encode(
            interlaced=False, h_sync_positive=False, v_sync_positive=True,
        )
        assert encoded[17] == 0x1C

    # --- length pin ---

    def test_encoded_length_is_18(self):
        encoded = self._encode()
        assert len(encoded) == 18

    # --- pixel clock validation messages ---

    def test_pc_negative_rejected(self):
        with pytest.raises(ValueError, match="positive multiple"):
            self._encode(pixel_clock_khz=-10)

    def test_pc_over_max_message(self):
        with pytest.raises(ValueError, match="655350"):
            self._encode(pixel_clock_khz=655360)


class TestRemoveDtdBaseByteLevel:
    """E-EDID A2 Table 3.20 keeps the preferred timing in the first slot."""

    def test_remove_leaves_dummy_after_survivor(self, lg_g4):
        result = remove_detailed_timing(lg_g4, 0)
        assert _slot_bytes(result, 1) == b"\0\0\0\x10" + bytes(14)

    def test_remove_index_1_releases_slot_1(self, lg_g4):
        result = remove_detailed_timing(lg_g4, 1)
        assert _slot_bytes(result, 1) == b"\0\0\0\x10" + bytes(14)

    def test_remove_dtd0_promotes_original_slot_1_intact(self, lg_g4):
        before = _slot_bytes(lg_g4, 1)
        result = remove_detailed_timing(lg_g4, 0)
        assert _slot_bytes(result, 0) == before

    def test_remove_dtd0_leaves_slot2_intact(self, lg_g4):
        before = _slot_bytes(lg_g4, 2)
        result = remove_detailed_timing(lg_g4, 0)
        after = _slot_bytes(result, 2)
        assert before == after

    def test_remove_dtd0_leaves_slot3_intact(self, lg_g4):
        before = _slot_bytes(lg_g4, 3)
        result = remove_detailed_timing(lg_g4, 0)
        after = _slot_bytes(result, 3)
        assert before == after

    def test_remove_preserves_header_bytes(self, lg_g4):
        result = remove_detailed_timing(lg_g4, 0)
        assert result.base.raw[:_DESC_START] == lg_g4.base.raw[:_DESC_START]

    def test_remove_preserves_extension_count_byte(self, lg_g4):
        result = remove_detailed_timing(lg_g4, 0)
        assert result.base.raw[126] == lg_g4.base.raw[126]

    def test_remove_updates_checksum(self, lg_g4):
        from edid_wizard.modifier._common import compute_checksum
        result = remove_detailed_timing(lg_g4, 0)
        assert result.base.raw[127] == compute_checksum(result.base.raw)

    def test_remove_index_equals_count_raises(self, lg_g4):
        num = _count_base_dtds(lg_g4.base.raw)
        with pytest.raises(ValueError, match="out of range"):
            remove_detailed_timing(lg_g4, num)

    def test_remove_negative_raises(self, lg_g4):
        with pytest.raises(ValueError, match="out of range"):
            remove_detailed_timing(lg_g4, -1)

    def test_remove_base_raw_length_128(self, lg_g4):
        result = remove_detailed_timing(lg_g4, 0)
        assert len(result.base.raw) == 128

    def test_count_decreases_by_one(self, lg_g4):
        before = _count_base_dtds(lg_g4.base.raw)
        result = remove_detailed_timing(lg_g4, 0)
        after = _count_base_dtds(result.base.raw)
        assert after == before - 1


class TestAddDtdCtaByteLevel:
    """Pin _add_dtd_cta insertion at dtd_offset and dtd_offset preservation."""

    def test_dtd_inserted_at_dtd_offset(self, lg_g4):
        """First DTD added is placed at byte dtd_offset of CTA block."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        dtd_offset = edid.cta.raw[2]
        result = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        # Pixel clock bytes at dtd_offset
        # 148500/10=14850=0x3A02 -> low=0x02 high=0x3A
        assert result.cta.raw[dtd_offset] == 0x02
        assert result.cta.raw[dtd_offset + 1] == 0x3A

    def test_dtd_offset_byte_unchanged_by_add(self, lg_g4):
        """Byte 2 (dtd_offset) must not change after adding a DTD."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        before = edid.cta.raw[2]
        result = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        assert result.cta.raw[2] == before

    def test_second_dtd_inserted_18_bytes_after_first(self, lg_g4):
        """Second add places DTD at dtd_offset + 18."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        dtd_offset = edid.cta.raw[2]
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        edid = add_detailed_timing(edid, **_720P_PARAMS, target="cta")
        # 720p pixel clock 74250/10=7425=0x1D01 -> low=0x01, high=0x1D
        assert edid.cta.raw[dtd_offset + 18] == 0x01
        assert edid.cta.raw[dtd_offset + 19] == 0x1D

    def test_first_dtd_bytes_intact_after_second_add(self, lg_g4):
        """Adding a second DTD does not corrupt the first DTD bytes."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        dtd_offset = edid.cta.raw[2]
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        first_bytes = bytes(edid.cta.raw[dtd_offset:dtd_offset + 18])
        edid = add_detailed_timing(edid, **_720P_PARAMS, target="cta")
        assert bytes(edid.cta.raw[dtd_offset:dtd_offset + 18]) == first_bytes

    def test_add_cta_updates_checksum(self, lg_g4):
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        from edid_wizard.modifier._common import compute_checksum
        edid = _make_cta_with_room(lg_g4)
        result = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        assert result.cta.raw[127] == compute_checksum(result.cta.raw)

    def test_add_cta_preserves_pre_dtd_bytes(self, lg_g4):
        """Bytes before dtd_offset are unchanged."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        dtd_offset = edid.cta.raw[2]
        before = bytes(edid.cta.raw[:dtd_offset])
        result = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        assert bytes(result.cta.raw[:dtd_offset]) == before

    def test_add_cta_no_room_message(self, lg_g4):
        """LG G4 raw CTA has dtd_offset=126 -> no room."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        with pytest.raises(ValueError, match="No room"):
            add_detailed_timing(lg_g4, **_1080P_PARAMS, target="cta")


class TestFindEmptySlotByteLevel:
    """Pin _find_empty_base_slot return values."""

    def test_fixture_returns_none_when_all_slots_occupied(self, lg_g4):
        """LG G4 has slot 0,1 = DTDs, slot 2 = Range Limits (0xFD),
        slot 3 = Monitor Name (0xFC). No slot is TRULY empty
        (all-zero 18 bytes), so the finder must return None — NOT
        slot 2 / 3 just because bytes 0-1 happen to be 00 00.

        Regression-pins the bug fixed by requiring all 18 bytes zero
        for a slot to count as empty. Pre-fix the finder returned
        slot 2, and add_detailed_timing silently overwrote the Range
        Limits descriptor (and on subsequent adds the Monitor Name)."""
        assert _find_empty_base_slot(lg_g4.base.raw) is None

    def test_all_slots_filled_returns_none(self, lg_g4):
        """Fill every slot with a DTD then expect None."""
        edid = lg_g4
        while _find_empty_base_slot(edid.base.raw) is not None:
            edid = add_detailed_timing(edid, **_1080P_PARAMS, target="base")
        assert _find_empty_base_slot(edid.base.raw) is None

    def test_all_zero_returns_slot_0(self):
        """A 128-byte all-zero base returns slot 0."""
        raw = bytes(128)
        assert _find_empty_base_slot(raw) == 0

    def test_slot_0_nonzero_returns_slot_1(self):
        """Mark byte 54 nonzero, expect slot 1."""
        ba = bytearray(128)
        ba[54] = 0x12
        assert _find_empty_base_slot(bytes(ba)) == 1

    def test_slot_0_and_1_nonzero_returns_slot_2(self):
        ba = bytearray(128)
        ba[54] = 1
        ba[72] = 1
        assert _find_empty_base_slot(bytes(ba)) == 2

    def test_slot_0_1_2_nonzero_returns_slot_3(self):
        ba = bytearray(128)
        ba[54] = 1
        ba[72] = 1
        ba[54 + 36] = 1
        assert _find_empty_base_slot(bytes(ba)) == 3

    def test_high_byte_only_marks_nonempty(self):
        """A slot with bytes[0]=0 but bytes[1]!=0 should be considered filled."""
        ba = bytearray(128)
        ba[55] = 1  # only the high byte of pixel clock
        assert _find_empty_base_slot(bytes(ba)) == 1

    def test_descriptor_offset_zero(self):
        """_base_descriptor_offset constants pin _DESC_START=54, _DESC_SIZE=18."""
        assert _base_descriptor_offset(0) == 54
        assert _base_descriptor_offset(1) == 72
        assert _base_descriptor_offset(2) == 90
        assert _base_descriptor_offset(3) == 108


class TestCountBaseDtdsByteLevel:
    """Pin _count_base_dtds counting logic."""

    def test_fixture_count_is_2(self, lg_g4):
        assert _count_base_dtds(lg_g4.base.raw) == 2

    def test_all_zero_count_is_0(self):
        assert _count_base_dtds(bytes(128)) == 0

    def test_all_four_slots_nonzero(self):
        ba = bytearray(128)
        for i in range(4):
            ba[54 + i * 18] = 1
        assert _count_base_dtds(bytes(ba)) == 4

    def test_high_byte_only_counted(self):
        ba = bytearray(128)
        ba[55] = 1
        assert _count_base_dtds(bytes(ba)) == 1

    def test_three_slots_filled(self):
        ba = bytearray(128)
        ba[54] = 1
        ba[72] = 1
        ba[90] = 1
        assert _count_base_dtds(bytes(ba)) == 3


class TestRemoveDtdCtaByteLevel:
    """Pin _remove_dtd_cta shift + zero-pad behavior."""

    def test_remove_only_dtd_zeros_slot(self, lg_g4):
        """Removing the lone DTD from CTA zeros its bytes."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        dtd_offset = edid.cta.raw[2]
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        result = remove_detailed_timing(edid, 0, target="cta")
        # After removal, dtd_offset bytes should be zero (only DTD)
        assert result.cta.raw[dtd_offset] == 0
        assert result.cta.raw[dtd_offset + 1] == 0

    def test_remove_first_of_two_shifts_second_left(self, lg_g4):
        """Removing DTD 0 shifts DTD 1 to position dtd_offset."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        dtd_offset = edid.cta.raw[2]
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        edid = add_detailed_timing(edid, **_720P_PARAMS, target="cta")
        # 720p pixel clock 74250/10 = 7425 = 0x1D01
        result = remove_detailed_timing(edid, 0, target="cta")
        assert result.cta.raw[dtd_offset] == 0x01
        assert result.cta.raw[dtd_offset + 1] == 0x1D

    def test_remove_zero_pads_freed_tail(self, lg_g4):
        """The 18 bytes before the checksum become zero after removing only DTD."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        result = remove_detailed_timing(edid, 0, target="cta")
        assert bytes(result.cta.raw[127 - 18:127]) == b'\x00' * 18

    def test_remove_preserves_dtd_offset(self, lg_g4):
        """Byte 2 (dtd_offset) unchanged after removal."""
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        before = edid.cta.raw[2]
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        result = remove_detailed_timing(edid, 0, target="cta")
        assert result.cta.raw[2] == before

    def test_remove_preserves_pre_dtd_bytes(self, lg_g4):
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        dtd_offset = edid.cta.raw[2]
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        before = bytes(edid.cta.raw[:dtd_offset])
        result = remove_detailed_timing(edid, 0, target="cta")
        assert bytes(result.cta.raw[:dtd_offset]) == before

    def test_remove_updates_checksum(self, lg_g4):
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        from edid_wizard.modifier._common import compute_checksum
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        result = remove_detailed_timing(edid, 0, target="cta")
        assert result.cta.raw[127] == compute_checksum(result.cta.raw)

    def test_remove_invalid_index_message(self, lg_g4):
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        with pytest.raises(ValueError, match="out of range"):
            remove_detailed_timing(edid, 5, target="cta")

    def test_remove_negative_index_raises(self, lg_g4):
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        with pytest.raises(ValueError, match="out of range"):
            remove_detailed_timing(edid, -1, target="cta")

    def test_remove_cta_raw_length_128(self, lg_g4):
        if lg_g4.cta is None:
            pytest.skip("No CTA block")
        edid = _make_cta_with_room(lg_g4)
        edid = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        result = remove_detailed_timing(edid, 0, target="cta")
        assert len(result.cta.raw) == 128


class TestEmptyCtaBoundary:
    """CTA Table 60 allows offset zero only in a truly empty block."""

    def test_empty_dtd_collection_starts_after_header(self, lg_g4):
        raw = recalculate_checksum(bytes([2, 3, 0, 0x40]).ljust(128, b"\0"))
        edid = rebuild_cta_edid(lg_g4, lg_g4.cta_index, raw)
        with pytest.raises(ValueError, match="out of range"):
            remove_detailed_timing(edid, 0, target="cta")
        added = add_detailed_timing(edid, **_1080P_PARAMS, target="cta")
        assert added.cta.raw[:4] == bytes([2, 3, 4, 0x40])
        assert added.cta.detailed_timings[0].h_active == 1920

    def test_hidden_audio_blocks_never_overwritten(self, lg_g4):
        # An offset of zero with nonzero data is malformed. Recreate the
        # historical audio and speaker bytes before the strict parser boundary.
        body = bytes.fromhex("02 03 00 40 23 09 07 07 83 01 00 00")
        raw = bytearray(lg_g4.raw)
        start = 128 * lg_g4.cta_index
        raw[start:start + 128] = recalculate_checksum(body.ljust(128, b"\0"))
        damaged = parse_edid(bytes(raw))
        assert damaged.extension(lg_g4.cta_index).error
        for fn, kwargs in ((add_detailed_timing, _1080P_PARAMS), (remove_detailed_timing, {"index": 0})):
            with pytest.raises(ValueError, match="CTA"):
                fn(damaged, **kwargs, target="cta")
            assert damaged.raw[start:start + 12] == body
