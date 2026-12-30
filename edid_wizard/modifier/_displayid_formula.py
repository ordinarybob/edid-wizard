"""Formula-based DisplayID timings, including Type X transported by CTA."""

from __future__ import annotations

from ..parser.models import EdidData
from ..signals import displayid_aspect_code, displayid_signals
from ._common import format_choices
from ._descriptors import integer
from ._displayid_section import _flag, _reject, _required, _Section

_FORMULAS = ("cvt", "cvt-rb", "cvt-rb2", "cvt-rb3")
_TAGS = {3: 5, 5: 0x11, 9: 0x24, 10: 0x2A}
_RB3_VBLANK_CTA = "460–705 µs in steps of 35 µs (460, 495, 530, 565, 600, 635, 670, 705)"
_RB3_VBLANK_FULL = "300–440 µs in steps of 20 µs or 460–705 µs in steps of 35 µs"


def _rb3(h_blank: int, min_vblank_us: int, cta: bool) -> tuple[int, int, int]:
    """Inverse of the RB3 blanking codes, including the two negative horizontal deltas."""
    schedule = _RB3_VBLANK_CTA if cta else _RB3_VBLANK_FULL
    if type(h_blank) is not int or not 80 <= h_blank <= 200 or h_blank % 8:
        raise ValueError(
            f"CVT-RB3 horizontal blanking ({h_blank}) must be 80–200 pixels in steps of 8 pixels"
        )
    low_vblank = 460 if cta else 300
    if type(min_vblank_us) is not int or not low_vblank <= min_vblank_us <= 705:
        raise ValueError(
            f"CVT-RB3 minimum vertical blanking ({min_vblank_us} µs) is outside the valid schedule: {schedule}"
        )
    alternate = min_vblank_us < 460
    base, step = (300, 20) if alternate else (460, 35)
    duration, remainder = divmod(min_vblank_us - base, step)
    if remainder or duration > 7:
        raise ValueError(
            f"CVT-RB3 minimum vertical blanking ({min_vblank_us} µs) is not on the valid schedule: {schedule}"
        )
    high = h_blank >= 144
    delta = (h_blank - (160 if high else 80)) // 8
    if delta < 0:
        delta = 5 - delta
    return 16 if high else 0, (delta << 2) | (duration << 5), int(alternate)


def _dimensions(
    data: bytearray, offset: int, width: int | None, height: int | None, refresh_hz: int | None, *, wide: bool,
) -> None:
    for pos, name, value in ((offset, "width", width), (offset + 2, "height", height)):
        if value is not None:
            data[pos:pos + 2] = (integer(name, value, 1, 65536) - 1).to_bytes(2, "little")
    if refresh_hz is not None:
        rate = integer("refresh_hz", refresh_hz, 1, 1024 if wide else 256) - 1
        data[offset + 4] = rate & 255
        if wide:
            data[offset + 5] = (data[offset + 5] & 252) | (rate >> 8)


def _check_width(data: bytearray) -> None:
    # Only RB2 preserves arbitrary widths. Never author a Type IX or X
    # descriptor whose active width would shrink when the formula runs.
    if (data[0] & 7) in (0, 1, 3) and (data[1] + 1) % 8:
        raise ValueError("CVT, CVT-RB and CVT-RB3 require horizontal active pixels in multiples of 8")


def _stereo(data: bytearray, stereo: int | None) -> None:
    if stereo is not None:
        data[0] = (data[0] & ~0x60) | (integer("stereo", stereo, 0, 2) << 5)
    if data[0] & 0x60 == 0x60:
        raise ValueError("Reserved DisplayID stereo code 3 (allowed: 0 none, 1 field-sequential, 2 3D supported)")


