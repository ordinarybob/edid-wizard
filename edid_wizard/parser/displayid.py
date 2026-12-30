"""DisplayID 1.x and 2.x sections inside EDID extensions.

All data-block offsets are physical positions within the extension.  The
layout and signal modules also serve the mutation and validation paths.
"""

from __future__ import annotations

import math
import re
import struct
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import replace
from typing import TYPE_CHECKING

from ..layout import Record, cta_collection, displayid_records
from ..modes import DMT_MODES, dmt_id_from_standard
from .models import (
    DisplayIdAdaptiveSync,
    DisplayIdBlock,
    DisplayIdBrightnessRange,
    DisplayIdCodeList,
    DisplayIdCtaRecord,
    DisplayIdDataBlock,
    DisplayIdDisplayParams,
    DisplayIdDisplayPort,
    DisplayIdEnumeratedTiming,
    DisplayIdEotf,
    DisplayIdInterfaceFeatures,
    DisplayIdProductIdentity,
    DisplayIdRange,
    DisplayIdTiledTopology,
    DisplayIdTiming,
)

if TYPE_CHECKING:
    from ..signals import Signal

DISPLAYID_RECORD_NAMES: dict[int, str] = {
    0x00: "Product identification",
    0x01: "Display parameters",
    0x02: "Color characteristics",
    0x03: "Type I detailed timings",
    0x04: "Type II detailed timings",
    0x05: "Type III short timings",
    0x06: "Type IV timing codes",
    0x07: "VESA DMT bitmap",
    0x08: "CTA video bitmap",
    0x09: "Timing range",
    0x0A: "Product serial",
    0x0B: "ASCII text",
    0x0C: "Display device",
    0x0D: "Power sequencing",
    0x0E: "Transfer characteristics",
    0x0F: "Display interface",
    0x10: "Stereo display",
    0x11: "Type V short timings",
    0x12: "Tiled display",
    0x13: "Type VI detailed timings",
    0x20: "Product identification",
    0x21: "Display parameters",
    0x22: "Type VII detailed timings",
    0x23: "Type VIII timing codes",
    0x24: "Type IX formula timings",
    0x25: "Dynamic timing range",
    0x26: "Display interface features",
    0x27: "Stereo display",
    0x28: "Tiled display",
    0x29: "Container ID",
    0x2A: "Type X formula timings",
    0x2B: "Adaptive Sync",
    0x2C: "AR/VR head-mounted display",
    0x2D: "AR/VR layer",
    0x2E: "Brightness range",
    0x7E: "Vendor data",
    0x7F: "Vendor data",
    0x81: "CTA data blocks",
}

_COLOR_SPACES = ("Interface default", "sRGB", "BT.601", "BT.709", "Adobe RGB", "DCI-P3", "BT.2020", "Custom")
_EOTF_NAMES = (
    "Interface default", "sRGB", "BT.601", "BT.1886", "Adobe RGB", "DCI-P3", "BT.2020",
    "Native gamma", "PQ", "HLG", "Custom",
)
_INTERFACE_PAYLOAD_FIELDS = {
    0: "RGB bit depths",
    1: "YCbCr 4:4:4 bit depths",
    2: "YCbCr 4:2:2 bit depths",
    3: "YCbCr 4:2:0 bit depths",
    5: "audio capabilities",
}


def displayid_record_label(tag: int) -> str:
    """Return a human-readable record name that retains the DisplayID hex tag."""
    name = DISPLAYID_RECORD_NAMES.get(tag)
    return f"{name} (DisplayID 0x{tag:02X})" if name else f"DisplayID 0x{tag:02X}"


def _color_space_name(code: int) -> str:
    space_code = code >> 4
    return _COLOR_SPACES[space_code] if space_code < len(_COLOR_SPACES) else f"reserved space {space_code}"


def _color_combination_label(code: int) -> str:
    eotf_code = code & 15
    eotf = _EOTF_NAMES[eotf_code] if eotf_code < len(_EOTF_NAMES) else f"reserved EOTF {eotf_code}"
    return f"0x{code:02X} ({_color_space_name(code)} / {eotf})"


_TIMING_TYPES = {
    0x03: "Type I", 0x04: "Type II", 0x05: "Type III", 0x06: "Type IV",
    0x07: "DMT bitmap", 0x08: "CTA bitmap", 0x11: "Type V", 0x13: "Type VI",
    0x22: "Type VII", 0x23: "Type VIII", 0x24: "Type IX", 0x2A: "Type X",
}
# DisplayID 1.3 Tables 4-30 and 4-31. Short inputs can be inspected and kept byte for byte.
_BITMAP_BYTES = {7: 10, 8: 8}
_FIXED_SIZES = {
    0x01: 12, 0x09: 15, 0x0C: 13, 0x0D: 6, 0x0F: 10, 0x12: 22,
    0x21: 29, 0x25: 9, 0x28: 22, 0x29: 16,
}
# Inspect these supplemental records without treating unimplemented layouts as editable.
_SUPPLEMENTAL_SIZES = {0x2C: 79, 0x2D: 20}
# DisplayID 2.1a Tables 4-31, 4-40 and 4-55. Only bits 2:0 select the block revision.
_RESERVED_HEADER_BITS = {0x27: 0x38, 0x28: 0xF8, 0x2E: 0xF8}
_CODE_FAMILIES = ("dmt", "cta", "hdmi")
_RGB_DEPTHS = (6, 8, 10, 12, 14, 16)
_YCC_DEPTHS = (8, 10, 12, 14, 16)
# DisplayID 2.1a Table 4-14 uses a three-bit code. The interface
# bitmaps in Table 4-27 can advertise 14 bpc independently.
_NATIVE_DEPTHS = (0, 6, 8, 10, 12, 16)
_INTERFACE_NAMES = {
    1: "LVDS", 2: "TMDS", 3: "RSDS", 4: "DVI-D", 5: "DVI-I analog", 6: "DVI-I digital",
    7: "HDMI-A", 8: "HDMI-B", 9: "MDDI", 10: "DisplayPort", 11: "Proprietary digital",
}
_PRODUCT_TYPES = {
    1: ("Test equipment", "Display panel", "Standalone display", "Television receiver",
        "Repeater or translator", "Direct drive monitor"),
    2: ("Test equipment", "Generic display", "Television", "Desktop productivity", "Desktop gaming",
        "Presentation", "VR headset", "AR headset"),
}


