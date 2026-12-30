"""DisplayID interface features, timing ranges and Adaptive-Sync records."""

from __future__ import annotations

import re
from dataclasses import replace

from ..parser.displayid import _COLOR_SPACES, _EOTF_NAMES, _RGB_DEPTHS, _YCC_DEPTHS
from ..parser.models import EdidData
from ._common import format_choices
from ._displayid_section import _bool, _flag, _integer, _reject, _required, _scaled, _Section

# DisplayID 1.x stores the same three signal bits at different payload offsets.
_SIGNAL_BYTE = {1: 9, 11: 8}  # LVDS, proprietary digital


def _version(name: str, value: str) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,2}\.[0-9]{1,2}", value):
        raise ValueError(f"{name} must be formatted as major.minor such as 1.4 (each 0–15; got {value!r})")
    major, minor = map(int, value.split("."))
    return (_integer(name, major, 0, 15) << 4) | _integer(name, minor, 0, 15)


def _distinct(name: str, values: list[int]) -> None:
    if not isinstance(values, (list, tuple)) or not all(type(n) is int for n in values):
        raise ValueError(f"{name} must contain integers")
    if len(values) != len(set(values)):
        raise ValueError(f"{name} must contain distinct values")


def _depth_mask(name: str, values: list[int], allowed: tuple[int, ...], original: int) -> int:
    _distinct(name, values)
    invalid = [v for v in values if v not in allowed]
    if invalid:
        raise ValueError(
            f"{name} depths ({format_choices(invalid)}) must be selected from {format_choices(allowed)} bpc"
        )
    reserved = original & ~((1 << len(allowed)) - 1)
    return reserved | sum(1 << allowed.index(n) for n in values)


