"""E-EDID base block and VTB-EXT decoding.

VESA E-EDID Release A revisions 1 and 2, Sections 3.4–3.10.
https://glenwing.github.io/docs/VESA-EEDID-A1.pdf
https://glenwing.github.io/docs/VESA-EEDID-A2.pdf
VESA VTB-EXT Release A, Tables 2-6 through 2-8.
https://glenwing.github.io/docs/VESA-EEDID-VTB-EXT-A.pdf
"""

from __future__ import annotations

import struct
from collections.abc import Iterator

from .._pnp_id_codec import decode_pnp_id
from ..layout import extension_override, vtb_sections
from ..modes import ESTABLISHED_III
from ._common import ASPECT_RATIO_BY_CODE as _ASPECT_RATIO
from ._common import (
    BLOCK_SIZE,
    EDID_HEADER,
    SRGB_CHROMATICITY,
    compute_checksum,
    validate_checksum,
)
from ._common import ESTABLISHED_TIMINGS as _ESTABLISHED_TIMINGS
from .models import (
    BaseBlock,
    BaseBlockFeatures,
    Chromaticity,
    CtaBlock,
    CvtTiming,
    DetailedTiming,
    DisplayDescriptor,
    DisplayIdBlock,
    DisplayInfoBlock,
    DisplayRangeLimits,
    DisplayTransfer,
    EdidData,
    StandardTiming,
    VideoInputDefinition,
    VtbBlock,
)

# DCM 1.0 §§1 and 3 assigned F9h version 03h to the Release A1 base block before A2 Table 3.34.
DCM_HEADER = b"\0\0\0\xf9\0\x03"
DCM_BASE_VERSIONS = (b"\x01\x03", b"\x01\x04")


class _BorderedBaseTiming(DetailedTiming):
    """E-EDID A2 Table 3.21 and §3.12 place both borders outside addressable video and blanking."""

    @property
    def h_total(self) -> int:
        return super().h_total + 2 * self.h_border

    @property
    def frame_v_total(self) -> int:
        return super().frame_v_total + (4 if self.interlaced else 2) * self.v_border


def _parse_detailed_timing(desc: bytes, *, base: bytes = b"") -> DetailedTiming:
    """Supply the base block only for one of its own four descriptor slots."""
    if len(desc) != 18:
        raise ValueError("Expected an 18-byte detailed timing descriptor")
    pixel_clock_khz = ((desc[1] << 8) | desc[0]) * 10
    h_active = desc[2] + ((desc[4] >> 4) << 8)
    h_blanking = desc[3] + ((desc[4] & 0x0F) << 8)
    v_active = desc[5] + ((desc[7] >> 4) << 8)
    v_blanking = desc[6] + ((desc[7] & 0x0F) << 8)
    h_front_porch = desc[8] + ((desc[11] >> 6) << 8)
    h_sync_width = desc[9] + (((desc[11] >> 4) & 0x03) << 8)
    v_front_porch = (desc[10] >> 4) + (((desc[11] >> 2) & 0x03) << 4)
    v_sync_width = (desc[10] & 0x0F) + ((desc[11] & 0x03) << 4)
    h_image_size_mm = desc[12] + ((desc[14] >> 4) << 8)
    v_image_size_mm = desc[13] + ((desc[14] & 0x0F) << 8)
    # E-EDID Table 3.22. The sync mode changes the meaning of bits 2 and 1.
    flags = desc[17]
    sync_type = (flags >> 3) & 3
    stereo = ((flags >> 4) & 6) | (flags & 1)

    # EDID 1.3 §3.12 counts the borders within the old totals. Preserve that
    # interpretation for extension descriptors and standalone CRU editing.
    separate = base[18:20] == b"\x01\x04" and (desc[15] or desc[16])
    timing = _BorderedBaseTiming if separate else DetailedTiming
    return timing(
        pixel_clock_khz=pixel_clock_khz,
        h_active=h_active,
        h_blanking=h_blanking,
        v_active=v_active,
        v_blanking=v_blanking,
        h_front_porch=h_front_porch,
        h_sync_width=h_sync_width,
        v_front_porch=v_front_porch,
        v_sync_width=v_sync_width,
        h_image_size_mm=h_image_size_mm,
        v_image_size_mm=v_image_size_mm,
        h_sync_positive=bool(flags & 2) if sync_type >= 2 else None,
        v_sync_positive=bool(flags & 4) if sync_type == 3 else None,
        interlaced=bool(flags & 0x80),
        h_border=desc[15], v_border=desc[16], sync_type=sync_type, stereo_mode=stereo,
        serrated=bool(flags & 4) if sync_type != 3 else None,
        sync_on_green=not bool(flags & 2) if sync_type < 2 else None,
    )