def displayid_version_issue(version: int) -> str | None:
    """Read 1.2 and 2.0 structures plus historic and edition-number headers."""
    if not (0x10 <= version <= 0x13 or 0x20 <= version <= 0x21):
        return f"Unsupported DisplayID section version {version >> 4}.{version & 15}"
    return None


def displayid_tag_issue(version: int, tag: int) -> str | None:
    """DisplayID 2.1a Table 3-1 assigns records within each physical section."""
    if ((version >> 4 == 1 and (0x20 <= tag <= 0x2E or tag == 0x7E))
            or (version >> 4 == 2 and (tag <= 0x1F or tag == 0x7F))):
        return "tag belongs to another DisplayID version"
    if version >> 4 == 2 and tag == 0x80:
        return "reserved DisplayID tag"
    return None


def displayid_timing_issue(tag: int, flags: int, *, cta: bool = False) -> str | None:
    """Recognize the descriptor layouts shared by inspection, inventory and typed edits."""
    if tag not in _TIMING_TYPES:
        return None
    if tag in (3, 5):
        supported = flags <= 1
    elif tag == 6:
        supported = flags >> 6 < 3 and flags & 63 in (0, 1)
    elif tag == 0x22:
        # Preserve each descriptor's extension bytes. CTA assigns bit 7 to 4:2:0.
        supported = flags == 2 if cta else flags & 0x8F in (0, 1, 2, 9, 10)
    elif tag == 0x23:
        supported = (flags & ~0x28 == 1 if cta else
                     flags >> 6 < 3 and flags & 63 in (0, 1, 8, 9, 0x21, 0x29))
    elif tag == 0x2A:
        supported = flags in (0, 0x10) if cta else not flags & ~0x70
    else:
        supported = not flags
    if not supported:
        return f"Unsupported DisplayID {_TIMING_TYPES[tag]} timing revision or flags 0x{flags:02X}"
    return None


def displayid_code(tag: int, flags: int, data: bytes) -> int:
    """Return the logical mode number, even when encoded as a Standard Timing pair."""
    # Check the complete pair first. Valid Standard Timings can end in 00h.
    # A legacy low-byte DMT ID with a zero pad remains readable as before.
    if tag == 0x23 and flags & 0xC8 == 8 and (code := dmt_id_from_standard(data)) is not None:
        return code
    return int.from_bytes(data, "little")


def _uint(data: bytes, offset: int, length: int = 2) -> int:
    return int.from_bytes(data[offset:offset + length], "little")


def _manufacturer(data: bytes, v2: bool) -> str:
    if v2:
        return data[:3].hex("-").upper()
    if not re.fullmatch(b"[A-Z]{3}", data[:3]):
        raise ValueError("Expected a three-letter DisplayID 1.x manufacturer")
    return data[:3].decode("ascii")


def _identity(data: bytes, v2: bool) -> DisplayIdProductIdentity:
    week, year = data[9:11]
    if week != 255 and week > (52 if v2 else 54):
        raise ValueError("Invalid product manufacture week")
    # DisplayID 2.1a §4.1.4 defines zero as an unused year. Table 4-5
    # reserves the remaining encodings before 2015. A model tag needs a year.
    if v2 and (0 < year < 15 or (week == 255 and not year)):
        raise ValueError("Invalid DisplayID 2.x manufacture or model year")
    name = data[12:12 + data[11]]
    if v2 and not name.isascii():
        raise ValueError("DisplayID 2.x product names must be ASCII")
    return DisplayIdProductIdentity(
        _manufacturer(data, v2), _uint(data, 3), _uint(data, 5, 4),
        None if v2 and not year else 2000 + year, name.decode("utf-8"), week,
    )


def _gamma(value: int) -> float | None:
    return None if value == 255 else (100 + value) / 100


def _luminance(data: bytes, offset: int, *, brightness: bool = False) -> float | None:
    bits = _uint(data, offset)
    if bits == 0x8000:
        return None
    value = float(struct.unpack_from("<e", data, offset)[0])
    if not math.isfinite(value) or value < 0 or (brightness and value == 0):
        if brightness:
            label = {
                0: "minimum SDR luminance",
                2: "max suggested SDR luminance",
                4: "max boost SDR luminance",
            }.get(offset, f"payload byte {offset}")
            raise ValueError(
                f"Invalid brightness luminance at payload byte {offset} ({label}). "
                "Use a positive finite cd/m² value or unspecified (0x8000)."
            )
        raise ValueError("Reserved native luminance")
    return value


def _brightness_range(data: bytes, row: int) -> DisplayIdBrightnessRange:
    """DisplayID 2.1a Table 4-55. Keep each binary16 value at its encoded precision."""
    return DisplayIdBrightnessRange(
        _luminance(data, 0, brightness=True),
        _luminance(data, 2, brightness=True),
        _luminance(data, 4, brightness=True),
        row,
    )


def _params(data: bytes, v2: bool, flags: int) -> DisplayIdDisplayParams:
    unit = 1000 if v2 and flags & 128 else 100
    params = DisplayIdDisplayParams(
        _uint(data, 0) * unit, _uint(data, 2) * unit, _uint(data, 4), _uint(data, 6), data[8],
        _gamma(data[28 if v2 else 9]), None, None,
    )
    if not v2:
        params.aspect_ratio = (100 + data[10]) / 100
        params.native_color_depth = (data[11] & 15) + 1
        params.color_depth = (data[11] >> 4) + 1
        return params
    depth = data[27] & 7
    params.native_color_depth = _NATIVE_DEPTHS[depth] if 0 < depth < len(_NATIVE_DEPTHS) else None
    params.technology = (data[27] >> 4) & 7
    if flags & 7:
        params.dark_theme = bool(data[27] & 128)
    params.chromaticity = tuple(
        ((_uint(data, start, 3) >> shift) & 4095) / 4096 for start in (9, 12, 15, 18) for shift in (0, 12)
    )
    params.max_luminance = _luminance(data, 21)
    params.peak_luminance = _luminance(data, 23)
    params.min_luminance = _luminance(data, 25)
    params.issues = tuple(_parameter_issues(params, data[27], flags))
    return params