def type10_descriptor(
    raw: bytes, *, width: int | None, height: int | None, refresh_hz: int | None,
    method: str | None, h_blank: int | None, min_vblank_us: int | None,
    early_vsync: bool | None, video_optimized: bool | None, ycbcr420: bool | None, stereo: int | None, cta: bool,
) -> bytes:
    """Update a single Type X descriptor without narrowing its physical stride."""
    valid_sizes = (6, 7) if cta else (6, 7, 8)
    if len(raw) not in valid_sizes:
        allowed = format_choices(valid_sizes)
        raise ValueError(
            f"Invalid Type X timing size: got {len(raw)} bytes "
            f"(expected {allowed} bytes for {'CTA' if cta else 'DisplayID'})"
        )
    data = bytearray(raw.ljust(8, b"\0"))
    old = data[0] & 7
    if method is not None and method not in _FORMULAS:
        raise ValueError(f"Type X formula must be one of {format_choices(_FORMULAS)} (got {method!r})")
    formula = old if method is None else _FORMULAS.index(method)
    if old >= len(_FORMULAS) or data[7] & 254:
        raise ValueError("Reserved Type X formula or unsupported flags")
    if formula != old:
        # These bits change meaning between formulae. Only the rate bits stay in byte 6.
        data[0] = (data[0] & 0xE0) | formula
        data[6] &= 3
        data[7] = 0
    _flag(data, 0, ycbcr420, 128, "ycbcr420")
    _stereo(data, stereo)
    if formula == 3:
        _flag(data, 0, early_vsync, 8, "early_vsync")
        if h_blank is not None:
            high, bits, _ = _rb3(h_blank, 460, cta)
            data[0] = (data[0] & ~16) | high
            data[6] = (data[6] & ~28) | bits
        if min_vblank_us is not None:
            _, bits, data[7] = _rb3(80, min_vblank_us, cta)
            data[6] = (data[6] & 31) | bits
    elif h_blank is not None or early_vsync is not None:
        raise ValueError("Explicit horizontal blanking and early vertical sync require cvt-rb3")
    elif min_vblank_us is not None:
        if formula != 2 or cta:
            raise ValueError("Explicit vertical blanking requires cvt-rb3 or native DisplayID Type X cvt-rb2")
        if integer("min_vblank_us", min_vblank_us, 300, 460) not in (300, 460):
            raise ValueError("DisplayID Type X CVT-RB2 requires 300 or 460 us")
        data[7] = int(min_vblank_us == 300)
    if formula == 2:
        _flag(data, 0, video_optimized, 16, "alternate_rate")
    elif video_optimized is not None:
        raise ValueError("Fractional refresh support in a Type X descriptor requires cvt-rb2")
    _dimensions(data, 1, width, height, refresh_hz, wide=True)
    _check_width(data)
    size = max(len(raw), 8 if data[7] else 7 if data[6] else 6)
    return bytes(data[:size])


def _type3(
    raw: bytes, width: int | None, height: int | None, refresh_hz: int | None,
    method: str | None, aspect_code: int | None, preferred: bool | None, interlaced: bool | None,
) -> bytes:
    data = bytearray(raw or bytes(3))
    if width is not None:
        if integer("h_active", width, 8, 2048) % 8:
            raise ValueError("Type III horizontal active must be a multiple of 8 pixels")
        data[1] = width // 8 - 1
    if refresh_hz is not None:
        data[2] = (data[2] & 128) | (integer("refresh_hz", refresh_hz, 1, 128) - 1)
    _flag(data, 2, interlaced, 128, "interlaced")
    _flag(data, 0, preferred, 128, "preferred")
    if method is not None:
        if method not in _FORMULAS[:2]:
            raise ValueError("DisplayID Type III supports cvt or cvt-rb")
        data[0] = (data[0] & 0x8F) | (_FORMULAS.index(method) << 4)
    if height is not None:
        integer("v_active", height, 1, 2048)
        if aspect_code is None:
            aspect_code = displayid_aspect_code((data[1] + 1) * 8, height)
    if aspect_code is not None:
        data[0] = (data[0] & 0xF0) | integer("aspect_code", aspect_code, 0, 7)
    elif not raw:
        raise ValueError("New Type III timings require aspect_code or v_active")
    result = bytes(data)
    if height is not None:
        _, signal, _ = next(displayid_signals(5, 1, result))
        if signal.height != height:
            actual_w = (data[1] + 1) * 8
            raise ValueError(
                f"Type III height ({height} px) does not match the width ({actual_w} px) "
                f"and aspect code {data[0] & 15} (computed height: {signal.height} px)"
            )
    return result


