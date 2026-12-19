"""Revision-aware base block and short timing edits.

Wire encodings follow VESA E-EDID A1 and A2 §§3.4–3.10, and VTB-EXT
Release A §§2.4–2.6. Timing setters replace only the named list.
"""

from __future__ import annotations

import math
from decimal import Decimal

from .._pnp_id_codec import encode_pnp_id
from ..layout import checksum_block
from ..modes import ESTABLISHED_III
from ..parser._common import ESTABLISHED_TIMINGS, SRGB_CHROMATICITY
from ..parser.base import (
    CVT_ASPECTS,
    CVT_RATES,
    parse_cvt_timing,
    parse_range_limits,
    range_formula_issues,
    standard_aspects,
)
from ._common import EdidData, rebuild_base_edid
from ._descriptors import (
    DUMMY,
    base_slots,
    boolean,
    integer,
    is_padding,
    is_timing,
    matching_slots,
    replace_descriptors,
    vtb_index,
    write_slots,
    write_vtb,
)

_ASPECT_RATIO_TO_CODE = {ratio: code for code, ratio in enumerate(standard_aspects(4))}


def _commit(edid: EdidData, base: bytearray) -> EdidData:
    if base == edid.base.raw:
        return edid
    return rebuild_base_edid(edid, checksum_block(bytes(base)))


def _apply_bit(byte: int, mask: int, flag: bool | None) -> int:
    if flag is None:
        return byte
    return byte | mask if boolean("Feature flag", flag) else byte & ~mask


def _number(name: str, value: float, low: float, high: float) -> float:
    if type(value) not in (float, int) or not low <= value <= high or not math.isfinite(value):
        raise ValueError(f"{name} must be {low}-{high}, got {value!r}")
    return value


def _encode_manufacturer_id(manufacturer_id: str) -> tuple[int, int]:
    b0, b1 = encode_pnp_id(manufacturer_id)
    return b0, b1


def set_manufacturer_id(edid: EdidData, manufacturer_id: str) -> EdidData:
    if not isinstance(manufacturer_id, str) or len(manufacturer_id) != 3 or not all(
        "A" <= ch <= "Z" for ch in manufacturer_id
    ):
        raise ValueError("Manufacturer ID must be exactly 3 uppercase ASCII letters (A-Z)")
    base = bytearray(edid.base.raw)
    base[8:10] = encode_pnp_id(manufacturer_id)
    return _commit(edid, base)


def set_model_code(edid: EdidData, model_code: int) -> EdidData:
    base = bytearray(edid.base.raw)
    base[10:12] = integer("Model code", model_code, 0, 65535).to_bytes(2, "little")
    return _commit(edid, base)


def set_serial_number(edid: EdidData, serial: int) -> EdidData:
    base = bytearray(edid.base.raw)
    base[12:16] = integer("Serial number", serial, 0, 0xFFFFFFFF).to_bytes(4, "little")
    return _commit(edid, base)


def _set_text(edid: EdidData, tag: int, title: str, text: str, create: bool) -> EdidData:
    if not isinstance(text, str) or not 1 <= len(text) <= 13:
        raise ValueError(f"{title} must be 1-13 characters")
    if not all(32 <= ord(c) <= 126 for c in text):
        raise ValueError(f"{title} must contain only ASCII printable characters")
    slots = base_slots(edid.base.raw)
    matches = matching_slots(slots, tag)
    if not boolean("create", create) and not matches:
        raise ValueError(f"No {title.lower()} descriptor found")
    value = text.encode("ascii")
    if matches and slots[matches[0]][5:].split(b"\n", 1)[0].rstrip(b" \0") == value:
        return edid
    payload = value if len(value) == 13 else (value + b"\n").ljust(13, b" ")
    return replace_descriptors(edid, tag, [bytes([0, 0, 0, tag, 0]) + payload])


def set_monitor_name(edid: EdidData, name: str, *, create: bool = False) -> EdidData:
    return _set_text(edid, 0xFC, "Monitor name", name, create)


def set_monitor_serial(edid: EdidData, serial: str, *, create: bool = False) -> EdidData:
    """Edit the serial string independently of the numeric serial in bytes 12–15."""
    return _set_text(edid, 0xFF, "Monitor serial", serial, create)


