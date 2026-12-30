"""Single timing inventory for comparison, refresh limits and editor feedback.

Field rates are used for interlace. The inventory retains physical locations,
so repeated records and the same picture signalled in different ways remain
distinguishable. Unresolved timing declarations are reported to the caller.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from fractions import Fraction

from . import _implicit
from ._validation_contract import NOMINAL_RATE_TOLERANCE_HZ, rate_within_integer_bounds
from .layout import Record, cta_collection, cta_descriptors, cta_start, displayid_records, range_records, vtb_sections
from .modes import CTA_MODES, DMT_MODES, ESTABLISHED_III, VideoMode, dmt_id_from_standard
from .parser import ESTABLISHED_TIMINGS, BaseBlock, EdidData, parse_dpvl_block
from .parser.base import (
    _BorderedBaseTiming,
    _header_issue,
    _parse_detailed_timing,
    parse_cvt_timing,
    parse_standard_timing,
)
from .parser.displayid import (
    displayid_code,
    displayid_tag_issue,
    displayid_timing_issue,
    displayid_version_issue,
    timing_attributes,
)
from .timing import TimingParams, _type_x_reduced, calculate_cvt_rb3, calculate_timing

HDMI_VICS = {1: 95, 2: 94, 3: 93, 4: 98}


@dataclass(frozen=True, slots=True)
class Signal:
    width: int
    height: int
    hz: float
    interlaced: bool = False
    pixel_clock_khz: int | Fraction = 0  # OVT fractional companions retain sub-kHz precision.
    h_total: int = 0
    v_total: int = 0
    nominal_hz: float | None = None
    # Do not conflate the same total with a changed sync position or polarity.
    sync: tuple[int, ...] = ()

    @property
    def transmitted_width(self) -> int:
        """Active samples including both borders of a bordered EDID 1.4 base timing."""
        return self.h_total - self.h_blanking

    @property
    def h_blanking(self) -> int:
        return self.h_total - self.width

    @property
    def v_blanking(self) -> int:
        return self.v_total - self.height

    @property
    def whole_clock_khz(self) -> int:
        """Fields encoded in whole kHz must never silently truncate another timing."""
        clock = self.pixel_clock_khz
        if clock.denominator != 1:
            raise ValueError("This timing does not have a whole-kHz pixel clock")
        return clock.numerator

    @property
    def h_rate_khz(self) -> float:
        return float(self.pixel_clock_khz / self.h_total) if self.h_total else 0.0

    @property
    def label(self) -> str:
        field = "i" if self.interlaced else "p"
        return f"{self.width}×{self.height}{field} {self.hz:.3f} Hz"

    @property
    def rate(self) -> float:
        """Advertised nominal rate, or the actual rate for a detailed timing."""
        return self.nominal_hz if self.nominal_hz is not None else self.hz

    @property
    def floor_hz(self) -> float:
        """A nominal rate can exceed the actual rate of a table or formula timing."""
        return min(self.hz, self.rate)

    @property
    def ceiling_hz(self) -> float:
        """Bound both the named rate and the rate delivered by the encoded clock."""
        return max(self.hz, self.rate)


class _BorderedBaseSignal(Signal):
    """Only an EDID 1.4 base DTD adds separate borders to its totals."""

    __slots__ = ()

    @property
    def h_blanking(self) -> int:
        return super().h_blanking - 2 * self.sync[4]

    @property
    def v_blanking(self) -> int:
        return super().v_blanking - (4 if self.interlaced else 2) * self.sync[5]


@dataclass(frozen=True, slots=True)
class Mode:
    block: int
    source: str
    record: int
    slot: int
    signal: Signal
    code: int | None = None
    # Type X records carry a formula input, distinct from the resulting signal.
    requested_vblank_us: int | None = None
    fractional_signal: Signal | None = None
    displayid_stereo: int = 0
    ycbcr420: bool = False
    dsc_passthrough: bool = False

    @property
    def blanking_us(self) -> Fraction | None:
        """Duration from whole lines and the delivered clock, after rounding."""
        s = self.signal
        if self.requested_vblank_us is None or not s.pixel_clock_khz:
            return None
        return Fraction((s.v_total - s.height) * s.h_total * 1000, s.pixel_clock_khz)

    def blanking_text(self, duration: Fraction) -> str:
        """Keep small shortfalls visible even when rounding would conceal them."""
        us = float(duration)
        if duration < (self.requested_vblank_us or 0) and round(us, 3) == self.requested_vblank_us:
            return f"{us:.7f}".rstrip("0").rstrip(".")
        return f"{us:.3f}"

    def formula_summary(self) -> str:
        details = []
        if self.fractional_signal is not None:
            s = self.fractional_signal
            details.append(f"1000/1001 alternate {s.hz:.3f} Hz at {float(s.pixel_clock_khz / 1000):.3f} MHz "
                           f"({s.h_total}×{s.v_total} total)")
        if (duration := self.blanking_us) is not None:
            details.append(f"Vertical blanking {self.requested_vblank_us} µs requested, "
                           f"{self.blanking_text(duration)} µs calculated")
        return " · ".join(details)

    def signals(self) -> Iterator[Signal]:
        """One physical slot may explicitly advertise two rates."""
        yield self.signal
        if self.fractional_signal is not None:
            yield self.fractional_signal


@dataclass
class Inventory:
    modes: list[Mode] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    # Keep the mode visible for diagnosis, but never infer timing support
    # from a descriptor whose 3D stereo code has no defined meaning.
    reserved_stereo: dict[Mode, bytes] = field(default_factory=dict)
    # Preserve records recognizable by tag but invalid in their containing format.
    misplaced: dict[Mode, bytes] = field(default_factory=dict)
    # Compare the original bytes even if a damaged F7, F8 or FA advertises no modes.
    invalid_lists: dict[tuple[int, int], bytes] = field(default_factory=dict)

    def supported(self) -> Iterator[Mode]:
        """Return only timings that can establish support for a new claim."""
        return (mode for mode in self.modes if mode not in self.reserved_stereo and mode not in self.misplaced)

    def above(self, hz: float, *, nominal: bool = True) -> list[Mode]:
        if nominal and hz > 0 and float(hz).is_integer():
            return [
                m
                for m in self.modes
                if not rate_within_integer_bounds(
                    0.0, m.signal.ceiling_hz, 0.0, hz, tolerance_hz=NOMINAL_RATE_TOLERANCE_HZ,
                )
            ]
        return [m for m in self.modes if m.signal.ceiling_hz > hz]

    def require_complete(self) -> None:
        if self.unresolved:
            raise ValueError("Cannot verify all video modes: " + " | ".join(self.unresolved))


@contextmanager
def _timing_entry(issues: list[str] | None, position: str) -> Iterator[None]:
    """Resume only at a known wire boundary. Strict callers still fail on the first error."""
    try:
        yield
    except ValueError as exc:
        if issues is None:
            raise
        issues.append(f"{position}: {exc}")


def _table_signal(t: VideoMode) -> Signal:
    return Signal(
        t.width, t.height, t.actual_refresh_hz, t.interlaced, t.pixel_clock_khz, t.h_total,
        t.v_total, t.refresh_hz, (t.h_front_porch, t.h_sync_width, t.v_front_porch,
                                t.v_sync_width, int(t.h_sync_positive), int(t.v_sync_positive)),
    )


def _formula(width: int, height: int, rate: int, method: str, *, interlaced: bool = False) -> Signal:
    t = calculate_timing(width, height, rate, method=method, interlaced=interlaced)
    return _formula_signal(t, rate)


def _formula_signal(t: TimingParams, rate: float) -> Signal:
    return Signal(
        t.h_active, t.v_active, t.refresh_rate, t.interlaced, t.pixel_clock_khz,
        t.h_total, t.v_total, rate, (t.h_front_porch, t.h_sync_width, t.v_front_porch,
                                    t.v_sync_width, int(t.h_sync_positive), int(t.v_sync_positive)),
    )


def drm_standard_signal(document: EdidData, signal: Signal) -> Signal | None:
    base = document.base
    if signal.width == 1366:  # The inventory already applied drm_mode_std's HDTV fixup.
        return signal
    match = _implicit.standard(
        signal.width, signal.height, int(signal.rate), base.edid_revision, None, bool(base.raw[20] & 128),
        drm=True, drm_ranges=range_records(document, drm=True),
    )
    return _table_signal(match) if match else None


def standard_signal(pair: bytes, revision: int, base: BaseBlock | None = None, *, vtb: bool = False) -> Signal | None:
    timing = parse_standard_timing(pair, revision)
    if timing is None:
        return None
    w, h, rate = timing.h_active, timing.v_active, timing.refresh_rate
    # E-EDID A2 §3.9 and Table 3.33. A pair names a specific DMT even if
    # generic DRM picks a reduced-blanking variant. Before 1.3, 00 means 1:1.
    code = dmt_id_from_standard(pair)
    if code is not None and DMT_MODES[code].height == h:
        return _table_signal(DMT_MODES[code])
    if vtb:
        # VTB-EXT §2.6 uses default GTF for unassigned pairs. Generic DRM
        # does not read them or apply its base-block fixups.
        return _formula(w, h, rate, "gtf")
    # drm_edid.c bad_std_timing treats two ASCII spaces as padding. Retain
    # the encoded EDID dimensions for inspection without inventing a clock.
    if pair == b"\x20\x20":
        return Signal(w, h, rate, nominal_hz=rate)
    limits = base.display_range_limits if base else None
    prediction = _implicit.standard(w, h, rate, revision, limits, bool(base and base.raw[20] & 128))
    if prediction is None:
        # EDID 1.0/1.1 does not define a fallback beyond the DMT table.
        return Signal(w, h, rate, nominal_hz=rate)
    return _table_signal(prediction)


def cvt_signals(code: bytes, *, vtb: bool = False) -> Iterator[tuple[int, Signal]]:
    timing = parse_cvt_timing(code, vtb=vtb)
    if timing is None:
        return
    if timing.reduced_blanking:
        yield 0, _formula(timing.h_active, timing.v_active, 60, "cvt-rb")
    for bit, rate in enumerate((85, 75, 60, 50), 1):
        if rate in timing.rates:
            yield bit, _formula(timing.h_active, timing.v_active, rate, "cvt")


def _check_geometry(
    w: int, h: int, hb: int, vb: int, clock: int, fp: int, sw: int, vfp: int, vsw: int,
) -> None:
    if min(w, h, hb, vb, clock, sw, vsw) <= 0 or fp + sw > hb or vfp + vsw > vb:
        raise ValueError(f"Invalid timing geometry (blanking, sync or porch) for {w}×{h}")


def _detailed(
    w: int, h: int, hb: int, vb: int, clock: int, interlaced: bool, fp: int, sw: int,
    vfp: int, vsw: int, flags: tuple[int, ...] = (),
) -> Signal:
    _check_geometry(w, h, hb, vb, clock, fp, sw, vfp, vsw)
    total = (w + hb) * (h + vb)
    rate = clock * (2000 if interlaced else 1000) / total
    return Signal(w, h, rate, interlaced, clock, w + hb, h + vb, None, (fp, sw, vfp, vsw, *flags))


def detailed_signal(raw: bytes, *, base: bytes = b"") -> Signal:
    t = _parse_detailed_timing(raw, base=base)
    pulses = (t.h_front_porch, t.h_sync_width, t.v_front_porch, t.v_sync_width)
    _check_geometry(t.h_active, t.v_active, t.h_blanking, t.v_blanking, t.pixel_clock_khz, *pulses)
    signal = _BorderedBaseSignal if isinstance(t, _BorderedBaseTiming) else Signal
    return signal(t.h_active, t.frame_v_active, t.refresh_rate, t.interlaced, t.pixel_clock_khz,
                  t.h_total, t.frame_v_total, sync=(*pulses, t.h_border, t.v_border, raw[17]))


def displayid_signal(raw: bytes, type7: bool) -> Signal:
    """Read full-frame Type I/VII counts. Porch bit 15 is polarity."""
    if len(raw) < 20:
        raise ValueError("Truncated DisplayID detailed timing")

    def dimension(i: int) -> int:
        return int.from_bytes(raw[i:i+2], "little") + 1

    return _detailed(
        dimension(4), dimension(12), dimension(6), dimension(14),
        (int.from_bytes(raw[:3], "little") + 1) * (1 if type7 else 10), bool(raw[3] & 16),
        ((dimension(8) - 1) & 32767) + 1, dimension(10), ((dimension(16) - 1) & 32767) + 1,
        dimension(18), (raw[9] >> 7, raw[17] >> 7),
    )


def _lookup(family: int, code: int) -> Signal:
    if family == 2:
        if code not in HDMI_VICS:
            raise ValueError(f"Unknown HDMI VIC {code}")
        code = HDMI_VICS[code]
        family = 1
    table = DMT_MODES if family == 0 else CTA_MODES
    if family not in (0, 1) or code not in table:
        raise ValueError(f"Unknown standard video code {code} in family {family}")
    return _table_signal(table[code])


def hdmi_codes(payload: bytes) -> bytes:
    """The HDMI video list follows any present latency pairs."""
    if len(payload) < 8 or not payload[7] & 32:
        return b""
    offset = 8 + 2 * int(bool(payload[7] & 128)) + 2 * int(bool(payload[7] & 64))
    if len(payload) < offset + 2:
        raise ValueError("Truncated HDMI video list")
    count = payload[offset + 1] >> 5
    if len(payload) < offset + 2 + count:
        raise ValueError("Truncated HDMI resolutions")
    return payload[offset + 2:offset + 2 + count]


def _chunks(data: bytes, size: int) -> Iterator[bytes]:
    if not data or len(data) % size:
        raise ValueError(f"Expected complete {size}-byte timings")
    for pos in range(0, len(data), size):
        yield data[pos:pos + size]


_DISPLAYID_ASPECTS = ((1, 1), (5, 4), (4, 3), (15, 9), (16, 9), (16, 10), (64, 27), (256, 135))


def displayid_aspect_code(width: int, height: int) -> int:
    """Return the exact Type I/VII aspect code or 8 for an undefined ratio."""
    if width <= 0 or height <= 0:
        raise ValueError("Aspect ratio requires positive dimensions")
    return next((code for code, (w, h) in enumerate(_DISPLAYID_ASPECTS) if width * h == height * w), 8)


def displayid_slots(tag: int, flags: int, data: bytes) -> Iterator[bytes]:
    """Split physical descriptors. Type VI has a per-descriptor size bit."""
    if tag == 0x13:
        offset = 0
        while offset < len(data):
            if offset + 14 > len(data):
                raise ValueError("Truncated DisplayID Type VI timing")
            size = 17 if data[offset + 2] & 64 else 14
            if offset + size > len(data):
                raise ValueError("Truncated DisplayID Type VI size")
            yield data[offset:offset + size]
            offset += size
        if not offset:
            raise ValueError("Empty DisplayID Type VI timing block")
        return
    yield from _chunks(data, _displayid_width(tag, flags))


def _displayid_width(tag: int, flags: int) -> int:
    extra = (flags >> 4) & 7
    widths = {
        3: 20, 4: 11, 5: 3, 6: 1, 0x11: 7,
        0x22: 20 + extra, 0x23: 2 if flags & 8 else 1, 0x24: 6,
        0x2A: 6 + extra, 0x2B: 6 + extra,
    }
    if tag not in widths:
        raise ValueError(f"Unknown DisplayID descriptor format 0x{tag:02X}")
    if tag == 0x2A and extra > 2:
        raise ValueError("Invalid DisplayID Type X descriptor size")
    return widths[tag]


def type_x_vblank_us(x: bytes) -> int:
    """DisplayID 2.1a Table 4-23. RB2 and RB3 share the base selector."""
    alternate = len(x) == 8 and x[7] & 1
    steps = x[6] >> 5 if len(x) >= 7 and x[0] & 7 == 3 else 0
    return 300 + steps * 20 if alternate else 460 + steps * 35


def rb3_blanking(x: bytes) -> tuple[int, int]:
    """Decode the Type X horizontal blanking and vertical time constraint."""
    extra = x[6] if len(x) >= 7 else 0
    delta = (extra >> 2) & 7
    h_blank = 80 + 8 * delta
    if x[0] & 16:
        h_blank = 160 + 8 * (delta if delta <= 5 else 5 - delta)
    return h_blank, type_x_vblank_us(x)


def _displayid_formula(tag: int, x: bytes) -> Signal:
    """DisplayID V, IX and X. The alternate NTSC rate does not replace the nominal rate."""
    offset = 2 if tag == 0x11 else 1
    w = 1 + int.from_bytes(x[offset:offset + 2], "little")
    h = 1 + int.from_bytes(x[offset + 2:offset + 4], "little")
    rate = x[offset + 4] + 1
    method = 2 if tag == 0x11 else x[0] & 7
    if tag == 0x11 and x[0] & 3:
        raise ValueError("Unknown custom DisplayID Type V reduced blanking")
    if tag == 0x24 and x[0] & 0x88:
        raise ValueError("Reserved DisplayID Type IX timing options")
    if tag in (0x24, 0x2A) and method in (0, 1) and w % 8:
        raise ValueError("DisplayID CVT and CVT-RB require horizontal active pixels in multiples of 8")
    if tag == 0x2A:
        extra = x[6] if len(x) >= 7 else 0
        rate += (extra & 3) << 8
        alternate = bool(len(x) == 8 and x[7] & 1)
        if len(x) == 8 and x[7] & 0xFE:
            raise ValueError("Unsupported DisplayID Type X descriptor flags")
        if method == 3:
            if w % 8:
                raise ValueError("DisplayID Type X CVT-RB3 requires horizontal active pixels in multiples of 8")
            h_blank, min_vblank = rb3_blanking(x)
            t = calculate_cvt_rb3(
                w, h, rate, h_blank=h_blank, min_vblank_us=min_vblank, early_vsync=bool(x[0] & 8),
            )
            return _formula_signal(t, rate)
        if extra & 0xFC or x[0] & 8 or (method != 2 and (x[0] & 16 or alternate)):
            raise ValueError("Unexpected blanking fields in DisplayID Type X timing")
    if tag in (0x24, 0x2A) and method == 2:
        # DisplayID 2.1a Tables 4-21 and 4-23 use the CVT 2.x ceiling rule.
        # Only native Type X can select the alternate base.
        minimum = type_x_vblank_us(x) if tag == 0x2A else 460
        t = _type_x_reduced(w, h, Fraction(rate), rb3=False, min_vblank_us=minimum)
        return _formula_signal(t, rate)
    if method > 2:
        raise ValueError("Unsupported DisplayID timing formula")
    return _formula(w, h, rate, ("cvt", "cvt-rb", "cvt-rb2")[method])


def displayid_signals(
    tag: int, flags: int, data: bytes, *, warnings: list[str] | None = None, location: str = "",
) -> Iterator[tuple[int, Signal, int | None]]:
    """Return physical slot, timing and any standard code. Editing and validation default to strict."""
    label = f"{location}DisplayID 0x{tag:02X}"
    if tag in (6, 7, 8, 0x23):
        if tag in (7, 8):
            if not 1 <= len(data) <= (10 if tag == 7 else 8):
                raise ValueError("Invalid DisplayID timing bitmap length")
            family = tag - 7
            codes = ((bit, bit + 1) for bit in range(len(data) * 8) if data[bit // 8] & (1 << (bit % 8)))
        else:
            family = flags >> 6
            codes = ((i, displayid_code(tag, flags, x)) for i, x in enumerate(displayid_slots(tag, flags, data)))
        for slot, code in codes:
            with _timing_entry(warnings, f"{label}, slot {slot}, code {code}"):
                yield slot, _lookup(family, code), code
        return
    if tag not in (3, 4, 5, 0x11, 0x13, 0x22, 0x24, 0x2A):
        return
    for slot, x in enumerate(displayid_slots(tag, flags, data)):
        with _timing_entry(warnings, f"{label}, slot {slot}"):
            yield slot, _displayid_descriptor(tag, x), None


def _displayid_descriptor(tag: int, x: bytes) -> Signal:
    if tag in (3, 0x22):
        return displayid_signal(x, tag == 0x22)
    if tag == 4:
        return _detailed(
            8 * (1 + x[4] + ((x[5] & 1) << 8)), 1 + x[7] + ((x[8] & 15) << 8),
            8 * (1 + (x[5] >> 1)), x[9] + 1, 10 * (1 + int.from_bytes(x[:3], "little")),
            bool(x[3] & 16), 8 * (1 + (x[6] >> 4)), 8 * (1 + (x[6] & 15)), 1 + (x[10] >> 4),
            1 + (x[10] & 15), ((x[3] >> 3) & 1, (x[3] >> 2) & 1),
        )
    if tag == 0x13:
        return _detailed(
            x[3] + ((x[4] & 63) << 8) + 1, x[5] + ((x[6] & 63) << 8) + 1,
            x[7] + ((x[9] & 15) << 8) + 1, x[11] + 1, (int.from_bytes(x[:3], "little") & 0x3FFFFF) + 1,
            bool(x[13] & 128), x[8] + ((x[9] & 240) << 4) + 1, x[10] + 1, x[12] + 1,
            (x[13] & 15) + 1, (x[4] >> 7, x[6] >> 7),
        )
    if tag == 5:
        aspect = x[0] & 15
        if aspect >= len(_DISPLAYID_ASPECTS) or x[0] & 0x60:
            raise ValueError("Unrecognized DisplayID Type III timing formula")
        a, b = _DISPLAYID_ASPECTS[aspect]
        width = (x[1] + 1) * 8
        return _formula(
            width, width * b // a, (x[2] & 127) + 1, "cvt-rb" if x[0] & 16 else "cvt",
            interlaced=bool(x[2] & 128),
        )
    return _displayid_formula(tag, x)


def video_code(value: int) -> int:
    return value & 127 if 129 <= value <= 192 else value


def _displayid_mode(
    mode: Mode, tag: int, flags: int, payload: bytes, reserved: dict[Mode, bytes] | None,
) -> Mode:
    """Bind both rates, stereo support and Type X blanking to their physical slot."""
    if tag not in (3, 4, 0x11, 0x13, 0x22, 0x23, 0x24, 0x2A):
        return mode
    if tag == 0x13:  # Type VI mixes 14- and 17-byte descriptors in one record.
        raw = tuple(displayid_slots(tag, flags, payload))[mode.slot]
    else:
        size = _displayid_width(tag, flags)
        start = size * mode.slot
        raw = payload[start:start + size]
    stereo, half, dsc = timing_attributes(tag, flags, raw)
    if stereo or half or dsc:
        mode = replace(mode, displayid_stereo=stereo, ycbcr420=half, dsc_passthrough=dsc)
    formula = raw[0] & 7
    if tag == 0x2A and formula in (2, 3):
        mode = replace(mode, requested_vblank_us=type_x_vblank_us(raw))
    if raw[0] & 16 and (tag == 0x11 or tag in (0x24, 0x2A) and formula == 2):
        # The 1000/1001 factor applies before kHz truncation. Scaling the
        # rounded primary clock can lose a tick on a one-pixel width.
        s = mode.signal
        pixels = s.h_total * s.v_total
        clock = int(s.rate) * pixels // 1001
        companion = replace(s, nominal_hz=s.rate * 1000 / 1001, hz=clock * 1000 / pixels, pixel_clock_khz=clock)
        mode = replace(mode, fractional_signal=companion)
    elif tag == 0x24 and raw[0] & 16:
        # IX also permits the fractional target on CVT and RB1. Those
        # algorithms use the requested rate directly and a 250 kHz step.
        s = mode.signal
        target = Fraction(int(s.rate) * 1000, 1001)
        t = calculate_timing(s.width, s.height, target, method=("cvt", "cvt-rb")[formula])
        mode = replace(mode, fractional_signal=_formula_signal(t, float(target)))
    if stereo == 3 and reserved is not None:
        reserved[mode] = bytes((tag, flags)) + raw
    return mode


def _cta_modes(
    index: int, records: Iterable[Record], prefix: str = "", *, warnings: list[str] | None = None,
    result: Inventory | None = None, unsupported_header: bytes = b"",
) -> Iterator[Mode]:
    def checked_timing(record: Record, mode: Mode, *, vic: bool = False, invalid: bool = False) -> Mode:
        # Keep the driver's view intact. A physical CTA extension retains the
        # VIC layout across revisions. An unknown DisplayID 81h header does
        # not establish that layout, even when Linux can see the inner VIC.
        if result is not None and (invalid or (unsupported_header and (prefix or not vic))):
            result.misplaced[mode] = unsupported_header + record.wire
        return mode

    for row, r in enumerate(records):
        p = r.payload
        position = f"{prefix}CTA byte {r.offset}"
        with _timing_entry(warnings, position):
            if r.tag == 2 or r.tag == 7 and p[0] == 14:
                source = "VIC" if r.tag == 2 else "4:2:0 only"
                for slot, svd in enumerate(p if r.tag == 2 else p[1:]):
                    vic = video_code(svd)
                    with _timing_entry(warnings, f"{position}, {source} slot {slot}"):
                        mode = Mode(index, prefix + source, row, slot, _lookup(1, vic), vic)
                        yield checked_timing(r, mode, vic=True)
            elif r.tag == 3 and p[:3] == b"\x03\x0c\x00":
                for slot, v in enumerate(hdmi_codes(p)):
                    with _timing_entry(warnings, f"{position}, HDMI VIC slot {slot}"):
                        mode = Mode(index, prefix + "HDMI VIC", row, slot, _lookup(2, v), v)
                        yield checked_timing(r, mode, vic=True)
            elif r.tag == 6:
                from .video_formats import video_format_companion, video_format_signals

                for slot, signal, rid in video_format_signals(p, warnings=warnings, location=f"{position}, "):
                    mode = Mode(index, prefix + "Video format", row, slot, signal, rid,
                                fractional_signal=video_format_companion(signal), ycbcr420=bool(p[0] & 128))
                    yield checked_timing(r, mode)
            elif r.tag == 7 and p[0] in (0x22, 0x23, 0x2A):
                if len(p) < 2:
                    raise ValueError("Missing CTA DisplayID timing flags")
                # A native layout can be readable but reserved in CTA. Such
                # records cannot establish support, even in a nested collection.
                if issue := displayid_timing_issue(p[0], p[1]):
                    raise ValueError(issue)
                misplaced = displayid_timing_issue(p[0], p[1], cta=True)
                for slot, signal, code in displayid_signals(
                    p[0], p[1], p[2:], warnings=warnings, location=f"{position}, ",
                ):
                    mode = Mode(index, prefix + "CTA DisplayID", row, slot, signal, code)
                    mode = _displayid_mode(mode, p[0], p[1], p[2:], result.reserved_stereo if result else None)
                    # A CTA VII record holds one 20-byte timing. Its fourth byte
                    # must describe progressive scan and a defined aspect (§7.5.17.1).
                    invalid_vii = p[0] == 0x22 and (signal.interlaced or p[5] & 15 > 8)
                    yield checked_timing(r, mode, invalid=bool(misplaced) or invalid_vii)


def _descriptor_modes(
    index: int, descriptors: Sequence[bytes], base: BaseBlock, offset: int, issues: list[str],
    result: Inventory, *, vtb: bool = False,
) -> Iterator[Mode]:
    for row, d in enumerate(descriptors):
        pos = offset + row * 18
        # VTB-EXT A §1.1 only permits detailed timings in its counted slots.
        if vtb or d[:2] != b"\0\0":
            with _timing_entry(issues, f"DTD at byte {pos}"):
                yield Mode(index, "DTD", row, 0, detailed_signal(d, base=base.raw if index == 0 else b""))
            continue
        if d[3] in (0xF7, 0xF8, 0xFA) and (
            _header_issue(d) or (d[3] == 0xF7 and d[5] != 10) or (d[3] == 0xF8 and d[5] != 1)
        ):
            result.invalid_lists[index, row] = d
        if d[3] == 0xFA:
            for slot, pair in enumerate(_chunks(d[5:17], 2)):
                with _timing_entry(issues, f"Additional standard timing at byte {pos + 5 + slot * 2}"):
                    signal = standard_signal(pair, base.edid_revision, base)
                    if signal:
                        yield Mode(index, "Additional standard", row, slot, signal)
        elif d[3] == 0xF7:
            for bit, dmt in enumerate(ESTABLISHED_III):
                if d[6 + bit // 8] & (128 >> (bit % 8)):
                    yield Mode(index, "Established III", row, bit, _lookup(0, dmt), dmt)
        elif d[3] == 0xF8:
            for slot, code in enumerate(_chunks(d[6:18], 3)):
                with _timing_entry(issues, f"CVT timing at byte {pos + 6 + slot * 3}"):
                    for bit, signal in cvt_signals(code):
                        yield Mode(index, "CVT", row, slot * 8 + bit, signal)


def _modes(
    index: int, raw: bytes, base: BaseBlock, issues: list[str], result: Inventory,
) -> Iterator[Mode]:
    reserved = result.reserved_stereo
    if index == 0:
        for slot, (byte, bit, label) in enumerate(ESTABLISHED_TIMINGS):
            if raw[byte] & 1 << bit:
                width, height, rate = (int(value) for value in re.findall(r"\d+", label))
                known = _implicit.established(width, height, rate, label.endswith("i"))
                yield Mode(0, "Established", slot, 0, _table_signal(known))
        for slot, pair in enumerate(_chunks(raw[38:54], 2)):
            with _timing_entry(issues, f"Standard timing at byte {38 + 2 * slot} ({pair.hex(' ')})"):
                standard = standard_signal(pair, base.edid_revision, base)
                if standard:
                    yield Mode(0, "Standard", slot, 0, standard)
        yield from _descriptor_modes(0, tuple(_chunks(raw[54:126], 18)), base, 54, issues, result)
    elif raw[0] == 2:
        start = cta_start(raw)
        if raw[1] >= 3:
            yield from _cta_modes(
                index, cta_collection(raw, 4, start), warnings=issues, result=result,
                unsupported_header=raw[:2] if raw[1] != 3 else b"",
            )
        yield from _descriptor_modes(index, cta_descriptors(raw), base, start, issues, result)
    elif raw[0] == 0x10:
        detailed, cvt, standards = vtb_sections(raw)
        yield from _descriptor_modes(index, detailed, base, 5, issues, result, vtb=True)
        pos = 5 + 18 * len(detailed)
        for row, timing in enumerate(cvt):
            with _timing_entry(issues, f"VTB CVT timing at byte {pos + 3 * row}"):
                if not any(timing):
                    raise ValueError("An unused CVT timing was counted in VTB-EXT")
                for bit, sig in cvt_signals(timing, vtb=True):
                    yield Mode(index, "VTB CVT", row, bit, sig)
        pos += 3 * len(cvt)
        for row, pair in enumerate(standards):
            with _timing_entry(issues, f"VTB standard timing at byte {pos + 2 * row}"):
                standard = standard_signal(pair, base.edid_revision, vtb=True)
                if standard is None:
                    raise ValueError("An unused standard timing was counted in VTB-EXT")
                yield Mode(index, "VTB standard", row, 0, standard)
    elif raw[0] == 0x40:
        # DI-EXT A, tables 3-15 and 3-16. Legacy VGA legibility and
        # internal scaler outputs do not declare host video timings.
        if raw[1] != 1 or sum(raw) & 255:
            raise ValueError("Cannot verify unsupported or corrupt DI-EXT block")
    elif raw[0] == 0x70:
        if issue := displayid_version_issue(raw[1]):
            raise ValueError(issue)
        for row, r in enumerate(displayid_records(raw)):
            with _timing_entry(issues, f"DisplayID byte {r.offset}"):
                flags = r.revision or 0
                if issue := displayid_timing_issue(r.tag, flags):
                    raise ValueError(issue)
                if r.tag == 0x81:
                    children = cta_collection(raw, r.offset + 3, r.end)
                    yield from _cta_modes(
                        index, children, f"Nested {row} ", warnings=issues, result=result,
                        unsupported_header=raw[:2] + bytes((r.tag, flags)) if flags else b"",
                    )
                else:
                    for slot, sig, ident in displayid_signals(
                        r.tag, flags, r.payload, warnings=issues, location=f"byte {r.offset}, ",
                    ):
                        mode = Mode(index, f"DisplayID {r.tag:02X}", row, slot, sig, ident)
                        mode = _displayid_mode(mode, r.tag, flags, r.payload, reserved)
                        if displayid_tag_issue(raw[1], r.tag):
                            result.misplaced[mode] = bytes((raw[1], r.tag, flags)) + r.payload
                        yield mode
    elif raw[:3] == b"\x60\x10\x10":
        # DPVL 1.0 Tables 5-6 to 5-8 describe a panel, a packet link and a buffer.
        # None of those is a host-selectable raster mode.
        parse_dpvl_block(raw)
    elif raw[0] not in (0x50, 0xF0):  # LS-EXT identity strings and block maps carry no modes.
        raise ValueError(f"Unrecognized timing content in extension 0x{raw[0]:02x}")


def _timing_descriptor(document: EdidData, mode: Mode) -> bytes:
    """Return the F7, F8 or FA containing this mode, or empty bytes for other carriers."""
    if mode.source not in ("Established III", "CVT", "Additional standard"):
        return b""
    block = document.extension(mode.block).raw if mode.block else document.base.raw
    start = (cta_start(block) if mode.block else 54) + 18 * mode.record
    return block[start:start + 18]


def inventory(edid: EdidData) -> Inventory:
    result = Inventory()
    for index, block in enumerate([edid.base.raw, *(e.raw for e in edid.extensions)]):
        issues: list[str] = []
        try:
            for mode in _modes(index, block, edid.base, issues, result):
                # E-EDID A2 Table 3.23. Keep these lists visible without using
                # a malformed header to prove display support on repair.
                if mode.source in ("Established III", "CVT", "Additional standard") and (
                    descriptor := result.invalid_lists.get((mode.block, mode.record))
                ):
                    result.misplaced[mode] = descriptor
                result.modes.append(mode)
        except ValueError as exc:
            # Framing failed. Further boundaries in this block cannot be inferred.
            issues.append(str(exc))
        result.unresolved.extend(f"Block {index}: {issue}" for issue in issues)
    return result
