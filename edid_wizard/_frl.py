"""Estimate line budgets for the six original HDMI FRL rates.

An EDID supplies link limits. Default helpers assume 32-channel 48 kHz PCM
unless the caller supplies a different stream (for example via
audio_stream_for_edid). See standards/hdmi for the public driver comparisons.
The caller checks sink limits and exact timings.
"""

from __future__ import annotations

from fractions import Fraction
from math import ceil, floor
from typing import TYPE_CHECKING, NamedTuple

from ._validation_contract import FrlFitResult
from .layout import requires_basic_audio
from .parser.cta import FRL_GBPS
from .parser.models import CtaBlock, DisplayIdBlock, HdmiAudio, HdmiAudioDescriptor, ShortAudioDescriptor
from .signals import Signal

if TYPE_CHECKING:
    from .parser.models import EdidData

# Highest selector covered by the line and packet model.
MAX_MODELED_RATE = 6


class _Line(NamedTuple):
    payload: Fraction  # Continuous character rate times one scanline
    available: int  # Line capacity after both rounding steps
    packets: int

    @property
    def audio_minimum(self) -> int:
        return 64 + 32 * self.packets


def _pick_stream(
    current: tuple[int, int | Fraction],
    candidate: tuple[int, int | Fraction],
) -> tuple[int, int | Fraction]:
    cur_hz, cur_pkt = current
    cand_hz, cand_pkt = candidate
    cur_key = (Fraction(cur_hz) * cur_pkt, Fraction(cur_pkt), cur_hz)
    cand_key = (Fraction(cand_hz) * cand_pkt, Fraction(cand_pkt), cand_hz)
    return candidate if cand_key > cur_key else current


def _audio_hz(rates_khz: list[float]) -> int:
    return max((48_000, *(round(rate * 1000) for rate in rates_khz)))


