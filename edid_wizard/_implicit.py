"""Clock predictions for EDID identifiers, where the OS supplies the porches.

Use the integer precision of DRM for GTF and CVT inference. This is separate
from calculating a new explicit detailed timing at a user's requested rate.
VESA GTF 1.1 §7.3, CVT 1.2 §5, E-EDID A2 Tables 3.27 and 3.28.
Linux behaviour checked against drm_edid.c, drm_modes.c and live KMS modes.
https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#3356
https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_modes.c.html#832
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

from .modes import DMT_MODES, DMT_STANDARD_CODES, VideoMode
from .parser.models import DisplayRangeLimits

# IBM and Macintosh modes without a DMT identifier. Preserve the actual
# Macintosh 1152×870 geometry, even when a driver aliases it to 1152×864.
_LEGACY = (
    VideoMode(0, 720, 400, 70, "9:5", 28320, 900, 18, 108, 449, 12, 2, False, True),
    VideoMode(0, 720, 400, 88, "9:5", 35500, 900, 18, 108, 449, 21, 2, False, False),
    VideoMode(0, 640, 480, 67, "4:3", 30240, 864, 64, 64, 525, 3, 3, False, False),
    VideoMode(0, 832, 624, 75, "4:3", 57284, 1152, 32, 64, 667, 1, 3, False, False),
    VideoMode(0, 1152, 870, 75, "192:145", 100000, 1456, 48, 128, 915, 3, 3, True, True),
)
# DMT 53h and 54h have assigned Standard Timing pairs despite the RB
# designation. They do not require a CVT reduced-blanking capability.
_DMT = {(m.width, m.height, m.refresh_hz, m.interlaced, m.reduced_blanking and m.code not in DMT_STANDARD_CODES): m
        for m in DMT_MODES.values()}
_ESTABLISHED = {(m.width, m.height, m.refresh_hz): m for m in _LEGACY}


def _drm_rb(mode: VideoMode) -> bool:
    """Linux mode_is_rb recognizes the CVT-RB geometry, independent of VESA's label."""
    return (mode.h_blanking == 160 and mode.h_front_porch == 48
            and mode.h_sync_width == 32 and mode.v_front_porch == 3)


# Linux drm_dmt_modes has negative syncs for 52h. Keep the VESA and CTA
# tables intact. drm_mode_find_dmt compares rounded field rates, so DMT 05h
# matches 73 Hz and 0Fh matches 87 Hz even for a Standard Timing pair.
_DRM_MODES = tuple(
    replace(m, h_sync_positive=False, v_sync_positive=False) if m.code == 0x52 else m
    for m in DMT_MODES.values()
)
_DRM_DMT = {(m.width, m.height, int(m.actual_refresh_hz + 0.5), _drm_rb(m)): m for m in _DRM_MODES}


def established(width: int, height: int, rate: int, interlaced: bool) -> VideoMode:
    mode = _DMT.get((width, height, rate, interlaced, False)) or _ESTABLISHED.get((width, height, rate))
    if mode is None:
        raise ValueError(f"Unknown established timing {width}×{height} at {rate} Hz")
    return mode