_DIGITAL_BIT_DEPTH = {
    0: 0,   # undefined
    1: 6,
    2: 8,
    3: 10,
    4: 12,
    5: 14,
    6: 16,
}

_DIGITAL_INTERFACE = {
    1: "DVI",
    2: "HDMI-a",
    3: "HDMI-b",
    4: "MDDI",
    5: "DisplayPort",
}

_DIGITAL_COLOR_TYPE = {
    0: "RGB 4:4:4",
    1: "RGB 4:4:4 + YCrCb 4:4:4",
    2: "RGB 4:4:4 + YCrCb 4:2:2",
    3: "RGB 4:4:4 + YCrCb 4:4:4 + YCrCb 4:2:2",
}

_ANALOG_COLOR_TYPE = {
    0: "Monochrome",
    1: "RGB",
    2: "Non-RGB",
    3: "Undefined",
}


def _parse_features(block: bytes) -> BaseBlockFeatures:
    """The interpretation of bytes 16..24 depends on the EDID revision."""
    modern = block[18:20] == b"\x01\x04"
    model_year = modern and block[16] == 0xFF
    year = block[17] + 1990
    code = block[20]
    digital = bool(code & 128)
    if digital:
        video_input = VideoInputDefinition(
            True,
            _DIGITAL_BIT_DEPTH.get((code >> 4) & 7) if modern else None,
            _DIGITAL_INTERFACE.get(code & 15) if modern else None,
            dfp_compatible=bool(code & 1) if block[18:20] == b"\x01\x03" else None,
        )
    else:
        video_input = VideoInputDefinition(
            False, None, None,
            analog_level=(code >> 5) & 3, blank_to_black_setup=bool(code & 16),
            separate_sync=bool(code & 8), composite_sync=bool(code & 4),
            sync_on_green=bool(code & 2), serration=bool(code & 1),
        )
    width, height = block[21:23]
    aspect = None
    if not width or not height:
        if modern and (width or height):
            aspect = (width + 99) / 100 if width else 100 / (height + 99)
        width = height = 0
    flags = block[24]
    colors = _DIGITAL_COLOR_TYPE if modern and digital else _ANALOG_COLOR_TYPE
    return BaseBlockFeatures(
        video_input=video_input,
        screen_width_cm=width,
        screen_height_cm=height,
        gamma=(block[23] + 100) / 100 if block[23] != 255 else None,
        dpms_standby=bool(flags & 128),
        dpms_suspend=bool(flags & 64),
        dpms_active_off=bool(flags & 32),
        color_type=colors[(flags >> 3) & 3],
        srgb_default=bool(flags & 4),
        preferred_timing_native=modern and bool(flags & 2),
        continuous_frequency=modern and bool(flags & 1),
        manufacture_week=None if model_year else block[16],
        manufacture_year=None if model_year else year,
        model_year=year if model_year else None,
        aspect_ratio=aspect,
        default_gtf=not modern and bool(flags & 1),
        preferred_timing_present=modern or bool(flags & 2),
    )


def parse_range_limits(desc: bytes, revision: int) -> DisplayRangeLimits:
    """Apply Table 3.26 offsets and Table 3.28 CVT quarter-MHz precision."""
    if len(desc) != 18 or desc[:4] != b"\0\0\0\xfd":
        raise ValueError("Expected a display range limits descriptor")
    offsets = desc[4]
    if (revision < 4 and offsets) or offsets > 15 or (offsets & 3) == 1 or (offsets >> 2) == 1:
        raise ValueError("Invalid EDID 1.4 rate offsets for this descriptor or revision")
    clock = desc[9] * 10
    correction = (desc[12] >> 2) / 4 if revision >= 4 and desc[10] == 4 else 0
    return DisplayRangeLimits(
        min_v_rate_hz=desc[5] + (255 if offsets & 1 else 0),
        max_v_rate_hz=desc[6] + (255 if offsets & 2 else 0),
        min_h_rate_khz=desc[7] + (255 if offsets & 4 else 0),
        max_h_rate_khz=desc[8] + (255 if offsets & 8 else 0),
        max_pixel_clock_mhz=clock - correction,
        timing_support=desc[10],
        formula_data=desc[11:18],
    )


