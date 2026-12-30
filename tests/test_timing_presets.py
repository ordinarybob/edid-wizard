"""Reference signals and clock selection for the public timing API.

Numeric references include E-EDID A2 pp. 62–63, VESA DMT 1.0 Rev. 13,
CTA-861-I Table 2 and CVT 1.2 Tables 5-3 and 5-4. CRU 1.5.3 labels
are checked against the timing profiles in DetailedResolutionClass.cpp.

https://glenwing.github.io/docs/VESA-EEDID-A2.pdf
https://glenwing.github.io/docs/VESA-DMT-1.13.pdf
https://glenwing.github.io/docs/VESA-CVT-1.2.pdf
https://www.monitortests.com/forum/Thread-Custom-Resolution-Utility-CRU
"""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

import pytest

from edid_wizard.modes import CTA_MODES, DMT_MODES, VIC_TABLE
from edid_wizard.timing import PRESET_METHODS, TIMING_METHODS, TimingParams, calculate_cvt_rb3, calculate_timing

# EDID 10 kHz precision. Target-rate clocks are checked independently below.
# Each row gives clock, totals, H and V front/sync lengths, and H/V polarity.
_HD = (148500, 2200, 1125, 88, 44, 4, 5, True, True)
_CVT = (173110, 2576, 1120, 128, 200, 3, 5, False, True)
_RB = (138660, 2080, 1111, 48, 32, 3, 5, True, False)
_RB2 = (133320, 2000, 1111, 8, 32, 17, 8, True, False)
_GTF = (172800, 2576, 1118, 120, 208, 1, 3, False, True)
PRESETS_1080P60 = {
    "automatic-pc": _HD,
    "automatic-hdtv": _HD,
    "automatic-crt": _CVT,
    "native-pc": _HD,
    "native-hdtv": _HD,
    "exact": (140400, 2080, 1125, 48, 32, 3, 5, True, False),
    "exact-reduced": (137280, 2080, 1100, 48, 32, 3, 5, True, False),
    "exact-crt": (178200, 2640, 1125, 128, 200, 3, 5, False, True),
    "cvt-standard": _CVT,
    "cvt-rb-standard": _RB,
    "cvt-rb2-standard": _RB2,
    "gtf-standard": _GTF,
    "cvt": (173000, *_CVT[1:]),
    "cvt-rb": (138500, *_RB[1:]),
    "cvt-rb2": _RB2,
    "cvt-rb3": (133367, 2000, 1111, 8, 32, 17, 8, True, False),
    "gtf": _GTF,
}


def _signal(t):
    return (t.pixel_clock_khz, t.h_total, t.v_total, t.h_front_porch, t.h_sync_width,
            t.v_front_porch, t.v_sync_width, t.h_sync_positive, t.v_sync_positive)


@pytest.mark.parametrize(
    "w,h,hz,hb,interval,early,clock,vf,vb",
    [
        # VESA CVT 2.0 Generator v1 and CVT 2.1 §4. RB3 adds 350 ppm.
        (1920, 1080, 60, 80, 460, False, 133367, 17, 6),
        (3840, 2160, 60, 80, 460, False, 522798, 48, 6),
        (2560, 1440, 144, 200, 705, True, 634934, 71, 78),
        (1920, 1080, 120, 160, 460, False, 285643, 50, 6),
        (5120, 1440, 50, 80, 460, False, 383375, 20, 6),
        (1920, 1080, 120, 160, 300, False, 279900, 27, 6),
        (3440, 1440, 240, 152, 440, True, 1383261, 74, 82),
        # This rate needs an extra line after applying the offset.
        (1280, 720, 180, 80, 460, False, 192481, 52, 6),
        # Early sync must leave at least one front line and uses the
        # unclamped line count even when the VBlank minimum is 15.
        (1280, 720, 50, 80, 460, True, 50134, 1, 8),
        (640, 480, 60, 80, 300, True, 21392, 3, 4),
        (1920, 1080, 1024, 200, 705, True, 5548540, 730, 737),
    ],
)
def test_cvt_rb3_displayid_type_x(w, h, hz, hb, interval, early, clock, vf, vb):
    t = calculate_cvt_rb3(w, h, hz, h_blank=hb, min_vblank_us=interval, early_vsync=early)
    assert _signal(t) == (clock, w + hb, h + vf + 8 + vb, 8, 32, vf, 8, True, False)
    assert not t.interlaced