def _sad_stream(sad: ShortAudioDescriptor) -> tuple[int, int | Fraction]:
    hz = _audio_hz(sad.sample_rates_khz)
    if sad.format_code in (10, 11, 12):
        # E-AC-3, DTS-HD, and MAT (TrueHD) use up to a 192 kHz packet rate on HDMI.
        return max(hz, 192_000), 1
    if sad.format_code == 9:
        channels = sad.max_channels or 8
        return hz, Fraction(min(4, max(1, (channels + 7) // 8)) * 64, 28)
    if sad.format_code == 15 and sad.format_code_extension in (11, 14) and sad.max_channels is None:
        return hz, 4
    channels = sad.max_channels or 8
    return hz, min(4, max(1, (channels + 7) // 8))


def _hdmi_audio_stream(desc: HdmiAudioDescriptor) -> tuple[int, int | Fraction]:
    hz = _audio_hz(desc.sample_rates_khz)
    packets = min(4, max(1, (desc.max_channels + 7) // 8))
    if desc.format_code == 9:
        return hz, Fraction(packets * 64, 28)
    return hz, packets


def audio_stream_for_edid(edid: EdidData) -> tuple[int, int | Fraction]:
    """Derive a conservative (audio_hz, packets_per_sample) from CTA audio declarations.

    Returns (0, 0) when no CTA extension or nested DisplayID 0x81 CTA collection
    declares Basic Audio or any audio, speaker, room, or vendor-audio record.
    """
    has_audio = False
    stream: tuple[int, int | Fraction] = (48_000, 1)

    def inspect_record(tag: int, payload: bytes, decoded: object | None) -> None:
        nonlocal has_audio, stream
        if requires_basic_audio(tag, payload):
            has_audio = True
        if isinstance(decoded, list):
            for item in decoded:
                if isinstance(item, ShortAudioDescriptor):
                    has_audio = True
                    stream = _pick_stream(stream, _sad_stream(item))
        elif isinstance(decoded, HdmiAudio):
            has_audio = True
            for desc in decoded.descriptors:
                stream = _pick_stream(stream, _hdmi_audio_stream(desc))

    decoded_blocks = [ext.decoded for ext in edid.extensions] if edid.extensions else [edid.cta, edid.displayid]

    for block in decoded_blocks:
        if isinstance(block, CtaBlock):
            if (
                block.basic_audio
                or block.speaker_allocation is not None
                or block.room_configuration is not None
                or block.speaker_locations
            ):
                has_audio = True
            for sad in block.audio_data_block:
                has_audio = True
                stream = _pick_stream(stream, _sad_stream(sad))
            if block.hdmi_audio is not None:
                has_audio = True
                for desc in block.hdmi_audio.descriptors:
                    stream = _pick_stream(stream, _hdmi_audio_stream(desc))
            for record in block.records:
                inspect_record(record.tag, record.payload, record.decoded)
        elif isinstance(block, DisplayIdBlock):
            for nested in block.nested_cta_records:
                inspect_record(nested.tag, nested.payload, nested.decoded)

    return stream if has_audio else (0, 0)


def _build_line(
    signal: Signal,
    frl: int,
    audio_hz: int,
    packets_per_sample: int | Fraction,
    *,
    only_420: bool = False,
    bpc: int = 8,
) -> _Line | FrlFitResult:
    # Use fast pixel and audio clocks and a slow lane clock. Round total characters before overhead.
    if not 1 <= frl <= MAX_MODELED_RATE:
        if frl > MAX_MODELED_RATE:
            detail = (
                f"FRL selector {frl} exceeds the modeled "
                f"FRL1–FRL{MAX_MODELED_RATE} (48 Gbit/s) link budget"
            )
        else:
            detail = f"FRL selector {frl} is outside the modeled FRL1–FRL{MAX_MODELED_RATE} range"
        return FrlFitResult(
            fits=False,
            reason="unsupported_rate",
            frl=frl,
            only_420=only_420,
            bpc=bpc,
            audio_hz=audio_hz if audio_hz >= 0 else 0,
            detail=detail,
            remediation="Use an FRL selector from 1 to 6 (9–48 Gbit/s) or verify higher rates separately.",
        )
    if not (
        signal.pixel_clock_khz > 0
        and 0 < signal.width <= signal.transmitted_width < signal.h_total
    ):
        clock_mhz = float(signal.pixel_clock_khz / 1000) if signal.pixel_clock_khz > 0 else 0.0
        return FrlFitResult(
            fits=False,
            reason="invalid_geometry",
            frl=frl,
            only_420=only_420,
            bpc=bpc,
            audio_hz=audio_hz if audio_hz >= 0 else 0,
            detail=(
                f"invalid timing geometry ({signal.width} active, "
                f"{signal.h_total} total, {clock_mhz:.3f} MHz)"
            ),
            remediation="Provide a complete timing with positive pixel clock and horizontal totals.",
        )
    if (
        audio_hz < 0
        or packets_per_sample < 0
        or (audio_hz == 0) != (packets_per_sample == 0)
    ):
        return FrlFitResult(
            fits=False,
            reason="invalid_geometry",
            frl=frl,
            only_420=only_420,
            bpc=bpc,
            audio_hz=audio_hz if audio_hz >= 0 else 0,
            detail=f"invalid audio stream parameters ({audio_hz} Hz, {packets_per_sample} packets/sample)",
            remediation="Pass (0, 0) for an audio-less sink or positive audio_hz and packets_per_sample.",
        )
    lanes = 3 if frl <= 2 else 4
    seconds = Fraction(signal.h_total, 1005) / signal.pixel_clock_khz
    chars = seconds * FRL_GBPS[frl] * 999_700_000 / 18
    # Per superblock, the framing occupies one character per lane,
    # parity 32 and maps 2.5. Allow a further 0.3% margin.
    usable = Fraction(997, 1000) - Fraction(2 * lanes + 69, 2 * (2040 + lanes))
    packets = ceil(seconds * audio_hz * packets_per_sample * 1001 / 1000)
    return _Line(chars * usable, floor(floor(chars) * usable), packets)


def _line(
    signal: Signal, frl: int, audio_hz: int, packets_per_sample: int | Fraction,
) -> _Line | None:
    built = _build_line(signal, frl, audio_hz, packets_per_sample)
    return None if isinstance(built, FrlFitResult) else built


def diagnose_uncompressed_fit(
    signal: Signal, frl: int, *, only_420: bool = False, bpc: int = 8,
    audio_hz: int = 48_000, packets_per_sample: int | Fraction = 4,
) -> FrlFitResult:
    """Diagnose an uncompressed HDMI FRL line-budget check. Use bpc=8 for 4:2:2."""
    line = _build_line(signal, frl, audio_hz, packets_per_sample, only_420=only_420, bpc=bpc)
    if isinstance(line, FrlFitResult):
        return line
    if bpc not in (8, 10, 12, 16):
        return FrlFitResult(
            fits=False,
            reason="invalid_geometry",
            frl=frl,
            only_420=only_420,
            bpc=bpc,
            audio_hz=audio_hz,
            audio_packets=line.packets,
            detail=f"unsupported color depth {bpc} bpc (expected 8, 10, 12, or 16)",
            remediation="Use a color depth of 8, 10, 12, or 16 bpc.",
        )
    factor = Fraction(bpc, 16 if only_420 else 8)
    active = ceil(signal.transmitted_width * factor)
    blanking = signal.h_blanking * factor
    blank = ceil(blanking)
    if blank < line.audio_minimum:
        min_px = ceil(line.audio_minimum / factor)
        mode_label = "4:2:0" if only_420 else "RGB/4:4:4"
        if line.packets:
            detail = (
                f"horizontal blanking {blank} tri-bytes is below the "
                f"{line.audio_minimum}-tri-byte audio/control minimum "
                f"({line.packets} audio packet(s) at {audio_hz} Hz)"
            )
        else:
            detail = (
                f"horizontal blanking {blank} tri-bytes is below the "
                f"{line.audio_minimum}-tri-byte fixed control minimum"
            )
        if only_420:
            remediation = (
                f"Use wider horizontal blanking (at least {min_px} px for {mode_label} "
                f"at {bpc} bpc; e.g. >=192 px for 8 bpc 4:2:0 with audio) "
                "or use RGB/4:4:4 if link capacity allows."
            )
        else:
            remediation = (
                f"Use CVT-RB v1 or wider horizontal blanking (at least {min_px} px for "
                f"{mode_label} at {bpc} bpc; e.g. >=96 px for 8 bpc RGB with audio)."
            )
        return FrlFitResult(
            fits=False,
            reason="audio_blanking_shortfall",
            frl=frl,
            only_420=only_420,
            bpc=bpc,
            blank_tribytes=blank,
            required_blank_tribytes=line.audio_minimum,
            available_tribytes=line.available,
            audio_hz=audio_hz,
            audio_packets=line.packets,
            detail=detail,
            remediation=remediation,
        )
    # AMD DML and Intel DFM reserve four whole alignment characters
    # after scaling the free control periods. Fractional characters cannot repeat.
    free = max(0, floor(blanking) - 32 * (1 + line.packets) - 7)
    savings = max(0, free * 7 // 8 - 4)
    used = (3 * active + 1) // 2 + blank - savings
    if used > line.available:
        remediation = (
            "Lower the refresh rate, tighten blanking (while staying above the audio/control minimum), "
            "or use 4:2:0-only if the pixel clock is at least 590 MHz."
            if not only_420 and signal.pixel_clock_khz >= 590_000
            else "Lower the refresh rate or tighten blanking (while staying above the audio/control minimum)."
        )
        return FrlFitResult(
            fits=False,
            reason="line_capacity_exceeded",
            frl=frl,
            only_420=only_420,
            bpc=bpc,
            blank_tribytes=blank,
            required_blank_tribytes=line.audio_minimum,
            used_tribytes=used,
            available_tribytes=line.available,
            audio_hz=audio_hz,
            audio_packets=line.packets,
            detail=f"line requires {used} tri-bytes but FRL{frl} provides {line.available} tri-bytes",
            remediation=remediation,
        )
    # All durations below are fractions of one line. Uncompressed video
    # may borrow blanking time to transmit active data, up to 400 tri-bytes.
    reference = Fraction(signal.transmitted_width, signal.h_total)
    blank_limit = (1 - reference) * line.payload
    if blank > blank_limit:
        overflow = ceil(blank - blank_limit)
        return FrlFitResult(
            fits=False,
            reason="metering_overflow",
            frl=frl,
            only_420=only_420,
            bpc=bpc,
            blank_tribytes=blank,
            required_blank_tribytes=line.audio_minimum,
            used_tribytes=used,
            available_tribytes=line.available,
            borrow_tribytes=overflow,
            audio_hz=audio_hz,
            audio_packets=line.packets,
            detail=(
                f"blanking period requires {blank} tri-bytes, exceeding its share "
                f"({float(blank_limit):.2f} tri-bytes) of the FRL{frl} line"
            ),
            remediation=(
                "Reduce horizontal blanking (keeping it above the audio/control minimum), "
                "lower the refresh rate, or use a higher FRL rate."
            ),
        )
    excess = Fraction(3 * active, 2) / line.payload - reference
    borrow = ceil(excess * (active + blank))
    if borrow > 400:
        remediation = (
            "Use a higher FRL rate, lower the refresh rate, adjust horizontal blanking, "
            "or use 4:2:0-only if the pixel clock is at least 590 MHz."
            if not only_420 and signal.pixel_clock_khz >= 590_000
            else "Use a higher FRL rate, lower the refresh rate, or adjust horizontal blanking."
        )
        return FrlFitResult(
            fits=False,
            reason="metering_overflow",
            frl=frl,
            only_420=only_420,
            bpc=bpc,
            blank_tribytes=blank,
            required_blank_tribytes=line.audio_minimum,
            used_tribytes=used,
            available_tribytes=line.available,
            borrow_tribytes=borrow,
            audio_hz=audio_hz,
            audio_packets=line.packets,
            detail=(
                f"active video must borrow {borrow} tri-bytes from blanking, "
                "exceeding the 400-tri-byte FRL metering limit"
            ),
            remediation=remediation,
        )
    return FrlFitResult(
        fits=True,
        reason="ok",
        frl=frl,
        only_420=only_420,
        bpc=bpc,
        blank_tribytes=blank,
        required_blank_tribytes=line.audio_minimum,
        used_tribytes=used,
        available_tribytes=line.available,
        borrow_tribytes=max(0, borrow),
        audio_hz=audio_hz,
        audio_packets=line.packets,
    )


def uncompressed_fits(
    signal: Signal, frl: int, *, only_420: bool = False, bpc: int = 8,
    audio_hz: int = 48_000, packets_per_sample: int | Fraction = 4,
) -> bool:
    """Use 8 for the equivalent 4:2:2 transport."""
    return diagnose_uncompressed_fit(
        signal, frl, only_420=only_420, bpc=bpc,
        audio_hz=audio_hz, packets_per_sample=packets_per_sample,
    ).fits


def chunk_bytes(slice_count: int, slice_width: int, bpp_x16: int) -> int:
    """Round each slice separately before summing the line."""
    return slice_count * ((slice_width * bpp_x16 + 127) // 128)


def _diagnose_compressed(
    signal: Signal, frl: int, line: _Line, size: int, audio_hz: int,
) -> FrlFitResult:
    # Compressed blanking is a multiple of four tri-bytes.
    active = (size + 2) // 3
    ideal = ceil(Fraction(active * signal.h_blanking, signal.transmitted_width))
    active_cost = (3 * active + 1) // 2
    space = line.available - active_cost
    blank = min(max(ideal, line.audio_minimum), space) // 4 * 4
    if blank < line.audio_minimum:
        clamped_blank = max(0, blank)
        used = active_cost + line.audio_minimum
        if space >= 64 and line.audio_minimum > 64:
            return FrlFitResult(
                fits=False,
                reason="audio_blanking_shortfall",
                frl=frl,
                blank_tribytes=clamped_blank,
                required_blank_tribytes=line.audio_minimum,
                used_tribytes=used,
                available_tribytes=line.available,
                audio_hz=audio_hz,
                audio_packets=line.packets,
                detail=(
                    f"compressed line leaves {clamped_blank} blanking tri-bytes, below the "
                    f"{line.audio_minimum}-tri-byte audio/control minimum "
                    f"({line.packets} audio packet(s) at {audio_hz} Hz)"
                ),
                remediation=(
                    "Use a higher DSC FRL rate, lower compressed bpp, "
                    "or reduce audio requirements if the sink declares no audio."
                ),
            )
        return FrlFitResult(
            fits=False,
            reason="line_capacity_exceeded",
            frl=frl,
            blank_tribytes=clamped_blank,
            required_blank_tribytes=line.audio_minimum,
            used_tribytes=used,
            available_tribytes=line.available,
            audio_hz=audio_hz,
            audio_packets=line.packets,
            detail=(
                f"compressed line requires {used} tri-bytes "
                f"but FRL{frl} provides {line.available} tri-bytes"
            ),
            remediation="Use a higher DSC FRL rate, lower compressed bpp, or lower the refresh rate.",
        )
    total = active + blank
    used = active_cost + blank
    # Check data-flow metering using the continuous rate, without rounding
    # the borrowed amount. Here the disparity can have either sign.
    actual = max(Fraction(active, total), Fraction(3 * active, 2) / line.payload)
    disparity = abs(actual - Fraction(signal.transmitted_width, signal.h_total)) * total
    if disparity > 400:
        return FrlFitResult(
            fits=False,
            reason="metering_overflow",
            frl=frl,
            blank_tribytes=blank,
            required_blank_tribytes=line.audio_minimum,
            used_tribytes=used,
            available_tribytes=line.available,
            borrow_tribytes=ceil(disparity),
            audio_hz=audio_hz,
            audio_packets=line.packets,
            detail=(
                f"DSC data-flow metering disparity is {float(disparity):.2f} tri-bytes, "
                "exceeding the 400-tri-byte FRL limit"
            ),
            remediation="Use a higher DSC FRL rate, adjust bpp or slice count, or lower the refresh rate.",
        )
    return FrlFitResult(
        fits=True,
        reason="ok",
        frl=frl,
        blank_tribytes=blank,
        required_blank_tribytes=line.audio_minimum,
        used_tribytes=used,
        available_tribytes=line.available,
        borrow_tribytes=ceil(disparity),
        audio_hz=audio_hz,
        audio_packets=line.packets,
    )


def diagnose_dsc_fit(
    signal: Signal, frl: int, slice_count: int, slice_width: int, bpp_x16: int, *,
    audio_hz: int = 48_000, packets_per_sample: int | Fraction = 4,
) -> FrlFitResult:
    """Diagnose a specified DSC transmission. Sink chunk capacity is independent."""
    line = _build_line(signal, frl, audio_hz, packets_per_sample)
    if isinstance(line, FrlFitResult):
        return line
    if bpp_x16 <= 0:
        return FrlFitResult(
            fits=False,
            reason="invalid_geometry",
            frl=frl,
            audio_hz=audio_hz,
            audio_packets=line.packets,
            detail=f"invalid DSC target bitrate {bpp_x16}/16 bpp (must be positive)",
            remediation="Specify a positive DSC target bits-per-pixel value.",
        )
    if (
        slice_count <= 0
        or slice_width <= 0
        or not (slice_count - 1) * slice_width < signal.transmitted_width <= slice_count * slice_width
    ):
        return FrlFitResult(
            fits=False,
            reason="slice_geometry_invalid",
            frl=frl,
            audio_hz=audio_hz,
            audio_packets=line.packets,
            detail=(
                f"{slice_count} slice(s) of width {slice_width} do not minimally cover "
                f"transmitted width {signal.transmitted_width}"
            ),
            remediation=(
                "Choose a positive slice count and width so "
                "(slice_count - 1) * slice_width < transmitted_width <= slice_count * slice_width."
            ),
        )
    return _diagnose_compressed(signal, frl, line, chunk_bytes(slice_count, slice_width, bpp_x16), audio_hz)


def dsc_fits(
    signal: Signal, frl: int, slice_count: int, slice_width: int, bpp_x16: int, *,
    audio_hz: int = 48_000, packets_per_sample: int | Fraction = 4,
) -> bool:
    """Check a specified DSC transmission. Sink chunk capacity is independent."""
    return diagnose_dsc_fit(
        signal, frl, slice_count, slice_width, bpp_x16,
        audio_hz=audio_hz, packets_per_sample=packets_per_sample,
    ).fits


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
            if _diagnose_compressed(signal, frl, line, chunk_bytes(slice_count, slice_width, bpp), audio_hz).fits:
                return frl, bpp
    return None