CVT_ASPECTS = ("4:3", "16:9", "16:10", "15:9")
CVT_RATES = (50, 60, 75, 85)


def parse_cvt_timing(code: bytes, *, vtb: bool = False) -> CvtTiming | None:
    """Decode a three-byte CVT code, distinguishing a supported 60 Hz RB mode."""
    if len(code) != 3:
        raise ValueError("Expected a three-byte CVT timing code")
    if not any(code):
        return None
    if code[1] & 3 or code[2] & 128 or not code[2] & 31:
        raise ValueError("Invalid three-byte CVT timing code")
    height = 2 * (1 + code[0] + ((code[1] & 240) << 4))
    aspect = CVT_ASPECTS[(code[1] >> 2) & 3]
    if vtb and aspect == "15:9":
        raise ValueError("VTB-EXT reserves aspect code 3")
    preferred = CVT_RATES[(code[2] >> 5) & 3]
    unsupported = None
    rates = [rate for i, rate in enumerate(CVT_RATES) if code[2] & (16 >> i)]
    reduced = bool(code[2] & 1)
    if preferred not in rates and not (preferred == 60 and reduced):
        if not vtb:
            raise ValueError("The preferred CVT refresh rate is not supported")
        # VTB-EXT Table 2-7 specifies a fallback for this older format.
        unsupported = preferred
        preferred = max([*rates, 60] if reduced else rates)
    return CvtTiming(height, aspect, preferred, rates, reduced, unsupported)


def standard_aspects(revision: int) -> tuple[str, ...]:
    return tuple("1:1" if code == 0 and revision < 3 else ratio for code, ratio in _ASPECT_RATIO.items())


def parse_standard_timing(pair: bytes, revision: int, *, offset: int | None = None) -> StandardTiming | None:
    if len(pair) != 2:
        raise ValueError("Expected a two-byte standard timing identifier")
    if pair in (b"\1\1", b"\0\0"):
        return None
    if not pair[0]:
        raise ValueError("Standard timing uses a reserved horizontal size")
    return StandardTiming(
        (pair[0] + 31) * 8, standard_aspects(revision)[pair[1] >> 6], 60 + (pair[1] & 63), offset=offset,
    )


def _standard_list(data: bytes, revision: int, warnings: list[str], *, start: int) -> list[StandardTiming]:
    result = []
    for slot, i in enumerate(range(0, len(data), 2), 1):
        try:
            timing = parse_standard_timing(data[i:i + 2], revision, offset=start + i)
        except ValueError as exc:
            warnings.append(f"Standard timing slot {slot}: {exc}")
        else:
            if timing is not None:
                result.append(timing)
    return result


def parse_vtb_block(raw: bytes, revision: int = 4) -> VtbBlock:
    """Parse all three VTB sections using their declared counts."""
    if not validate_checksum(raw):
        raise ValueError("VTB-EXT checksum invalid")
    dtd, cvt, standard = vtb_sections(raw)
    if any(row[:2] == b"\0\0" for row in dtd):
        raise ValueError("A VTB detailed timing has no pixel clock")
    cvt_rows = [parse_cvt_timing(code, vtb=True) for code in cvt]
    start = 5 + 18 * len(dtd) + 3 * len(cvt)
    rows = [parse_standard_timing(pair, revision, offset=start + i * 2) for i, pair in enumerate(standard)]
    if None in rows or None in cvt_rows:
        raise ValueError("An unused timing was counted in VTB-EXT")
    return VtbBlock(raw, [_parse_detailed_timing(d) for d in dtd],
                    [c for c in cvt_rows if c is not None], [s for s in rows if s is not None])