def set_displayid_formula(
    edid: EdidData, timing_type: int, index: int, *, h_active: int | None = None,
    v_active: int | None = None, refresh_hz: int | None = None, method: str | None = None,
    aspect_code: int | None = None, preferred: bool | None = None, interlaced: bool | None = None,
    stereo: int | None = None, alternate_rate: bool | None = None, ycbcr420: bool | None = None,
    h_blank: int | None = None, min_vblank_us: int | None = None, early_vsync: bool | None = None,
    record_index: int | None = None, create: bool = False,
) -> EdidData:
    """Edit a Type III, V, IX or X formula, or insert a descriptor at a local index.

    New Type III defaults to CVT, Type V and IX to CVT-RB2, and Type X to CVT-RB3.
    When switching the formula on an existing Type X descriptor, leftover options
    that do not apply to the new formula are ignored.
    """
    if type(timing_type) is not int or timing_type not in _TAGS:
        raise ValueError(f"Formula timing type must be 3, 5, 9, or 10 (got {timing_type!r})")
    tag = _TAGS[timing_type]
    section = _Section(edid)
    row, items = section.descriptors(tag, record_index, index, create)
    if create:
        _required(h_active=h_active, refresh_hz=refresh_hz)
        if timing_type != 3:
            _required(v_active=v_active)
    raw = items[index]
    if timing_type != 3:
        _reject("this timing format", aspect_code=aspect_code, interlaced=interlaced)
    if timing_type != 10:
        _reject("this timing format", ycbcr420=ycbcr420, h_blank=h_blank, min_vblank_us=min_vblank_us,
                early_vsync=early_vsync)
    if timing_type in (9, 10):
        _reject("DisplayID 2.x formula timings", preferred=preferred)
    if timing_type == 3:
        _reject("Type III", stereo=stereo, alternate_rate=alternate_rate)
        items[index] = _type3(raw, h_active, v_active, refresh_hz, method, aspect_code, preferred, interlaced)
    elif timing_type == 10:
        if raw and method in _FORMULAS and _FORMULAS.index(method) != (raw[0] & 7):
            # Ignore irrelevant leftover kwargs when switching formula on an existing descriptor.
            if method != "cvt-rb3":
                h_blank = None
                early_vsync = None
            if method not in ("cvt-rb3", "cvt-rb2"):
                min_vblank_us = None
            if method != "cvt-rb2":
                alternate_rate = None
        items[index] = type10_descriptor(
            raw or b"\x03" + bytes(5), width=h_active, height=v_active, refresh_hz=refresh_hz, method=method,
            h_blank=h_blank, min_vblank_us=min_vblank_us, early_vsync=early_vsync,
            video_optimized=alternate_rate, ycbcr420=ycbcr420, stereo=stereo, cta=False,
        )
    else:
        if timing_type == 5:
            if method is not None and method != "cvt-rb2":
                raise ValueError(f"Type V only supports standard cvt-rb2 (got {method!r})")
            data = bytearray(raw or bytes(7))
            _flag(data, 0, preferred, 128, "preferred")
        else:
            data = bytearray(raw or b"\x02" + bytes(5))
            if method is not None:
                if method not in _FORMULAS[:3]:
                    raise ValueError(
                        f"Type IX requires one of {format_choices(_FORMULAS[:3])} (got {method!r})"
                    )
                data[0] = (data[0] & 248) | _FORMULAS.index(method)
        _stereo(data, stereo)
        _flag(data, 0, alternate_rate, 16, "alternate_rate")
        _dimensions(data, 2 if timing_type == 5 else 1, h_active, v_active, refresh_hz, wide=False)
        if timing_type == 9:
            _check_width(data)
        items[index] = bytes(data)
    return section.write_descriptors(row, items)