def _parameter_issues(params: DisplayIdDisplayParams, panel: int, flags: int) -> Iterator[str]:
    if params.feature_bits & 32:
        yield "Reserved DisplayID display parameters feature bit 5 must be zero (got 1; expected 0)"
    if params.feature_bits & 16:
        yield (
            f"DisplayID display parameters use a reserved luminance mode {(params.feature_bits >> 3) & 3} "
            "(allowed: 0 or 1)"
        )
    if panel & 7 >= len(_NATIVE_DEPTHS):
        yield f"DisplayID display parameters use a reserved native color depth code {panel & 7} (allowed: 0–5)"
    if panel & 8:
        yield "Reserved DisplayID display parameters panel bit 3 must be zero (got 1; expected 0)"
    if (panel >> 4) & 7 > 2:
        yield (
            f"DisplayID display parameters use a reserved display technology code {(panel >> 4) & 7} "
            "(allowed: 0–2)"
        )
    if panel & 128 and not flags & 7:
        yield "DisplayID dark theme preference requires revision 1 or newer of Display parameters (got revision 0)"
    levels = (params.max_luminance, params.peak_luminance, params.min_luminance)
    if all(level is None for level in levels):
        if params.feature_bits & 8:
            yield "DisplayID luminance mode must be zero when native luminance is unspecified (got 1)"
    elif not all(level is not None and level > 0 for level in levels):
        yield "DisplayID requires three positive native luminance values or three unspecified (0x8000) values"


def displayid_color_issues(
    sections: Iterable[DisplayIdBlock], *, original: Iterable[DisplayIdBlock] = (),
) -> Iterator[str]:
    """DisplayID 2.1a Tables 4-10, 4-13 to 4-15 and 4-27 to 4-30, across continuation sections."""
    gammas: set[float] = set()
    native_gamma_codes: list[int] = []
    for section in sections:
        if section.version_major != 2:
            continue
        params = section.display_params
        if params and params.chromaticity:  # Only a 2.x parameters record has these fields.
            if params.gamma is not None:
                gammas.add(params.gamma)
            yield from params.issues
        for interface in section.interfaces:
            if interface.color_eotf_flags is None:
                continue
            data = interface.raw_payload
            # Keep each inherited reserved bit distinguishable across edits.
            for pos, mask in ((0, 0xC0), (1, 0xC0), (2, 0xE0), (3, 0xE0), (5, 0x1F)):
                for bit in range(8):
                    if data[pos] & mask & (1 << bit):
                        field = _INTERFACE_PAYLOAD_FIELDS[pos]
                        yield f"Reserved DisplayID interface {field} byte {pos} bit {bit} must be zero"
            if data[6] & 128:
                yield "Reserved DisplayID color and EOTF byte 6 bit 7 must be zero"
            for bit in range(8):
                if data[7] & (1 << bit):
                    yield f"Reserved DisplayID second color and EOTF byte 7 bit {bit} must be zero"
            for code in interface.color_combinations:
                if code >> 4 > 7 or code & 15 > 10:
                    yield f"Reserved DisplayID color space or EOTF in combination {_color_combination_label(code)}"
                elif code >> 4 == 7 or code & 15 == 10:
                    # Table 4-30 assigns these codes but requires a separate definition.
                    # An arbitrary vendor record cannot establish the association.
                    yield (
                        f"Cannot verify the separate definition for custom DisplayID combination "
                        f"{_color_combination_label(code)}. Keep new custom combinations in an offline draft."
                    )
                if code & 15 == 7:
                    native_gamma_codes.append(code)
    # A continuation can supply gamma. Compare each unresolved occurrence by code, independent of section order.
    if len(gammas) > 1 and native_gamma_codes:
        # A partial repair changes the displayed values. Exempt only the
        # original occurrences when the new values are a strict subset.
        prior = [section for section in original if section.version_major == 2]
        previous = {p.gamma for section in prior if (p := section.display_params)
                    and p.chromaticity and p.gamma is not None}
        inherited: Counter[int] = Counter()
        if gammas < previous:
            inherited.update(code for section in prior for i in section.interfaces
                             if i.color_eotf_flags is not None for code in i.color_combinations if code & 15 == 7)
        values = ", ".join(f"{value:.2f}" for value in sorted(gammas))
        for code in native_gamma_codes:
            if inherited[code]:
                inherited[code] -= 1
                continue
            yield (
                f"DisplayID EOTF 7 requires a native gamma in the DisplayID 2.x parameters "
                f"with conflicting native gamma values ({values}) "
                f"for combination {_color_combination_label(code)}"
            )
    elif not gammas:
        for code in native_gamma_codes:
            yield (
                "DisplayID EOTF 7 requires a native gamma in the DisplayID 2.x parameters "
                f"for combination {_color_combination_label(code)}"
            )


def tile_fields(data: bytes, v2: bool) -> DisplayIdTiledTopology:
    """Unpack editable fields even if a draft cannot describe a working tile."""
    if len(data) != 22:
        raise ValueError("A tiled display record needs 22 bytes")
    caps, grid, location, high = data[:4]
    columns = 1 + (grid >> 4) + ((high >> 2) & 0x30)
    rows = 1 + (grid & 15) + (high & 0x30)
    column = (location >> 4) + ((high & 12) << 2)
    row = (location & 15) + ((high & 3) << 4)
    vendor = data[13:16]
    maker = (vendor.hex().upper() if not v2 and not re.fullmatch(b"[A-Z]{3}", vendor)
             else _manufacturer(vendor, v2))
    return DisplayIdTiledTopology(
        columns, rows, column, row, _uint(data, 4) + 1, _uint(data, 6) + 1,
        maker, _uint(data, 16), _uint(data, 18, 4),
        bool(caps & 128), caps & 7, (caps >> 3) & 3, data[8], data[9], data[10], data[11], data[12],
    )


def cru_tile_record(record: Record) -> bool:
    """CRU writes revision 0, clears reserved codes and derives the bezel bit."""
    data = record.payload
    return (record.tag in (0x12, 0x28) and record.revision == 0 and len(data) == 22
            and not data[0] & 0x34 and bool(data[0] & 64) == bool(data[8]))