@pytest.mark.parametrize("options", [
    {"h_blank": 72}, {"h_blank": 82}, {"h_blank": 208},
    {"min_vblank_us": 299}, {"min_vblank_us": 450}, {"min_vblank_us": 706},
    {"early_vsync": 1},
])
def test_cvt_rb3_rejects_unrepresentable_options(options):
    with pytest.raises(ValueError):
        calculate_cvt_rb3(1920, 1080, 60, **options)


def test_cvt_rb3_cell_rounding_and_exact_line_boundary():
    t = calculate_cvt_rb3(1366, 768, 60)
    assert (t.h_active, t.h_total, t.pixel_clock_khz) == (1360, 1440, 68280)
    with pytest.raises(ValueError, match="h_active"):
        calculate_cvt_rb3(7, 768, 60)
    with pytest.raises(ValueError, match="refresh_hz"):
        calculate_cvt_rb3(1920, 1080, 2174)
    # Exactly 20 lines at 460 us. Section 4 step 7 uses ROUNDUP.
    rate = Fraction(20_000_000, 460 * 1100) * Fraction(1_000_000, 1_000_350)
    assert calculate_cvt_rb3(1920, 1080, rate).v_blanking == 20
    assert calculate_cvt_rb3(1920, 1080, rate + Fraction(1, 10**8)).v_blanking == 21


@pytest.mark.parametrize("method", ["cvt", "cvt-rb"])
def test_minimum_vertical_back_porch_distinguishes_vesa_and_cru(method):
    # CVT 1.2 §§3.4.1(6), 3.4.2(7). CRU 1.5.3 GetVBackForCVT[RB].
    direct = calculate_timing(640, 480, 30, method=method)
    target = calculate_timing(640, 480, 30, method=method + "-standard")
    assert (direct.v_back_porch, direct.v_total) == (7, 494)
    assert (target.v_back_porch, target.v_total) == (6, 493)


def test_all_methods_have_reference_cases():
    assert set(PRESET_METHODS) == PRESETS_1080P60.keys()
    assert TIMING_METHODS.keys() == set(PRESET_METHODS) | {"manual", "manual-vtotal"}
    assert len(set(TIMING_METHODS.values())) == len(TIMING_METHODS)


@pytest.mark.parametrize("method,expected", PRESETS_1080P60.items())
def test_preset_signal_1080p60(method, expected):
    t = calculate_timing(1920, 1080, 60, method=method, dtd=method != "cvt-rb3")
    assert _signal(t) == expected
    assert not t.interlaced
    if method not in ("cvt", "cvt-rb", "cvt-rb2", "cvt-rb3", "gtf"):
        requested = 60 * t.h_total * t.v_total
        assert (t.pixel_clock_khz - 10) * 1000 < requested <= t.pixel_clock_khz * 1000


@pytest.mark.parametrize(
    "method,w,h,hz,clock,ht,vt,hfront",
    [
        ("automatic-pc", 1366, 768, 60, 85810, 1792, 798, 70),
        ("automatic-pc", 1920, 1080, 120, 285550, 2080, 1144, 48),
        ("native-pc", 1920, 1080, 120, 297000, 2200, 1125, 88),
        ("automatic-pc", 3840, 2160, 60, 533280, 4000, 2222, 48),
        ("automatic-hdtv", 3840, 2160, 60, 594000, 4400, 2250, 176),
        ("native-hdtv", 3840, 2160, 30, 297000, 4400, 2250, 176),
        ("automatic-crt", 1024, 768, 85, 94510, 1376, 808, 48),
        ("exact-reduced", 1920, 1080, 75, 165000, 2000, 1100, 24),
        ("exact-reduced", 1920, 1080, 69, 161460, 2080, 1125, 48),
        ("exact-reduced", 1920, 1080, 71, 156200, 2000, 1100, 24),
    ],
)
def test_profile_selection(method, w, h, hz, clock, ht, vt, hfront):
    t = calculate_timing(w, h, hz, method=method, dtd=True)
    assert (t.pixel_clock_khz, t.h_total, t.v_total, t.h_front_porch) == (clock, ht, vt, hfront)
    assert (t.h_active, t.v_active) == (w, h)