def set_displayid_interface(
    edid: EdidData, *, rgb: list[int] | None = None, ycbcr444: list[int] | None = None,
    ycbcr422: list[int] | None = None, ycbcr420: list[int] | None = None, minimum_420_khz: int | None = None,
    audio_flags: int | None = None, color_eotf_flags: int | None = None, color_combinations: list[int] | None = None,
    interface_code: int | None = None, links: int | None = None, interface_version: str | None = None,
    protection: int | None = None, protection_version: str | None = None, spread: int | None = None,
    spread_percent: float | None = None, lvds_flags: int | None = None, signal_flags: int | None = None,
    record_index: int | None = None, create: bool = False,
) -> EdidData:
    """Edit 1.x display interface data or 2.x interface features by physical record.

    For analog interface_code 0 the links nibble is the analog connector subtype.
    Supply links when switching between analog and digital. LVDS and proprietary
    digital share signal_flags. Newly enabled flags otherwise default to zero.
    Enabling protection or spread requires protection_version or spread_percent,
    respectively, even if the disabled record still contains an old value.
    Depth arguments list bits per component. Additional color combinations are
    one byte each, with color space in the high nibble and EOTF in the low.
    """
    section = _Section(edid)
    v2 = section.v2
    row, added = section.select(0x26 if v2 else 0x0F, record_index, create, 9 if v2 else 10)
    data = bytearray(section.records[row].payload)
    for offset, (name, values) in enumerate((("rgb", rgb), ("ycbcr444", ycbcr444), ("ycbcr422", ycbcr422))):
        if values is not None:
            pos = offset if v2 else offset + 2
            data[pos] = _depth_mask(name, values, _YCC_DEPTHS if offset == 2 else _RGB_DEPTHS, data[pos])
    if v2:
        _reject("DisplayID 2.x", interface_code=interface_code, links=links, interface_version=interface_version,
                protection=protection, protection_version=protection_version, spread=spread,
                spread_percent=spread_percent, lvds_flags=lvds_flags, signal_flags=signal_flags)
        if ycbcr420 is not None:
            data[3] = _depth_mask("ycbcr420", ycbcr420, _YCC_DEPTHS, data[3])
        if minimum_420_khz is not None:
            _integer("minimum_420_khz", minimum_420_khz, 0, 74250 * 255)
            if minimum_420_khz % 74250:
                nearest = round(minimum_420_khz / 74250) * 74250
                raise ValueError(
                    f"minimum_420_khz ({minimum_420_khz} kHz) must be a multiple of 74250 kHz "
                    f"(74.25 MHz steps; nearest valid value: {nearest} kHz)"
                )
            data[4] = minimum_420_khz // 74250
        if (minimum_420_khz is not None or ycbcr420 is not None) and data[4] and not data[3] & 31:
            raise ValueError("A YCbCr 4:2:0 minimum pixel rate requires at least one YCbCr 4:2:0 bit depth")
        if audio_flags is not None:
            if _integer("audio_flags", audio_flags) & 31:
                raise ValueError(
                    f"audio_flags (0x{audio_flags:02X}) may only use bit 7 (32 kHz / 0x80), "
                    "bit 6 (44.1 kHz / 0x40), and bit 5 (48 kHz / 0x20); lower 5 bits must be zero"
                )
            data[5] = (data[5] & 31) | audio_flags
        if color_eotf_flags is not None:
            data[6] = (data[6] & 128) | _integer("color_eotf_flags", color_eotf_flags, 0, 127)
        if color_combinations is not None:
            _distinct("color_combinations", color_combinations)
            if len(color_combinations) > 7 or any(code < 0 or code >> 4 > 7 or code & 15 > 10
                                                  for code in color_combinations):
                spaces = format_choices(f"{i}={name}" for i, name in enumerate(_COLOR_SPACES))
                eotfs = format_choices(f"{i}={name}" for i, name in enumerate(_EOTF_NAMES))
                raise ValueError(
                    f"Provide up to 7 color/EOTF combinations (got {len(color_combinations)}). "
                    f"High nibble color space: {spaces}. Low nibble EOTF: {eotfs}."
                )
            data[8] = len(color_combinations)
            data[9:] = bytes(color_combinations)
        if added and not any(data):
            raise ValueError("A new DisplayID interface must specify its capabilities")
    else:
        _reject("DisplayID 1.x", ycbcr420=ycbcr420, minimum_420_khz=minimum_420_khz,
                audio_flags=audio_flags, color_eotf_flags=color_eotf_flags, color_combinations=color_combinations)
        if added:
            _required(interface_code=interface_code, links=links, interface_version=interface_version)
        previous = data[0] >> 4
        if interface_code is not None:
            data[0] = (data[0] & 15) | (_integer("interface_code", interface_code, 0, 11) << 4)
        code = data[0] >> 4
        if code != previous:
            if links is None and (not previous or not code):
                raise ValueError("Supply links when switching between analog and digital interfaces")
            if code in _SIGNAL_BYTE and signal_flags is None:
                signal_flags = data[_SIGNAL_BYTE[previous]] & 7 if previous in _SIGNAL_BYTE else 0
            if code == 1 and lvds_flags is None:
                lvds_flags = 0
        if links is not None:
            data[0] = (data[0] & 240) | _integer("links", links, 0, 15 if code else 2)
        if not code and data[0] > 2:
            raise ValueError("Analog display interface subtype must be 0, 1 or 2")
        if interface_version is not None:
            data[1] = _version("interface_version", interface_version)
        if protection is not None:
            _integer("protection", protection, 0, 3)
            if (
                protection
                and not 1 <= data[5] & 15 <= 3
                and protection_version is None
                and not 0 < data[6] < 0xFF
            ):
                raise ValueError(
                    f"Supply protection_version (formatted like '1.4') when enabling content protection "
                    f"(stored byte 0x{data[6]:02X} is unset or invalid)"
                )
            data[5] = (data[5] & 240) | protection
        if protection_version is not None:
            if not 1 <= data[5] & 15 <= 3:
                raise ValueError("protection_version requires an active content protection scheme (1–3)")
            data[6] = _version("protection_version", protection_version)
        if spread is not None:
            _integer("spread", spread, 0, 2)
            if (
                spread
                and data[7] >> 6 not in (1, 2)
                and spread_percent is None
                and ((data[7] & 0x30) != 0 or (data[7] & 0x0F) == 0)
            ):
                raise ValueError(
                    f"Supply spread_percent (0.1–1.5 in steps of 0.1) when enabling spread spectrum "
                    f"(stored byte 0x{data[7]:02X} is unset or has reserved bits set)"
                )
            data[7] = (data[7] & 63) | (spread << 6)
        if spread_percent is not None:
            if data[7] >> 6 not in (1, 2):
                raise ValueError("spread_percent requires down spread or center spread")
            data[7] = (data[7] & 240) | _scaled("spread_percent", spread_percent, 10, 0, 15)
        if lvds_flags is not None:
            if code != 1:
                raise ValueError("lvds_flags require LVDS")
            data[8] = (data[8] & 224) | _integer("lvds_flags", lvds_flags, 0, 31)
        if signal_flags is not None:
            if code not in _SIGNAL_BYTE:
                raise ValueError("signal_flags require LVDS or a proprietary digital interface")
            pos = _SIGNAL_BYTE[code]
            data[pos] = (data[pos] & 248) | _integer("signal_flags", signal_flags, 0, 7)
    return section.update(row, data)