def legacy_field_issues(version: int, tag: int, data: bytes) -> Iterator[tuple[str, bytes]]:
    """DisplayID 1.3 §§4.1.6, 4.5, 4.14 and 4.15. Preserve inherited violations on unrelated edits."""
    if tag == 0 and version == 0x12:
        name = data[12:12 + data[11]]
        if not name.isascii():
            yield "product name must be ASCII in DisplayID 1.3", name
    if version == 0x12 and tag in _BITMAP_BYTES and len(data) != _BITMAP_BYTES[tag]:
        yield f"DisplayID 1.3 {_TIMING_TYPES[tag]} requires {_BITMAP_BYTES[tag]} bytes", data
    if version == 0x12 and tag == 0x7F and not re.fullmatch(b"[A-Z]{3}", data[:3]):
        yield "DisplayID 1.3 vendor block requires a three-letter vendor ID", data[:3]
    if tag != 0x12:
        return
    caps, grid, _, high = data[:4]
    two_tiles = grid in (0x01, 0x10) and not high & 0xF0
    if caps & 32:
        yield "reserved capability bit 5 set", b""
    if caps & 4:
        yield f"unsupported single-tile behavior {caps & 7}", b""
    if caps & 16 and not two_tiles:
        yield f"unsupported partial-tile behavior {(caps >> 3) & 3}", b""
    if not data[8]:
        if not caps & 128:
            yield "multiple enclosures require a nonzero tile pixel multiplier", b""
        if any(data[9:13]):
            yield "bezel sizes set without a pixel multiplier", data[9:13]


def _tile(data: bytes, v2: bool) -> DisplayIdTiledTopology:
    tile = tile_fields(data, v2)
    caps = data[0]
    if tile.column >= tile.columns or tile.row >= tile.rows:
        raise ValueError(
            f"Tile location ({tile.column}, {tile.row}) outside grid ({tile.columns}×{tile.rows})"
        )
    if bool(caps & 64) != bool(data[8]):
        raise ValueError(f"Tile bezel flag ({bool(caps & 64)}) and pixel multiplier ({data[8]}) disagree")
    if v2:
        # DisplayID 2.1a Table 4-41. A two-tile grid ignores partial-operation bits.
        if (caps & 7) > 3:
            raise ValueError(f"Reserved single-tile behavior code {caps & 7} (allowed: 0–3)")
        if tile.columns * tile.rows != 2 and caps & 0x10:
            raise ValueError(
                f"Reserved partial-tile behavior {(caps >> 3) & 3} for a {tile.columns}×{tile.rows} grid "
                "(only defined for 2 tiles)"
            )
        if caps & 128 and not caps & 64:
            raise ValueError("A single enclosure requires a nonzero tile pixel multiplier (got 0)")
        if not caps & 64 and any(data[9:13]):
            raise ValueError(
                f"Tile bezel sizes {tuple(data[9:13])} must be zero when the bezel descriptor is absent"
            )
        # DisplayID 1.3 §4.14.6.3 includes zero. DisplayID 2.0 §4.7.5.3 reserves it.
        if not tile.serial_number:
            raise ValueError("Tiled display serial number must be nonzero (got 0)")
    if not v2 and len(tile.manufacturer) != 3:
        raise ValueError(f"Expected a three-letter DisplayID 1.x manufacturer (got {tile.manufacturer!r})")
    return tile


