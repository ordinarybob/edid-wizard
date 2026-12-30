"""CTA-861-I Video Format Data Blocks and Optimized Video Timing.

Resolution IDs and rate indices follow Tables 11–13. A descriptor declares
progressive formats using §7.5.19, Tables 120–122. Timing is calculated using
Annex U with integer arithmetic up to the final, optional 1000/1001 scaling.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import lru_cache
from math import gcd, lcm
from typing import TYPE_CHECKING

from .modes import CTA_MODES

if TYPE_CHECKING:
    from .parser.models import EdidData
    from .signals import Signal


# Picture aspect is independent of the dimensions for anamorphic formats.
_RESOLUTIONS = (
    (1280, 720, "16:9"), (1280, 720, "64:27"), (1680, 720, "64:27"),
    (1920, 1080, "16:9"), (1920, 1080, "64:27"), (2560, 1080, "64:27"), (3840, 1080, "32:9"),
    (2560, 1440, "16:9"), (3440, 1440, "64:27"), (5120, 1440, "32:9"),
    (3840, 2160, "16:9"), (3840, 2160, "64:27"), (5120, 2160, "64:27"), (7680, 2160, "32:9"),
    (5120, 2880, "16:9"), (5120, 2880, "64:27"), (6880, 2880, "64:27"), (10240, 2880, "32:9"),
    (7680, 4320, "16:9"), (7680, 4320, "64:27"), (10240, 4320, "64:27"), (15360, 4320, "32:9"),
    (11520, 6480, "16:9"), (11520, 6480, "64:27"), (15360, 6480, "64:27"),
    (15360, 8640, "16:9"), (15360, 8640, "64:27"), (20480, 8640, "64:27"),
)
# Rate index is one-based. The two base families share factor bits in a single descriptor.
_RATES = (24, 25, 30, 48, 50, 60, 100, 120, 144, 200, 240, 300, 360, 400, 480)
_BASE_50 = (25, 50, 100, 200, 300, 400)
_BASE_60 = (30, 60, 120, 240, 360, 480)
_FRACTIONAL = frozenset((24, 48, 144, *_BASE_60))
_VICS = {
    (m.width, m.height, m.aspect, m.refresh_hz): code
    for code, m in CTA_MODES.items() if not m.interlaced and m.pixel_repetition == 1
}


@dataclass(frozen=True, slots=True)
class VideoFormatDescriptor:
    rid: int
    width: int
    height: int
    aspect: str
    rates: tuple[int, ...]
    fractional_rates: tuple[int, ...]
    preferred_rates: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class VideoFormatBlock:
    descriptors: tuple[VideoFormatDescriptor, ...]
    ycbcr420: bool
    prefer_fractional: bool
    descriptor_size: int


@dataclass(frozen=True, slots=True)
class OptimizedTiming:
    """A progressive timing with positive sync and exact, unrounded clock and frequency."""

    rid: int
    width: int
    height: int
    aspect: str
    rate: int
    fractional: bool
    h_total: int
    v_total: int
    v_front_porch: int

    @property
    def refresh_hz(self) -> Fraction:
        return Fraction(self.rate * 1000, 1001) if self.fractional else Fraction(self.rate)

    @property
    def pixel_clock_khz(self) -> Fraction:
        return self.refresh_hz * self.h_total * self.v_total / 1000

    @property
    def h_front_porch(self) -> int:
        return self.h_total - self.width - 64

    @property
    def v_back_porch(self) -> int:
        return self.v_total - self.height - self.v_front_porch - 8

    @property
    def sync(self) -> tuple[int, int, int, int, int, int]:
        return self.h_front_porch, 32, self.v_front_porch, 8, 1, 1


def _resolution(rid: int) -> tuple[int, int, str]:
    if type(rid) is not int or not 1 <= rid <= len(_RESOLUTIONS):
        raise ValueError("CTA Video Format Descriptor requires a defined RID (1–28)")
    return _RESOLUTIONS[rid - 1]


def rid_to_vic(rid: int, rate: int) -> int | None:
    """Return the corresponding CTA video code, if defined, for the nominal integer rate."""
    if type(rate) is not int or rate not in _RATES:
        raise ValueError(f"Invalid CTA Video Format frame rate {rate!r}")
    return _VICS.get((*_resolution(rid), rate))


def _check_rate(rid: int, rate: int) -> None:
    vic = rid_to_vic(rid, rate)
    if vic is not None:
        raise ValueError(f"RID {rid} at {rate} Hz must be advertised as VIC {vic}, not in a Video Format Data Block")


def video_format_catalog() -> list[dict[str, object]]:
    """JSON-ready RID choices, legal rates and the VICs required for excluded rates."""
    result = []
    for rid, (width, height, aspect) in enumerate(_RESOLUTIONS, 1):
        vics = {str(rate): vic for rate in _RATES if (vic := rid_to_vic(rid, rate)) is not None}
        rates = [rate for rate in _RATES if str(rate) not in vics]
        result.append({
            "rid": rid, "width": width, "height": height, "aspect": aspect, "rates": rates,
            "fractional_rates": [r for r in rates if r in _FRACTIONAL], "vics": vics,
        })
    return result


def _ceil(n: int, d: int) -> int:
    return (n + d - 1) // d


def _multiple(n: int, step: int) -> int:
    return _ceil(n, step) * step


def _power_of_two(n: int) -> int:
    return 1 << (n - 1).bit_length()


def _minimum_area(h_min: int, v_min: int, h_step: int, v_step: int, rate: int) -> tuple[int, int]:
    """Minimize H × V, preferring the first (smallest V) solution on ties.

    At each V, clock granularity sets an exact divisor of H. The pixel chunk
    limit can only increase that divisor, so jump directly to the next valid
    multiple instead of probing every horizontal step.
    """
    v = v_min
    best_h = best_v = 0
    while not best_v or h_min * v < best_h * best_v:
        divisor = lcm(h_step, 1000 // gcd(1000, rate * v))
        h = _multiple(h_min, divisor)
        while True:
            chunk = _power_of_two(_ceil(rate * h * v, 650_000_000))
            if h % chunk == 0:
                break
            divisor = lcm(divisor, chunk)
            h = _multiple(h_min, divisor)
        if not best_v or h * v < best_h * best_v:
            best_h, best_v = h, v
        v += v_step
    return best_h, best_v


@lru_cache(maxsize=256)
def _geometry(width: int, height: int, rate: int) -> tuple[int, int, int]:
    # All integer rates in a group share a pixel clock. Vertical stretching
    # creates the lower frame rates after the search for the group's fastest.
    if rate in (24, 25, 30):
        peak, v_step = 30, 20
    elif rate in (48, 50, 60):
        peak, v_step = 60, 20
    elif rate == 144:
        peak, v_step = 144, 1
    else:
        peak, v_step = (_BASE_60[_BASE_50.index(rate)] if rate in _BASE_50 else rate), 5
    blank = max(20, _ceil(460 * peak * height, 1_000_000 - 460 * peak))
    v_min = _multiple(height + blank, v_step)
    audio = 32 * (1 + _ceil(195_000, peak * v_min))
    h_min = width + max(80, audio)
    h_step = max(8, _power_of_two(_ceil(peak * v_min * h_min, 650_000_000)))
    h, v = _minimum_area(h_min, v_min, h_step, v_step, peak)
    # The high-clock transport constraint applies regardless of the block's Y420 flag.
    wider = width + max(128, 2 * audio)
    if peak * h * v >= 590_000_000 and h < wider:
        h, v = _minimum_area(wider, v_min, h_step, v_step, peak)
    sync_lead = max(14, _ceil(400 * peak * v, 1_000_000))
    v_total = v * peak // rate
    return h, v_total, v_total - height - sync_lead


def calculate_ovt(rid: int, rate: int, *, fractional: bool = False) -> OptimizedTiming:
    """Calculate an Annex U timing for a VFD, optionally selecting its 1000/1001 clock."""
    _check_rate(rid, rate)
    if type(fractional) is not bool or (fractional and rate not in _FRACTIONAL):
        raise ValueError(f"Unsupported fractional frame rate for {rate} Hz")
    width, height, aspect = _resolution(rid)
    return OptimizedTiming(rid, width, height, aspect, rate, fractional, *_geometry(width, height, rate))


def _descriptor(raw: bytes, prefer_fractional: bool) -> VideoFormatDescriptor:
    rid = raw[0] & 63
    width, height, aspect = _resolution(rid)
    if (len(raw) > 2 and raw[2] & 0xFE) or (len(raw) > 3 and raw[3]):
        raise ValueError("Reserved bits in CTA Video Format Descriptor")
    second = raw[1] if len(raw) > 1 else 0x83
    enabled: set[int] = set()
    if raw[0] & 64:
        enabled.add(24)
    if second & 64:
        enabled.add(144)
    if len(raw) > 2 and raw[2] & 1:
        enabled.add(48)
    for base, flag in ((_BASE_50, raw[0]), (_BASE_60, second)):
        if flag & 128:
            enabled.update(rate for bit, rate in enumerate(base) if (1 << bit) & second)
    if not enabled:
        raise ValueError(f"Video Format Descriptor for RID {rid} declares no frame rates")
    rates = tuple(sorted(enabled))
    for rate in rates:
        _check_rate(rid, rate)
    fractional = tuple(rate for rate in rates if rate in _FRACTIONAL)
    preferred = tuple(rate * 1000 / 1001 if prefer_fractional and rate in fractional else float(rate) for rate in rates)
    return VideoFormatDescriptor(rid, width, height, aspect, rates, fractional, preferred)


def check_video_formats_framing(payload: bytes) -> None:
    """Validate CTA Video Format Data Block byte lengths without semantic rate or reserved-bit checks."""
    if not 2 <= len(payload) <= 31:
        raise ValueError("CTA Video Format Data Block requires a header and at least one descriptor (2–31 bytes)")
    size = (payload[0] & 3) + 1
    if (len(payload) - 1) % size:
        raise ValueError(f"Incomplete {size}-byte CTA Video Format Descriptor")


def _video_format_descriptors(
    payload: bytes, warnings: list[str] | None = None, location: str = "",
) -> Iterator[tuple[int, VideoFormatDescriptor]]:
    """Validate the shared header before visiting each independently framed descriptor."""
    check_video_formats_framing(payload)
    flags = payload[0]
    if flags & 0x3C:
        raise ValueError("Reserved bits in CTA Video Format Data Block header")
    size = (flags & 3) + 1
    ntsc = bool(flags & 64)
    for slot, i in enumerate(range(1, len(payload), size)):
        try:
            yield slot, _descriptor(payload[i:i + size], ntsc)
        except ValueError as error:
            if warnings is None:
                raise
            warnings.append(f"{location}Video Format Descriptor slot {slot}: {error}")


def decode_video_formats(payload: bytes) -> VideoFormatBlock:
    """Decode the complete tag 6 payload, excluding its CTA record header."""
    descriptors = tuple(d for _, d in _video_format_descriptors(payload))
    flags = payload[0]
    return VideoFormatBlock(descriptors, bool(flags & 128), bool(flags & 64), (flags & 3) + 1)


def video_format_signals(
    payload: bytes, *, warnings: list[str] | None = None, location: str = "",
) -> Iterator[tuple[int, Signal, int]]:
    """Yield each nominal timing once. The integer variant sets the upper clock and rate."""
    from .signals import Signal

    for slot, desc in _video_format_descriptors(payload, warnings, location):
        for rate in desc.rates:
            t = calculate_ovt(desc.rid, rate)
            yield slot, Signal(
                t.width, t.height, rate, False, int(t.pixel_clock_khz), t.h_total, t.v_total, rate, t.sync,
            ), desc.rid


def video_format_companion(signal: Signal) -> Signal | None:
    """CTA-861-I §7.5.19.1 declares both rates regardless of the preference bit."""
    if signal.rate not in _FRACTIONAL:
        return None
    # OVT scales the clock itself by 1000/1001, with no whole-kHz truncation.
    rate = signal.rate * 1000 / 1001
    clock = signal.pixel_clock_khz * Fraction(1000, 1001)
    return replace(signal, hz=rate, nominal_hz=rate, pixel_clock_khz=clock)


def supports_video_reference(payload: bytes, reference: int) -> bool:
    """SVR 161–175 indexes a rate of the first descriptor of the first VFDB only."""
    return (
        type(reference) is int and 161 <= reference <= 175
        and _RATES[reference - 161] in decode_video_formats(payload).descriptors[0].rates
    )


def resolve_video_reference(payload: bytes, reference: int) -> OptimizedTiming:
    if not supports_video_reference(payload, reference):
        raise ValueError(f"Short video reference {reference} has no corresponding VFD rate")
    block = decode_video_formats(payload)
    rate = _RATES[reference - 161]
    return calculate_ovt(block.descriptors[0].rid, rate, fractional=block.prefer_fractional and rate in _FRACTIONAL)


def _encode_descriptor(item: dict[str, int | list[int]]) -> bytes:
    if not isinstance(item, dict) or item.keys() != {"rid", "rates"}:
        raise ValueError("Each Video Format Descriptor requires rid and rates")
    rid, rates = item["rid"], item["rates"]
    if type(rid) is not int or not isinstance(rates, (list, tuple)) or not rates:
        raise ValueError("Expected an integer RID and a nonempty list of nominal frame rates")
    for rate in rates:
        _check_rate(rid, rate)
    if len(set(rates)) != len(rates):
        raise ValueError("A Video Format Descriptor cannot encode repeated rates")
    first = rid | (64 if 24 in rates else 0)
    second = 64 if 144 in rates else 0
    third = int(48 in rates)
    factors50 = sum(1 << i for i, rate in enumerate(_BASE_50) if rate in rates)
    factors60 = sum(1 << i for i, rate in enumerate(_BASE_60) if rate in rates)
    if factors50 and factors60 and factors50 != factors60:
        raise ValueError("50 and 60 Hz families share factor bits. Use separate descriptors for independent factors")
    if factors50:
        first |= 128
    if factors60:
        second |= 128
    second |= factors50 | factors60
    if third:
        return bytes([first, second, third])
    return bytes([first]) if second == 0x83 else bytes([first, second])


def _first_descriptor(edid: EdidData) -> VideoFormatDescriptor | None:
    from .layout import collections

    for group in collections(edid):
        for record in group:
            if record.tag == 6:
                return decode_video_formats(record.payload).descriptors[0]
    return None


def encode_video_formats(
    existing: bytes | None, formats: list[dict[str, int | list[int]]], *,
    ycbcr420: bool | None = None, prefer_fractional: bool | None = None,
    descriptor_size: int | None = None,
) -> bytes | None:
    """Encode one direct or DisplayID-embedded CTA Video Format payload."""
    if not isinstance(formats, (list, tuple)) or len(formats) > 30:
        raise ValueError("Expected a list of at most 30 Video Format Descriptors")
    if descriptor_size is not None and (type(descriptor_size) is not int or not 1 <= descriptor_size <= 4):
        raise ValueError("descriptor_size must be an integer from 1 through 4")
    for name, flag in (("ycbcr420", ycbcr420), ("prefer_fractional", prefer_fractional)):
        if flag is not None and type(flag) is not bool:
            raise ValueError(f"{name} must be a boolean")
    original = decode_video_formats(existing) if existing is not None else None
    payload: bytes | None = None
    if formats:
        items = [_encode_descriptor(item) for item in formats]
        minimum = max(map(len, items))
        size = descriptor_size or max(minimum, original.descriptor_size if original else 1)
        if size < minimum:
            raise ValueError(f"Selected rates require descriptor_size >= {minimum}")
        used = 1 + len(items) * size
        if used > 31:
            raise ValueError(
                f"Video Format Data Block exceeds the 31-byte CTA payload limit: "
                f"need {used} bytes, limit 31 bytes ({used - 31} bytes over). "
                "Remove descriptors or use a smaller descriptor_size."
            )
        if ycbcr420 is None:
            ycbcr420 = original.ycbcr420 if original else False
        if prefer_fractional is None:
            prefer_fractional = original.prefer_fractional if original else False
        flags = (int(ycbcr420) << 7) | (int(prefer_fractional) << 6) | (size - 1)
        wires = []
        for i, data in enumerate(items):
            # A short descriptor has implicit defaults when expanded.
            raw = (data + b"\x83" if len(data) == 1 and size > 1 else data).ljust(size, b"\0")
            # Keep the original representation for unchanged descriptors, even
            # when some rate factor bits are unused in that descriptor.
            if (existing and original and original.descriptor_size == size and i < len(original.descriptors)
                    and _descriptor(raw, original.prefer_fractional) == original.descriptors[i]):
                raw = existing[1 + i * size:1 + (i + 1) * size]
            wires.append(raw)
        payload = bytes([flags]) + b"".join(wires)
        decode_video_formats(payload)
    elif any(value is not None for value in (descriptor_size, ycbcr420, prefer_fractional)):
        raise ValueError("Cannot set video format flags when removing a Video Format Data Block")

    return payload


def cap_video_formats(
    payload: bytes, max_hz: int, *, references: frozenset[int] = frozenset(),
) -> bytes | None:
    """Split shared multipliers without losing references to surviving rates."""
    block = decode_video_formats(payload)
    if all(rate <= max_hz for desc in block.descriptors for rate in desc.rates):
        return payload
    formats: list[dict[str, int | list[int]]] = []
    for slot, desc in enumerate(block.descriptors):
        rates = [r for r in desc.rates if r <= max_hz]
        if not rates:
            continue
        fifty = {n for n, rate in enumerate(_BASE_50) if rate in rates}
        sixty = {n for n, rate in enumerate(_BASE_60) if rate in rates}
        if fifty and sixty and fifty != sixty:
            # SVRs 161–175 can point only into the first descriptor (CTA-861-I §7.5.12).
            # A cap can trim a 60-family multiplier while its 50-family peer still fits.
            # Keep the usual split unless a surviving reference needs a 60-family rate.
            needed = {_RATES[ref - 161] for ref in references}.intersection(rates) if slot == 0 else set()
            tail = set(_BASE_60)
            if linked := needed & tail:
                tail = {_BASE_50[n] for n in fifty - sixty}
                if conflict := needed & tail:
                    raise ValueError(
                        f"RID {desc.rid} references to {min(linked)} Hz and {min(conflict)} Hz cannot share "
                        f"the first Video Format Descriptor under a {max_hz} Hz cap. "
                        "Edit the video preference or native resolution references first."
                    )
            formats.append({"rid": desc.rid, "rates": [r for r in rates if r not in tail]})
            rates = [r for r in rates if r in tail]
        formats.append({"rid": desc.rid, "rates": rates})
    return encode_video_formats(payload, formats)


def set_video_formats(
    edid: EdidData, formats: list[dict[str, int | list[int]]], *,
    ycbcr420: bool | None = None, prefer_fractional: bool | None = None,
    descriptor_size: int | None = None, record_index: int | None = None,
) -> EdidData:
    """Create or replace a VFDB with ordered {rid, rates} descriptors. An empty list removes it.

    Use nominal integer rates. A rate such as 60 advertises both 60 and 60/1.001.
    A single descriptor shares multiplier bits between the 50 and 60 Hz families.
    Repeating a RID in two descriptors permits independent factors.
    """
    from .modifier._cta_records import find_record, write_record

    match = find_record(edid, 6, record_index=record_index)
    payload = encode_video_formats(
        match[1].payload if match else None, formats, ycbcr420=ycbcr420,
        prefer_fractional=prefer_fractional, descriptor_size=descriptor_size,
    )
    result = write_record(edid, match[0] if match else None, 6, payload)
    if result is edid:
        return result
    first, updated = _first_descriptor(edid), _first_descriptor(result)
    if first and (not updated or first.rid != updated.rid or set(first.rates).difference(updated.rates)):
        from .modifier.cta import remap_vfd_references

        return remap_vfd_references(result, drop_all=updated is None or first.rid != updated.rid)
    return result