def set_display_text(edid: EdidData, text: str, *, create: bool = False) -> EdidData:
    return _set_text(edid, 0xFE, "Display text", text, create)


def remove_display_descriptor(edid: EdidData, slot: int) -> EdidData:
    """Remove a display descriptor by physical slot. Use the timing API for DTDs."""
    slots = base_slots(edid.base.raw)
    row = slots[integer("slot", slot, 0, 3)]
    if is_timing(row) or is_padding(row):
        raise ValueError("Select a live display descriptor")
    tag = row[3]
    required = (edid.base.edid_revision == 3 and tag in (0xFC, 0xFD)) or (tag == 0xFD and edid.base.raw[24] & 1)
    if required and len(matching_slots(slots, tag, multiple=True)) == 1:
        raise ValueError("This EDID revision or feature requires the selected descriptor")
    slots[slot] = DUMMY
    return write_slots(edid, slots)


def set_display_range_limits(
    edid: EdidData,
    *,
    min_v_rate_hz: int | None = None,
    max_v_rate_hz: int | None = None,
    min_h_rate_khz: int | None = None,
    max_h_rate_khz: int | None = None,
    max_pixel_clock_mhz: float | None = None,
    create: bool = False,
    timing_support: int | None = None,
    formula_data: bytes | None = None,
) -> EdidData:
    """Use absolute rates and the actual pixel clock, including any CVT correction."""
    slots = base_slots(edid.base.raw)
    matches = matching_slots(slots, 0xFD)
    if not boolean("create", create) and not matches:
        raise ValueError("No display range limits descriptor found")
    revision = edid.base.edid_revision
    modern = revision == 4
    if matches:
        desc = bytearray(slots[matches[0]])
        old = parse_range_limits(bytes(desc), revision)
    else:
        desc = bytearray(b"\0\0\0\xfd" + bytes(6) + bytes([int(modern)]) + b"\n" + b" " * 6)
        old = None
    support = desc[10] if timing_support is None else integer("timing_support", timing_support, 0, 4)
    if support not in ((0, 1, 2, 4) if modern else (0, 2)):
        raise ValueError(f"Unsupported timing_support for EDID 1.{revision}")
    changed = support != desc[10]
    if formula_data is not None:
        if not isinstance(formula_data, bytes) or len(formula_data) != 7 or support not in (2, 4):
            raise ValueError("formula_data requires seven bytes for secondary GTF or CVT")
        issue = next(range_formula_issues(support, formula_data), None)
        if issue:
            raise ValueError(issue)
        if support == 4 and formula_data[1] & 0xFC:
            raise ValueError("Use max_pixel_clock_mhz to specify CVT clock precision")
        desc[11:] = formula_data
    elif changed:
        if support in (2, 4):
            raise ValueError("Supply formula_data when changing to secondary GTF or CVT")
        desc[11:] = b"\n" + b" " * 6
    desc[10] = support

    def rate(name: str, supplied: int | None, pos: int) -> int:
        if supplied is None and old is not None:
            return int(getattr(old, name))
        value = integer(name, supplied, 1, 510 if modern else 255)
        desc[4] = _apply_bit(desc[4], 1 << (pos - 5), value > 255)
        desc[pos] = value - 255 if value > 255 else value
        return value

    vmin = rate("min_v_rate_hz", min_v_rate_hz, 5)
    vmax = rate("max_v_rate_hz", max_v_rate_hz, 6)
    hmin = rate("min_h_rate_khz", min_h_rate_khz, 7)
    hmax = rate("max_h_rate_khz", max_h_rate_khz, 8)
    if vmin > vmax:
        raise ValueError(f"min_v_rate_hz ({vmin}) must be <= max_v_rate_hz ({vmax})")
    if hmin > hmax:
        raise ValueError(f"min_h_rate_khz ({hmin}) must be <= max_h_rate_khz ({hmax})")
    if max_pixel_clock_mhz is None and old is None:
        raise ValueError("max_pixel_clock_mhz is required for a new range descriptor")
    clock = old.max_pixel_clock_mhz if old is not None and max_pixel_clock_mhz is None else max_pixel_clock_mhz
    if clock is not None and (max_pixel_clock_mhz is not None or changed or formula_data is not None):
        _number("max_pixel_clock_mhz", clock, 0.25 if support == 4 else 10, 2550)
        step = 0.25 if support == 4 else 10
        if clock % step:
            raise ValueError(f"max_pixel_clock_mhz must be a multiple of {step} MHz")
        desc[9] = math.ceil(clock / 10)
        if support == 4:
            desc[12] = (desc[12] & 3) | (int((desc[9] * 10 - clock) * 4) << 2)
    result = replace_descriptors(edid, 0xFD, [bytes(desc)])
    if (changed or old is None) and (support == 2 or modern and support in (0, 4)):
        base = bytearray(result.base.raw)
        base[24] |= 1
        result = _commit(result, base)
    return result