def _depths(value: int, depths: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(bpc for bit, bpc in enumerate(depths) if (1 << bit) & value)


def _interface(data: bytes, v2: bool) -> DisplayIdInterfaceFeatures:
    start = 0 if v2 else 2
    rgb = _depths(data[start], _RGB_DEPTHS)
    y444 = _depths(data[start + 1], _RGB_DEPTHS)
    y422 = _depths(data[start + 2], _YCC_DEPTHS)
    result = DisplayIdInterfaceFeatures(
        None, None, max(rgb, default=None), max(y444, default=None), max(y422, default=None),
        data, rgb, y444, y422,
    )
    if v2:
        result.ycbcr420 = _depths(data[3], _YCC_DEPTHS)
        result.minimum_420_khz = 74250 * data[4] if data[4] else None
        result.audio_flags = data[5] & 0xE0
        result.audio_rates_khz = tuple(rate for i, rate in enumerate((32.0, 44.1, 48.0)) if data[5] & (128 >> i))
        result.audio_support = bool(result.audio_flags)
        result.color_eotf_flags = data[6] & 0x7F
        result.color_combinations = tuple(data[9:])
    else:
        code, links = divmod(data[0], 16)
        result.interface_code = code
        result.links = links
        if code:
            result.interface_type = _INTERFACE_NAMES.get(code)
        else:
            result.interface_type = {0: "VGA", 1: "VESA NAVI-V", 2: "VESA NAVI-D"}.get(links)
        result.interface_version = f"{data[1] >> 4}.{data[1] & 15}"
        result.protection = data[5] & 15
        if result.protection:
            result.protection_version = f"{data[6] >> 4}.{data[6] & 15}"
        result.spread = data[7] >> 6
        if result.spread in (1, 2):
            result.spread_percent = (data[7] & 15) / 10
        if code == 1:
            result.lvds_flags = data[8] & 31
            result.signal_flags = data[9] & 7
        elif code == 11:
            result.signal_flags = data[8] & 7
    return result


def _transfer(data: bytes, flags: int) -> DisplayIdEotf:
    if not data:
        raise ValueError("Empty transfer characteristics")
    curves = []
    offset = 1
    parametric = bool(data[0] & 32)
    while offset < len(data):
        count = data[offset]
        if not count or (parametric and count != 5):
            raise ValueError("Invalid transfer characteristics sample count")
        # A sampled curve omits its fixed final point. A parametric curve stores all five values.
        end = offset + count + int(parametric)
        if end > len(data):
            raise ValueError("Truncated transfer characteristics curve")
        curves.append(data[offset + 1:end])
        offset = end
    return DisplayIdEotf(len(curves), data, tuple(curves), flags >> 4)


def _timing_range(data: bytes, v2: bool, flags: int) -> DisplayIdRange:
    minimum = _uint(data, 0, 3) + 1
    maximum = _uint(data, 3, 3) + 1
    if v2:
        high = (data[8] & 3) << 8 if flags & 7 else 0
        return DisplayIdRange(
            minimum, maximum, data[6], data[7] + high, flags=data[8], seamless=bool(data[8] & 128),
        )
    return DisplayIdRange(
        minimum * 10, maximum * 10, data[10], data[11], data[6], data[7], _uint(data, 8), _uint(data, 12), data[14],
        interlaced=bool(data[14] & 128), cvt=bool(data[14] & 64), cvt_rb=bool(data[14] & 32),
        discrete=bool(data[14] & 16),
    )


def _check_range(limits: DisplayIdRange) -> None:
    # Table 4-24 uses absolute values for both 2.x dynamic rates, including zero.
    floor = 0 if limits.min_h_khz is None else 1
    if limits.max_clock_khz < limits.min_clock_khz or not floor <= limits.min_hz <= limits.max_hz:
        raise ValueError(
            f"Invalid DisplayID clock or vertical refresh range "
            f"(clock {limits.min_clock_khz}–{limits.max_clock_khz} kHz, "
            f"vertical {limits.min_hz}–{limits.max_hz} Hz; minimum allowed: {floor} Hz)"
        )
    if limits.min_h_khz is not None and not 0 < limits.min_h_khz <= (limits.max_h_khz or 0):
        raise ValueError(
            f"Invalid DisplayID horizontal frequency range "
            f"({limits.min_h_khz}–{limits.max_h_khz or 0} kHz; must satisfy 0 < min <= max)"
        )


def _adaptive(item: bytes, row: int, slot: int, offset: int) -> DisplayIdAdaptiveSync:
    if item[0] & 8:
        raise ValueError(f"Reserved adaptive sync mode flags 0x{item[0]:02X} (bit 3 must be zero)")
    low, high = item[2], item[3] + 1 + ((item[4] & 3) << 8)
    if low > high:
        raise ValueError(f"Invalid DisplayID adaptive sync refresh range ({low}–{high} Hz; min exceeds max)")
    return DisplayIdAdaptiveSync(
        low, high, bool(item[0] & 1), not bool(item[0] & 16), bool(item[0] & 4), item[1] / 4, item[5] / 4,
        bool(item[0] & 2), bool(item[0] & 32), row, slot, offset, item[6:],
    )


def _codes(r: Record, record_index: int) -> DisplayIdCodeList:
    flags = r.revision or 0
    if r.tag in (7, 8):
        codes = [i + 1 for i in range(len(r.payload) * 8) if r.payload[i // 8] & (1 << (i % 8))]
        return DisplayIdCodeList(_CODE_FAMILIES[r.tag - 7], codes, True, record_index)
    family = flags >> 6
    if family >= len(_CODE_FAMILIES):
        raise ValueError("Reserved timing code family")
    width = 2 if r.tag == 0x23 and flags & 8 else 1
    codes = [displayid_code(r.tag, flags, r.payload[i:i + width]) for i in range(0, len(r.payload), width)]
    return DisplayIdCodeList(_CODE_FAMILIES[family], codes, False, record_index, width == 2)


def _opaque_metadata(tag: int, flags: int) -> bool:
    """Future metadata layouts can be retained, but their field offsets are unknown."""
    if tag == 0x21:
        return bool(flags & 0x7E)
    if tag == 0x0E:
        return (flags & 15) > 1
    if tag == 0x25:
        return flags > 1
    if tag in _RESERVED_HEADER_BITS:
        return bool(flags & 7)
    if tag == 0x2B:
        return bool(flags & ~0x70)
    return tag in (0, 1, 9, 0x0C, 0x0D, 0x0F, 0x12, 0x20, 0x26, 0x29) and flags != 0


_VESA_OUI = bytes.fromhex("3a0292")


def _displayport(data: bytes) -> DisplayIdDisplayPort:
    """Decode VESA Organization revision 0. The OUI uses most significant byte first."""
    if len(data) not in (5, 7):
        raise ValueError(f"Invalid VESA vendor block length: got {len(data)} bytes (expected 5 or 7)")
    port, streams = data[3:5]
    if port & 0x7F not in (0, 1):
        raise ValueError(f"Reserved VESA DisplayPort interface or flags byte 0x{port:02X} (bits 6:1 must be zero)")
    mode, overlap = (streams >> 5) & 3, streams & 15
    if streams & 0x90 or mode == 3 or overlap > 8:
        raise ValueError(
            f"Reserved VESA DisplayPort multi-stream byte 0x{streams:02X} "
            f"(mode {mode}, overlap {overlap} px; allowed mode 0–2, overlap 0–8)"
        )
    if port & 1 and streams:
        raise ValueError(
            f"External DisplayPort must clear multi-SST and pixel overlap (got 0x{streams:02X}, expected 0x00)"
        )
    target = None
    if len(data) == 7:
        integer, fraction = data[5:]
        if fraction > 15 or not (integer == 0 or 8 <= integer <= 16):
            raise ValueError(
                f"Invalid VESA DisplayPort DSC target bits per pixel {integer} + {fraction}/16 "
                "(integer must be 0 or 8–16, fraction 0–15)"
            )
        # DisplayID 2.0 E9 Table B-1 lists zero separately. Keep the raw
        # fraction, but do not infer a usable target from a zero integer.
        if integer:
            target = integer + fraction / 16
    return DisplayIdDisplayPort(
        "DisplayPort" if port & 1 else "eDP", "native" if port & 128 else "sRGB",
        1 << mode, overlap, target,
    )


def stereo_codes(data: bytes, flags: int) -> list[tuple[int, int]]:
    """Check the method and each optional timing-code list (DisplayID 2.1a tables 4-31/32)."""
    sizes = {0: 1, 1: 1, 2: 8, 3: 1, 4: 2, 5: 1, 255: 0}
    if len(data) < 2 or data[1] not in sizes or data[0] != 1 + sizes[data[1]]:
        raise ValueError("Invalid DisplayID stereo interface method or size")
    pos = 1 + data[0]
    if pos > len(data) or bool(flags & 0x40) != (pos < len(data)):
        raise ValueError("DisplayID stereo timing list does not match its header")
    codes: list[tuple[int, int]] = []
    while pos < len(data):
        header = data[pos]
        start = pos + 1
        pos = start + (header & 31)
        if header & 32 or header >> 6 == 3 or pos > len(data):
            raise ValueError("Invalid DisplayID stereo timing list")
        codes.extend((header >> 6, code) for code in data[start:pos])
    return codes


def _check_stereo_parameters(data: bytes) -> None:
    """DisplayID 2.1a Tables 4-33 to 4-39, after the structural size checks."""
    method = data[1]
    if method in (0, 1) and data[2] > 1:
        raise ValueError("Reserved DisplayID stereo polarity or view identity bits")
    if method == 3 and data[2] > 5:
        raise ValueError("Reserved DisplayID dual-interface stereo mirroring or flags")
    if method == 4 and data[2] < 3:
        raise ValueError("DisplayID multi-view stereo requires at least three views")
    if method == 5 and data[2]:
        raise ValueError("DisplayID stacked frame stereo requires view identity zero")


def validate_displayid_record(r: Record, *, content: bool = False) -> None:
    """Validate a known record's boundaries. Opaque tags and future contents remain untouched."""
    from ..signals import displayid_slots

    tag, data, flags = r.tag, r.payload, r.revision or 0
    fmt = f"{displayid_record_label(tag)} at offset {r.offset}"
    if _opaque_metadata(tag, flags):
        if content:
            raise ValueError(f"{fmt} has unsupported flags 0x{flags:02X}")
        return
    if content and flags & _RESERVED_HEADER_BITS.get(tag, 0):
        raise ValueError(f"{fmt} has reserved header bits set")
    if tag in _FIXED_SIZES and len(data) != _FIXED_SIZES[tag]:
        raise ValueError(f"{fmt} must contain {_FIXED_SIZES[tag]} bytes, got {len(data)}")
    if tag in (0, 0x20):
        if len(data) < 12 or 12 + data[11] > len(data):
            raise ValueError(f"{fmt} has a truncated product identity or model string")
    elif tag in _BITMAP_BYTES:
        if not 1 <= len(data) <= _BITMAP_BYTES[tag]:
            raise ValueError(f"{fmt} has an invalid supported mode bitmap size")
    elif tag in _TIMING_TYPES or tag == 0x2B:
        try:
            tuple(displayid_slots(tag, flags, data))
        except ValueError as exc:
            label = displayid_record_label(tag)
            raise ValueError(f"Incomplete DisplayID timing ({label}) at offset {r.offset}: {exc}") from exc
    elif tag == 0x0E:
        _transfer(data, flags)
    elif tag == 0x26:
        if len(data) < 9 or data[8] > 7 or len(data) != 9 + data[8]:
            raise ValueError(f"{fmt} has an invalid interface features length")
    elif tag == 0x27:
        stereo_codes(data, flags)
        if content:
            _check_stereo_parameters(data)
    elif tag == 0x2E:
        if len(data) != 6:
            raise ValueError(f"{fmt}: expected 6 bytes, got {len(data)}")
        if content:
            _brightness_range(data, 0)
    elif tag == 0x7E and not flags:
        if len(data) < 3:
            raise ValueError(f"{fmt} must include the three-byte vendor identifier")
        if data.startswith(_VESA_OUI):
            _displayport(data)
    elif tag == 0x81:
        tuple(cta_collection(data, 0, len(data)))
    if content:
        if tag in (0, 0x20):
            _identity(data, tag == 0x20)
        elif tag in (1, 0x21):
            _params(data, tag == 0x21, flags)
        elif tag in (0x12, 0x28):
            if tag == 0x28 and data[0] & 32:
                raise ValueError("Reserved tile capability bit 5 must be zero")
            _tile(data, tag == 0x28)
        elif tag in (9, 0x25):
            _check_range(_timing_range(data, tag == 0x25, flags))
        elif tag == 0x2B:
            for slot, item in enumerate(displayid_slots(tag, flags, data)):
                _adaptive(item, 0, slot, r.offset + 3 + slot * len(item))


def timing_attributes(tag: int, flags: int, raw: bytes) -> tuple[int, bool, bool]:
    """Decode stereo, 4:2:0 and DSC once for the inspector and timing inventory."""
    field = {3: 3, 4: 3, 0x11: 0, 0x13: 13, 0x22: 3, 0x24: 0, 0x2A: 0}.get(tag)
    stereo = 0 if field is None else (raw[field] >> 5) & 3
    revision = flags & 7
    half = (
        tag == 0x22 and revision >= 2 and bool(raw[3] & 128)
        or tag == 0x23 and revision == 1 and bool(flags & 32)
        or tag == 0x2A and bool(raw[0] & 128)
    )
    return stereo, half, tag == 0x22 and revision >= 1 and bool(flags & 8)


def decode_displayid_timing(raw: bytes, *, type7: bool, flags: int = 0) -> DisplayIdTiming:
    """Decode one physical descriptor. The meaning of bit 7 changed in revision 2."""
    from ..signals import displayid_signal

    width = 20 + (((flags >> 4) & 7) if type7 else 0)
    if len(raw) != width:
        raise ValueError(f"Expected a {width}-byte DisplayID timing")
    signal = displayid_signal(raw, type7)
    hfp, hsync, vfp, vsync, hp, vp = signal.sync
    revision = flags & 7
    mark = bool(raw[3] & 128)
    stereo, half, dsc = timing_attributes(0x22 if type7 else 3, flags, raw)
    return DisplayIdTiming(
        signal.whole_clock_khz, signal.width, signal.h_total - signal.width, hfp, hsync, bool(hp),
        signal.height, signal.v_total - signal.height, vfp, vsync, bool(vp),
        signal.interlaced, mark and not half, timing_type=7 if type7 else 1,
        aspect_code=raw[3] & 15, stereo=stereo, ycbcr420=half,
        dsc_passthrough=dsc, revision=revision, extra=raw[20:],
    )


def _enumerated(
    name: str, signal: Signal, code: int | None, record_index: int, slot: int, offset: int,
) -> DisplayIdEnumeratedTiming:
    return DisplayIdEnumeratedTiming(
        name, signal.width, signal.height, signal.hz, signal.label, code, signal.whole_clock_khz,
        signal.interlaced, record_index=record_index, slot=slot, offset=offset,
        nominal_hz=signal.nominal_hz, h_total=signal.h_total, v_total=signal.v_total, sync=signal.sync,
    )


def _formula_details(entry: DisplayIdEnumeratedTiming, tag: int, raw: bytes) -> None:
    """Keep Type IX and X formula options consistent across native and embedded records."""
    from ..signals import rb3_blanking, type_x_vblank_us

    entry.method = ("cvt", "cvt-rb", "cvt-rb2", "cvt-rb3")[raw[0] & 7]
    if tag == 0x2A:
        if entry.method == "cvt-rb3":
            entry.h_blank, entry.min_vblank_us = rb3_blanking(raw)
            entry.early_vsync = bool(raw[0] & 8)
        elif entry.method == "cvt-rb2":
            entry.min_vblank_us = type_x_vblank_us(raw)


def _decode_modes(
    r: Record, row: int, detailed: list[DisplayIdTiming], others: list[DisplayIdEnumeratedTiming],
    warnings: list[str] | None = None,
) -> None:
    from ..signals import _cta_modes, displayid_signals, displayid_slots

    tag, flags, data = r.tag, r.revision or 0, r.payload
    pos = r.offset + 3
    if tag == 0x81:
        nested = tuple(replace(c, offset=pos + c.offset) for c in cta_collection(data, 0, len(data)))
        for mode in _cta_modes(0, nested, warnings=warnings):
            child = nested[mode.record]
            entry = _enumerated("CTA " + mode.source, mode.signal, mode.code, row, mode.slot, child.offset)
            entry.stereo = mode.displayid_stereo
            entry.ycbcr420 = mode.ycbcr420 or mode.source == "4:2:0 only"
            entry.alternate_rate = mode.fractional_signal is not None
            if child.tag == 7 and child.payload[0] in (0x22, 0x2A):
                # A damaged descriptor can precede a readable slot in the same CTA record.
                kind, revision = child.payload[:2]
                raw = tuple(displayid_slots(kind, revision, child.payload[2:]))[mode.slot]
                if kind == 0x22:
                    entry.aspect_code = raw[3] & 15
                    entry.preferred = bool(raw[3] & 128) and not entry.ycbcr420
                    entry.h_blank = mode.signal.h_total - mode.signal.width
                    entry.v_blank = mode.signal.v_total - mode.signal.height
                else:
                    _formula_details(entry, kind, raw)
            others.append(entry)
        return
    if tag not in _TIMING_TYPES:
        return
    if tag in (3, 0x22):
        for slot, raw in enumerate(displayid_slots(tag, flags, data)):
            try:
                timing = decode_displayid_timing(raw, type7=tag == 0x22, flags=flags)
            except ValueError as error:
                if warnings is None:
                    raise
                warnings.append(f"DisplayID timing at offset {pos}: {error}")
                pos += len(raw)
                continue
            timing.record_index, timing.slot, timing.offset = row, slot, pos
            detailed.append(timing)
            pos += len(raw)
        return
    slots = () if tag in (7, 8) else tuple(displayid_slots(tag, flags, data))
    for slot, signal, code in displayid_signals(tag, flags, data, warnings=warnings):
        at = pos + (sum(map(len, slots[:slot])) if slots else slot // 8)
        entry = _enumerated(_TIMING_TYPES[tag], signal, code, row, slot, at)
        if slots:
            raw = slots[slot]
            if tag in (4, 0x13):
                entry.h_blank = signal.h_total - signal.width
                entry.v_blank = signal.v_total - signal.height
            if tag == 5:
                entry.aspect_code = raw[0] & 15
                entry.method = "cvt-rb" if raw[0] & 16 else "cvt"
            if tag == 0x11:
                entry.method = "cvt-rb2"
            if tag == 0x13 and len(raw) == 17:
                entry.aspect_ratio = raw[14] * 3 / 256
                entry.v_image_size_mm = (1 + (raw[16] >> 4)) * (1 + (_uint(raw, 15) & 4095))
                entry.h_image_size_mm = entry.v_image_size_mm * raw[14] * 3 // 256
            entry.stereo, entry.ycbcr420, _ = timing_attributes(tag, flags, raw)
            if tag in (4, 5, 0x11, 0x13):
                bit = {4: 3, 5: 0, 0x11: 0, 0x13: 2}[tag]
                entry.preferred = bool(raw[bit] & 128)
            if tag in (0x11, 0x24) or (tag == 0x2A and raw[0] & 7 == 2):
                entry.alternate_rate = bool(raw[0] & 16)
            if tag in (0x24, 0x2A):
                _formula_details(entry, tag, raw)
        others.append(entry)


def decode_displayid_records(
    records: tuple[Record, ...], *, warnings: list[str] | None = None,
) -> tuple[list[DisplayIdTiming], list[DisplayIdEnumeratedTiming]]:
    """Decode a collection of DisplayID records, including timing records transported by CTA."""
    detailed: list[DisplayIdTiming] = []
    others: list[DisplayIdEnumeratedTiming] = []
    for row, record in enumerate(records):
        validate_displayid_record(record)
        _decode_modes(record, row, detailed, others, warnings=warnings)
    return detailed, others


def _decode_record(block: DisplayIdBlock, r: Record, row: int) -> None:
    from ..signals import displayid_slots

    tag, data, flags = r.tag, r.payload, r.revision or 0
    if tag == 0x7E and not flags and data.startswith(_VESA_OUI):
        block.displayport.append(_displayport(data))
    elif tag in (0, 0x20):
        if block.product_identity:
            raise ValueError("Duplicate product identity")
        block.product_identity = _identity(data, tag == 0x20)
    elif tag in (1, 0x21):
        if block.display_params:
            raise ValueError("Duplicate display parameters")
        block.display_params = _params(data, tag == 0x21, flags)
        for issue in block.display_params.issues:
            block.parse_warnings.append(f"DisplayID parameters at offset {r.offset}: {issue}")
    elif tag in (0x12, 0x28):
        if block.tiled_topology:
            raise ValueError("Duplicate tile topology")
        tile = _tile(data, tag == 0x28)
        block.tiled_topology = tile
        if tag == 0x28 and data[0] & 32:
            block.parse_warnings.append(f"DisplayID tile at offset {r.offset}: reserved capability bit 5 set")
    elif tag == 0x27:
        _check_stereo_parameters(data)
    elif tag == 0x2E:
        block.brightness_ranges.append(_brightness_range(data, row))
    elif tag in (0x0F, 0x26):
        interface = _interface(data, tag == 0x26)
        interface.record_index = row
        block.interfaces.append(interface)
        if block.interface_features is None:
            block.interface_features = interface
    elif tag == 0x0E:
        transfer = _transfer(data, flags)
        transfer.record_index = row
        block.eotfs.append(transfer)
        block.eotf = transfer  # Preserve the last decoded record for callers of the singular field.
    elif tag in (9, 0x25):
        limits = _timing_range(data, tag == 0x25, flags)
        limits.record_index = row
        _check_range(limits)
        block.timing_ranges.append(limits)
    elif tag == 0x2B:
        for slot, item in enumerate(displayid_slots(tag, flags, data)):
            offset = r.offset + 3 + slot * len(item)
            try:
                block.adaptive_sync.append(_adaptive(item, row, slot, offset))
                if item[0] & 0xC0 or item[4] & 0xFC:
                    block.parse_warnings.append(f"DisplayID adaptive sync at offset {offset}: reserved bits set")
            except ValueError as exc:
                block.parse_warnings.append(f"DisplayID adaptive sync at offset {offset}: {exc}")
    elif tag in (6, 7, 8, 0x23):
        codes = _codes(r, row)
        block.code_lists.append(codes)
        if codes.wide and codes.family == "dmt" and any(
            code in DMT_MODES and dmt_id_from_standard(data[i * 2:i * 2 + 2]) is None
            for i, code in enumerate(codes.codes)
        ):
            block.parse_warnings.append(
                f"DisplayID Type VIII at offset {r.offset} uses a zero-padded DMT ID in a two-byte timing list."
            )
    elif tag == 0x81:
        from .cta import decode_cta_collection
        from .models import CtaBlock

        nested = CtaBlock(raw=data, revision=3)
        decode_cta_collection(nested, tuple(cta_collection(data, 0, len(data))), origin=r.offset + 3, embedded=True)
        block.parse_warnings.extend(nested.parse_warnings)
        for child in nested.records:
            block.nested_cta_records.append(DisplayIdCtaRecord(
                row, child.offset, child.tag, child.payload, child.decoded, child.error,
            ))
    if block.version_major == 1 and not flags:
        for issue, _ in legacy_field_issues(block.raw[1], tag, data):
            block.parse_warnings.append(f"{displayid_record_label(tag)} at offset {r.offset}: {issue}")
    _decode_modes(r, row, block.timings, block.enumerated_timings, block.parse_warnings)


def parse_displayid_block(block: bytes) -> DisplayIdBlock:
    """Inspect one EDID extension. Reject framing errors, report malformed individual records."""
    if len(block) != 128:
        raise ValueError(f"DisplayID block must be 128 bytes, got {len(block)}")
    if block[0] != 0x70:
        raise ValueError(f"Not a DisplayID block: tag=0x{block[0]:02X}")
    if block[2] <= 121:
        end = 5 + block[2]
        for name, checksum, at in (
            ("section", sum(block[1:end + 1]) & 255, end), ("EDID extension", sum(block) & 255, 127),
        ):
            if checksum:
                expected = (block[at] - checksum) & 255
                raise ValueError(
                    f"DisplayID block checksum invalid ({name} checksum byte at offset {at}): "
                    f"stored=0x{block[at]:02X}, expected=0x{expected:02X}, "
                    f"computed=0x{expected:02X} (sum mod 256 = {checksum}, expected 0 mod 256)"
                )
    records = displayid_records(block)
    parsed = DisplayIdBlock(block[1] >> 4, block[1] & 15, block[2], block[3], block[4], [], [], bytes(block))
    version_issue = displayid_version_issue(block[1])
    if version_issue:
        parsed.parse_warnings.append(version_issue)
    for row, r in enumerate(records):
        tag, flags = r.tag, r.revision or 0
        parsed.data_blocks.append(DisplayIdDataBlock(tag, flags, r.payload, r.offset))
        where = f"{displayid_record_label(tag)} at offset {r.offset}"
        if version_issue:
            continue
        misplaced = displayid_tag_issue(block[1], tag)
        if misplaced:
            parsed.parse_warnings.append(f"{where}: {misplaced}")
        if tag in _SUPPLEMENTAL_SIZES and flags in (0, 1):
            if not flags:
                parsed.parse_warnings.append(f"{where}: deprecated AR/VR revision 0")
            size = _SUPPLEMENTAL_SIZES[tag]
            if len(r.payload) != size:
                parsed.parse_warnings.append(f"{where}: expected {size} bytes, got {len(r.payload)}")
        if tag in (0x22, 0x2B) and flags & 0x70:
            parsed.parse_warnings.append(f"{where}: descriptor extension reserved in DisplayID 2.1a")
        if _opaque_metadata(tag, flags):
            parsed.parse_warnings.append(f"{where}: unsupported flags 0x{flags:02X}, retained raw record")
            continue
        if (tag in (0x7E, 0x81) and flags) or flags & _RESERVED_HEADER_BITS.get(tag, 0):
            parsed.parse_warnings.append(f"{where}: unsupported revision or reserved header flags")
        if issue := displayid_timing_issue(tag, flags):
            parsed.parse_warnings.append(f"{where}: {issue}")
            continue
        try:
            # Keep Linux-visible timings at their physical indices. A misplaced
            # identity, range or interface must not replace the section's own data.
            if misplaced and tag not in _TIMING_TYPES:
                validate_displayid_record(r, content=True)
            else:
                validate_displayid_record(r)
                _decode_record(parsed, r, row)
        except ValueError as exc:
            parsed.parse_warnings.append(str(exc) if str(exc).startswith(where) else f"{where}: {exc}")
    if parsed.display_params and parsed.version_major == 1:
        for interface in parsed.interfaces:
            if records[interface.record_index].tag == 0x0F:
                interface.audio_support = bool(parsed.display_params.feature_bits & 128)
    timings: list[DisplayIdTiming | DisplayIdEnumeratedTiming] = [*parsed.timings, *parsed.enumerated_timings]
    for timing in timings:
        if timing.stereo == 3:
            parsed.parse_warnings.append(f"DisplayID timing at offset {timing.offset}: reserved stereo code")
        if timing.aspect_code is not None and timing.aspect_code > 8:
            parsed.parse_warnings.append(f"DisplayID timing at offset {timing.offset}: reserved aspect code")
        if timing.interlaced and timing.v_active % 2:
            parsed.parse_warnings.append(f"DisplayID timing at offset {timing.offset}: odd interlaced frame height")
    return parsed