def descriptor_order_issues(base: BaseBlock) -> Iterator[str]:
    """E-EDID §3.10 requires detailed timings before any display or dummy descriptor."""
    seen_display = False
    for index, descriptor in enumerate(base.descriptors):
        if isinstance(descriptor, DisplayDescriptor):
            seen_display = True
        elif seen_display:
            yield f"Detailed timing at byte {54 + 18 * index} follows a display descriptor"


_DESCRIPTOR_TAG_NAMES = {
    0x10: "Dummy",
    0xF7: "Established Timings III",
    0xF8: "CVT 3-byte timing codes",
    0xF9: "color management data",
    0xFA: "Additional standard timings",
    0xFB: "White point",
    0xFC: "monitor name",
    0xFD: "Display range limits",
    0xFE: "Unspecified text",
    0xFF: "Monitor serial number",
}

_RANGE_FIELD_NAMES = {
    5: "minimum vertical rate",
    6: "maximum vertical rate",
    7: "minimum horizontal rate",
    8: "maximum horizontal rate",
}

_RANGE_FORMULA_NAMES = {
    0: "Default GTF",
    1: "Range limits only",
    2: "Secondary GTF",
    4: "CVT",
}


def _descriptor_label(tag: int) -> str:
    name = _DESCRIPTOR_TAG_NAMES.get(tag)
    return f"{name} descriptor (0x{tag:02X})" if name else f"descriptor 0x{tag:02X}"


def _range_formula_label(code: int) -> str:
    name = _RANGE_FORMULA_NAMES.get(code)
    return f"{name} (formula code 0x{code:02X})" if name else f"formula code 0x{code:02X}"


def range_formula_issues(support: int, data: bytes) -> Iterator[str]:
    """E-EDID A1 table 3.20 and A2 tables 3.26–3.28. Offsets here start at byte 11."""
    if support in (0, 1) and data != b"\n      ":
        yield f"Display range limits need newline (0x0A) and six spaces after the formula flag, found {data.hex(' ')}."
    elif support == 2 and data[0]:
        yield f"Secondary GTF requires a zero reserved byte, found 0x{data[0]:02X}."
    elif support == 4:
        if not data[0] >> 4:
            yield f"Invalid CVT version {data[0] >> 4}.{data[0] & 0x0F} (byte 0x{data[0]:02X}) in the display range."
        # Table 3.28 rounds the pixel clock up to a 10 MHz multiple in byte 9.
        correction = (data[1] >> 2) / 4
        if correction >= 10:
            yield f"CVT clock correction of {correction:g} MHz exceeds 9.75 MHz in the display range."
        if data[3] & 7:
            yield f"Reserved CVT aspect support bits 0x{data[3] & 7:X} in the display range (bits 2:0 must be zero)."
        if data[4] >> 5 > 4 or data[4] & 7:
            yield (
                f"Reserved CVT preference or blanking bits in display range byte 15 "
                f"(0x{data[4]:02X}; preferred aspect code {data[4] >> 5}, reserved low bits 0x{data[4] & 7:X})."
            )
        if data[5] & 15:
            yield f"Reserved CVT scaling bits 0x{data[5] & 15:X} in the display range (bits 3:0 must be zero)."
        if not data[6]:
            yield "The display range must specify a nonzero preferred CVT refresh rate."


def _range_issues(row: bytes, revision: int, features: int) -> Iterator[str]:
    try:
        limits = parse_range_limits(row, revision)
    except ValueError:
        yield f"Invalid display range offsets 0x{row[4]:02X} for EDID 1.{revision}."
    else:
        if limits.min_v_rate_hz > limits.max_v_rate_hz:
            yield f"Inverted vertical display range {limits.min_v_rate_hz}–{limits.max_v_rate_hz} Hz."
        if limits.min_h_rate_khz > limits.max_h_rate_khz:
            yield f"Inverted horizontal display range {limits.min_h_rate_khz}–{limits.max_h_rate_khz} kHz."
        if revision == 4 and limits.max_pixel_clock_mhz <= 0:
            yield "The EDID 1.4 display range has no positive maximum pixel clock."
    if revision == 4:
        for pos in range(5, 9):
            if not row[pos]:
                yield f"The EDID 1.4 display range {_RANGE_FIELD_NAMES[pos]} (byte {pos}) cannot be zero."
        if not features & 1 and row[10] in (0, 2, 4):
            yield f"Display range formula {_range_formula_label(row[10])} requires continuous frequency."
    if row[10] not in ((0, 1, 2, 4) if revision == 4 else (0, 2)):
        allowed = "0, 1, 2, or 4" if revision == 4 else "0 or 2"
        yield f"Reserved display range formula 0x{row[10]:02X} in EDID 1.{revision} (allowed: {allowed})."
    else:
        yield from range_formula_issues(row[10], row[11:])