def _canonicalize_established_timing_label(label: str) -> str:
    if not isinstance(label, str):
        raise ValueError("Expected established timing labels")
    return "".join(label.split()).lower().removesuffix("hz")


def set_established_timings(edid: EdidData, timings: list[str]) -> EdidData:
    """Edit just the 17 defined flags, retaining the seven manufacturer bits."""
    if not isinstance(timings, (list, tuple)):
        raise ValueError("Expected a list of established timing labels")
    wanted = {_canonicalize_established_timing_label(label) for label in timings}
    unknown = wanted.difference(label for _, _, label in ESTABLISHED_TIMINGS)
    if unknown:
        raise ValueError(f"Unknown established timing {min(unknown)!r}")
    base = bytearray(edid.base.raw)
    for pos, bit, label in ESTABLISHED_TIMINGS:
        base[pos] = _apply_bit(base[pos], 1 << bit, label in wanted)
    return _commit(edid, base)


def set_established_timings_iii(edid: EdidData, dmt_codes: list[int]) -> EdidData:
    """Set the 44 Established Timings III flags using VESA DMT identifiers."""
    if edid.base.edid_revision != 4:
        raise ValueError("Established Timings III requires EDID 1.4")
    if not isinstance(dmt_codes, (list, tuple)) or any(
        type(code) is not int or code not in ESTABLISHED_III for code in dmt_codes
    ):
        raise ValueError("Expected DMT codes from the Established Timings III list")
    rows = base_slots(edid.base.raw)
    slots = matching_slots(rows, 0xF7)
    row = bytearray(rows[slots[0]] if slots else b"\0\0\0\xf7\0\x0a" + bytes(12))
    if row[5] != 10:
        raise ValueError("Unsupported Established Timings III descriptor revision")
    for bit, code in enumerate(ESTABLISHED_III):
        pos = 6 + bit // 8
        row[pos] = _apply_bit(row[pos], 128 >> (bit % 8), code in dmt_codes)
    return replace_descriptors(edid, 0xF7, [bytes(row)] if dmt_codes else [])