def set_displayid_range(
    edid: EdidData, *, min_clock_khz: int | None = None, max_clock_khz: int | None = None,
    min_hz: int | None = None, max_hz: int | None = None, min_h_khz: int | None = None,
    max_h_khz: int | None = None, min_h_blank: int | None = None, min_v_blank: int | None = None,
    interlaced: bool | None = None, cvt: bool | None = None, cvt_rb: bool | None = None,
    discrete: bool | None = None, seamless: bool | None = None, record_index: int | None = None,
    create: bool = False,
) -> EdidData:
    """Edit a 1.x timing range or a 2.x dynamic video timing range."""
    section = _Section(edid)
    v2 = section.v2
    row, added = section.select(0x25 if v2 else 9, record_index, create, 9 if v2 else 15)
    record = section.records[row]
    data = bytearray(record.payload)
    if added:
        _required(min_clock_khz=min_clock_khz, max_clock_khz=max_clock_khz, min_hz=min_hz, max_hz=max_hz)
    clock_step = 1 if v2 else 10
    for pos, name, value in ((0, "min_clock_khz", min_clock_khz), (3, "max_clock_khz", max_clock_khz)):
        if value is not None:
            _integer(name, value, clock_step, (1 << 24) * clock_step)
            if value % clock_step:
                raise ValueError(f"{name} ({value} kHz) must use 10 kHz steps in DisplayID 1.x")
            data[pos:pos + 3] = (value // clock_step - 1).to_bytes(3, "little")
    if min_hz is not None:
        data[6 if v2 else 10] = _integer("min_hz", min_hz, 0 if v2 else 1, 255)
    if v2:
        _reject("DisplayID 2.x", min_h_khz=min_h_khz, max_h_khz=max_h_khz, min_h_blank=min_h_blank,
                min_v_blank=min_v_blank, interlaced=interlaced, cvt=cvt, cvt_rb=cvt_rb, discrete=discrete)
        if max_hz is not None:
            data[7] = _integer("max_hz", max_hz, 0, 1023) & 255
            if max_hz > 255 or record.revision == 1:
                section.records[row] = replace(record, revision=1)
                data[8] = (data[8] & 252) | (max_hz >> 8)
        _flag(data, 8, seamless, 128, "seamless")
    else:
        _reject("DisplayID 1.x", seamless=seamless)
        if added:
            _required(min_h_khz=min_h_khz, max_h_khz=max_h_khz, min_h_blank=min_h_blank, min_v_blank=min_v_blank)
        if max_hz is not None:
            data[11] = _integer("max_hz", max_hz, 1, 255)
        if min_h_khz is not None:
            data[6] = _integer("min_h_khz", min_h_khz, 1, 255)
        if max_h_khz is not None:
            data[7] = _integer("max_h_khz", max_h_khz, 1, 255)
        if min_h_blank is not None:
            data[8:10] = _integer("min_h_blank", min_h_blank, 0, 65535).to_bytes(2, "little")
        if min_v_blank is not None:
            data[12:14] = _integer("min_v_blank", min_v_blank, 0, 65535).to_bytes(2, "little")
        _flag(data, 14, interlaced, 128, "interlaced")
        _flag(data, 14, cvt, 64, "cvt")
        _flag(data, 14, cvt_rb, 32, "cvt_rb")
        _flag(data, 14, discrete, 16, "discrete")
    return section.update(row, data)


def _adaptive_descriptor(original: bytes, data: bytearray, minimum: int | None, maximum: int | None) -> bytes:
    """DisplayID 2.1a Table 4-52 permits zero as a base minimum code."""
    if minimum is not None:
        data[2] = _integer("min_hz", minimum, 0, 255)
    if maximum is not None:
        code = _integer("max_hz", maximum, 1, 1024) - 1
        data[3] = code & 255
        data[4] = (data[4] & 0xFC) | (code >> 8)
    if data != original:
        data[0] &= 0x3F
        data[4] &= 3
    return bytes(data)


def _sync_paired_rb3_timing(
    result: EdidData, target_max_hz: int, old_max_hz: int | None, band_row: int, band_index: int,
) -> EdidData:
    """Add or update a CVT-RB3 Type X timing matching target_max_hz."""
    from ._displayid_formula import set_displayid_formula

    block = result.displayid
    if block is None:
        return result
    rb3_timings = [
        t for t in block.enumerated_timings
        if t.timing_type == "Type X" and t.method == "cvt-rb3"
    ]
    if any(t.nominal_hz == target_max_hz for t in rb3_timings):
        return result
    other_maxima = {
        b.max_hz for b in block.adaptive_sync
        if not (b.record_index == band_row and b.slot == band_index)
    }
    if old_max_hz is not None and old_max_hz not in other_maxima:
        replaceable = [t for t in rb3_timings if t.nominal_hz == old_max_hz]
        if len(replaceable) == 1:
            match = replaceable[0]
            return set_displayid_formula(
                result, 10, match.slot, refresh_hz=target_max_hz, record_index=match.record_index,
            )
    ref_width: int | None = None
    ref_height: int | None = None
    type_x_records = [i for i, r in enumerate(block.data_blocks) if r.tag == 0x2A]
    if rb3_timings:
        ref_width, ref_height = rb3_timings[0].h_active, rb3_timings[0].v_active
    elif block.enumerated_timings:
        for t in block.enumerated_timings:
            if t.timing_type == "Type X":
                ref_width, ref_height = t.h_active, t.v_active
                break
    if ref_width is None and block.timings:
        ref_width, ref_height = block.timings[0].h_active, block.timings[0].v_active
    if ref_width is None and result.base.detailed_timings:
        base_t = result.base.detailed_timings[0]
        ref_width, ref_height = base_t.h_active, base_t.frame_v_active
    if ref_width is None or ref_height is None:
        raise ValueError(
            f"Cannot create paired CVT-RB3 Type X timing for {target_max_hz} Hz: "
            "no existing timing found to determine width and height."
        )
    if ref_width % 8:
        raise ValueError(
            f"Cannot create paired CVT-RB3 Type X timing for {target_max_hz} Hz: "
            f"reference width {ref_width} px is not a multiple of 8 pixels."
        )
    if type_x_records:
        rec_idx = type_x_records[0]
        slot_count = sum(1 for t in block.enumerated_timings if t.record_index == rec_idx)
        return set_displayid_formula(
            result, 10, slot_count, h_active=ref_width, v_active=ref_height,
            refresh_hz=target_max_hz, method="cvt-rb3", record_index=rec_idx, create=True,
        )
    return set_displayid_formula(
        result, 10, 0, h_active=ref_width, v_active=ref_height,
        refresh_hz=target_max_hz, method="cvt-rb3", create=True,
    )


def set_displayid_adaptive_sync(
    edid: EdidData, index: int, *, min_hz: int | None = None, max_hz: int | None = None,
    native: bool | None = None, seamless: bool | None = None, adaptive_vtotal: bool | None = None,
    increase_ms: float | None = None, decrease_ms: float | None = None,
    increase_no_jitter: bool | None = None, decrease_no_jitter: bool | None = None,
    record_index: int | None = None, create: bool = False, sync_rb3_timing: bool = False,
) -> EdidData:
    """Change one Adaptive-Sync mode, or insert one at the selected local index.

    With sync_rb3_timing=True, add or update a paired CVT-RB3 Type X timing
    matching the resulting max_hz so export validation passes in one step.
    """
    _bool("sync_rb3_timing", sync_rb3_timing)
    section = _Section(edid)
    row, items = section.descriptors(0x2B, record_index, index, create)
    old_max_hz: int | None = None
    if create:
        _required(min_hz=min_hz, max_hz=max_hz)
        # DisplayID 2.1a Table 4-51 reserves every longer stride. We can
        # retain an existing tail, but cannot invent the contents of a new one.
        if section.records[row].revision:
            raise ValueError("Cannot create an extended Adaptive-Sync descriptor with unknown trailing bytes")
        data = bytearray(6)
        data[0] = 16  # Do not claim seamless transitions unless requested.
    else:
        data = bytearray(items[index])
        old_max_hz = data[3] + 1 + ((data[4] & 3) << 8)
    _flag(data, 0, native, 1, "native")
    _flag(data, 0, increase_no_jitter, 2, "increase_no_jitter")
    _flag(data, 0, adaptive_vtotal, 4, "adaptive_vtotal")
    if seamless is not None:
        _flag(data, 0, not _bool("seamless", seamless), 16, "no seamless transition")
    _flag(data, 0, decrease_no_jitter, 32, "decrease_no_jitter")
    for pos, name, value in ((1, "increase_ms", increase_ms), (5, "decrease_ms", decrease_ms)):
        if value is not None:
            data[pos] = _scaled(name, value, 4, 0, 255)
    items[index] = _adaptive_descriptor(items[index], data, min_hz, max_hz)
    target_max_hz = items[index][3] + 1 + ((items[index][4] & 3) << 8)
    result = section.write_descriptors(row, items)
    if sync_rb3_timing:
        return _sync_paired_rb3_timing(result, target_max_hz, old_max_hz, row, index)
    return result