def _standard_issues(data: bytes, label: str) -> Iterator[str]:
    # Inspection tolerates firmware's 0000 padding. New unused slots must be 0101.
    for slot, i in enumerate(range(0, len(data), 2), 1):
        if not data[i]:
            yield (
                f"Reserved {label} standard timing in slot {slot} (0x00{data[i + 1]:02X}). "
                "Use 0x0101 for an empty slot."
            )


def _header_issue(row: bytes) -> str | None:
    if row[2] or (row[3] != 0xFD and row[4]):
        return f"Reserved header bytes in base {_descriptor_label(row[3])} ({row[:5].hex(' ')})."
    return None


def _descriptor_issues(row: bytes, revision: int, flags: int) -> Iterator[str]:
    """Check the wire fields even if the editor leaves a descriptor opaque."""
    tag = row[3]
    if issue := _header_issue(row):
        yield issue
    if tag in (0xFC, 0xFE, 0xFF):
        text, _, padding = row[5:].partition(b"\n")
        # A1 table 3.19 refers to code page 437. A2 tables 3.24, 3.25 and 3.29 use ASCII.
        if any(c < 32 or (revision == 4 and c > 126) for c in text) or padding.strip(b" "):
            yield (
                f"Invalid text or newline (0x0A) and space padding in {_descriptor_label(tag)} "
                f"({row[5:].hex(' ')})."
            )
    elif tag == 0xFD:
        yield from _range_issues(row, revision, flags)
    elif tag == 0xFB:
        if revision == 4:
            if not row[5] or row[10] in (1, row[5]) or not row[10] and any(row[11:15]):
                yield (
                    f"Invalid white point indices or unused point in {_descriptor_label(tag)} "
                    f"({row[5:15].hex(' ')})."
                )
            if row[6] & 240 or row[11] & 240:
                yield (
                    f"Reserved white point bits in {_descriptor_label(tag)} "
                    f"(byte 6=0x{row[6]:02X}, byte 11=0x{row[11]:02X})."
                )
        if row[15:] != b"\n  ":
            yield (
                f"White point descriptor (0xFB) must end in LF (newline, 0x0A) and two spaces, "
                f"found {row[15:].hex(' ')}."
            )
    elif tag == 0xFA:
        yield from _standard_issues(row[5:17], "additional")
        if row[17] != 10:
            yield (
                f"Additional standard timing descriptor (0xFA) must end in LF (newline, 0x0A), "
                f"found 0x{row[17]:02X}."
            )
    elif tag == 0xF9 and revision in (3, 4):
        if row[5] != 3:
            yield f"Reserved {_descriptor_label(tag)} version 0x{row[5]:02X} (expected 0x03)."
    elif 0x11 <= tag <= (0xF6 if revision == 4 else 0xF9):
        yield f"Reserved {_descriptor_label(tag)} in EDID 1.{revision} ({row[5:].hex(' ')})."
    elif tag == 0xF8:
        if row[5] != 1:
            yield f"Reserved CVT descriptor (0xF8 3-byte timing codes) version 0x{row[5]:02X} (expected 0x01)."
        if not any(row[6:9]):
            yield f"Missing first CVT timing in {_descriptor_label(tag)}."
        for pos in range(6, 18, 3):
            code = row[pos:pos + 3]
            if not code[0] and any(code):
                yield f"Reserved CVT size code in slot {pos // 3 - 1} of {_descriptor_label(tag)} ({code.hex(' ')})."
    elif tag == 0xF7:
        if row[5] != 10:
            yield f"Reserved Established Timings III revision 0x{row[5]:02X} (expected 0x0A)."
        if row[11] & 15 or any(row[12:]):
            yield (
                f"Reserved bits in Established Timings III descriptor (0xF7) "
                f"(byte 11 low nibble 0x{row[11] & 15:X}, trailing {row[12:].hex(' ')})."
            )
    elif tag == 0x10 and revision == 4 and any(row[5:]):
        yield f"Nonzero dummy descriptor (0x10) payload ({row[5:].hex(' ')})."


