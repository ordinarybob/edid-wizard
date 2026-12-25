"""Estimate line budgets for the six original HDMI FRL rates.

An EDID supplies link limits. Estimate the load with 32-channel 48 kHz PCM
unless the caller provides a different stream. See standards/hdmi for the
public driver comparisons. The caller checks sink limits and exact timings.
"""

from __future__ import annotations

from fractions import Fraction
from math import ceil, floor
from typing import NamedTuple

from .parser.cta import FRL_GBPS
from .signals import Signal

# Highest selector covered by the line and packet model.
MAX_MODELED_RATE = 6


class _Line(NamedTuple):
    payload: Fraction  # Continuous character rate times one scanline
    available: int  # Line capacity after both rounding steps
    packets: int

    @property
    def audio_minimum(self) -> int:
        return 64 + 32 * self.packets


def _line(
    signal: Signal, frl: int, audio_hz: int, packets_per_sample: int | Fraction,
) -> _Line | None:
    # Use fast pixel and audio clocks and a slow lane clock. Round total characters before overhead.
    if not (1 <= frl <= MAX_MODELED_RATE and signal.pixel_clock_khz > 0
            and 0 < signal.width <= signal.transmitted_width < signal.h_total):
        return None
    if audio_hz < 0 or packets_per_sample < 0 or (audio_hz == 0 and packets_per_sample != 0):
        return None
    lanes = 3 if frl <= 2 else 4
    seconds = Fraction(signal.h_total, 1005) / signal.pixel_clock_khz
    chars = seconds * FRL_GBPS[frl] * 999_700_000 / 18
    # Per superblock, the framing occupies one character per lane,
    # parity 32 and maps 2.5. Allow a further 0.3% margin.
    usable = Fraction(997, 1000) - Fraction(2 * lanes + 69, 2 * (2040 + lanes))
    packets = ceil(seconds * audio_hz * packets_per_sample * 1001 / 1000)
    return _Line(chars * usable, floor(floor(chars) * usable), packets)


def uncompressed_fits(
    signal: Signal, frl: int, *, only_420: bool = False, bpc: int = 8,
    audio_hz: int = 48_000, packets_per_sample: int | Fraction = 4,
) -> bool:
    """Use 8 for the equivalent 4:2:2 transport."""
    line = _line(signal, frl, audio_hz, packets_per_sample)
    if line is None or bpc not in (8, 10, 12, 16):
        return False
    factor = Fraction(bpc, 16 if only_420 else 8)
    active = ceil(signal.transmitted_width * factor)
    blanking = signal.h_blanking * factor
    blank = ceil(blanking)
    if blank < line.audio_minimum:
        return False
    # AMD DML and Intel DFM reserve four whole alignment characters
    # after scaling the free control periods. Fractional characters cannot repeat.
    free = max(0, floor(blanking) - 32 * (1 + line.packets) - 7)
    savings = max(0, free * 7 // 8 - 4)
    if (3 * active + 1) // 2 + blank - savings > line.available:
        return False
    # All durations below are fractions of one line. Uncompressed video
    # may borrow blanking time to transmit active data, up to 400 tri-bytes.
    reference = Fraction(signal.transmitted_width, signal.h_total)
    if blank > (1 - reference) * line.payload:
        return False
    excess = Fraction(3 * active, 2) / line.payload - reference
    return ceil(excess * (active + blank)) <= 400


def chunk_bytes(slice_count: int, slice_width: int, bpp_x16: int) -> int:
    """Round each slice separately before summing the line."""
    return slice_count * ((slice_width * bpp_x16 + 127) // 128)


def _compressed_fits(signal: Signal, line: _Line, size: int) -> bool:
    # Compressed blanking is a multiple of four tri-bytes.
    active = (size + 2) // 3
    ideal = ceil(Fraction(active * signal.h_blanking, signal.transmitted_width))
    space = line.available - (3 * active + 1) // 2
    blank = min(max(ideal, line.audio_minimum), space) // 4 * 4
    if blank < line.audio_minimum:
        return False
    total = active + blank
    # Check data-flow metering using the continuous rate, without rounding
    # the borrowed amount. Here the disparity can have either sign.
    actual = max(Fraction(active, total), Fraction(3 * active, 2) / line.payload)
    return abs(actual - Fraction(signal.transmitted_width, signal.h_total)) * total <= 400


def dsc_fits(
    signal: Signal, frl: int, slice_count: int, slice_width: int, bpp_x16: int, *,
    audio_hz: int = 48_000, packets_per_sample: int | Fraction = 4,
) -> bool:
    """Check a specified DSC transmission. Sink chunk capacity is independent."""
    line = _line(signal, frl, audio_hz, packets_per_sample)
    if line is None or bpp_x16 <= 0 or slice_count <= 0:
        return False
    if not (slice_count - 1) * slice_width < signal.transmitted_width <= slice_count * slice_width:
        return False
    return _compressed_fits(signal, line, chunk_bytes(slice_count, slice_width, bpp_x16))


def primary(
    signal: Signal, max_frl: int, slice_count: int, slice_width: int, min_bpp_x16: int, *,
    audio_hz: int = 48_000, packets_per_sample: int | Fraction = 4,
) -> tuple[int, int] | None:
    """Return a primary DSC transport for an unlisted 4:4:4 or 4:2:2 format.

    After excluding uncompressed FRL1 and checking the slice geometry,
    choose the lowest working rate and highest bpp up to 12 at that rate.
    A small sink buffer cannot lower the required primary bpp.
    """
    if not 1 <= max_frl <= MAX_MODELED_RATE or min_bpp_x16 not in (7 * 16, 8 * 16):
        return None
    if slice_count <= 0 or not (slice_count - 1) * slice_width < signal.transmitted_width <= slice_count * slice_width:
        return None
    smallest = chunk_bytes(slice_count, slice_width, min_bpp_x16)
    for frl in range(1, max_frl + 1):
        line = _line(signal, frl, audio_hz, packets_per_sample)
        if line is None:
            return None
        if smallest > 2 * (line.available - line.audio_minimum):
            continue
        # Do not binary-search the metering test. Rounding a new slice or
        # blanking group can change the disparity at adjacent bpp values.
        for bpp in range(12 * 16, min_bpp_x16 - 1, -1):
            if _compressed_fits(signal, line, chunk_bytes(slice_count, slice_width, bpp)):
                return frl, bpp
    return None