@pytest.mark.parametrize(
    "hz,expected_total", [(24.499, 2750), (24.5, 2640), (59.5, 2200), (60.5, 2200), (60.501, 2080)],
)
def test_automatic_rate_windows(hz, expected_total):
    t = calculate_timing(1920, 1080, hz, method="automatic-hdtv")
    assert t.h_total == expected_total


def test_automatic_uses_smaller_porch_if_required_by_format():
    wide = calculate_timing(1280, 720, 24, method="automatic-hdtv")
    assert (wide.h_total, wide.h_front_porch, wide.pixel_clock_khz) == (3300, 1760, 59400)
    with pytest.raises(ValueError, match="h_front_porch"):
        wide.as_dtd()
    dtd = calculate_timing(1280, 720, 24, method="automatic-hdtv", dtd=True)
    assert (dtd.h_total, dtd.h_front_porch, dtd.pixel_clock_khz) == (1440, 48, 25370)


@pytest.mark.parametrize("method", ["exact", "exact-reduced", "exact-crt"])
@pytest.mark.parametrize("interlaced", [True, False])
def test_exact_integral_10khz_ticks(method, interlaced):
    t = calculate_timing(1920, 1080, 60, method=method, interlaced=interlaced, dtd=True)
    assert t.pixel_clock_khz % 10 == 0
    assert t.refresh_rate == 60
    assert t.frame_rate == (30 if interlaced else 60)
    assert t.h_total % (160 if interlaced else 80) == 0
    if interlaced:
        assert t.v_total % 2 == 1


def test_exact_polarity_override_changes_only_polarities():
    t = calculate_timing(1920, 1080, 60, method="exact", polarity=(False, True))
    assert t == replace(calculate_timing(1920, 1080, 60, method="exact"), h_sync_positive=False, v_sync_positive=True)


def test_standard_recalculates_near_a_line_boundary():
    # 58.754 Hz gives 1110 lines at first. 135.66 MHz achieves 58.757 Hz
    # at three decimals and requires a 31st blank line to exceed 460 us.
    assert 135660 * 1_000_000 // (2080 * 1110) == 58757
    t = calculate_timing(1920, 1080, 58.754, method="cvt-rb-standard", dtd=True)
    assert (t.h_total, t.v_total, t.pixel_clock_khz) == (2080, 1111, 135790)


@pytest.mark.parametrize("method", ["cvt", "cvt-rb", "gtf"])
def test_preserved_width_and_character_cell_policy(method):
    raw = calculate_timing(1366, 768, 60, method=method)
    assert raw.h_active == (1368 if method == "gtf" else 1360)
    requested = calculate_timing(1366, 768, 60, method=method + "-standard")
    assert requested.h_active == 1366
    assert requested.v_sync_width == (3 if method == "gtf" else 5)


def test_1080i60_uses_fields_in_edid_and_full_frames_in_displayid():
    # E-EDID A2, p. 62, offsets 48h–59h.
    t = calculate_timing(1920, 1080, 60, method="automatic-hdtv", interlaced=True, dtd=True)
    assert (t.refresh_rate, t.frame_rate, t.h_rate_khz) == (60, 30, 33.75)
    dtd = t.as_dtd()
    assert dtd == {
        "pixel_clock_khz": 74250, "h_active": 1920, "h_blanking": 280,
        "h_front_porch": 88, "h_sync_width": 44, "h_sync_positive": True,
        "v_active": 540, "v_blanking": 22, "v_front_porch": 2, "v_sync_width": 5,
        "v_sync_positive": True, "interlaced": True,
    }
    frame = {**dtd, "v_active": 1080, "v_blanking": 45, "v_front_porch": 4, "v_sync_width": 10}
    assert t.as_displayid(1) == t.as_displayid(7) == frame
    for bad in [replace(t, v_blanking=44), replace(t, v_front_porch=3), replace(t, v_sync_width=5)]:
        with pytest.raises(ValueError, match="Interlaced DTD"):
            bad.as_dtd()