def _analog_issue(block: bytes) -> str | None:
    if block[18:20] == b"\x01\x04" and not block[20] & 129 and block[20] & 6:
        return f"EDID 1.4 analog composite sync or sync on green lacks vertical serration (0x{block[20] & 6:02X})."
    return None


def _has_extension_transfer(document: EdidData) -> bool:
    """A2 Tables 3.13 and 3.30. HDR format flags alone do not supply a gamma curve."""
    for ext in document.extensions:
        block = ext.decoded
        if isinstance(block, DisplayInfoBlock) and block.curves:
            return True
        if isinstance(block, DisplayIdBlock):
            if block.display_params and block.display_params.gamma is not None:
                return True
            if any(record.has_transfer_data for record in block.eotfs):
                return True
            if any(isinstance(r.decoded, DisplayTransfer) for r in block.nested_cta_records):
                return True
        if isinstance(block, CtaBlock) and any(isinstance(r.decoded, DisplayTransfer) for r in block.records):
            return True
    return False


def base_declaration_issues(document: EdidData) -> Iterator[str]:
    """Report individual declaration defects to compare edits against the source."""
    base = document.base
    b = base.raw
    revision = base.edid_revision
    yield from descriptor_order_issues(base)
    if b[8] & 128 or any(not "A" <= c <= "Z" for c in base.manufacturer_id):
        yield f"Invalid manufacturer ID 0x{b[8:10].hex()}. Use three letters A–Z and clear the reserved bit."
    # A raw record edit must follow the same policy as set_extension_override.
    # Existing one-extension overrides can still be read, replaced or removed.
    override = extension_override(document.raw)
    if override == 1:
        yield (
            "Redundant HF-EEODB (HDMI Forum EDID Extension Override Data Block). "
            "Author an override only for two or more extensions."
        )
    if override is not None and document.raw[129] != 3:
        yield (
            f"HF-EEODB (HDMI Forum EDID Extension Override Data Block) count {override} in CTA revision "
            f"{document.raw[129]}. Use CTA revision 3 so readers agree on the number of extensions."
        )
    # DPVL 1.0 §5.2.1.1. Count each extension so a new copy cannot inherit an old exception.
    if base.edid_version == 1 and revision < 3:
        if b[23] == 255:
            yield "EDID Wizard requires EDID 1.3 or later for clearing gamma."
        for ext in document.extensions:
            if ext.tag == 0x60:
                yield "DPVL-EXT (0x60) requires EDID 1.3 or newer."
    if revision not in (3, 4):
        return
    if revision == 3:
        if b[16] > 53:
            yield f"Invalid EDID 1.3 manufacture week {b[16]}."
        if b[20] & 128 and b[20] & 126:
            yield f"Reserved EDID 1.3 digital input bits 0x{b[20] & 126:02X}."
        # A1 §2.2.1.1 and A2 table 2.4. HF-EEODB has its own count and placement rules.
        if extension_override(document.raw) is None:
            n = len(document.extensions)
            if n > 1 and document.extension(1).tag != 0xF0:
                yield f"EDID 1.3 requires an extension block map in block 1 for {n} extensions."
            if n in (1, 128) and document.extension(n).tag == 0xF0:
                yield f"EDID 1.3 block map {n} has no following data."
            if n >= 128 and document.extension(128).tag != 0xF0:
                yield "EDID 1.3 requires a second block map at block 128."
            if n > 254:
                yield "EDID 1.3 can address at most 254 extension blocks."
    else:
        if 54 < b[16] < 255:
            yield f"Invalid EDID 1.4 manufacture week {b[16]}."
        if b[17] < 16:
            yield f"Invalid EDID 1.4 manufacture or model year {1990 + b[17]}."
        if b[20] & 128:
            if b[20] & 112 == 112:
                yield "Reserved digital input depth code 7 in EDID 1.4."
            if b[20] & 15 > 5:
                yield f"Reserved digital input interface code {b[20] & 15} in EDID 1.4."
        elif issue := _analog_issue(b):
            yield issue
        # A2 Table 3.16 note 5. For digital input the same two feature
        # bits describe color encoding support, with 00 meaning RGB.
        if not b[20] & 128 and not b[24] & 24 and (b[25] or b[26] & 240 or any(b[27:33])):
            yield "EDID 1.4 monochrome displays must set the RGB primary coordinates to zero."
        if not _has_extension_transfer(document):
            if b[23] == 255:
                yield (
                    "EDID 1.4 gamma 0xFF requires transfer data in an extension block "
                    "(0xFF means defined in extension)."
                )
            for descriptor in base.descriptors:
                if isinstance(descriptor, DisplayDescriptor) and descriptor.tag == 0xFB:
                    row = descriptor.raw
                    for pos in (5, 10):
                        if row[pos] and row[pos + 4] == 255:
                            # A2 Table 3.30 ties each gamma to its indexed 10-bit xy pair.
                            # Repairing the reserved high nibble does not change that pair.
                            low, high_x, high_y = row[pos + 1:pos + 4]
                            x = (high_x << 2) | ((low >> 2) & 3)
                            y = (high_y << 2) | (low & 3)
                            yield (
                                f"EDID 1.4 white point {row[pos]} gamma 0xFF requires transfer data in an extension "
                                f"(0xFF means defined in extension). "
                                f"The coordinates are x={x / 1024:.4f}, y={y / 1024:.4f} "
                                f"(x={x}/1024 and y={y}/1024)."
                            )
    if b[24] & 4:
        if b[25:35] != SRGB_CHROMATICITY:
            yield f"The sRGB flag is set, but the chromaticity coordinates differ from sRGB ({b[25:35].hex(' ')})."
        if b[23] != 120:
            # Keep a different raw byte from inheriting an existing exception.
            gamma_text = (
                "defined in extension (0xFF)"
                if b[23] == 255
                else f"{(100 + b[23]) / 100:.2f} (code 0x{b[23]:02X})"
            )
            yield f"The editor uses gamma 2.20 for new EDID sRGB declarations. The file specifies gamma {gamma_text}."
    yield from _standard_issues(b[38:54], "base")
    for descriptor in base.descriptors:
        if isinstance(descriptor, DisplayDescriptor):
            yield from _descriptor_issues(descriptor.raw, revision, b[24])