def _standard_pair(entry: tuple[int, str, int], revision: int) -> bytes:
    if not isinstance(entry, (list, tuple)) or len(entry) != 3:
        raise ValueError("A standard timing requires width, aspect ratio and refresh rate")
    width, aspect, refresh = entry
    integer("h_active", width, 256, 2288)
    if width % 8:
        raise ValueError("h_active must be 256-2288 in steps of 8")
    integer("refresh_rate", refresh, 60, 123)
    aspects = standard_aspects(revision)
    if aspect not in aspects:
        raise ValueError(f"aspect_ratio must be one of {aspects} for EDID 1.{revision}")
    code = aspects.index(aspect)
    pair = bytes([width // 8 - 31, code << 6 | (refresh - 60)])
    if pair == b"\1\1":
        raise ValueError("This standard timing encodes to the EDID unused-slot sentinel 0x0101")
    return pair


def set_standard_timings(
    edid: EdidData, timings: list[tuple[int, str, int]], *,
    target: str = "base", extension_index: int | None = None,
) -> EdidData:
    """Replace standard timings in base bytes 38–53, additional descriptors or a VTB."""
    if not isinstance(timings, (list, tuple)):
        raise ValueError("Expected a list of standard timings")
    if target != "vtb" and extension_index is not None:
        raise ValueError("An extension_index requires target='vtb'")
    if target == "base" and len(timings) > 8:
        raise ValueError("At most 8 standard timings fit in the base list")
    revision = edid.base.edid_revision
    pairs = [_standard_pair(t, revision) for t in timings]
    if target == "vtb":
        index = vtb_index(edid, extension_index)
        if pairs and len(edid.base.standard_timings) < 8:
            raise ValueError("Fill all eight base standard timings before adding VTB standard timings")
        return write_vtb(edid, index, 2, pairs)
    if target == "additional":
        if revision < 2:
            raise ValueError("Additional standard timing descriptors require EDID 1.2 or later")
        rows = [
            b"\0\0\0\xfa\0" + b"".join(pairs[i:i + 6]).ljust(12, b"\1") + b"\n"
            for i in range(0, len(pairs), 6)
        ]
        return replace_descriptors(edid, 0xFA, rows, multiple=True)
    if target != "base":
        raise ValueError("Expected 'base', 'additional' or 'vtb' for standard timings")
    if len(pairs) < 8 and any(e.tag == 0x10 and e.raw[4] for e in edid.extensions):
        raise ValueError("Remove VTB standard timings before reducing the base standard timing count")
    base = bytearray(edid.base.raw)
    # Preserve untouched records, holes and firmware padding on same-size edits.
    used = [i for i in range(38, 54, 2) if base[i] and base[i:i + 2] != b"\1\1"]
    if len(pairs) == len(used):
        for i, pair in zip(used, pairs, strict=True):
            base[i:i + 2] = pair
    else:
        base[38:54] = b"".join(pairs).ljust(16, b"\1")
    return _commit(edid, base)


def _cvt_code(entry: tuple[int, str, int, list[int], bool], vtb: bool) -> bytes:
    if not isinstance(entry, (list, tuple)) or len(entry) != 5:
        raise ValueError("CVT requires height, aspect, preferred rate, supported rates and 60 Hz RB support")
    height, aspect, preferred, rates, reduced = entry
    integer("v_active", height, 2, 8192)
    if height % 2 or aspect not in CVT_ASPECTS:
        raise ValueError("CVT requires an even height and a supported aspect ratio")
    if type(preferred) is not int or preferred not in CVT_RATES:
        raise ValueError("CVT preferred rate must be 50, 60, 75 or 85 Hz")
    if not isinstance(rates, (tuple, list)) or any(type(r) is not int or r not in CVT_RATES for r in rates):
        raise ValueError("CVT supported rates must use 50, 60, 75 or 85 Hz")
    boolean("reduced_blanking", reduced)
    if preferred not in rates and not (preferred == 60 and reduced):
        raise ValueError("The preferred CVT rate must be supported")
    size = height // 2 - 1
    mask = sum(16 >> i for i, r in enumerate(CVT_RATES) if r in rates) | int(reduced)
    row = bytes([size & 255, (size >> 8) << 4 | CVT_ASPECTS.index(aspect) << 2, CVT_RATES.index(preferred) << 5 | mask])
    parsed = parse_cvt_timing(row, vtb=vtb)
    if parsed is None or not parsed.h_active or (not vtb and not row[0]):
        raise ValueError("Reserved CVT size code")
    return row


def set_cvt_timings(
    edid: EdidData, timings: list[tuple[int, str, int, list[int], bool]], *,
    target: str = "base", extension_index: int | None = None,
) -> EdidData:
    """Set CVT code priority. Each row gives lines, aspect, preferred Hz, standard rates and RB60."""
    if not isinstance(timings, (list, tuple)):
        raise ValueError("Expected a list of CVT codes")
    codes = [_cvt_code(row, target == "vtb") for row in timings]
    if target == "vtb":
        return write_vtb(edid, vtb_index(edid, extension_index), 1, codes)
    if target != "base" or extension_index is not None:
        raise ValueError("Expected a base or VTB timing list")
    if edid.base.edid_revision != 4:
        raise ValueError("CVT code descriptors require EDID 1.4")
    slots = base_slots(edid.base.raw)
    if any(slots[i][5] != 1 for i in matching_slots(slots, 0xF8, multiple=True)):
        raise ValueError("Unsupported CVT descriptor revision")
    rows = [b"\0\0\0\xf8\0\1" + b"".join(codes[i:i + 4]).ljust(12, b"\0") for i in range(0, len(codes), 4)]
    return replace_descriptors(edid, 0xF8, rows, multiple=True)


def _xy_code(value: float) -> int:
    """Nearest ten-bit fractional coordinate, clipping 1.0 to the last representable step."""
    return min(1023, round(_number("Chromaticity value", value, 0.0, 1.0) * 1024))


def set_chromaticity(
    edid: EdidData, *,
    red_x: float | None = None, red_y: float | None = None,
    green_x: float | None = None, green_y: float | None = None,
    blue_x: float | None = None, blue_y: float | None = None,
    white_x: float | None = None, white_y: float | None = None,
) -> EdidData:
    """Quantize xy coordinates to the nearest 10-bit value, with 1.0 at the upper endpoint."""
    base = bytearray(edid.base.raw)
    for i, value in enumerate((red_x, red_y, green_x, green_y, blue_x, blue_y, white_x, white_y)):
        if value is not None:
            code = _xy_code(value)
            shift = 6 - 2 * (i % 4)
            pos = 25 + i // 4
            base[pos] = (base[pos] & ~(3 << shift)) | ((code & 3) << shift)
            base[27 + i] = code >> 2
    if base[25:35] != edid.base.raw[25:35] and base[25:35] != SRGB_CHROMATICITY:
        base[24] &= ~4
    return _commit(edid, base)


def set_base_features(
    edid: EdidData, *,
    screen_width_cm: int | None = None, screen_height_cm: int | None = None,
    aspect_ratio: float | None = None, gamma: float | None = None, gamma_unspecified: bool = False,
    dpms_standby: bool | None = None, dpms_suspend: bool | None = None,
    dpms_active_off: bool | None = None, digital_bit_depth: int | None = None,
    digital_interface: int | None = None, dfp_compatible: bool | None = None,
    analog_level: int | None = None, blank_to_black_setup: bool | None = None,
    separate_sync: bool | None = None, composite_sync: bool | None = None,
    sync_on_green: bool | None = None, serration: bool | None = None,
    color_type: int | None = None, srgb_default: bool | None = None,
    preferred_timing_native: bool | None = None, continuous_frequency: bool | None = None,
    default_gtf: bool | None = None, manufacture_week: int | None = None,
    manufacture_year: int | None = None, model_year: int | None = None,
) -> EdidData:
    """Edit the input type already present. Depth, interface, signal level and color use EDID codes."""
    base = bytearray(edid.base.raw)
    modern = base[18:20] == b"\x01\x04"
    if model_year is not None:
        if not modern or manufacture_week is not None or manufacture_year is not None:
            raise ValueError("A model year requires EDID 1.4 and excludes a manufacture date")
        base[16:18] = bytes([255, integer("model_year", model_year, 2006, 2245) - 1990])
    if manufacture_week is not None:
        if modern and base[16] == 255 and manufacture_year is None:
            raise ValueError("Supply the manufacture year when replacing a model year")
        base[16] = integer("manufacture_week", manufacture_week, 0, 54 if modern else 53)
    if manufacture_year is not None:
        if base[16] == 255:
            base[16] = 0
        base[17] = integer("manufacture_year", manufacture_year, 2006 if modern else 1990, 2245) - 1990

    if not base[20] & 128 and any(v is not None for v in (digital_bit_depth, digital_interface, dfp_compatible)):
        raise ValueError("A digital video input is required, this EDID has an analog input")
    analog_flags = (serration, sync_on_green, composite_sync, separate_sync, blank_to_black_setup)
    if analog_level is not None or any(flag is not None for flag in analog_flags):
        if base[20] & 128:
            raise ValueError("Analog signal level, setup and sync require an analog video input")
        if analog_level is not None:
            base[20] = (base[20] & 31) | integer("analog_level", analog_level, 0, 3) << 5
        for bit, enabled in enumerate(analog_flags):
            base[20] = _apply_bit(base[20], 1 << bit, enabled)
        # A1 Table 3.9 bit 0 declares a requirement. A2 Table 3.11 note 2
        # requires serration support for either form of composite sync.
        if modern and (base[20] ^ edid.base.raw[20]) & 7 and base[20] & 6 and not base[20] & 1:
            raise ValueError("EDID 1.4 composite sync and sync on green require serration support")
    if digital_bit_depth is not None or digital_interface is not None:
        if not modern:
            raise ValueError("digital_bit_depth and digital_interface require EDID 1.4")
        if digital_bit_depth is not None:
            base[20] = (base[20] & 0x8F) | integer("digital_bit_depth", digital_bit_depth, 0, 6) << 4
        if digital_interface is not None:
            base[20] = (base[20] & 0xF0) | integer("digital_interface", digital_interface, 0, 5)
    if dfp_compatible is not None:
        if base[19] != 3:
            raise ValueError("DFP compatibility requires EDID 1.3")
        base[20] = _apply_bit(base[20], 1, dfp_compatible)

    if aspect_ratio is not None:
        if not modern or screen_width_cm is not None or screen_height_cm is not None:
            raise ValueError("An aspect-only specification requires EDID 1.4 and excludes physical size")
        aspect = _number("aspect_ratio", aspect_ratio, 100 / 354, 3.54)
        # E-EDID Table 3.12 stores the long-to-short ratio in hundredths.
        value = round(100 * max(aspect, 1 / aspect)) - 99
        base[21:23] = bytes([value, 0] if aspect >= 1 else [0, value])
    else:
        # In Table 3.12 the nonzero partner of a zero byte encodes an
        # aspect ratio. It must never be reused as a length in centimetres.
        if modern and bool(base[21]) != bool(base[22]) and (screen_width_cm is None) != (screen_height_cm is None):
            raise ValueError("Set both physical dimensions when replacing an aspect ratio")
        if screen_width_cm is not None:
            base[21] = integer("screen_width_cm", screen_width_cm, 0, 255)
        if screen_height_cm is not None:
            base[22] = integer("screen_height_cm", screen_height_cm, 0, 255)
        resizing = screen_width_cm is not None or screen_height_cm is not None
        if modern and resizing and bool(base[21]) != bool(base[22]):
            raise ValueError("Set both physical dimensions or use aspect_ratio for an aspect-only display")
    if boolean("gamma_unspecified", gamma_unspecified):
        if gamma is not None:
            raise ValueError("gamma and gamma_unspecified cannot be set together")
        base[23] = 255
    elif gamma is not None:
        value100 = Decimal(str(_number("gamma", gamma, 1.0, 3.54))) * 100
        if value100 != int(value100):
            raise ValueError("gamma must be in steps of 0.01")
        base[23] = int(value100) - 100

    base[24] = _apply_bit(base[24], 128, dpms_standby)
    base[24] = _apply_bit(base[24], 64, dpms_suspend)
    base[24] = _apply_bit(base[24], 32, dpms_active_off)
    if color_type is not None:
        base[24] = (base[24] & ~24) | integer("color_type", color_type, 0, 3) << 3
    if srgb_default is True and base[25:35] != SRGB_CHROMATICITY:
        raise ValueError("sRGB requires the standard sRGB primaries and white point")
    if srgb_default is True and base[23] != 120:
        raise ValueError("sRGB requires gamma 2.2")
    if base[23] != edid.base.raw[23] and base[23] != 120:
        base[24] &= ~4
    base[24] = _apply_bit(base[24], 4, srgb_default)
    if not modern and (preferred_timing_native is not None or continuous_frequency is not None):
        raise ValueError("Native preferred and continuous frequency flags require EDID 1.4")
    if default_gtf is not None and modern:
        raise ValueError("Use the EDID 1.4 timing support and continuous frequency fields")
    if continuous_frequency is not None:
        limits = edid.base.display_range_limits
        if continuous_frequency and limits is None:
            raise ValueError("Continuous frequency requires a display range limits descriptor")
        if not continuous_frequency and limits is not None and limits.timing_support != 1:
            raise ValueError("Choose range limits only before clearing continuous frequency")
    base[24] = _apply_bit(base[24], 2, preferred_timing_native)
    base[24] = _apply_bit(base[24], 1, continuous_frequency if modern else default_gtf)
    return _commit(edid, base)