def test_limits_follow_the_target_format():
    t = calculate_timing(2560, 1440, 144)
    assert t.as_displayid(7)["v_front_porch"] == 89
    with pytest.raises(ValueError, match="v_front_porch"):
        t.as_dtd()
    with pytest.raises(ValueError, match="pixel_clock_khz"):
        calculate_timing(3840, 2160, 120, method="automatic-hdtv", dtd=True)
    with pytest.raises(ValueError, match="h_active"):
        calculate_timing(4096, 2160, 60, dtd=True)
    with pytest.raises(ValueError, match="timing_type"):
        t.as_displayid(True)
    assert replace(t, pixel_clock_khz=2**24).as_displayid(7)["pixel_clock_khz"] == 2**24
    with pytest.raises(ValueError, match="pixel_clock_khz"):
        replace(t, pixel_clock_khz=2**24 + 1).as_displayid(7)


def test_fine_clock_is_rounded_only_at_the_format_boundary():
    t = calculate_timing(1280, 720, 60)
    assert t.pixel_clock_khz == t.as_displayid(7)["pixel_clock_khz"] == 60465
    assert t.as_displayid(1)["pixel_clock_khz"] == t.as_dtd()["pixel_clock_khz"] == 60470
    assert calculate_timing(1280, 720, 60, dtd=True).pixel_clock_khz == 60470


_PORCH = {
    "h_front_porch": 88, "h_sync_width": 44, "h_sync_positive": True,
    "v_front_porch": 4, "v_sync_width": 5, "v_sync_positive": True,
}
_MANUAL = {**_PORCH, "h_total": 2200, "v_total": 1125}


@pytest.mark.parametrize("horizontal", [{"h_total": 2200}, {"h_back_porch": 148}, {"h_blanking": 280}])
@pytest.mark.parametrize("vertical", [{"v_total": 1125}, {"v_back_porch": 36}, {"v_blanking": 45}])
@pytest.mark.parametrize("hz,source", [(60, {}), (None, {"h_rate_khz": 67.5}), (None, {"pixel_clock_khz": 148500})])
def test_manual_equivalent_rate_and_geometry_sources(horizontal, vertical, hz, source):
    manual = {**_PORCH, **horizontal, **vertical, **source}
    t = calculate_timing(1920, 1080, hz, method="manual", manual=manual)
    assert _signal(t) == _HD
    assert t == TimingParams(**t.as_dtd())


@pytest.mark.parametrize("hz", [59.94, Decimal("59.94"), Fraction(60_000, 1001)])
def test_manual_rate_clock_ceil(hz):
    fine = calculate_timing(1920, 1080, hz, method="manual", manual=_MANUAL)
    coarse = calculate_timing(1920, 1080, hz, method="manual", manual=_MANUAL, dtd=True)
    assert (fine.pixel_clock_khz, coarse.pixel_clock_khz) == (148352, 148360)
    assert float(hz) <= fine.refresh_rate < coarse.refresh_rate


def test_manual_vertical_total():
    manual = {**_PORCH, "h_total": 2200, "pixel_clock_khz": 297000}
    t = calculate_timing(1920, 1080, 60, method="manual-vtotal", manual=manual)
    assert (t.v_total, t.v_blanking, t.v_back_porch, t.refresh_rate) == (2250, 1170, 1161, 60)
    manual.update(pixel_clock_khz=74316, v_sync_width=10)
    i = calculate_timing(1920, 1080, 60, method="manual-vtotal", manual=manual, interlaced=True)
    # 1126 lines at the target rate. Interlaced fields require an extra half-line.
    assert i.v_total == 1125
    assert i.refresh_rate >= 60