def _parse_descriptors(block: bytes, *, parsed: BaseBlock | None = None) -> tuple[
    list[DetailedTiming], str | None, str | None, DisplayRangeLimits | None, list[DisplayDescriptor]
]:
    """Keep every physical slot, including unrecognized and duplicate records."""
    detailed: list[DetailedTiming] = []
    other: list[DisplayDescriptor] = []
    warnings = parsed.parse_warnings if parsed else []
    seen: set[int] = set()
    name = serial = None
    limits = None
    for offset in range(54, 126, 18):
        desc = bytes(block[offset:offset + 18])
        if desc[:2] != b"\0\0":
            timing = _parse_detailed_timing(desc, base=block)
            detailed.append(timing)
            if parsed is not None:
                parsed.descriptors.append(timing)
            continue
        tag = desc[3]
        info = DisplayDescriptor(tag, desc)
        if block[18:20] in DCM_BASE_VERSIONS and desc.startswith(DCM_HEADER):
            info.dcm_coefficients = tuple((a3, a2) for a3, a2 in struct.iter_unpack("<hh", desc[6:]))
        if parsed is not None:
            parsed.descriptors.append(info)
        duplicate = tag in seen and tag in (0xFC, 0xFD, 0xFF, 0xF7)
        seen.add(tag)
        if duplicate:
            warnings.append(f"Duplicate base {_descriptor_label(tag)} at byte {offset}")
        if issue := _header_issue(desc):
            warnings.append(f"Byte {offset}: {issue}")
        if tag == 0xFC and not duplicate:
            name = info.text
        elif tag == 0xFF and not duplicate:
            serial = info.text
        elif tag == 0xFD and not duplicate:
            try:
                limits = parse_range_limits(desc, block[19])
            except ValueError as error:
                warnings.append(str(error))
                other.append(info)
        else:
            other.append(info)
            if parsed is None:
                continue
            if tag == 0xFA:
                parsed.additional_standard_timings.extend(
                    _standard_list(desc[5:17], block[19], warnings, start=offset + 5)
                )
            elif tag == 0xF7:
                parsed.established_timings_iii.extend(
                    code for bit, code in enumerate(ESTABLISHED_III) if desc[6 + bit // 8] & (128 >> (bit % 8))
                )
            elif tag == 0xF8:
                for pos in range(6, 18, 3):
                    try:
                        cvt = parse_cvt_timing(desc[pos:pos + 3])
                    except ValueError as error:
                        warnings.append(f"CVT code at byte {offset + pos}: {error}")
                    else:
                        if cvt is not None:
                            parsed.cvt_timings.append(cvt)
    if parsed is not None:
        warnings.extend(descriptor_order_issues(parsed))
    return detailed, name, serial, limits, other


def _parse_established_timings(block: bytes) -> list[str]:
    """Parse established timings bitmap (bytes 35-37)."""
    result: list[str] = []
    for byte_offset, bit, label in _ESTABLISHED_TIMINGS:
        if block[byte_offset] & (1 << bit):
            result.append(label)
    return result


def _parse_standard_timings(block: bytes) -> list[StandardTiming]:
    return _standard_list(block[38:54], block[19], [], start=38)


def _parse_chromaticity(block: bytes) -> Chromaticity:
    """Parse chromaticity coordinates (bytes 25-34)."""
    low1 = block[25]
    low2 = block[26]
    # Extract low 2 bits for each coordinate
    rx_lo = (low1 >> 6) & 0x03
    ry_lo = (low1 >> 4) & 0x03
    gx_lo = (low1 >> 2) & 0x03
    gy_lo = low1 & 0x03
    bx_lo = (low2 >> 6) & 0x03
    by_lo = (low2 >> 4) & 0x03
    wx_lo = (low2 >> 2) & 0x03
    wy_lo = low2 & 0x03
    # High 8 bits are in bytes 27-34 in order: Rx, Ry, Gx, Gy, Bx, By, Wx, Wy
    lows = [rx_lo, ry_lo, gx_lo, gy_lo, bx_lo, by_lo, wx_lo, wy_lo]
    values = [(block[27 + i] << 2 | lows[i]) / 1024.0 for i in range(8)]
    return Chromaticity(
        red_x=values[0], red_y=values[1],
        green_x=values[2], green_y=values[3],
        blue_x=values[4], blue_y=values[5],
        white_x=values[6], white_y=values[7],
    )


def parse_base_block(block: bytes) -> BaseBlock:
    """
    Parse a 128-byte EDID base block.

    Raises ValueError on header mismatch or checksum failure.
    """
    if len(block) != BLOCK_SIZE:
        raise ValueError(f"Base block must be {BLOCK_SIZE} bytes, got {len(block)}")

    if block[:8] != EDID_HEADER:
        raise ValueError(
            f"Invalid EDID header: {block[:8].hex()} "
            f"(expected {EDID_HEADER.hex()})"
        )

    if not validate_checksum(block):
        raise ValueError(
            f"Base block checksum invalid: stored=0x{block[127]:02X}, "
            f"computed=0x{compute_checksum(block):02X}"
        )

    manufacturer_id = decode_pnp_id(block[8:10])
    model_code = struct.unpack_from("<H", block, 10)[0]
    serial_number = struct.unpack_from("<I", block, 12)[0]
    edid_version = block[18]
    edid_revision = block[19]
    extension_count = block[126]
    checksum = block[127]

    result = BaseBlock(
        raw=bytes(block),
        manufacturer_id=manufacturer_id,
        model_code=model_code,
        serial_number=serial_number,
        edid_version=edid_version,
        edid_revision=edid_revision,
        extension_count=extension_count,
        checksum=checksum,
        features=_parse_features(block),
        established_timings=_parse_established_timings(block),
        chromaticity=_parse_chromaticity(block),
    )
    result.standard_timings = _standard_list(block[38:54], edid_revision, result.parse_warnings, start=38)
    if issue := _analog_issue(block):
        result.parse_warnings.append(issue)
    (result.detailed_timings, result.monitor_name, result.monitor_serial,
     result.display_range_limits, result.other_descriptors) = _parse_descriptors(block, parsed=result)
    return result