def _gtf(
    width: int, height: int, rate: int, curve: bytes | None, *, drm: bool, legacy_pair: bool = False,
) -> VideoMode:
    """Compute GTF geometry. Explicit and inferred entries handle invalid blanking differently."""
    # The kernel uses the estimated line frequency for the clock, quantizing
    # the available active interval in half-millisecond steps per second.
    line_hz = (height + 1) * rate * 2_000 // ((1_000_000 - 550 * rate) // 500)
    lines = height + 1 + (550 * line_hz + 500_000) // 1_000_000
    c, m, secondary = 30, 300, False
    if curve is not None:
        if len(curve) != 7 or not any(curve[1:]):
            raise ValueError(
                f"Invalid secondary GTF breakpoint for {width}×{height} @ {rate} Hz "
                f"(expected 7 bytes with nonzero parameters, got {curve.hex(' ')})"
            )
        # Linux standard_timing_level needs a nonzero breakpoint for a 1.3
        # standard pair. The 1.4 and range-inference paths use the range flag.
        if (not legacy_pair or curve[1] != 0) and (line_hz + 500) // 1000 > 2 * curve[1]:
            c2, k, j2 = curve[2], curve[5], curve[6]
            slope = int.from_bytes(curve[3:5], "little")
            if not (c2 or j2):
                raise ValueError(
                    f"Invalid secondary GTF coefficients for {width}×{height} @ {rate} Hz "
                    "(both C and J are 0; set nonzero C or J or use the default GTF curve)"
                )
            secondary = (c2, slope, k, j2) != (80, 600, 128, 40)
            # GTF 1.1 p.11 permits K=0, giving C'=J and M'=0. For C<J
            # drm_gtf_mode_complex truncates the signed quotient toward zero.
            delta = (c2 - j2) * k
            adjustment = abs(delta) // 256
            c = (j2 + (adjustment if delta >= 0 else -adjustment)) // 2
            m = slope * k // 256
    numerator = m * 1_000_000
    if drm:
        # Linux v6.16 drm_modes.c:865–866,967–968 and Makefile:1061.
        # The int product wraps before division by unsigned hfreq_est.
        numerator &= 0xFFFFFFFF
    duty = c * 1000 - numerator // line_hz
    if not 0 < duty < 100_000:
        raise ValueError(
            f"GTF does not produce a usable duty cycle for {width}×{height} @ {rate} Hz "
            f"(duty={duty / 1000:.3f}%, line_hz={line_hz / 1000:.2f} kHz). "
            "Try CVT-RB or a lower refresh rate."
        )
    blank = (width * duty // (100_000 - duty) + 8) // 16 * 16
    total = width + blank
    sync = (total + 50) // 100 * 8
    clock_hz = total * line_hz
    if drm and total > 0xFFFF:
        raise ValueError(
            f"GTF horizontal total ({total} px) exceeds the 16-bit Linux DRM field (max 65535) "
            f"for {width}×{height} @ {rate} Hz. Try CVT-RB or a lower refresh rate."
        )
    if drm and clock_hz > 0xFFFFFFFF:
        raise ValueError(
            f"GTF pixel clock product ({clock_hz} Hz) exceeds 32-bit Linux DRM arithmetic (max 4294967295) "
            f"for {width}×{height} @ {rate} Hz. Try CVT-RB or a lower refresh rate."
        )
    return VideoMode(0, width, height, rate, "", clock_hz // 1000,
                     total, blank // 2 - sync, sync, lines, 1, 3, secondary, not secondary)


def _usable_gtf_blanking(mode: VideoMode) -> bool:
    return mode.h_sync_width > 0 and mode.h_front_porch >= 0 and mode.v_blanking >= 4


def _cvt(width: int, height: int, rate: int, *, reduced: bool = False) -> VideoMode:
    # DRM uses a whole-nanosecond period for inferred timings and assigns
    # a whole-kHz clock. The kernel also requires an integral ratio divisor
    # before selecting VSync, including the unsimplified 16:10 and 15:9 cases.
    # https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_modes.c.html#695
    pixels = width // 8 * 8
    vsync = next((n for a, b, n in ((4, 3, 4), (16, 9, 5), (16, 10, 6), (5, 4, 7), (15, 9, 7))
                  if height % b == 0 and width * b == height * a), 10)
    if reduced:
        period = (1_000_000_000 - 460_000 * rate) // (rate * height)
        if period <= 0:
            raise ValueError(
                f"CVT does not produce usable blanking for {width}×{height} @ {rate} Hz "
                f"(line period={period} ns). Try CVT-RB or a lower refresh rate."
            )
        total = pixels + 160
        lines = height + max(460_000 // period + 1, vsync + 9)
        return VideoMode(0, pixels, height, rate, "", total * 1_000_000 // period, total,
                         48, 32, lines, 3, vsync, True, False, reduced_blanking=True)
    period = (1_000_000_000 - 550_000 * rate) // (rate * (height + 3))
    if period <= 0:
        raise ValueError(
            f"CVT does not produce usable blanking for {width}×{height} @ {rate} Hz "
            f"(line period={period} ns). Try CVT-RB or a lower refresh rate."
        )
    duty = max(20_000, 30_000 - 300 * period // 1000)
    blank = pixels * duty // (100_000 - duty) // 16 * 16
    total = pixels + blank
    hsync = (total * 8 // 100 - 1) // 8 * 8
    lines = height + 3 + max(550_000 // period + 1, vsync + 3)
    front = blank // 2 - hsync
    if not hsync or front < 0:
        raise ValueError(
            f"CVT does not produce usable blanking for {width}×{height} @ {rate} Hz "
            f"(hsync={hsync} px, front={front} px, total={total} px). Try CVT-RB or a lower refresh rate."
        )
    return VideoMode(0, pixels, height, rate, "", total * 1_000_000 // period, total,
                     front, hsync, lines, 3, vsync, False, True)


def standard(
    width: int, height: int, rate: int, revision: int, limits: DisplayRangeLimits | None, digital: bool,
    *, drm: bool = False, drm_ranges: list[bytes] | None = None,
) -> VideoMode | None:
    if rate == 60 and (width, height) in ((1360, 765), (1368, 769)):
        # drm_mode_std applies a 1366-wide HDTV fixup after CVT rounds down to 1360.
        mode = _cvt(1366, 768, rate)
        return replace(mode, width=1366, h_front_porch=mode.h_front_porch - 7)
    formula = limits.timing_support if limits else None
    data = limits.formula_data if limits else b""
    reduced = digital if revision < 4 else formula == 4 and len(data) == 7 and bool(data[4] & 16)
    if drm and drm_ranges is not None:
        # drm_monitor_supports_rb accepts any CVT RB declaration. The
        # formula fallback uses the last recognized timing level.
        # EDID 1.3 only looks for the last secondary GTF descriptor.
        formula, data = None, b""
        reduced = revision < 4 and digital
        for row in drm_ranges:
            kind = row[10]
            if revision >= 4 and kind == 4 and row[15] & 16:
                reduced = True
            if (revision >= 4 and kind in (0, 2, 4)) or (revision == 3 and kind == 2):
                formula, data = kind, row[11:18]
    if drm:
        match = _DRM_DMT.get((width, height, rate, reduced)) or _DRM_DMT.get((width, height, rate, False))
    else:
        match = _DMT.get((width, height, rate, False, reduced)) or _DMT.get((width, height, rate, False, False))
    if match is not None or revision < 2:
        return match
    if revision >= 4 and formula not in (0, 2):
        return _cvt(width, height, rate)
    curve = data if revision >= 3 and formula == 2 else None
    mode = _gtf(width, height, rate, curve, drm=drm, legacy_pair=revision == 3)
    if not _usable_gtf_blanking(mode):
        raise ValueError(
            f"GTF does not produce usable blanking for {width}×{height} @ {rate} Hz "
            f"(hsync={mode.h_sync_width} px, front={mode.h_front_porch} px, vblank={mode.v_blanking} lines). "
            "Try CVT-RB or a lower refresh rate."
        )
    return mode


def cvt_width(limits: DisplayRangeLimits) -> int:
    """E-EDID A2 Table 3.28 uses a ten-bit count of eight-pixel cells."""
    data = limits.formula_data
    if limits.timing_support != 4:
        return 0
    return 8 * (data[2] + 256 * (data[1] & 3))


def _range_candidates(limits: DisplayRangeLimits, revision: int, reduced: bool) -> Iterator[VideoMode]:
    yield from _DRM_MODES
    # DRM's extra_modes list is independent of explicit standard timings.
    if revision < 2 or limits.timing_support == 1:
        return
    for w, h in ((1024, 576), (1366, 768), (1600, 900), (1680, 945),
                 (1920, 1080), (2048, 1152), (2048, 1536)):
        if limits.timing_support == 4:
            yield _cvt(w, h, 60, reduced=reduced)
        else:
            curve = limits.formula_data if limits.timing_support == 2 else None
            mode = _gtf((w + 4) // 8 * 8, h, 60, curve, drm=True)
            # drm_mode_fixup_1366x768 adjusts the active size and sync position.
            if w == 1366:
                mode = replace(mode, width=w, h_front_porch=mode.h_front_porch + 1)
            # drm_mode_validate_basic rejects sync before the active width.
            # Prune that optional proposal, without relaxing explicit pairs or
            # the arithmetic limits in _gtf (drm_modes.c, drm_probe_helper.c).
            if _usable_gtf_blanking(mode):
                yield mode


def inferred(
    limits: DisplayRangeLimits, revision: int, digital: bool, explicit: set[tuple[int, int, int]],
) -> Iterator[VideoMode]:
    """Predict extra modes in generic DRM. The driver compares rounded Hz and kHz.

    Its clock tolerance applies only to enumeration, never as hardware evidence.
    See mode_in_range, valid_inferred_mode and do_inferred_modes in drm_edid.c.
    """
    cvt = limits.timing_support == 4
    reduced = digital if revision < 4 else cvt and bool(limits.formula_data[4] & 16)
    # DRM tests the low byte before decoding the full ten-bit field.
    width = cvt_width(limits) if cvt and limits.formula_data[2] else 0
    clock = int(limits.max_pixel_clock_mhz * 1000)
    unspecified = (clock + 9999) // 10000 in (0, 255)
    probed = explicit.copy()
    for mode in _range_candidates(limits, revision, reduced):
        hz, khz = int(mode.actual_refresh_hz + 0.5), int(mode.h_rate_khz + 0.5)
        if not (limits.min_v_rate_hz <= hz <= limits.max_v_rate_hz
                and limits.min_h_rate_khz <= khz <= limits.max_h_rate_khz):
            continue
        if not unspecified and mode.pixel_clock_khz > clock + (0 if cvt else 5001):
            continue
        if width and mode.width > width:
            continue
        if not reduced and _drm_rb(mode):
            continue
        key = mode.width, mode.height, hz
        if key not in probed and any(w >= mode.width and h >= mode.height for w, h, _ in explicit):
            probed.add(key)
            yield mode
