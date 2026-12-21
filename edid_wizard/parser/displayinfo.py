"""VESA Display Information Extension A (tag 40h), distinct from DisplayID.

The wire data stays available even when one field is invalid. Version 1 has
no timing descriptors. Its conversion rates are outputs of the panel scaler.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from ._common import BLOCK_SIZE, validate_checksum
from .models import BaseBlock, DisplayInfoBlock, DisplayInfoCurve, EdidData

if TYPE_CHECKING:
    from ..signals import Signal

_INTERFACES = (
    "Analog", "Unspecified digital", "DVI single link", "DVI dual link (high resolution)",
    "DVI dual link (high color)", "DVI consumer electronics", "Plug & Display", "DFP",
    "OpenLDI single link", "OpenLDI dual link", "OpenLDI consumer electronics",
)
_FORMATS = {
    0: "Analog", 0x15: "8 over 8-bit RGB", 0x19: "12 over 12-bit RGB",
    0x24: "24-bit RGB single link", 0x48: "48-bit RGB dual link (high resolution)",
    0x49: "48-bit RGB dual link (high color)",
}
_COLORS = (
    "Unspecified", "BGR", "Y/C NTSC", "Y/C PAL", "Y/C SECAM",
    "YCrCb 293M/294M 4:4:4", "YCrCb 293M/294M 4:2:2", "YCrCb 293M/294M 4:2:0",
    "YCrCb 260M", "YPbPr 240M", "YCrCb 274M", "YPbPr 274M", "BetaCam", "M-2", "Monochrome",
)
_PREFERRED = ("Default only", "BGR", "Y/C", "Component video", "Monochrome")


def _interface_version(data: bytes, warnings: list[str]) -> str | None:
    """The selector indicates numeric version/revision, ASCII letter or calendar date."""
    control, a, b, c = data
    kind, major = control >> 6, control & 63
    if kind != 1 and major:
        warnings.append("Unused interface version bits set at 0x03")
    if kind == 0:
        if a or b or c:
            warnings.append("Unexpected interface version bytes at 0x04–0x06")
        return None
    if kind == 1:
        if a > 99 or c > 99:
            warnings.append("Interface version or revision fractional part exceeds 99")
            return None
        return f"{major}.{a}" + (f" rev {b}.{c}" if b or c else "")
    if kind == 2:
        if b or c:
            warnings.append("Unused interface revision bytes set at 0x05–0x06")
        if not (65 <= a <= 90 or 97 <= a <= 122):
            warnings.append("Expected an ASCII interface letter at 0x04")
            return None
        return chr(a)
    try:
        return date(1990 + a, b, c).isoformat()
    except ValueError:
        warnings.append("Invalid interface date at 0x04–0x06")
        return None


def _curves(data: bytes, warnings: list[str]) -> tuple[DisplayInfoCurve, ...]:
    """Table 3-27. BGR channels start 15 bytes apart even for shorter curves."""
    kind, count = data[0] >> 6, data[0] & 63
    if kind == 0:
        if any(data):
            warnings.append("Unused transfer table at 0x51–0x7E must be zero")
        return ()
    if kind == 3:
        warnings.append("Reserved transfer table type at 0x51")
        return ()
    stride = 45 if kind == 1 else 15
    if not 1 <= count <= stride:
        warnings.append(f"Invalid transfer table count {count} at 0x51 (expected 1–{stride})")
        return ()
    channels = ("White",) if kind == 1 else ("Blue", "Green", "Red")
    curves = []
    for index, channel in enumerate(channels):
        start = 1 + index * stride
        samples = data[start:start + count]
        if 255 in samples:
            warnings.append(f"{channel} transfer table stores the implicit 255 endpoint")
        if any(data[start + count:start + stride]):
            warnings.append(f"Nonzero {channel} transfer table padding")
        curves.append(DisplayInfoCurve(channel, (*samples, 255)))
    return tuple(curves)


DIGITAL_ZERO_CROSSOVER = (
    "DI-EXT crossover 0000h denotes analog input. Use FFFFh for a single link or specify the crossover in MHz."
)


def digital_zero_crossover(raw: bytes) -> bool:
    """Recognize the illustrative digital exception without treating it as a timing constraint."""
    return raw[:2] == b"\x40\x01" and raw[2] != 0 and raw[12:14] == b"\0\0"


def _clock_limits(block: bytes, warnings: list[str]) -> tuple[int | None, int | None, int | None]:
    """Table 3-9 uses little endian words. Read the zero in examples 2 and 4 with separate advice."""
    interface, mapping = block[2], block[8]
    if not interface:
        if any(block[3:14]):
            warnings.append("Analog input has nonzero digital interface data at 0x03–0x0D")
        return None, None, None
    if not mapping:
        warnings.append("Digital input specifies an analog data format at 0x08")
    if interface in (3, 4) and mapping != {3: 0x48, 4: 0x49}[interface]:
        warnings.append("Dual-link DVI interface and data format disagree")
    minimum = block[9]
    maximum = int.from_bytes(block[10:12], "little")
    crossover = int.from_bytes(block[12:14], "little")
    if not 1 <= minimum <= 254 or not minimum <= maximum <= 65534:
        warnings.append("Invalid per-link pixel clock limits at 0x09–0x0B")
    if crossover in (0, 65535):
        if mapping == 0x48:
            warnings.append("Dual-link high-resolution data requires a crossover frequency")
    elif interface in (2, 8) or mapping == 0x24:
        warnings.append("Single-link interface declares a crossover frequency")
    if interface in (2, 8) and mapping in (0x48, 0x49):
        warnings.append("Single-link interface declares a dual-link data format")
    return (
        minimum if 0 < minimum < 255 else None,
        maximum if 0 < maximum < 65535 else None,
        crossover if 0 < crossover < 65535 else None,
    )


def parse_displayinfo_block(block: bytes, *, base: BaseBlock | None = None) -> DisplayInfoBlock:
    """Decode the fixed version 1 layout. Unsupported layouts remain opaque in parse_edid."""
    if len(block) != BLOCK_SIZE or block[0] != 0x40:
        raise ValueError("Expected a 128-byte DI-EXT block with tag 0x40")
    if not validate_checksum(block):
        raise ValueError("Invalid DI-EXT checksum")
    if block[1] != 1:
        raise ValueError(f"Unsupported DI-EXT version {block[1]}")
    block = bytes(block)
    warnings: list[str] = []
    if base and (base.edid_version, base.edid_revision) < (1, 3):
        warnings.append("Requires EDID 1.3 or later")

    def lookup(code: int, names: tuple[str, ...], field: str) -> str:
        if code < len(names):
            return names[code]
        warnings.append(f"Reserved {field} code 0x{code:02X}")
        return f"Reserved (0x{code:02X})"

    def conversion(offset: int, mask: int, axis: str) -> float | None:
        value = int.from_bytes(block[offset:offset + 2], "little")
        if value == 65535 or bool(value) != bool(block[0x15] & mask):
            warnings.append(f"Invalid {axis} conversion frequency at 0x{offset:02X}")
        return value / 100 if 0 < value < 65535 else None

    for offset, mask in ((7, 1), (0x13, 1), (0x15, 31), (0x1E, 3), (0x1F, 127), (0x26, 15)):
        if block[offset] & mask:
            warnings.append(f"Reserved bits set at 0x{offset:02X}")
    for start, end in ((0x27, 0x37), (0x37, 0x48), (0x48, 0x51)):
        if any(block[start:end]):
            warnings.append(f"Reserved bytes at 0x{start:02X}–0x{end - 1:02X} must be zero")

    flags = block[7]
    if flags & 0xC0 == 0x40:
        warnings.append("Data enable polarity set without data enable support at 0x07")
    if block[8] not in _FORMATS:
        warnings.append(f"Reserved data format code 0x{block[8]:02X}")
    minimum, maximum, crossover = _clock_limits(block, warnings)
    device, features, frame = block[0x13:0x16]
    scan = block[0x1A]
    orientation = scan >> 6
    default, preferred = block[0x1B:0x1D]
    # Table 3-20 follows the order of default color codes, most significant bit first.
    mask = int.from_bytes(block[0x1D:0x1F], "big") & 0xFFFC
    colors = tuple(color for i, color in enumerate(_COLORS[1:], 1) if mask & (1 << (16 - i)))
    if mask and 0 < default < len(_COLORS) and _COLORS[default] not in colors:
        warnings.append("Default color decoding absent from capabilities")
    if mask and 0 < preferred < len(_PREFERRED) and (
        len(colors) == 1 or not mask & (0, 0x8000, 0x7000, 0x0FF8, 4)[preferred]
    ):
        warnings.append("Preferred color decoding conflicts with capabilities")
    depths = tuple(value if 1 <= value <= 16 else None for value in block[0x20:0x26])
    for offset in range(0x20, 0x26):
        if block[offset] > 16:
            warnings.append(f"Reserved color depth at 0x{offset:02X}")
    aspects = ("Full", "Zoom", "Squeeze", "Variable")

    return DisplayInfoBlock(
        raw=block, version=block[1], interface_code=block[2],
        interface=lookup(block[2], _INTERFACES, "interface"),
        interface_version=_interface_version(block[3:7], warnings),
        data_enable_high=bool(flags & 64) if flags & 128 else None,
        shift_clock=("Unspecified", "Rising", "Falling", "Both")[flags >> 4 & 3],
        hdcp=bool(flags & 8), double_clocking=bool(flags & 4), packetized_video=bool(flags & 2),
        data_format_code=block[8], data_format=_FORMATS.get(block[8], f"Reserved (0x{block[8]:02X})"),
        min_clock_mhz=minimum, max_clock_mhz=maximum, crossover_mhz=crossover,
        subpixel_layout=lookup(block[14], (
            "Unspecified", "RGB", "BGR", "Quad (green lower left and upper right)",
            "Quad (green lower right and upper left)",
        ), "subpixel layout"),
        subpixel_configuration=lookup(block[15], ("Unspecified", "Delta", "Stripe", "Offset stripe", "Quad"),
                                      "subpixel configuration"),
        subpixel_shape=lookup(block[16], ("Unspecified", "Round", "Square", "Rectangular", "Oval", "Elliptical"),
                              "subpixel shape"),
        horizontal_pitch_mm=block[17] / 100 if block[17] else None,
        vertical_pitch_mm=block[18] / 100 if block[18] else None,
        fixed_pixel_format=bool(device & 128),
        view_direction=("Unspecified", "Direct", "Reflected", "Direct and reflected")[device >> 5 & 3],
        transparent_background=bool(device & 16),
        physical_implementation=("Unspecified", "Group viewing", "Personal display", "Eyepiece")[device >> 2 & 3],
        ddc_ci=bool(device & 2), legacy_modes=bool(features & 128),
        stereo_video=lookup(features >> 4 & 7, ("None", "Field sequential", "Column interleave", "Line interleave"),
                            "stereo video"),
        scaler=bool(features & 8), image_centering=bool(features & 4),
        conditional_update=bool(features & 2), interlaced=bool(features & 1),
        frame_lock=bool(frame & 128), conversion=("None", "Vertical", "Horizontal", "Both")[frame >> 5 & 3],
        vertical_conversion_hz=conversion(0x16, 32, "vertical"),
        horizontal_conversion_khz=conversion(0x18, 64, "horizontal"),
        orientation_type=("Unspecified", "Fixed", "Rotating (default)", "Rotating (current)")[orientation],
        orientation=("Portrait" if scan & 32 else "Landscape") if orientation else None,
        zero_pixel=("Upper left", "Upper right", "Lower left", "Lower right")[scan >> 3 & 3] if orientation else None,
        scan_direction=lookup(scan >> 1 & 3, ("Unspecified", "Fast on major axis", "Fast on minor axis"),
                              "scan direction") if orientation else None,
        standalone_projector=bool(scan & 1) if orientation else None,
        default_color=lookup(default, _COLORS, "default color"),
        preferred_color=lookup(preferred, _PREFERRED, "preferred color"),
        supported_colors=colors, dithering=bool(block[0x1F] & 128),
        bgr_depths=depths[:3], component_depths=depths[3:],
        aspect_modes=tuple(name for i, name in enumerate(aspects) if block[0x26] & (128 >> i)),
        curves=_curves(block[0x51:0x7F], warnings),
        parse_warnings=tuple(f"DI-EXT: {message}" for message in warnings),
    )


def check_displayinfo_timing(signal: Signal, document: EdidData) -> None:
    """Check a new input signal against each original DI-EXT declaration."""
    for ext in document.extensions:
        if ext.tag != 0x40:
            continue
        info = ext.decoded
        if not isinstance(info, DisplayInfoBlock) or info.parse_warnings:
            raise ValueError(f"Cannot verify DI-EXT limits in extension {ext.index}")
        if signal.interlaced and not info.interlaced:
            raise ValueError(f"DI-EXT does not support interlaced input for {signal.label}")
        # Section 1.1 says to ignore digital interface data on an analog input.
        if not document.base.raw[20] & 128 or not info.interface_code:
            continue
        if not signal.pixel_clock_khz or not info.min_clock_mhz or not info.max_clock_mhz:
            raise ValueError(f"Cannot verify DI-EXT pixel clock for {signal.label}")
        # Tables 4-6 and 4-7. High resolution alternates pixels between
        # links above crossover. High color sends parts of the same pixel.
        split = (info.data_format_code == 0x48 and info.crossover_mhz is not None
                 and signal.pixel_clock_khz > info.crossover_mhz * 1000)
        scale = 2000 if split else 1000
        if not info.min_clock_mhz * scale <= signal.pixel_clock_khz <= info.max_clock_mhz * scale:
            raise ValueError(
                f"{signal.label} conflicts with DI-EXT per-link pixel clock limits "
                f"({info.min_clock_mhz}–{info.max_clock_mhz} MHz)"
            )