@pytest.mark.parametrize(
    "hz,method,extra",
    [
        (None, "manual", {}), (60, "manual", {"pixel_clock_khz": 148500}),
        (None, "manual", {"pixel_clock_khz": 148500, "h_rate_khz": 67.5}),
        (None, "manual", {"pixel_clock_khz": 148501}), (None, "manual", {"h_rate_khz": float("inf")}),
        (60, "manual", {"h_blanking": 280}), (60, "manual", {"v_back_porch": 36}),
        (60, "manual", {"h_total": 1920}), (60, "manual", {"v_total": 1088}),
        (60, "manual", {"h_sync_positive": 1}), (60, "manual", {"v_sync_width": False}),
        (60, "manual", {"h_front_porch": 1.25}), (60, "manual", {"unknown": True}),
        (60, "manual-vtotal", {"pixel_clock_khz": 148500}), (60, "exact", {}),
    ],
)
def test_manual_rejects_invalid_or_conflicting_inputs(hz, method, extra):
    with pytest.raises(ValueError):
        calculate_timing(1920, 1080, hz, method=method, manual={**_MANUAL, **extra}, dtd=True)


@pytest.mark.parametrize("rate", [None, True, 0, -1, "60", float("nan"), float("inf"), Decimal("-Infinity")])
def test_invalid_rate(rate):
    with pytest.raises(ValueError, match="refresh_hz"):
        calculate_timing(1920, 1080, rate)


@pytest.mark.parametrize(
    "options",
    [
        {"interlaced": 1}, {"dtd": 0}, {"video_optimized": "false"}, {"clock_step_khz": True},
        {"clock_step_khz": 250}, {"method": "gtf", "video_optimized": True},
        {"method": "exact", "polarity": (1, True)}, {"method": "cvt", "polarity": (True, True)},
    ],
)
def test_invalid_options(options):
    with pytest.raises(ValueError):
        calculate_timing(1920, 1080, 60, **options)


def test_standard_mode_catalogue():
    assert CTA_MODES.keys() == set(range(1, 128)) | set(range(193, 220))
    assert DMT_MODES.keys() == set(range(1, 0x59))
    assert VIC_TABLE.keys() == CTA_MODES.keys()
    for modes in (CTA_MODES, DMT_MODES):
        for code, m in modes.items():
            assert code == m.code
            assert m.h_front_porch > 0 and m.v_front_porch >= 0
            assert m.h_sync_width > 0 and m.v_sync_width > 0
            assert m.h_back_porch > 0 and m.v_back_porch > 0
            assert abs(m.refresh_hz - m.actual_refresh_hz) < (0.25 if modes is CTA_MODES else 1)
    assert VIC_TABLE[6] == (1440, 480, 60, True)
    assert CTA_MODES[6].pixel_repetition == 2
    assert (CTA_MODES[6].aspect, CTA_MODES[7].aspect) == ("4:3", "16:9")
    assert CTA_MODES[39].interlaced and CTA_MODES[39].v_total == 1250
    assert VIC_TABLE[193] == (5120, 2160, 120, False)
    assert VIC_TABLE[219] == (4096, 2160, 120, False)
    assert DMT_MODES[0x0F].interlaced and DMT_MODES[0x0F].refresh_hz == 87
    assert _signal(DMT_MODES[0x52]) == _signal(CTA_MODES[16]) == _HD
    assert DMT_MODES[0x43].v_total == 1474
    assert DMT_MODES[0x4B].v_total == 1525


@pytest.mark.parametrize("code", [c for c, m in DMT_MODES.items() if m.reduced_blanking and m.h_sync_width == 32])
def test_dmt_reference_for_vesa_reduced_blanking(code):
    mode = DMT_MODES[code]
    t = calculate_timing(
        mode.width, mode.height, 60 if code == 0x58 else mode.refresh_hz,
        method="cvt-rb2" if code >= 0x57 else "cvt-rb", video_optimized=code == 0x58,
    )
    assert _signal(t) == _signal(mode)
