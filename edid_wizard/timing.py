"""Deterministic EDID and DisplayID timing calculations.

Inputs use active pixels per frame and vertical Hz per field (1080i60 is
1920, 1080, 60). All results retain full-frame counts. Convert to the EDID
field representation only at the boundary with TimingParams.as_dtd().

VESA CVT 1.2 §§3.4–3.6 and 5.2–5.5
https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/93518784646
VESA CVT 1.2 Errata E2 and CVT 2.1 §§2.4, 3 and 4 (RB3)
https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/835868677851
https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/1405504624207
VESA GTF 1.1 §§7.2–7.6
https://glenwing.github.io/docs/VESA-GTF-1.1.pdf
CRU timing option descriptions
https://www.monitortests.com/forum/Thread-Custom-Resolution-Utility-CRU
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction
from typing import TYPE_CHECKING, TypedDict

from .modes import CTA_MODES, DMT_MODES, VideoMode

if TYPE_CHECKING:
    from .parser.models import DetailedTiming

__all__ = [
    "PRESET_METHODS",
    "TIMING_METHODS",
    "MarginDtdFields",
    "MarginTiming",
    "TimingFields",
    "TimingParams",
    "calculate_cvt",
    "calculate_cvt_rb",
    "calculate_cvt_rb2",
    "calculate_cvt_rb3",
    "calculate_gtf",
    "calculate_timing",
]

TIMING_METHODS = {
    "manual": "Manual",
    "automatic-pc": "Automatic PC",
    "automatic-hdtv": "Automatic HDTV",
    "automatic-crt": "Automatic CRT",
    "native-pc": "Native PC",
    "native-hdtv": "Native HDTV",
    "exact": "Exact",
    "exact-reduced": "Exact reduced",
    "exact-crt": "Exact CRT",
    "cvt-standard": "CVT standard (target refresh)",
    "cvt-rb-standard": "CVT-RB standard (target refresh)",
    "cvt-rb2-standard": "CVT-RB2 standard (target refresh)",
    "gtf-standard": "GTF standard (target refresh)",
    "manual-vtotal": "Vertical total calculator (QFT)",
    "cvt": "VESA CVT",
    "cvt-rb": "VESA CVT-RB",
    "cvt-rb2": "VESA CVT-RB2",
    "gtf": "VESA GTF",
}
PRESET_METHODS = tuple(k for k in TIMING_METHODS if k not in ("manual", "manual-vtotal"))
_Rate = float | Decimal | Fraction


class TimingFields(TypedDict):
    """Keyword arguments for a detailed timing encoder."""

    pixel_clock_khz: int
    h_active: int
    h_blanking: int
    h_front_porch: int
    h_sync_width: int
    v_active: int
    v_blanking: int
    v_front_porch: int
    v_sync_width: int
    h_sync_positive: bool
    v_sync_positive: bool
    interlaced: bool


@dataclass(frozen=True)
class TimingParams:
    """Frame geometry, including the extra half-line of each interlaced field."""

    pixel_clock_khz: int
    h_active: int
    h_blanking: int
    h_front_porch: int
    h_sync_width: int
    v_active: int
    v_blanking: int
    v_front_porch: int
    v_sync_width: int
    h_sync_positive: bool
    v_sync_positive: bool
    interlaced: bool

    @property
    def h_total(self) -> int:
        return self.h_active + self.h_blanking

    @property
    def v_total(self) -> int:
        return self.v_active + self.v_blanking

    @property
    def h_back_porch(self) -> int:
        return self.h_blanking - self.h_front_porch - self.h_sync_width

    @property
    def v_back_porch(self) -> int:
        return self.v_blanking - self.v_front_porch - self.v_sync_width

    @property
    def frame_rate(self) -> float:
        total = self.h_total * self.v_total
        return self.pixel_clock_khz * 1000 / total if total else 0.0

    @property
    def refresh_rate(self) -> float:
        """Vertical scan rate in fields per second."""
        return self.frame_rate * (2 if self.interlaced else 1)

    @property
    def h_rate_khz(self) -> float:
        return self.pixel_clock_khz / self.h_total if self.h_total else 0.0

    def _fields(self, step: int, *, dtd: bool) -> TimingFields:
        _validate(self)
        divisor = 2 if dtd and self.interlaced else 1
        if divisor == 2 and (self.v_front_porch % 2 or self.v_sync_width % 2 or self.v_blanking % 2 == 0):
            raise ValueError("Interlaced DTD requires even front and sync counts and odd frame blanking")
        # E-EDID A2 §3.10.2 and p. 62. The extra frame line is implicit in a DTD.
        fields = TimingFields(
            pixel_clock_khz=(self.pixel_clock_khz + step // 2) // step * step,
            h_active=self.h_active, h_blanking=self.h_blanking,
            h_front_porch=self.h_front_porch, h_sync_width=self.h_sync_width,
            v_active=self.v_active // divisor, v_blanking=self.v_blanking // divisor,
            v_front_porch=self.v_front_porch // divisor, v_sync_width=self.v_sync_width // divisor,
            h_sync_positive=self.h_sync_positive, v_sync_positive=self.v_sync_positive,
            interlaced=self.interlaced,
        )
        _integer("pixel_clock_khz", fields["pixel_clock_khz"], (65535 if dtd else 1 << 24) * step)
        if dtd:
            for name in ("h_active", "v_active", "h_blanking", "v_blanking"):
                _integer(name, fields.get(name), 4095)
            for name in ("h_front_porch", "h_sync_width", "v_front_porch", "v_sync_width"):
                _integer(name, fields.get(name), 1023 if name.startswith("h") else 63)
        return fields

    def as_dtd(self) -> TimingFields:
        """Return per-field EDID units, rejecting geometry that cannot be packed."""
        try:
            return self._fields(10, dtd=True)
        except ValueError as exc:
            raise ValueError(f"{exc}. For timings beyond the EDID descriptor limits, choose DisplayID.") from exc

    def as_displayid(self, timing_type: int) -> TimingFields:
        """Use full frames and a 10 kHz Type I or 1 kHz Type VII clock."""
        if type(timing_type) is not int or timing_type not in (1, 7):
            raise ValueError("DisplayID timing_type must be 1 or 7")
        return self._fields(10 if timing_type == 1 else 1, dtd=False)


class MarginDtdFields(TimingFields):
    """EDID addressable area and blanking with separate one-sided borders."""

    h_border: int
    v_border: int


@dataclass(frozen=True)
class MarginTiming(TimingParams):
    """GTF or CVT overscan. Each margin is per edge, in pixels or full-frame lines."""

    h_margin: int
    v_margin: int

    @property
    def h_total(self) -> int:
        return super().h_total + 2 * self.h_margin

    @property
    def v_total(self) -> int:
        return super().v_total + 2 * self.v_margin

    def as_dtd(self) -> MarginDtdFields:
        """Preserve the addressable image, clock and borders exactly (E-EDID A2 §3.12)."""
        if self.pixel_clock_khz % 10:
            raise ValueError("Lossless border conversion requires a multiple of 10 kHz")
        fields = 2 if self.interlaced else 1
        if self.v_margin % fields:
            raise ValueError("Interlaced timing requires an even full-frame vertical margin")
        return MarginDtdFields(
            **self._fields(10, dtd=True),
            h_border=_integer("h_border", self.h_margin, 255, 0),
            v_border=_integer("v_border", self.v_margin // fields, 255, 0),
        )

    def as_displayid(self, timing_type: int) -> TimingFields:
        raise ValueError("DisplayID Type I and VII cannot encode separate margins")


def _integer(name: str, value: object, maximum: int = 65536, minimum: int = 1) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer between {minimum} and {maximum}")
    return value


def _boolean(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def _rate(name: str, value: object) -> Fraction:
    # Interpret web and CLI decimal numbers consistently, including at integer
    # line and clock boundaries. Keep exact NTSC fractions when supplied.
    if isinstance(value, float) and math.isfinite(value):
        value = Decimal(str(value))
    if isinstance(value, Decimal) and (not value.is_finite() or not -12 <= value.adjusted() <= 9):
        raise ValueError(f"Invalid {name}")
    if isinstance(value, bool) or not isinstance(value, (int, Fraction, Decimal)) or value <= 0:
        raise ValueError(f"{name} must be a finite, positive number")
    return Fraction(value)


def _validate(t: TimingParams, clock_step_khz: int = 10) -> None:
    """Check full-frame counts. Apply narrower field limits at packing."""
    _integer("pixel_clock_khz", t.pixel_clock_khz, (1 << 24) * clock_step_khz)
    _integer("h_active", t.h_active)
    _integer("v_active", t.v_active)
    _integer("h_blanking", t.h_blanking)
    _integer("v_blanking", t.v_blanking)
    _integer("h_front_porch", t.h_front_porch, 32768)
    _integer("v_front_porch", t.v_front_porch, 32768)
    _integer("h_sync_width", t.h_sync_width)
    _integer("v_sync_width", t.v_sync_width)
    _boolean("h_sync_positive", t.h_sync_positive)
    _boolean("v_sync_positive", t.v_sync_positive)
    if _boolean("interlaced", t.interlaced) and t.v_active % 2:
        raise ValueError("Interlaced v_active must be even")
    if t.h_back_porch < 0 or t.v_back_porch < 0:
        raise ValueError("Front porch plus sync width exceeds blanking")


def _v_sync_lines(width: int, height: int, *, approximate: bool = False) -> int:
    """CVT Table 3-2, allowing character-cell truncation per Tables 4-4 and 4-5."""
    for num, den, lines in ((4, 3, 4), (16, 9, 5), (16, 10, 6), (5, 4, 7), (15, 9, 7)):
        if approximate:
            # CRU profiles use the vertical size per 4000 columns, with a
            # two percent tolerance on either side of the nominal aspect.
            if abs((height * 4000 // width) * num - 4000 * den) * 50 <= 4000 * den:
                return lines
        elif width == (height * num // (8 * den)) * 8:
            return lines
    return 10


def _nearest(value: Fraction) -> int:
    """Round halfway cases upward as in the VESA spreadsheets."""
    return math.floor(value + Fraction(1, 2))


def _formula(
    width: int, height: int, hz: Fraction, method: str, interlaced: bool,
    *, preserve_width: bool = False, video_optimized: bool = False, margins: bool = False, gtf_step: int = 1,
) -> TimingParams:
    """Use exact rational periods in microseconds, counting lines per field."""
    fields = 2 if interlaced else 1
    gtf = method == "gtf"
    rb2 = method == "cvt-rb2"
    reduced = rb2 or method == "cvt-rb"
    if not preserve_width and not rb2:
        width = (width + (4 if gtf else 0)) // 8 * 8
        if not width:
            raise ValueError("h_active is below the character-cell width")
    vsync = 3 if gtf else 8 if rb2 else _v_sync_lines(width, height, approximate=preserve_width)
    # CVT 1.2 §5.2. Sync encodes the addressable aspect ratio. Add the borders
    # only after selecting it, rounding down to whole cells and field lines.
    h_active, v_active = width, height
    hm = vm = 0
    if margins:
        hm = width * 18 // 8000 * 8
        vm = height * 18 // (1000 * fields) * fields
        width += 2 * hm
        height += 2 * vm
    field_us = 1_000_000 / hz
    vfront = 1 if gtf else 3
    reserved = 460 if reduced else 550
    period_lines = height if reduced else height + fields * vfront + int(interlaced)
    period = (field_us - reserved) * fields / period_lines
    if preserve_width:
        # CRU's target-rate profiles measure the estimated line period in
        # whole picoseconds. A sub-ps remainder can change the blank line count.
        period = Fraction(math.floor(period * 1_000_000), 1_000_000)
    if period <= 0:
        raise ValueError("refresh_hz leaves no time for active lines")

    # CVT 1.2 §§3.4.1(6), 3.4.2(7) require at least seven back lines.
    # RB2 fixes the porch at six. CRU's target-rate profiles also use six.
    min_back = 6 if rb2 or preserve_width else 7
    if reduced:
        # CVT §5.4. Reserve 460 us first, then take the first *greater*
        # integer line count. Table 5-4 fixes the RB2 back porch to six.
        blank = max(460 // period + 1, (1 if rb2 else 3) + vsync + min_back)
        if rb2:
            vfront = blank - vsync - min_back
        hblank = 80 if rb2 else 160
        hsync = 32
        hfront = hblank // 2 - hsync
    else:
        if gtf:
            blank = vfront + _nearest(550 / period)
            if not preserve_width:
                # GTF §7.3 steps 10–12 correct the estimated line period after rounding.
                period = field_us * fields / (height + fields * blank + int(interlaced))
        else:
            blank = vfront + max(550 // period + 1, vsync + min_back)
        duty = 30 - 300 * period / 1000
        if not gtf:
            duty = max(Fraction(20), duty)
        if duty <= 0:
            raise ValueError("refresh_hz gives non-positive horizontal blanking")
        cells = width * duty / ((100 - duty) * 16)
        hblank = 16 * (_nearest(cells) if gtf else math.floor(cells))
        hsync = 8 * ((width + hblank + (50 if gtf else 0)) // 100)
        hfront = hblank // 2 - hsync

    vblank = fields * blank + int(interlaced)
    pixels = width + hblank
    raw = hz * pixels * (height + vblank) / (1000 * fields)
    if gtf:
        # Round directly to the output tick. Rounding to kHz first can move a 10 kHz tie.
        clock = _nearest(raw / gtf_step) * gtf_step
    elif rb2:
        clock = math.floor(raw * 1000 / 1001 if video_optimized else raw)
    else:
        # Standard CVT §5.3 uses the *estimated* period. RB1 §5.4 uses totals.
        clock = (raw if reduced else pixels * 1000 / period) // 250 * 250
    geometry = (clock, h_active, hblank, hfront, hsync, v_active, vblank, vfront * fields,
                vsync * fields, reduced, not reduced, interlaced)
    return MarginTiming(*geometry, hm, vm) if margins else TimingParams(*geometry)


def _at_rate(t: TimingParams, hz: Fraction, step: int) -> TimingParams:
    """CRU rate-driven inputs select the first clock tick reaching the requested Hz."""
    clock = math.ceil(hz * t.h_total * t.v_total / ((2000 if t.interlaced else 1000) * step)) * step
    return replace(t, pixel_clock_khz=clock)


def _recover_refresh_hz(
    pixel_clock_khz: int, h_total: int, v_total: int, *, interlaced: bool, clock_step_khz: int,
) -> float | None:
    """Recover the field rate CRU will hold on subsequent manual geometry edits."""
    pixels = h_total * v_total
    if not pixels or pixel_clock_khz % clock_step_khz:
        return None

    # CRU 1.5.3 DetailedResolutionClass::Init truncates to millihertz before
    # trying whole Hz, a fractional video rate, tenths and the measured rate.
    scale = 2_000_000 if interlaced else 1_000_000
    actual = pixel_clock_khz * scale // pixels
    whole = (actual + 500) // 1000 * 1000
    candidates = [whole]
    if whole % 24000 == 0 or whole % 30000 == 0:
        candidates.append(whole * 1000 // 1001)
    candidates.append((actual + 50) // 100 * 100)
    for rate in candidates:
        # Invert _at_rate's ceiling exactly for each nominal candidate.
        if rate > 0 and (pixel_clock_khz - clock_step_khz) * scale < rate * pixels <= pixel_clock_khz * scale:
            return rate / 1000
    # Init keeps the original clock but uses truncated millihertz on the
    # next edit, even when that rate cannot reproduce the exact clock tick.
    return actual / 1000 if actual else None


def _standard(width: int, height: int, hz: Fraction, method: str, interlaced: bool, step: int) -> TimingParams:
    # Preserve the requested width and recalculate geometry at the rate shown
    # to three decimals after quantization. This can move a blanking boundary.
    base = _formula(width, height, hz, method, interlaced, preserve_width=True)
    first = _at_rate(base, hz, step)
    millihz = first.pixel_clock_khz * (2_000_000 if interlaced else 1_000_000) // (first.h_total * first.v_total)
    actual = Fraction(millihz, 1000)
    if actual <= hz:
        # The API also accepts rates finer than CRU's millihertz input.
        # Never lower such a request to the displayed rate on a second pass.
        return first
    adjusted = _formula(width, height, actual, method, interlaced, preserve_width=True)
    return _at_rate(adjusted, actual, step)


# Profiles refer to the shared standard signal definitions. Overlapping
# aspect variants use the same geometry. VIC 39 has an even interlaced total.
_PC_VICS = (1, 2, 4, 5, 6, 16, 17, 19, 20, 21, 31, 32, 33, 34, 60, 61, 62, 108, 111)
_PC_DMT = tuple(DMT_MODES[key] for key in (0x27, 0x51, 0x53))
_TV_MODES = tuple(
    m for m in CTA_MODES.values()
    if m.height >= 480 and m.width != 2880 and (m.width != 1440 or m.interlaced) and m.code != 39
)
_PROFILES = {
    "pc": _PC_DMT + tuple(CTA_MODES[key] for key in _PC_VICS),
    "hdtv": _PC_DMT + _TV_MODES,
    "crt": tuple(
        m for m in DMT_MODES.values()
        if m.aspect in ("4:3", "5:4") and m.width != 1400 and not m.reduced_blanking and not m.interlaced
    ) + tuple(CTA_MODES[key] for key in (2, 6, 17, 21)),
}


def _from_mode(mode: VideoMode) -> TimingParams:
    return TimingParams(
        mode.pixel_clock_khz, mode.width, mode.h_blanking, mode.h_front_porch, mode.h_sync_width,
        mode.height, mode.v_blanking, mode.v_front_porch, mode.v_sync_width,
        mode.h_sync_positive, mode.v_sync_positive, mode.interlaced,
    )


# DetailedResolutionClass::Native, in millihertz. These are the requested
# rates for new rows, distinct from the measured rates of the stored modes.
_CRU_NATIVE_MILLIHZ = {
    (1920, 1080, False): 60000, (1920, 1080, True): 60000, (1600, 900, False): 60000,
    (1366, 768, False): 59789, (1360, 768, False): 60015, (1280, 720, False): 60000,
    (1440, 576, True): 50000, (1440, 480, True): 59940, (720, 576, False): 50000,
    (720, 480, False): 59940, (640, 480, False): 60000,
}


def _automatic(
    width: int, height: int, hz: Fraction, method: str, interlaced: bool, step: int, *, dtd: bool,
) -> TimingParams:
    family, profile = method.split("-", 1)
    # Native retains the normal-rate geometry even at a different scan rate.
    normal = _CRU_NATIVE_MILLIHZ.get((width, height, interlaced), 60000)
    base_rate = Fraction(normal, 1000) if family == "native" else hz
    candidates = (
        m for m in _PROFILES[profile]
        if (m.width, m.height, m.interlaced) == (width, height, interlaced)
        and abs(base_rate - m.refresh_hz) <= 0.5
    )
    selected = max(candidates, key=lambda m: m.refresh_hz, default=None)
    if selected is not None and not (dtd and selected.h_front_porch > 1023):
        return _at_rate(_from_mode(selected), hz, step)
    fallback = "cvt" if profile == "crt" else "cvt-rb"
    generated = _standard(width, height, base_rate, fallback, interlaced, step)
    return _at_rate(generated, hz, step) if family == "native" else generated


def _cru_starting_signal(source: DetailedTiming | None, digital: bool) -> TimingParams:
    """CRU 1.5.3 CalculateNative starts in EDID precision, even for DisplayID."""
    if source is None:
        return _automatic(1024, 768, Fraction(60), "automatic-crt", False, 10, dtd=True)
    width, height, scan = source.h_active, source.frame_v_active, source.interlaced
    _integer("h_active", width)
    _integer("v_active", height)
    normal = _CRU_NATIVE_MILLIHZ.get((width, height, scan))
    if normal is not None:
        return _automatic(width, height, Fraction(normal, 1000), "automatic-pc", scan, 10, dtd=True)
    if not digital and source.h_sync_width > 48:
        signal = _standard(width, height, Fraction(60), "cvt", scan, 10)
    else:
        back = source.h_blanking - source.h_front_porch - source.h_sync_width
        pc = source.h_front_porch <= 48 or source.h_sync_width <= 32 or back <= 80
        profile = "automatic-pc" if pc else "automatic-hdtv"
        signal = _automatic(width, height, Fraction(60), profile, scan, 10, dtd=True)
    # Only the fallback path rounds down to a quarter MHz.
    result = replace(signal, pixel_clock_khz=signal.pixel_clock_khz // 250 * 250)
    _validate(result)
    return result


def _exact(
    width: int, height: int, hz: Fraction, method: str, interlaced: bool, step: int,
    polarity: tuple[bool, bool] | None,
) -> TimingParams:
    """Align frame size to integral 10 kHz ticks for integer target rates."""
    fields = 2 if interlaced else 1
    reduced = method == "exact-reduced"
    crt = method == "exact-crt"
    if crt:
        ref = _standard(width, height, hz, "cvt", interlaced, step)
        hfront, hsync, vfront, vsync = ref.h_front_porch, ref.h_sync_width, ref.v_front_porch, ref.v_sync_width
        min_width, min_height = ref.h_total, ref.v_total
    else:
        hfront, hsync = 48, 32
        vfront = 3 * fields
        vsync = _v_sync_lines(width, height, approximate=True) * fields
        min_width = width + hfront + hsync + 1
        min_height = height + vfront + vsync + 1

    # 80 x 125 pixels per field give a multiple of 10,000. If the row
    # or rate supplies the missing factor of five, 25 lines will do.
    def aligned(front: int, minimum: int) -> TimingParams:
        quantum = 80 * fields
        ht = (minimum + quantum - 1) // quantum * quantum
        lines = 25 if reduced and (ht % 400 == 0 or hz % 5 == 0) else 125
        blocks = (min_height + lines - 1) // lines
        if interlaced and blocks % 2 == 0:
            blocks += 1
        hp, vp = polarity if polarity is not None else (not crt, crt)
        geometry = TimingParams(
            0, width, ht - width, front, hsync, height, blocks * lines - height, vfront, vsync,
            hp, vp, interlaced,
        )
        return _at_rate(geometry, hz, step)

    timing = aligned(hfront, min_width)
    if reduced and not interlaced and width * height <= 2048 * 1200 and timing.pixel_clock_khz > 165_000:
        return aligned(24, width + 24 + hsync + 1)
    return timing


def _manual_axis(
    data: Mapping[str, object], axis: str, active: int, *, solve_total: bool = False,
) -> tuple[int, int, int]:
    front = _integer(f"{axis}_front_porch", data.get(f"{axis}_front_porch"), 32768)
    sync = _integer(f"{axis}_sync_width", data.get(f"{axis}_sync_width"))
    keys = (f"{axis}_total", f"{axis}_blanking", f"{axis}_back_porch")
    supplied = [key for key in keys if key in data]
    if solve_total:
        if supplied:
            raise ValueError("The vertical total calculator derives blanking, back porch and total")
        return front, sync, 0
    if len(supplied) != 1:
        raise ValueError(f"Specify exactly one of {', '.join(keys)}")
    key = supplied[0]
    value = _integer(key, data[key], 131072, 0)
    if key == keys[0]:
        value -= active
    elif key == keys[2]:
        value += front + sync
    return front, sync, value


MANUAL_FIELD_TYPES = {
    "h_front_porch": int, "h_sync_width": int, "h_sync_positive": bool,
    "h_total": int, "h_blanking": int, "h_back_porch": int,
    "v_front_porch": int, "v_sync_width": int, "v_sync_positive": bool,
    "v_total": int, "v_blanking": int, "v_back_porch": int,
    "h_rate_khz": float, "pixel_clock_khz": int, "adjust_pixel_clock": bool,
}


def _manual(
    width: int, height: int, hz: Fraction | None, data: Mapping[str, object] | None,
    interlaced: bool, step: int, *, solve_total: bool, max_clock: int,
) -> TimingParams:
    if not isinstance(data, Mapping) or data.keys() - MANUAL_FIELD_TYPES.keys():
        raise ValueError("Expected a mapping of supported manual timing fields")
    if not solve_total and "adjust_pixel_clock" in data:
        raise ValueError("adjust_pixel_clock requires the vertical total calculator")
    adjust_clock = _boolean("adjust_pixel_clock", data.get("adjust_pixel_clock", False))
    hf, hs, hb = _manual_axis(data, "h", width)
    vf, vs, vb = _manual_axis(data, "v", height, solve_total=solve_total)
    hp = _boolean("h_sync_positive", data.get("h_sync_positive"))
    vp = _boolean("v_sync_positive", data.get("v_sync_positive"))
    ht = width + hb
    if ht <= width:
        raise ValueError("h_total must exceed h_active")
    sources = (hz is not None, "pixel_clock_khz" in data, "h_rate_khz" in data)
    if solve_total and sources != (True, True, False):
        raise ValueError("Vertical total requires refresh_hz and pixel_clock_khz")
    if not solve_total and sum(sources) != 1:
        raise ValueError("Provide exactly one of refresh_hz, pixel_clock_khz and h_rate_khz")
    if "pixel_clock_khz" in data:
        clock = _integer("pixel_clock_khz", data["pixel_clock_khz"], max_clock)
        if clock % step:
            raise ValueError(f"pixel_clock_khz must be a multiple of {step}")
    elif "h_rate_khz" in data:
        clock = math.ceil(_rate("h_rate_khz", data["h_rate_khz"]) * ht / step) * step
    else:
        clock = 0  # Set from the vertical rate once both totals are available.
    if solve_total and hz is not None:
        total = clock * (2000 if interlaced else 1000) // (ht * hz)
        if interlaced and total % 2 == 0:
            total -= 1
        vb = total - height
    timing = TimingParams(clock, width, hb, hf, hs, height, vb, vf, vs, hp, vp, interlaced)
    return _at_rate(timing, hz, step) if hz is not None and (not solve_total or adjust_clock) else timing


def calculate_timing(
    h_active: int, v_active: int, refresh_hz: _Rate | None = None,
    *, method: str = "cvt-rb2", interlaced: bool = False,
    manual: Mapping[str, object] | None = None, video_optimized: bool = False,
    clock_step_khz: int = 1, dtd: bool = False, polarity: tuple[bool, bool] | None = None,
    h_rate_khz: _Rate | None = None, pixel_clock_khz: int | None = None, margins: bool = False,
) -> TimingParams:
    """Calculate frame timings, with refresh_hz measured in fields per second.

    Direct VESA methods apply specification rounding. Interlaced CVT-RB2
    retains the legacy arithmetic for compatibility only. The "-standard"
    profiles use the entered width and target refresh, like CRU. Set dtd=True
    for a 10 kHz EDID clock and field capacity checks, or clock_step_khz=10
    for DisplayID Type I. Results always use the actual quantized clock.

    GTF also accepts a horizontal rate or a fixed pixel clock instead of refresh_hz.
    Only standard CVT, CVT-RB version 1 and GTF have a margins option. The
    returned blanking excludes those margins. Calculated clocks use the destination
    precision. An explicitly chosen pixel clock must already be representable.

    Manual accepts each axis's front porch, sync width, sync polarity and
    one of back porch, blanking or total. Set exactly one vertical rate,
    horizontal rate or clock. For manual-vtotal omit vertical blanking and
    supply both refresh_hz and pixel_clock_khz. Set manual.adjust_pixel_clock
    to True to trim the clock to the requested rate after solving the total.
    Use full-frame units.
    """
    return _calculate_signal(
        h_active, v_active, refresh_hz, method=method, interlaced=interlaced, manual=manual,
        video_optimized=video_optimized, clock_step_khz=clock_step_khz, dtd=dtd, polarity=polarity,
        clipboard=False, h_rate_khz=h_rate_khz, pixel_clock_khz=pixel_clock_khz, margins=margins,
    )


def _calculate_signal(
    h_active: int, v_active: int, refresh_hz: _Rate | None, *, method: str, interlaced: bool,
    manual: Mapping[str, object] | None, video_optimized: bool, clock_step_khz: int,
    dtd: bool, polarity: tuple[bool, bool] | None, clipboard: bool,
    h_rate_khz: _Rate | None = None, pixel_clock_khz: int | None = None, margins: bool = False,
) -> TimingParams:
    """A clipboard calculation uses the source precision but needs no slot in the source list."""
    if not isinstance(method, str) or method not in TIMING_METHODS:
        raise ValueError(f"Unknown timing method {method!r}. Valid methods include {', '.join(TIMING_METHODS)}")
    _integer("h_active", h_active)
    _integer("v_active", v_active)
    if _boolean("interlaced", interlaced) and v_active % 2:
        raise ValueError("Interlaced v_active must be even")
    if type(clock_step_khz) is not int or clock_step_khz not in (1, 10):
        raise ValueError("clock_step_khz must be 1 or 10")
    if _boolean("video_optimized", video_optimized) and method != "cvt-rb2":
        raise ValueError("video_optimized requires the VESA cvt-rb2 method")
    if manual is not None and method in PRESET_METHODS:
        raise ValueError("Manual fields cannot be combined with a preset")
    if polarity is not None and (
        method not in ("exact", "exact-reduced") or not isinstance(polarity, tuple)
        or len(polarity) != 2 or any(type(value) is not bool for value in polarity)
    ):
        raise ValueError("An H/V polarity pair is supported by Exact and Exact reduced")
    step = 10 if _boolean("dtd", dtd) else clock_step_khz
    hz = _rate("refresh_hz", refresh_hz) if refresh_hz is not None else None
    alternate = h_rate_khz is not None or pixel_clock_khz is not None
    if alternate and method != "gtf":
        raise ValueError("Only GTF takes a direct horizontal rate or pixel clock outside the manual fields")
    if _boolean("margins", margins) and method not in ("gtf", "cvt", "cvt-rb"):
        raise ValueError("Margins require GTF, standard CVT or CVT-RB v1")
    # CRU DetailedResolutionClass::IsSupportedActualPClock uses the Type I
    # range even for a Type VII calculation, retaining the finer clock tick.
    limit_step = 10 if clipboard else step
    max_clock = (1 << 24) * limit_step
    if method in ("manual", "manual-vtotal"):
        timing = _manual(
            h_active, v_active, hz, manual, interlaced, step,
            solve_total=method == "manual-vtotal", max_clock=max_clock,
        )
    elif method == "gtf":
        timing = _gtf_signal(
            h_active, v_active, hz, interlaced=interlaced, h_rate_khz=h_rate_khz,
            pixel_clock_khz=pixel_clock_khz, margins=margins, step=step, max_clock=max_clock,
        )
        if pixel_clock_khz is not None and pixel_clock_khz % step:
            raise ValueError(f"An explicit GTF pixel clock must be a multiple of {step} kHz")
    elif hz is None:
        raise ValueError("refresh_hz is required for a timing preset")
    elif method.startswith(("automatic-", "native-")):
        timing = _automatic(h_active, v_active, hz, method, interlaced, step, dtd=dtd)
    elif method.startswith("exact"):
        timing = _exact(h_active, v_active, hz, method, interlaced, step, polarity)
    elif method.endswith("-standard"):
        timing = _standard(h_active, v_active, hz, method.removesuffix("-standard"), interlaced, step)
    else:
        timing = _formula(
            h_active, v_active, hz, method, interlaced, video_optimized=video_optimized, margins=margins,
        )
    if step > 1 and method in ("cvt", "cvt-rb", "cvt-rb2"):
        timing = replace(timing, pixel_clock_khz=(timing.pixel_clock_khz + step // 2) // step * step)
    if dtd and not clipboard:
        timing.as_dtd()
    else:
        _validate(timing, limit_step)
    return timing


def calculate_cvt(
    h_active: int, v_active: int, refresh_hz: _Rate, *, interlaced: bool = False, margins: bool = False,
) -> TimingParams:
    """VESA CVT 1.2 standard blanking with optional 1.8% margins per edge."""
    return calculate_timing(
        h_active, v_active, refresh_hz, method="cvt", interlaced=interlaced, margins=margins,
    )


def calculate_cvt_rb(
    h_active: int, v_active: int, refresh_hz: _Rate, *, interlaced: bool = False, margins: bool = False,
) -> TimingParams:
    """VESA CVT 1.2 reduced blanking version 1 with optional 1.8% margins per edge."""
    return calculate_timing(
        h_active, v_active, refresh_hz, method="cvt-rb", interlaced=interlaced, margins=margins,
    )


def calculate_cvt_rb2(
    h_active: int, v_active: int, refresh_hz: _Rate, *, interlaced: bool = False, video_optimized: bool = False,
) -> TimingParams:
    """CVT 1.2 reduced blanking version 2 with optional 1000/1001 clock scaling.

    Interlaced input uses the legacy field equations for compatibility only.
    CVT 2.0 and 2.1 require progressive scan for RB2.
    """
    return calculate_timing(
        h_active, v_active, refresh_hz, method="cvt-rb2", interlaced=interlaced, video_optimized=video_optimized,
    )


def _gtf_clock_blank(active: int, margin: int, clock: int) -> int:
    """GTF §7.5 steps 6–9, with clock in kHz. Round only the final double-cell count."""
    # Step 7 adds both margins again inside the root. Substitution into the duty equation
    # gives a*T² + b*T - c = 0 for the ideal total T. The final cell boundary is integral,
    # so flooring the square root before the integer division keeps half-cell ties exact.
    a = 300 * (active + 2 * margin)
    b = 70 * active * clock
    c = 100 * active * active * clock
    total = (math.isqrt(b * b + 4 * a * c) - b) // (2 * a)
    return (total - active + 8) // 16 * 16


def calculate_gtf(
    h_active: int, v_active: int, refresh_hz: _Rate | None = None, *, interlaced: bool = False,
    h_rate_khz: _Rate | None = None, pixel_clock_khz: int | None = None, margins: bool = False,
) -> TimingParams:
    """GTF 1.1 default curve. Supply one of field Hz, line kHz or integer pixel-clock kHz.

    With margins=True the result is a MarginTiming. Its addressable image and blanking
    exclude the 1.8% borders. Totals include both sides and interlaced counts span a frame.
    """
    return calculate_timing(
        h_active, v_active, refresh_hz, method="gtf", interlaced=interlaced, h_rate_khz=h_rate_khz,
        pixel_clock_khz=pixel_clock_khz, margins=margins,
    )


def _gtf_signal(
    h_active: int, v_active: int, refresh_hz: Fraction | None, *, interlaced: bool,
    h_rate_khz: _Rate | None, pixel_clock_khz: int | None, margins: bool, step: int, max_clock: int,
) -> TimingParams:
    if sum(value is not None for value in (refresh_hz, h_rate_khz, pixel_clock_khz)) != 1:
        raise ValueError("Provide exactly one of refresh_hz, h_rate_khz and pixel_clock_khz")
    if not margins and refresh_hz is not None:
        return _formula(h_active, v_active, refresh_hz, "gtf", interlaced, gtf_step=step)

    width = (_integer("h_active", h_active) + 4) // 8 * 8
    if not width:
        raise ValueError("h_active is below the character-cell width")
    fields = 2 if _boolean("interlaced", interlaced) else 1
    if _integer("v_active", v_active) % fields:
        raise ValueError("Interlaced v_active must be even")
    # Round each side independently in character cells and each vertical edge in field lines.
    hm = 8 * _nearest(Fraction(width * 18, 8000)) if margins else 0
    vm = fields * _nearest(Fraction(v_active * 18, 1000 * fields)) if margins else 0
    active = width + 2 * hm
    if refresh_hz is not None:
        # §7.3 estimates the period from the full active raster, including both margins.
        base = _formula(active, v_active + 2 * vm, refresh_hz, "gtf", interlaced, gtf_step=step)
        clock, hb, vb = base.pixel_clock_khz, base.h_blanking, base.v_blanking
    else:
        if pixel_clock_khz is not None:
            clock = _integer("pixel_clock_khz", pixel_clock_khz, max_clock)
            hb = _gtf_clock_blank(active, hm, clock)
            if hb <= 0:
                raise ValueError("pixel_clock_khz gives non-positive horizontal blanking")
            line = Fraction(clock, active + hb)
        else:
            # §7.4 holds the input line rate through the vertical rounding step.
            line = _rate("h_rate_khz", h_rate_khz)
            duty = 30 - 300 / line
            if duty <= 0:
                raise ValueError("h_rate_khz gives non-positive horizontal blanking")
            hb = 16 * _nearest(active * duty / (100 - duty) / 16)
            clock = _nearest((active + hb) * line / step) * step
        vb = fields * (1 + _nearest(550 * line / 1000)) + int(interlaced)
    hs = 8 * ((active + hb + 50) // 100)
    geometry = (clock, width, hb, hb // 2 - hs, hs, v_active, vb, fields, 3 * fields, False, True, interlaced)
    return MarginTiming(*geometry, hm, vm) if margins else TimingParams(*geometry)


def calculate_cvt_rb3(
    h_active: int, v_active: int, refresh_hz: _Rate, *,
    h_blank: int = 80, min_vblank_us: int = 460, early_vsync: bool = False,
) -> TimingParams:
    """Resolve progressive DisplayID Type X CVT-RBv3 formula timings.

    Use the nominal refresh. CVT 2.1 §4 adds 350 ppm before estimating
    the line period and rounds the clock upward to a whole kHz. The
    alternate 300 us minimum requires support from the interface.
    """
    h_active = _integer("h_active", h_active, minimum=8) // 8 * 8
    _integer("v_active", v_active)
    _integer("h_blank", h_blank, 200, 80)
    if h_blank % 8:
        raise ValueError("RB3 horizontal blanking must be a multiple of eight pixels")
    _integer("min_vblank_us", min_vblank_us, 705, 300)
    if 440 < min_vblank_us < 460:
        raise ValueError("Use an RB3 vertical blanking interval in 300–440 or 460–705 us")
    return _type_x_reduced(
        h_active, v_active, _rate("refresh_hz", refresh_hz), rb3=True, h_blank=h_blank,
        min_vblank_us=min_vblank_us, early_vsync=_boolean("early_vsync", early_vsync),
    )


def _type_x_reduced(
    h_active: int, v_active: int, hz: Fraction, *, rb3: bool, h_blank: int = 80,
    min_vblank_us: int = 460, early_vsync: bool = False,
) -> TimingParams:
    """CVT 2.x section 4.2 for progressive Type X timings at the nominal rate.

    Both RB versions round VBlank lines up, keeping exact integers. CVT 1.2
    uses floor plus one instead, so retain the older calculation separately.
    """
    if rb3:
        hz *= Fraction(1_000_350, 1_000_000)
    frame_us = 1_000_000 / hz
    if frame_us <= min_vblank_us:
        raise ValueError("refresh_hz leaves no time for active lines")
    # Estimate the line period from the base interval. Extended blanking
    # changes the requested line count, not the period used to convert it.
    minimum = 300 if min_vblank_us < 460 else 460
    period = (frame_us - minimum) / v_active
    idle = math.ceil(min_vblank_us / period)
    blank = max(15, idle)
    # §4 step 10 halves the ideal line count, before the 15-line clamp.
    back = min(idle // 2, blank - 9) if early_vsync else 6
    raw = hz * (h_active + h_blank) * (v_active + blank) / 1000
    clock = math.ceil(raw) if rb3 else math.floor(raw)
    result = TimingParams(
        clock, h_active, h_blank, 8, 32, v_active, blank, blank - back - 8, 8, True, False, False,
    )
    _validate(result, 1)
    return result
