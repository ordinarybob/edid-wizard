"""Conformance observations kept separate from lossless parsing and activation.

Existing manufacturer quirks are useful to the editor. They are never edited
as a side effect of opening, saving or modifying a different field.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

from . import _implicit
from ._capabilities import (
    cta_420_vics,
    declaration_issues,
    displayid_420_limit,
    drm_eld_audio,
    drm_mso,
    drm_reads_vdb,
    drm_tile,
    hdmi_sink_profile,
    hdmi_tmds_advice,
    sdr_bound_issues,
    stereo_interfaces,
)
from ._validation_contract import (
    ValidationIssue,
    ValidationScope,
    ValidationTier,
    h_rate_within_integer_bounds,
    rate_within_integer_bounds,
)
from .layout import EXTENSIONS, displayid_header_issue, displayid_order_issue, vtb_sections
from .modes import CTA_MODES, DMT_MODES, DMT_STANDARD_CODES, VideoMode, cta_timing_variants
from .parser import CtaBlock, DisplayIdBlock, DisplayRangeLimits, EdidData, Y420CapabilityMap
from .parser._common import SPEAKERS, SRGB_CHROMATICITY
from .parser.displayid import _PRODUCT_TYPES, _TIMING_TYPES, displayid_version_issue
from .parser.displayinfo import DIGITAL_ZERO_CROSSOVER, digital_zero_crossover
from .parser.models import (
    DisplayIdDisplayParams,
    DisplayIdEnumeratedTiming,
    DisplayIdTiming,
    HdmiAudio,
    HdmiVsdb,
    HfVsdb,
    NativeVideoResolution,
    ProductInformation,
    VideoCapability,
    VtbBlock,
)
from .signals import (
    _DISPLAYID_ASPECTS,
    HDMI_VICS,
    Inventory,
    Mode,
    Signal,
    _formula_signal,
    _table_signal,
    _timing_descriptor,
    displayid_aspect_code,
    drm_standard_signal,
    inventory,
    standard_signal,
    video_code,
)
from .timing import TimingParams, _from_mode

_DISPLAYID_TAG_NAMES = {
    0x00: "Product identification", 0x01: "Display parameters", 0x02: "Color characteristics",
    0x03: "Type I detailed timings", 0x04: "Type II detailed timings", 0x05: "Type III short timings",
    0x06: "Type IV timing codes", 0x07: "VESA DMT bitmap", 0x08: "CTA video bitmap",
    0x09: "Timing range", 0x0A: "Product serial", 0x0B: "ASCII text", 0x0C: "Display device",
    0x0D: "Power sequencing", 0x0E: "Transfer characteristics", 0x0F: "Display interface",
    0x10: "Stereo display", 0x11: "Type V short timings", 0x12: "Tiled display",
    0x13: "Type VI detailed timings", 0x20: "Product identification", 0x21: "Display parameters",
    0x22: "Type VII detailed timings", 0x23: "Type VIII timing codes", 0x24: "Type IX formula timings",
    0x25: "Dynamic timing range", 0x26: "Display interface features", 0x27: "Stereo display",
    0x28: "Tiled display", 0x29: "Container ID", 0x2A: "Type X formula timings",
    0x2B: "Adaptive Sync", 0x2C: "AR/VR head-mounted display", 0x2D: "AR/VR layer",
    0x2E: "Brightness range", 0x7E: "Vendor data", 0x7F: "Vendor data", 0x81: "CTA data blocks",
}


def _speaker_mask_names(mask: int) -> str:
    names = [name.upper().replace("_", "/") for bit, name in enumerate(SPEAKERS) if mask & (1 << bit)]
    return ", ".join(names) if names else "none"


def _omission_hint(ignored: str) -> str:
    if ignored == "DisplayID timings carried in CTA":
        return " Move the timing to a standalone DisplayID 2.x extension or an 18-byte DTD for Linux DRM."
    if ignored == "CTA Video Format Data Block timings":
        return " Add a matching CTA VIC, DTD, or standalone DisplayID timing for Linux DRM."
    if ignored == "extended DisplayID Type VII timings":
        return " Use standard 20-byte Type VII records (revision/flags 0) for Linux DRM."
    if "RBv2/RBv3" in ignored:
        return " Use CVT-RB v1 or a Type VII detailed timing for Linux DRM."
    return ""


@dataclass(frozen=True, slots=True)
class _Observation:
    """A diagnostic stays identifiable when its physical location changes."""

    text: str
    issue: tuple[str, str | int | bytes]
    # Each aggregate range has one observation. Treat its ends independently.
    below: float = 0
    above: float = 0
    tier: ValidationTier = "spec_profile"
    scope: ValidationScope = "export"


def _drm_dtd_size(width: int, height: int, interlaced: bool) -> bool:
    """drm_mode_detailed checks the encoded field height before restoring a frame."""
    return width >= 64 and height >= (128 if interlaced else 64)


def drm_mode_omission(document: EdidData, mode: Mode) -> str:
    """Return the reason generic DRM skips a timing, or an empty string if it reads it."""
    name = mode.source
    signal = mode.signal
    if name.endswith("CTA DisplayID"):
        return "DisplayID timings carried in CTA"
    if name.endswith("Video format"):
        return "CTA Video Format Data Block timings"
    if name in ("VTB CVT", "VTB standard"):
        return f"{name} timings"
    if name.endswith("VIC") and not name.endswith("HDMI VIC") and not drm_reads_vdb(document):
        return "regular CTA video entries for analog inputs or EDID before 1.3"
    # drm_edid.c is_display_descriptor checks the third byte, but not byte 4.
    descriptor = _timing_descriptor(document, mode)
    if descriptor and descriptor[2]:
        return f"{name} descriptors with a nonzero third header byte"
    revision = document.base.edid_revision
    if revision == 0 and name in ("Additional standard", "Established III"):
        return f"{name} descriptors in EDID 1.0"
    if name in ("Standard", "Additional standard"):
        if revision < 2:
            if not drm_standard_signal(document, signal):
                return "standard timings without a DMT match in EDID 1.0 or 1.1"
        elif not signal.pixel_clock_khz:
            return "standard timing code 20 20 (legacy padding)"
    if name == "CVT":
        if revision < 3:
            return "three-byte CVT descriptors before EDID 1.3"
        # drm_cvt_modes reads only bits 1–4. The low three slot bits hold
        # the rate selector within each three-byte code, including bit 0.
        if mode.slot % 8 == 0:
            return "the 60 Hz reduced-blanking bit in three-byte CVT descriptors"
    if name == "DTD":
        if signal.sync[-1] & 32 or not _drm_dtd_size(signal.width, signal.height, signal.interlaced):
            return "stereo or undersized detailed timings"
    elif name.startswith("DisplayID "):
        block = document.extension(mode.block).decoded
        if isinstance(block, DisplayIdBlock):
            row = block.data_blocks[mode.record]
            kind = _TIMING_TYPES[row.tag]
            if row.tag == 0x22 and row.revision & 0x70 and len(row.payload) % 20:
                return "extended DisplayID Type VII timings"
            if row.tag in (0x24, 0x2A):
                if row.revision & 0x70 or row.payload[mode.slot * 6] & 7 > 1:
                    return f"extended or RBv2/RBv3 DisplayID {kind} timings"
            elif row.tag not in (3, 0x22):
                return f"DisplayID {kind} timings"
    return ""


def _cvt_aspect_code(document: EdidData, mode: Mode) -> int:
    """Read the F8 or VTB aspect before horizontal cell rounding can obscure it."""
    if mode.source == "VTB CVT":
        # VTB-EXT §2.5. Three-byte codes immediately follow the detailed timings.
        block = document.extension(mode.block).raw
        offset = 5 + 18 * block[2] + 3 * mode.record
    else:
        block = _timing_descriptor(document, mode)
        offset = 6 + 3 * (mode.slot // 8)
    return (block[offset + 1] >> 2) & 3


def _drm_dtd_signal(s: Signal) -> Signal:
    """drm_mode_detailed adds just addressable and blanking counts, ignoring DTD borders."""
    ht, vt = s.width + s.h_blanking, s.height + s.v_blanking
    if (ht, vt) == (s.h_total, s.v_total):
        return s
    hz = s.whole_clock_khz * (2000 if s.interlaced else 1000) / (ht * vt)
    return Signal(s.width, s.height, hz, s.interlaced, s.pixel_clock_khz, ht, vt, sync=s.sync)


def _dtd_sync(s: Signal) -> tuple[int, ...]:
    hfp, hsw, vfp, vsw, _, _, flags = s.sync
    fields = 2 if s.interlaced else 1
    return hfp, hsw, vfp * fields, vsw * fields, (flags >> 1) & 1, (flags >> 2) & 1


# Linux v6.19 drm_edid.c:161,183,192 and drm_mode_detailed:3535-3585.
# Match both manufacturer bytes and the little-endian product code.
_DTD_FIXED_CLOCK = bytes.fromhex("16 09 80 e7")  # EPIE780, product 59264
_DTD_POSITIVE_SYNC = bytes.fromhex("4c 2d 1d 02")  # SAM021D, product 541
_DTD_FORCED_RB = bytes.fromhex("5a 63 9c 13")  # VSC139C, product 5020


def _drm_panel_dtd(s: Signal, panel_id: bytes) -> Signal:
    """Apply drm_mode_detailed's panel overrides to an encoded or proposed DTD."""
    if panel_id not in (_DTD_FIXED_CLOCK, _DTD_POSITIVE_SYNC, _DTD_FORCED_RB):
        return s
    # Encoded DTDs use per-field pulses. Proposed DTDs already use frame sync.
    sync = _dtd_sync(s) if len(s.sync) == 7 else s.sync
    original = replace(s, sync=sync, nominal_hz=None)
    if panel_id == _DTD_FIXED_CLOCK:
        clock = 10_880
        hz = clock * (2000 if s.interlaced else 1000) / (s.h_total * s.v_total)
        projected = replace(original, pixel_clock_khz=clock, hz=hz)
    elif panel_id == _DTD_POSITIVE_SYNC:
        projected = replace(original, sync=(*sync[:4], 1, 1))
    else:
        # Linux returns CVT-RB before restoring the interlaced frame height.
        height = s.height // 2 if s.interlaced else s.height
        forced = _implicit._cvt(s.width, height, 60, reduced=True)
        projected = replace(_table_signal(forced), nominal_hz=None)
    # Preserve the raw representation when the override has no effect.
    return s if projected == original else projected


def drm_mode_signal(document: EdidData, mode: Mode) -> Signal | None:
    """Interpret one slot as generic DRM does, before deduplication and driver filters."""
    if drm_mode_omission(document, mode):
        return None
    signal = mode.signal
    if mode.source == "DTD":
        return _drm_panel_dtd(_drm_dtd_signal(signal), document.base.raw[8:12])
    if mode.source == "Established" and (signal.width, signal.height) == (1152, 870):
        # edid_est_modes substitutes DMT 15h only for EDID byte 37, bit 7.
        return _table_signal(DMT_MODES[0x15])
    if mode.source in ("Standard", "Additional standard"):
        return drm_standard_signal(document, signal)
    # drm_cvt_modes and drm_mode_displayid_formula both call drm_cvt_mode.
    # The kernel keeps the whole-kHz clock and selects sync from the width
    # before cell rounding. Keep the separate VESA interpretation in inventory.
    if mode.source == "CVT":
        a, b = ((4, 3), (16, 9), (16, 10), (15, 9))[_cvt_aspect_code(document, mode)]
        return _table_signal(_implicit._cvt(signal.height * a // b, signal.height, int(signal.rate)))
    if mode.source in ("DisplayID 24", "DisplayID 2A"):
        section = document.extension(mode.block).decoded
        if isinstance(section, DisplayIdBlock):
            data = section.data_blocks[mode.record].payload
            start = mode.slot * 6  # Extended records and RB2/RB3 are skipped above.
            width = int.from_bytes(data[start + 1:start + 3], "little") + 1
            return _table_signal(_implicit._cvt(width, signal.height, int(signal.rate), reduced=bool(data[start] & 1)))
    return signal


def _alternate_clock(timing: VideoMode) -> int:
    """drm_edid.c:cea_mode_alternate_clock rounds before pixel repetition."""
    if int(timing.actual_refresh_hz + 0.5) % 6:
        return timing.pixel_clock_khz
    numerator, denominator = (1001, 1000) if timing.height in (240, 480) else (1000, 1001)
    repeat = timing.pixel_repetition
    clock = timing.pixel_clock_khz // repeat
    return ((clock * numerator + denominator // 2) // denominator) * repeat


def _faster_vic_clock(mode: Mode) -> Signal | None:
    """Return an alternate clock only when it exceeds both declared rates."""
    s = mode.signal
    if (not mode.source.endswith(("VIC", "4:2:0 only")) or mode.source.endswith("HDMI VIC")
            or s.height not in (240, 480) or mode.code is None):
        return None
    clock = _alternate_clock(CTA_MODES[mode.code])
    hz = clock * (2000 if s.interlaced else 1000) / (s.h_total * s.v_total)
    return replace(s, pixel_clock_khz=clock, hz=hz) if hz > s.ceiling_hz else None


def _vic_wire_signals(vic: int) -> Iterator[Signal]:
    """Apply both DRM clock choices to every permitted vertical timing."""
    variants = cta_timing_variants(vic)
    timing = variants[0]
    for clock in dict.fromkeys((timing.pixel_clock_khz, _alternate_clock(timing))):
        for variant in variants:
            current = variant if clock == timing.pixel_clock_khz else replace(variant, pixel_clock_khz=clock)
            yield replace(_table_signal(current), nominal_hz=None)


def _cta_420_signals(document: EdidData) -> set[Signal]:
    return {signal for vic in cta_420_vics(document) for signal in _vic_wire_signals(vic)}


def _displayid_420_signals(document: EdidData, mode: Mode) -> Iterator[Signal]:
    """Type VIII names a code family. Only a CTA or HDMI VIC carries the VIC clock variants."""
    if mode.source == "DisplayID 23" and mode.code is not None:
        section = document.extension(mode.block).decoded
        if isinstance(section, DisplayIdBlock):
            family = section.data_blocks[mode.record].revision >> 6
            if family in (1, 2):
                yield from _vic_wire_signals(mode.code if family == 1 else HDMI_VICS[mode.code])
                return
    for signal in mode.signals():
        yield replace(signal, nominal_hz=None)


def _matched_cea_clocks(
    s: Signal, has_cta: bool, *, detailed: bool, include_lower: bool,
) -> Iterator[Signal]:
    """DRM snaps DTD clocks, then pairs exact CEA modes before adding DisplayID or inferred modes."""
    # An unpacked DTD has per-field pulses and flags. A proposed DTD already has frame sync.
    sync = _dtd_sync(s) if detailed and len(s.sync) == 7 else s.sync
    for timing in CTA_MODES.values():
        # An EDID DTD never carries DRM_MODE_FLAG_DBLCLK.
        if (timing.pixel_repetition != 1 or s.width != timing.width or s.height != timing.height
                or s.h_total != timing.h_total or s.interlaced != timing.interlaced):
            continue
        match = next((m for m in cta_timing_variants(timing.code) if m.v_total == s.v_total), None)
        if match is None or sync != _table_signal(match).sync:
            continue
        first, other = timing.pixel_clock_khz, _alternate_clock(timing)
        clock = s.whole_clock_khz
        if abs(clock - first) >= abs(clock - other):
            first, other = other, first
        # Only a DTD has the 10 kHz encoding step and corresponding 5 kHz tolerance.
        if abs(clock - first) > (5 if detailed else 0):
            continue
        scale = 2000 if s.interlaced else 1000
        if first > clock or (include_lower and first < clock):
            yield replace(s, pixel_clock_khz=first, hz=first * scale / (s.h_total * s.v_total), sync=sync)
        if has_cta and first != other:
            # DRM builds the partner from the original VIC, even for a longer matched porch.
            base = _table_signal(timing)
            hz = other * scale / (base.h_total * base.v_total)
            if (detailed and hz > s.ceiling_hz) or (include_lower and hz < s.hz):
                yield replace(base, pixel_clock_khz=other, hz=hz, nominal_hz=None)
        return


def drm_mode_projections(
    document: EdidData, modes: Inventory, *, scan_limits: DisplayRangeLimits | None = None,
    outside_range: Callable[[Signal], bool] | None = None,
) -> Iterator[tuple[Mode, Signal]]:
    """Yield the Linux interpretation of each slot after omissions and standard timing suppression."""
    check_lower = scan_limits is not None or outside_range is not None
    # drm_mode_std suppresses an entry if a DTD, three-byte CVT or earlier
    # standard entry already supplies its resolution and rounded field rate.
    # Established timings and CTA VICs are added later in drm_edid.c.
    earlier = {(s.width, s.height, int(s.hz + 0.5))
               for m in modes.modes if m.source in ("DTD", "CVT") and (s := drm_mode_signal(document, m))}
    has_cta = any(ext.tag == 2 or isinstance(ext.decoded, DisplayIdBlock)
                  and any(row.tag == 0x81 for row in ext.decoded.data_blocks) for ext in document.extensions)
    for mode in modes.modes:
        s = mode.signal
        standard = mode.source in ("Standard", "Additional standard")
        if standard and (s.width, s.height, s.rate) in earlier:
            continue
        projected = drm_mode_signal(document, mode)
        if projected is None:
            continue
        if standard:
            earlier.add((projected.width, projected.height, int(projected.hz + 0.5)))
        yield mode, projected
        detailed = mode.source == "DTD"
        # add_alternate_cea_modes runs before add_displayid_detailed_modes.
        # Only include lower clocks that breach a base or extension limit.
        # In-range partners do not need a separate discrete timing claim.
        if detailed or (check_lower and has_cta and not mode.source.startswith("DisplayID ")):
            for variant in _matched_cea_clocks(
                projected, has_cta, detailed=detailed, include_lower=check_lower,
            ):
                below_floor = scan_limits is not None and (
                    variant.hz < scan_limits.min_v_rate_hz or variant.h_rate_khz < scan_limits.min_h_rate_khz
                )
                if variant.hz >= projected.hz or below_floor or (outside_range is not None and outside_range(variant)):
                    yield mode, variant
        if alternate := _faster_vic_clock(mode):
            yield mode, alternate


def drm_mode_aliases(
    document: EdidData, modes: Inventory, *, scan_limits: DisplayRangeLimits | None = None,
) -> Iterator[tuple[Mode, Signal]]:
    """Include lower clock variants when testing scan minima, independently of refresh caps."""
    for mode, projected in drm_mode_projections(document, modes, scan_limits=scan_limits):
        if projected != mode.signal:
            yield mode, projected


def _drm_differences(document: EdidData, modes: Inventory) -> Iterator[_Observation]:
    def describe(signal: Signal) -> str:
        if not signal.pixel_clock_khz:
            return signal.label
        sync = _dtd_sync(signal) if len(signal.sync) == 7 else signal.sync
        horizontal, vertical = ("+" if value else "-" for value in sync[-2:])
        return f"{signal.label}, {float(signal.pixel_clock_khz / 1000):g} MHz, {horizontal}H/{vertical}V sync"

    try:
        for mode, projected in drm_mode_aliases(document, modes):
            change = f"{describe(mode.signal)} as {describe(projected)}"
            yield _Observation(
                f"Block {mode.block}: Generic Linux DRM reads the {mode.source.lower()} timing {change}. "
                "The displayed mode clock or sync polarity may differ from the EDID bytes.",
                ("Linux timing interpretation", change),
                tier="advisory",
                scope="export",
            )
    except ValueError as error:
        # An unusable fallback formula must remain inspectable. Validation
        # calls drm_mode_aliases directly and refuses an unverifiable signal.
        yield _Observation(
            f"Cannot predict a Linux standard timing. {error}",
            ("Linux timing formula", str(error)),
            tier="spec_profile",
            scope="activation",
        )


def _drm_restores_dtd_height(width: int, height: int) -> bool:
    """Frame dimensions recognized by Linux drm_mode_do_interlace_quirk."""
    return (width, height) == (1920, 1080) or (width in (720, 1440, 2880) and height in (480, 576))


def drm_mode_issues(document: EdidData, modes: Inventory) -> tuple[list[str], list[str]]:
    """Return activation errors and nonfatal omissions in the generic Linux DRM reader.

    See drm_mode_do_interlace_quirk, add_cea_modes and add_displayid_detailed_modes
    in https://github.com/torvalds/linux/blob/master/drivers/gpu/drm/drm_edid.c.
    A file may describe formats that a particular driver does not enumerate.
    """
    errors: list[str] = []
    warnings: list[str] = []
    skipped = 0
    for mode in modes.modes:
        name = mode.source
        signal = mode.signal
        location = f"Block {mode.block}"
        ignored = drm_mode_omission(document, mode)
        if ignored:
            if name.startswith("DisplayID "):
                block = document.extension(mode.block).decoded
                if isinstance(block, DisplayIdBlock):
                    location += f", byte {block.data_blocks[mode.record].offset}"
            skipped += 1
            hint = _omission_hint(ignored)
            warnings.append(
                f"{location}: The generic Linux DRM EDID reader skips {ignored} ({signal.label}).{hint}"
            )
        elif name.endswith("4:2:0 only") and not drm_reads_vdb(document):
            # add_cea_modes reads this list directly, independently of update_display_info.
            warnings.append(
                f"{location}: Linux DRM reads {signal.label} without recording the 4:2:0-only restriction; "
                "sources may attempt RGB/4:4:4 output beyond link limits."
            )
        elif name == "DTD" and signal.interlaced:
            if document.base.raw[8:12] == _DTD_FORCED_RB or not _drm_restores_dtd_height(signal.width, signal.height):
                errors.append(
                    f"{location}: Linux DRM reads the field height of {signal.label} as the frame height, "
                    "producing a half-height mode. Use a progressive timing or a supported interlaced resolution."
                )
        elif name.startswith("DisplayID "):
            block = document.extension(mode.block).decoded
            if not isinstance(block, DisplayIdBlock):
                continue
            row = block.data_blocks[mode.record]
            kind = _TIMING_TYPES[row.tag]
            location += f", byte {row.offset}"
            if row.tag == 0x22 and row.revision & 0x70:
                # DRM steps through the entire record in 20-byte units. Four
                # 25-byte descriptors would otherwise be read as five timings.
                errors.append(
                    f"{location}: Linux DRM misreads this extended Type VII record for {signal.label} "
                    "because it steps in 20-byte units instead of reading the extra metadata bytes. "
                    "Use standard 20-byte Type VII records or a DTD."
                )
            elif row.tag in (3, 0x22) and signal.interlaced:
                errors.append(
                    f"{location}: Linux DRM treats interlaced DisplayID {kind} timing {signal.label} "
                    "as progressive. Use a progressive mode or a supported interlaced DTD."
                )
            if max(signal.h_total, signal.v_total) > 65535:
                errors.append(
                    f"{location}: DisplayID {kind} timing {signal.label} totals "
                    f"({signal.h_total}×{signal.v_total}) exceed Linux DRM's 16-bit mode fields (limit 65535)."
                )
    if modes.modes and skipped == len(modes.modes):
        errors.append("No advertised video mode remains usable by the generic Linux DRM EDID reader.")
    return list(dict.fromkeys(errors)), list(dict.fromkeys(warnings))


def _base(document: EdidData) -> Iterator[str]:
    b = document.base.raw
    if b[18] != 1 or b[19] > 4:
        yield f"Unrecognized EDID version {b[18]}.{b[19]}."
    if b[18:20] == b"\x01\x04" and not b[23]:
        yield ("Base gamma byte 00h decodes to 1.00 by the EDID 1.4 formula. "
               "Table 3.13 starts at 01h. Verify the display’s transfer characteristic.")
    # Setting the flag is optional. Invalid affirmative claims are checked by declaration_issues.
    if b[19] >= 3 and b[25:35] == SRGB_CHROMATICITY and not b[24] & 4 and b[23] == 120:
        yield "The chromaticity coordinates match sRGB, but the sRGB flag is clear."


def _displayid_sizes(document: EdidData, params: DisplayIdDisplayParams) -> Iterator[str]:
    width, height = params.h_image_size_um, params.v_image_size_um
    if not width or not height:
        return
    size = f"{width / 1000:g} × {height / 1000:g} mm"
    base = document.base.features
    # Base size is rounded in centimetres. A zero may instead signal an aspect ratio.
    if (base and base.screen_width_cm and base.screen_height_cm and max(width, height) < 2_560_000
            and (abs(width - base.screen_width_cm * 10000) >= 10000
                 or abs(height - base.screen_height_cm * 10000) >= 10000)):
        yield (f"DisplayID image size {size} differs from the base EDID size of "
               f"{base.screen_width_cm} × {base.screen_height_cm} cm.")
    for section in document.extensions:
        block = section.decoded
        if not isinstance(block, (CtaBlock, DisplayIdBlock)):
            continue
        for record in (block.records if isinstance(block, CtaBlock) else block.nested_cta_records):
            native = record.decoded
            if (isinstance(native, NativeVideoResolution) and native.width_mm and native.height_mm
                    and (width, height) != (round(1000 * native.width_mm), round(1000 * native.height_mm))):
                yield (f"DisplayID image size {size} differs from the CTA native image size of "
                       f"{native.width_mm:g} × {native.height_mm:g} mm in extension {section.index}.")


def _brightness_ranges(sections: list[DisplayIdBlock], params: list[DisplayIdDisplayParams]) -> Iterator[str]:
    """Report DisplayID 2.1a Table 4-55 expectations across continuation sections."""
    limits = dict.fromkeys((p.min_luminance, p.max_luminance) for p in params)
    for section in sections:
        for bounds in section.brightness_ranges:
            low = bounds.min_sdr_luminance
            high = bounds.max_suggested_sdr_luminance
            boost = bounds.max_boost_sdr_luminance
            for black, full in limits:
                for label, value, bound in sdr_bound_issues(low, high, black, full):
                    relationship = ("exceeds the native full-coverage maximum" if value > bound
                                    else "is expected to exceed the native minimum")
                    yield f"DisplayID 2Eh {label} SDR luminance ({value:g} cd/m²) {relationship} ({bound:g} cd/m²)."
            if low is not None and any(value is not None and low > value for value in (high, boost)):
                yield f"DisplayID 2Eh Minimum SDR luminance ({low:g} cd/m²) exceeds an SDR maximum."
            if boost is not None and high is not None and boost < high:
                yield (f"DisplayID 2Eh Maximum boost SDR luminance ({boost:g} cd/m²) is below "
                       f"the suggested maximum ({high:g} cd/m²).")
            if boost is not None and boost > 16_777.215:
                yield (f"DisplayID 2Eh Maximum boost SDR luminance ({boost:g} cd/m²) exceeds "
                       "the expected brightness control limit of 16,777.215 cd/m².")


def _legacy_compatibility(
    document: EdidData, sections: list[DisplayIdBlock], timings: list[DisplayIdTiming | DisplayIdEnumeratedTiming],
) -> Iterator[str]:
    """Report edid-decode 1.32.0 expectations separately from mandatory 2.x requirements."""
    physical = [e for e in document.extensions if e.tag == 0x70]
    if physical[0].decoded is sections[0] and not sections[0].product_type:
        yield (
            "The first DisplayID 1.x section uses product type 0 (extension section). "
            "edid-decode expects a nonzero type here."
        )
    # The decoder pools preferred timings across every DisplayID section. A
    # mixed or incompletely decoded chain cannot support this inference.
    if len(physical) != len(sections) or any(s.parse_warnings for s in sections):
        return
    # Only Types I, II, III, V and VI carry this bit. Codes and bitmaps cannot set it.
    can_mark = any(t.timing_type in (1, "Type II", "Type III", "Type V", "Type VI") for t in timings)
    if can_mark and not any(t.preferred for t in timings):
        yield (
            "No DisplayID 1.x timing is marked preferred. "
            "edid-decode checks for a preferred timing separately from the base EDID."
        )


def _displayid(document: EdidData, sections: list[DisplayIdBlock], modes: Inventory) -> Iterator[str]:
    """Check the complete chain. An individual continuation can omit any of these records."""
    first = sections[0]
    if issue := displayid_header_issue([s.raw for s in sections]):
        yield issue
    elif first.extension_count:
        yield "Legacy DisplayID count. EDID extensions use zero in each DisplayID section count."
    if displayid_version_issue(first.raw[1]):
        return
    v2 = first.version_major == 2
    if first.raw[1] in (0x13, 0x21):
        yield (
            f"Nonstandard DisplayID header byte {first.raw[1]:02X}h. "
            "Editions 1.3 and 2.1a use structure bytes 12h and 20h."
        )
    if v2 and any(s.raw[2] != 121 for s in sections):
        yield "Compact DisplayID 2.x section. EDID extensions use a fixed 121-byte data area."
    if v2 and not first.product_type:
        yield "The first DisplayID section has no primary use case."
    elif first.product_type > len(_PRODUCT_TYPES[first.version_major]):
        yield f"DisplayID {first.version_major}.x uses a reserved product type ({first.product_type})."
    # VESA 2.1a §2.1 makes all 1.x data blocks optional in EDID extensions.
    display = v2 and first.product_type in range(2, 9)
    if v2 and first.product_type in (7, 8) and any(
        r.tag in (0x2C, 0x2D) for s in sections for r in s.data_blocks
    ):
        yield "DisplayID headset and layer records belong in standalone DisplayID, outside an EDID extension."
    params = [
        s.display_params for s in sections
        if s.display_params and any(r.tag == (0x21 if v2 else 1) for r in s.data_blocks)
    ]
    if display and not params:
        yield "DisplayID identifies a display but omits its display parameters."
    if len(params) > 1:
        yield "More than one DisplayID section declares display parameters."
    if params:
        yield from _displayid_sizes(document, params[0])
    if v2:
        yield from _brightness_ranges(sections, params)
        if any(span.seamless is False for section in sections for span in section.timing_ranges):
            yield (
                "The DisplayID dynamic range does not advertise seamless changes with a fixed horizontal rate. "
                "Clearing this flag alone does not disable variable refresh."
            )
    native = {(p.h_pixel_count, p.v_pixel_count) for p in params}
    for section in sections:
        for record in section.data_blocks:
            # 1.x Display Device reports counts minus one. Zero means unspecified.
            if record.tag == 0x0C and not record.revision and len(record.payload) == 13:
                x = int.from_bytes(record.payload[2:4], "little")
                y = int.from_bytes(record.payload[4:6], "little")
                native.add((x + 1 if x else 0, y + 1 if y else 0))
    native.discard((0, 0))
    if any(not w or not h for w, h in native):
        yield "DisplayID requires both horizontal and vertical native pixel counts."
    if len(native) > 1:
        yield "DisplayID records disagree on the native pixel dimensions."

    detailed = [t for s in sections for t in s.timings]
    others = [t for s in sections for t in s.enumerated_timings if not t.timing_type.startswith("CTA ")]
    if display and not any(t.timing_type == (7 if v2 else 1) for t in detailed):
        yield f"DisplayID identifies a display but omits a Type {'VII' if v2 else 'I'} detailed timing."
    timings: list[DisplayIdTiming | DisplayIdEnumeratedTiming] = [*detailed, *others]
    if not v2 and not issue:
        yield from _legacy_compatibility(document, sections, timings)
    # The first timing in the base section has priority. Type VII revision
    # 2 uses the former preference bit to declare YCbCr 4:2:0 support.
    if display and not (first.timings or first.enumerated_timings or any(t.preferred for t in timings)):
        yield "DisplayID does not identify a preferred timing."
    if display:
        # CTA can establish 4:2:0 support for Table 3-1. Only native timings
        # participate in the DisplayID clock and restricted-set comparisons.
        explicit = {
            wire for mode in modes.supported() if mode.ycbcr420 and mode.source.startswith("DisplayID ")
            for wire in _displayid_420_signals(document, mode)
        }
        present, minimum = displayid_420_limit(sections)
        if not present:
            if explicit or cta_420_vics(document) or any(mode.ycbcr420 for mode in modes.supported()):
                yield "This display advertises 4:2:0 timings without display interface features in DisplayID."
            return
        if not explicit:
            return
        if minimum is None:
            yield "DisplayID declares 4:2:0 timings but no interface specifies a 4:2:0 color depth."
        elif minimum is not None and (below := [s for s in explicit if s.pixel_clock_khz < minimum]):
            labels = ", ".join(f"{s.label} ({float(s.pixel_clock_khz / 1000):g} MHz)" for s in below)
            yield (
                f"DisplayID declares a 4:2:0 timing below the minimum interface pixel rate "
                f"({minimum / 1000:g} MHz): {labels}."
            )
        if (allowed := _cta_420_signals(document)) and explicit - allowed:
            yield "DisplayID declares a 4:2:0 timing outside the restricted CTA timing set."


_STANDARD_PAIRS = {_table_signal(DMT_MODES[code]): pair for code, pair in DMT_STANDARD_CODES.items()}


def _type_x_interpretations(index: int, block: DisplayIdBlock) -> Iterator[_Observation]:
    """Table 4-23 marks byte 6's refresh and horizontal fields for seven bytes only."""
    for timing in block.enumerated_timings:
        if timing.timing_type != "Type X":
            continue
        row = block.data_blocks[timing.record_index]
        if row.revision != 0x20:
            continue
        start = timing.slot * 8
        raw = row.payload[start:start + 8]
        fields = []
        if raw[6] & 3 and timing.nominal_hz is not None:
            fields.append(f"{timing.nominal_hz:g} Hz")
        if raw[6] & 0x1C and timing.h_blank is not None:
            fields.append(f"{timing.h_blank} pixels of horizontal blanking")
        if fields:
            yield _Observation(
                f"Extension {index}, byte {timing.offset}: this eight-byte Type X timing uses "
                f"{' and '.join(fields)}. Other readers may ignore the optional refresh-rate or "
                "horizontal-blanking fields in descriptor byte 6.",
                ("eight-byte Type X", raw),
            )


def _type_x_preference(document: EdidData, t: DisplayIdEnumeratedTiming) -> bytes | None:
    """CTA-861.7 §6 prefers a two-byte Standard Timing ID when it is equivalent."""
    if t.stereo or t.ycbcr420 or t.alternate_rate:
        return None
    signal = Signal(t.h_active, t.v_active, t.refresh_rate, t.interlaced, t.pixel_clock_khz,
                    t.h_total, t.v_total, t.nominal_hz, t.sync)
    pair = _STANDARD_PAIRS.get(signal)
    base = document.base
    if pair and len(base.standard_timings) < 8:
        # Only suggest a base pair if Linux also interprets it as this signal.
        declared = standard_signal(pair, base.edid_revision, base)
        if declared != signal or drm_standard_signal(document, signal) != signal:
            return None
    return pair


def _fits_dtd(timing: TimingParams, panel_id: bytes) -> bool:
    """Recommend a DTD only when Linux reads the intended signal."""
    if not _drm_dtd_size(timing.h_active, timing.v_active, timing.interlaced):
        return False
    if timing.interlaced and not _drm_restores_dtd_height(timing.h_active, timing.v_active):
        return False
    try:
        fields = timing.as_dtd()
    except ValueError:
        return False
    if fields["pixel_clock_khz"] != timing.pixel_clock_khz:
        return False
    signal = _formula_signal(timing, timing.refresh_rate)
    if _drm_panel_dtd(signal, panel_id) != signal:
        return False
    # Check fixup_detailed_cea_mode_clock in both directions. A separate CTA
    # partner can add another mode without changing this descriptor's clock.
    return not any(_matched_cea_clocks(signal, has_cta=False, detailed=True, include_lower=True))


def _type_i_fits_dtd(t: DisplayIdTiming, panel_id: bytes, *, svd39: bool) -> bool:
    """Compare the signal only. DisplayID preference is a separate declaration."""
    # DisplayID 1.3 §4.13 needs a separate stereo interface block to resolve the method.
    if t.stereo:
        return False
    timing = TimingParams(
        t.pixel_clock_khz, t.h_active, t.h_blank, t.h_front_porch, t.h_sync_width,
        t.v_active, t.v_blank, t.v_front_porch, t.v_sync_width,
        t.h_sync_positive, t.v_sync_positive, t.interlaced,
    )
    if t.aspect_code not in (8, displayid_aspect_code(t.h_active, t.v_active)):
        # E-EDID A2 Table 3.21 note 18 and CTA-861-I §§4.1, 7.2.1. A DTV
        # descriptor can carry the picture ratio in its image size fields.
        x, y = _DISPLAYID_ASPECTS[t.aspect_code]
        if not any(
            timing == _from_mode(variant)
            for mode in CTA_MODES.values()
            if mode.width == t.h_active and mode.height == t.v_active and mode.aspect == f"{x}:{y}"
            for variant in cta_timing_variants(mode.code)
        ):
            return False
    if svd39 and timing.interlaced:
        # CTA-861-I Table 57 can give this DTD 1250 lines with SVD 39.
        # Our DTD reader and Linux restore 1251. Do not recommend either
        # interpretation as a lossless conversion in that context.
        special = _from_mode(CTA_MODES[39])
        if timing == replace(special, v_blanking=special.v_blanking + 1):
            return False
    return _fits_dtd(timing, panel_id)


def _section_fits_dtd(block: DisplayIdBlock, panel_id: bytes, *, svd39: bool) -> bool:
    """Every declared signal in a physical HDMI DisplayID section must be representable."""
    if block.parse_warnings or not (block.timings or block.enumerated_timings):
        return False
    if any(r.tag not in (3, 7) for r in block.data_blocks):
        return False
    if not all(_type_i_fits_dtd(t, panel_id, svd39=svd39) for t in block.timings):
        return False
    # Use the VESA bitmap's DMT identity, never just a width and nominal rate.
    return all(
        t.code is not None and t.code in DMT_MODES and _fits_dtd(_from_mode(DMT_MODES[t.code]), panel_id)
        for t in block.enumerated_timings
    )


def _hdmi_cta_codes(document: EdidData) -> tuple[set[int], set[int], set[int]]:
    """Collect regular VICs, legacy HDMI VICs and extended tags from physical CTA blocks."""
    tags: set[int] = set()
    video: set[int] = set()
    legacy: set[int] = set()
    for ext in document.extensions:
        if not isinstance(ext.decoded, CtaBlock):
            continue
        for row in ext.decoded.records:
            if row.tag == 2:
                video.update(map(video_code, row.payload))
            elif isinstance(row.decoded, HdmiVsdb):
                legacy.update(row.decoded.hdmi_vics)
            elif row.tag == 7 and row.payload:
                tags.add(row.payload[0])
    return video, legacy, tags


def _hdmi_profile_notes(document: EdidData) -> Iterator[str | _Observation]:
    """Check HDMI declarations in the physical extensions."""
    if not hdmi_sink_profile(document):
        return
    for ext in document.extensions:
        if isinstance(ext.decoded, CtaBlock) and (advice := hdmi_tmds_advice(ext.decoded)):
            yield advice
    video, legacy, cta_tags = _hdmi_cta_codes(document)
    # Neither the base interface nor the VSDB establishes an HDMI edition.
    for hdmi, vic in HDMI_VICS.items():
        if (hdmi in legacy) != (vic in video):
            mode_info = CTA_MODES.get(vic)
            vic_label = (
                f"CTA VIC {vic} ({mode_info.width}×{mode_info.height}@{mode_info.refresh_hz:g} Hz)"
                if mode_info else f"CTA VIC {vic}"
            )
            short_missing = f"CTA VIC {vic}" if hdmi in legacy else f"HDMI VIC {hdmi}"
            yield (
                f"HDMI code pairing links {vic_label} with HDMI VIC {hdmi}. "
                f"The physical CTA blocks lack {short_missing}."
            )

    # Keep profile advice distinct from byte-level DisplayID errors.
    other = {ext.tag for ext in document.extensions} - {2, 0x70, 0xF0}
    if other:
        labels = ", ".join(f"{tag:02X}h" for tag in sorted(other))
        names = ", ".join(f"{tag:02X}h = {EXTENSIONS[tag]}" for tag in sorted(other) if tag in EXTENSIONS)
        detail = f" [{names}]" if names else ""
        yield (
            "The HDMI compatibility profile covers only CTA, block map and DisplayID extensions. "
            f"HDMI sources may ignore other extension tags ({labels}){detail}."
        )

    tags: set[int] = set()
    simple: list[int] = []
    sections = [(e.index, e.decoded) for e in document.extensions if isinstance(e.decoded, DisplayIdBlock)]
    # A stereo interface in a continuation can cover the whole DisplayID chain.
    stereo = stereo_interfaces([block for _, block in sections]).all_timings
    panel_id = document.base.raw[8:12]
    for index, block in sections:
        tags.update(record.tag for record in block.data_blocks)
        if block.version_major not in stereo and _section_fits_dtd(block, panel_id, svd39=39 in video):
            simple.append(index)
    if 3 in tags and 0x22 in cta_tags:
        yield "The HDMI compatibility profile prefers CTA Type VII in place of DisplayID Type I. Both are present."
    if 7 in tags and 0x23 in cta_tags:
        yield ("The HDMI compatibility profile prefers CTA Type VIII in place of a DisplayID VESA timing bitmap. "
               "Both are present.")
    if unsupported := tags - {3, 7}:
        labels = ", ".join(f"{tag:02X}h" for tag in sorted(unsupported))
        names = ", ".join(
            f"{tag:02X}h = {_DISPLAYID_TAG_NAMES[tag]}"
            for tag in sorted(unsupported)
            if tag in _DISPLAYID_TAG_NAMES
        )
        detail = f" [{names}]" if names else ""
        yield (
            "The HDMI compatibility profile uses Type I timings (03h) and VESA timing bitmaps (07h). "
            f"HDMI sources may ignore other DisplayID tags ({labels}){detail}."
        )
    if simple:
        label = "extension" if len(simple) == 1 else "extensions"
        locations = ", ".join(map(str, simple))
        yield _Observation(
            f"All timings in DisplayID {label} {locations} fit 18-byte detailed timing descriptors. "
            "The HDMI compatibility profile favors CTA. Check space and preference. "
            "For non-square pixels, set the DTD image dimensions to encode each picture aspect ratio. "
            "Linux may merge identical timings despite different image dimensions. "
            "Keep the matching CTA video codes if both ratios are required.",
            ("HDMI timings fit CTA", 0), above=len(simple),
            tier="advisory",
        )


# Linux 7.4-rc3 hdmi-codec.c, lines 193–280 and 326–380. Keep the lookup
# order. Each row gives the allocation code, required ELD mask and number
# of speaker positions. The requested PCM channel count can be larger.
_ASOC_ALLOCATIONS: dict[int, tuple[tuple[int, int, int], ...]] = {
    2: (
        (0x00, 0x01, 2),
    ),
    4: (
        (0x03, 0x07, 4), (0x02, 0x05, 3), (0x01, 0x03, 3),
    ),
    6: (
        (0x0B, 0x0F, 6), (0x0A, 0x0D, 5), (0x09, 0x0B, 5), (0x08, 0x09, 4), (0x07, 0x17, 5),
        (0x06, 0x15, 4), (0x05, 0x13, 4), (0x04, 0x11, 3),
    ),
    8: (
        (0x13, 0x4F, 8), (0x1F, 0x2F, 8), (0x12, 0x4D, 7), (0x1E, 0x2D, 7), (0x11, 0x4B, 7),
        (0x1D, 0x2B, 7), (0x10, 0x49, 6), (0x1C, 0x29, 6), (0x0F, 0x1F, 7), (0x1B, 0x37, 7),
        (0x0E, 0x1D, 6), (0x1A, 0x35, 6), (0x0D, 0x1B, 6), (0x19, 0x33, 6), (0x0C, 0x19, 5),
        (0x18, 0x31, 5), (0x17, 0x27, 6), (0x16, 0x25, 5), (0x15, 0x23, 5), (0x14, 0x21, 4),
        (0x0B, 0x0F, 6), (0x0A, 0x0D, 5), (0x09, 0x0B, 5), (0x08, 0x09, 4), (0x07, 0x17, 5),
        (0x06, 0x15, 4), (0x05, 0x13, 4), (0x04, 0x11, 3), (0x03, 0x07, 4), (0x02, 0x05, 3),
        (0x01, 0x03, 3),
    ),
}


def _asoc_allocation(eld: int, channels: int) -> tuple[int, int] | None:
    if eld == 0:
        return 0, 2
    for code, mask, count in _ASOC_ALLOCATIONS.get(channels, ()):
        if eld & mask == mask:
            return code, count
    return None


def _extensions(document: EdidData, modes: Inventory) -> Iterator[str | _Observation]:
    selected, maxima = drm_eld_audio(document)
    for channels in maxima:
        if selected is None or channels <= 2:
            continue
        choice = _asoc_allocation(selected, channels)
        if choice is None or choice[1] < channels:
            detail = ("finds no matching allocation" if choice is None
                      else f"selects allocation {choice[0]:02X}h with {choice[1]} speaker positions")
            yield _Observation(
                f"Linux ELD selects speaker mask {selected:02X}h ({_speaker_mask_names(selected)}). "
                f"For {channels}-channel PCM requests, "
                f"the Linux ASoC HDMI codec {detail}. Check the actual audio route.",
                ("selected Linux ELD speaker allocation", bytes([selected, channels])),
                tier="spec_profile",
                scope="activation",
            )
    displayid: dict[int, list[DisplayIdBlock]] = defaultdict(list)
    svds: dict[int, tuple[int, int]] = {}
    maps: list[tuple[int, int, Y420CapabilityMap]] = []
    slots = 0
    first_vic = 0
    has_vfpdb = has_nvrdb = False
    native = 0
    total = len(document.base.detailed_timings)
    for (index, row), wire in modes.invalid_lists.items():
        if not index:  # Base warnings already identify the individual reserved fields.
            continue
        yield _Observation(
            f"Extension {index}, descriptor {row + 1} has an unsupported 0x{wire[3]:02X} timing list header "
            f"({wire[:6].hex(' ')}). It cannot establish display support.",
            ("CTA timing list header", wire),
        )
    for section in document.extensions:
        block = section.decoded
        if digital_zero_crossover(section.raw):
            # Match the interface and mapping used by the export check, even after a move.
            yield _Observation(
                f"Extension {section.index}: {DIGITAL_ZERO_CROSSOVER}",
                ("DI-EXT crossover", bytes((section.raw[2], section.raw[8]))),
            )
        if isinstance(block, VtbBlock):
            _, codes, _ = vtb_sections(section.raw)
            for slot, (wire, timing) in enumerate(zip(codes, block.cvt_timings, strict=True)):
                preferred = timing.unsupported_preference
                if preferred is not None:
                    yield _Observation(
                        f"Extension {section.index}, VTB timing {slot + 1} ({wire.hex(' ').upper()}) "
                        f"prefers {preferred} Hz without listing it as supported. "
                        f"The VTB fallback is {timing.preferred_rate} Hz.",
                        ("VTB preference", wire),
                    )
            continue
        if isinstance(block, DisplayIdBlock):
            displayid[block.version_major].append(block)
            yield from _type_x_interpretations(section.index, block)
        elif isinstance(block, CtaBlock):
            total += len(block.detailed_timings)
            native = max(native, block.raw[3] & 15 if block.revision >= 2 else 0)
        else:
            continue
        for r in (block.records if isinstance(block, CtaBlock) else block.nested_cta_records):
            if r.tag == 2:
                # A native flag does not change the underlying VIC. Keep both
                # slot numbers because 4:2:0 maps refer to physical positions.
                if not slots and r.payload:
                    first_vic = video_code(r.payload[0])
                slots += len(r.payload)
                for pos, value in enumerate(r.payload, r.offset + 1):
                    vic = video_code(value)
                    if vic not in CTA_MODES:
                        continue
                    if vic in svds:
                        previous, at = svds[vic]
                        yield _Observation(
                            f"Extension {section.index}, byte {pos} repeats CTA VIC {vic} from "
                            f"extension {previous}, byte {at}.", ("repeated VIC", vic),
                        )
                    else:
                        svds[vic] = section.index, pos
            if (r.tag == 7 and r.payload[:2] in (b"\x2a\x00", b"\x2a\x10") and isinstance(r.decoded, list)):
                for t in r.decoded:
                    if isinstance(t, DisplayIdEnumeratedTiming) and (pair := _type_x_preference(document, t)):
                        target = "the base block" if len(document.base.standard_timings) < 8 else "CTA Type VIII"
                        yield _Observation(
                            f"Extension {section.index}, byte {r.offset}, Type X slot {t.slot + 1} matches "
                            f"Standard Timing ID {pair.hex(' ').upper()}. CTA-861.7 prefers that code in {target}.",
                            ("Type X standard", pair),
                            tier="advisory",
                        )
            # CTA-861.7 Table 122 sends the most significant octet last.
            # Both IEEE OUI and CID have M=0, even for historical X=1 assignments.
            if isinstance(r.decoded, ProductInformation) and r.decoded.version == 0 and len(r.payload) == 5:
                yield _Observation(
                    f"Extension {section.index}, byte {r.offset} declares CTA product name version 0 "
                    "without a name.",
                    ("empty CTA product name", r.payload[1:4]),
                    tier="advisory",
                )
            if isinstance(r.decoded, ProductInformation) and r.decoded.identifier and r.payload[3] & 1:
                identifier = r.decoded.identifier
                yield _Observation(
                    f"Extension {section.index}, byte {r.offset} has CTA manufacturer ID {identifier}. "
                    "Its first octet has the group bit set. Check the company ID and byte order. "
                    "The product block stores the three bytes least significant first.",
                    ("CTA manufacturer group bit", identifier),
                )
            if isinstance(r.decoded, HfVsdb) and r.decoded.version == 1:
                hf = r.decoded
                if 7 <= hf.max_frl_rate <= 9 or (hf.dsc_1p2 and 7 <= hf.dsc_frl_rate <= 9):
                    yield _Observation(
                        f"Extension {section.index}, byte {r.offset} advertises an FRL rate above 48 Gbit/s. "
                        "Linux DRM 7.4-rc3 decodes this in the EDID, but its SCDC status reader rejects "
                        "live rate codes 7–9. EDID Wizard checks complete lines through 48 Gbit/s. "
                        "Check the negotiated rate and lane lock separately.",
                        ("HDMI SCDC status reader", 7),
                    )
            if isinstance(r.decoded, HfVsdb) and r.decoded.dsc_1p2 and r.decoded.dsc_max_chunk_code == 0:
                yield _Observation(
                    f"Extension {section.index}, byte {r.offset} uses HDMI DSC chunk code 0. "
                    "The editor and libdisplay-info use 1 KiB per line. NVIDIA 620.85.02 records zero. "
                    "Verify compressed modes with the target driver.",
                    ("HDMI DSC chunk code", 0),
                )
            if isinstance(r.decoded, HfVsdb) and r.decoded.dsc_1p2 and r.decoded.dsc_max_slices_code == 7:
                yield _Observation(
                    f"Extension {section.index}, byte {r.offset} uses HDMI DSC slice selector 7. "
                    "The editor and Linux DRM decode 16 slices at 400 MHz. "
                    "NVIDIA 615.71.09 and 620.85.02 read 12 at 600 MHz. Only the latter uses 600 for RGB. "
                    "The editor checks RGB and 4:4:4 at up to 12 slices of 340 Mpixel/s each. "
                    "Check the active refresh rate and color format before confirming a trial.",
                    ("HDMI DSC slice selector", 7),
                )
            if r.tag == 7 and r.payload:
                has_vfpdb |= r.payload[0] == 13
                has_nvrdb |= r.payload[0] == 8
            if isinstance(r.decoded, HdmiAudio) and r.decoded.descriptors:
                yield _Observation(
                    f"Extension {section.index}, byte {r.offset} uses deprecated HDMI 3D audio descriptors. "
                    "This follows edid-decode. Multistream support alone does not require them.",
                    ("legacy HDMI 3D audio", r.payload[2:]),
                    tier="advisory",
                )
            if isinstance(block, CtaBlock) and isinstance(r.decoded, VideoCapability):
                scan = r.decoded.it_overunderscan
                if scan in (1, 2) and (scan == 2) != block.underscan:
                    fixed, default = ("underscan", "overscan") if scan == 2 else ("overscan", "underscan")
                    yield _Observation(
                        f"Extension {section.index}, byte {r.offset} specifies fixed IT {fixed}, "
                        f"but the CTA header defaults to {default}. Check both scan settings.",
                        ("IT scan conflict", scan),
                    )
            if isinstance(r.decoded, Y420CapabilityMap):
                maps.append((section.index, r.offset, r.decoded))
            if r.tag == 4:
                mask = int.from_bytes(r.payload, "little")
                # DRM passes only the low seven bits of the selected speaker byte.
                # Zero takes the stereo fallback. The Raspberry Pi codec also has
                # a two-channel bypass, so this is advice specific to the route.
                if mask & 0x7E and not mask & 1:
                    low = mask & 0x7F
                    effective = selected == low
                    selection = (
                        f"Linux ELD selects speaker mask {low:02X}h ({_speaker_mask_names(low)}). Some"
                        if effective
                        else "If this block supplies the ELD speaker byte, some"
                    )
                    yield _Observation(
                        f"Extension {section.index}, byte {r.offset} omits front left and right. "
                        f"{selection} Linux ASoC HDMI drivers can reject even stereo PCM. "
                        "Check the audio route before editing.",
                        ("ELD without front speakers", low), above=int(effective),
                        tier="spec_profile",
                        scope="activation",
                    )
                if mask & 0x40:
                    yield _Observation(
                        f"Extension {section.index}, byte {r.offset} sets speaker bit 6 (RLC/RRC or BL/BR). "
                        "CTA-861.7 treats it as a legacy alias for BL/BR. The corrected edid-decode "
                        "CTA-861-J map uses bit 3 for LS/RS and bit 6 for BL/BR.",
                        ("speaker bit 6", 6),
                        tier="advisory",
                    )
                # The decoder checks all bits above 6. Only 7–18 have
                # matching positions in the Room Configuration mask.
                if mask & 0x7FF80:
                    detail = ""
                    eld = mask & 0x7F
                    if eld == 0x07:
                        detail = (
                            f" Linux ASoC sees 07h ({_speaker_mask_names(0x07)}) if this block supplies the ELD "
                            "speaker byte. Its HDMI codec has no six-channel PCM match for that byte."
                        )
                    elif eld == 0x0F:
                        detail = (
                            f" Linux ASoC sees 0Fh ({_speaker_mask_names(0x0F)}) if this block supplies the ELD "
                            "speaker byte. Its HDMI codec maps eight-channel PCM to six positions (allocation 0Bh)."
                        )
                    deprecated_names = _speaker_mask_names(mask & 0x7FF80)
                    yield _Observation(
                        f"Extension {section.index}, byte {r.offset} uses deprecated speaker assignments "
                        f"({deprecated_names}) in the edid-decode CTA-861-J check. "
                        "Use Room Configuration for extended speaker positions."
                        + detail,
                        ("speaker assignments", mask & 0x7FFFF),
                        tier="advisory",
                    )
                if mask & 0x80000:
                    yield _Observation(
                        f"Extension {section.index}, byte {r.offset} uses deprecated speaker bit 19 (TPLS/TPRS). "
                        "Room Configuration reserves this bit.",
                        ("legacy speaker bit", 19),
                        tier="advisory",
                    )
            if r.tag == 7 and len(r.payload) >= 3 and r.payload[0] == 5 and r.payload[2] & 0x0E:
                yield _Observation(
                    f"Extension {section.index}, byte {r.offset}: CTA-861.7 reserves the former colorimetry bits "
                    "(MD1–3 in byte 2). Review them in the Colorimetry editor.",
                    ("reserved colorimetry", r.payload[2] & 0x0E),
                    tier="advisory",
                )
    # A regular SVD can describe a raster beyond the 12-bit active fields in an 18-byte DTD.
    first = CTA_MODES.get(first_vic)
    if first and max(first.width, first.height) >= 4096 and not has_vfpdb:
        message = (f"The first regular CTA VIC {first_vic} is {first.width} × {first.height}, too large for an "
                   "18-byte detailed timing. Consider a Video Format Preference Data Block (VFPDB).")
        if not has_nvrdb:
            message += " A Native Video Resolution Data Block (NVRDB) can identify native resolution separately."
        yield _Observation(message, ("large first VIC", first_vic), above=int(not has_nvrdb), tier="advisory")
    if native > total:
        yield f"CTA marks {native} native detailed timings, but the document has only {total}."
    for index, offset, mapping in maps:
        highest = max(mapping.svd_indices, default=-1) + 1
        if not slots:
            yield _Observation(
                f"Extension {index}, byte {offset} has a 4:2:0 capability map without any regular CTA video entries. "
                "Add regular CTA Video Data Block entries (VICs) or remove the unused map.",
                ("map without video", mapping.raw_payload),
            )
        elif highest > slots:
            yield _Observation(
                f"Extension {index}, byte {offset} maps 4:2:0 support to video entry {highest}. "
                f"The document has only {slots} regular CTA video entries.",
                ("out-of-bounds map", mapping.raw_payload), above=highest - slots,
            )
    if issue := displayid_order_issue(e.raw for e in document.extensions):
        yield issue
    yield from _hdmi_profile_notes(document)
    for sections in displayid.values():
        yield from _displayid(document, sections, modes)


def _ranges(document: EdidData, modes: Inventory) -> Iterator[_Observation]:
    for mode in modes.modes:
        requested = mode.requested_vblank_us
        signal = mode.signal
        if requested is not None and (actual := mode.blanking_us) is not None and actual < requested:
            lines = signal.v_total - signal.height
            yield _Observation(
                f"Block {mode.block}: Type X timing {signal.label} requests {requested} µs of vertical blanking. "
                f"The calculated interval is {mode.blanking_text(actual)} µs across {lines} lines.",
                ("Type X blanking", f"{signal.label} {requested}"), below=float(requested - actual),
            )
        if (mode.source in ("Standard", "Additional standard", "VTB standard")
                and mode.signal.sync and mode.signal.sync[0] == 0):
            yield _Observation(
                f"Block {mode.block}: Standard timing {mode.signal.label} "
                "has a predicted horizontal front porch of zero pixels. "
                "Some displays or transmitters may fail to lock onto it.",
                ("zero porch", mode.signal.label),
            )
    limits = document.base.display_range_limits
    if not limits or not modes.modes:
        return
    signals = [s for m in modes.modes for s in m.signals()]
    v_low, v_high = limits.min_v_rate_hz, limits.max_v_rate_hz
    v_floors = [s.floor_hz for s in signals]
    v_ceilings = [s.ceiling_hz for s in signals]
    v_min, v_max = min(v_floors), max(v_ceilings)
    v_below = max(0.0, v_low - v_min) if not rate_within_integer_bounds(v_min, v_min, v_low, float("inf")) else 0.0
    v_above = max(0.0, v_max - v_high) if not rate_within_integer_bounds(v_max, v_max, 0.0, v_high) else 0.0
    if v_below or v_above:
        note = ""
        if document.base.edid_revision < 4 and v_high == 255 and v_max > v_high:
            note = " This EDID revision cannot encode a higher limit."
        offenders = list(dict.fromkeys(
            s.label for s in signals if not rate_within_integer_bounds(s.floor_hz, s.ceiling_hz, v_low, v_high)
        ))
        detail = _format_affected_timings(offenders)
        yield _Observation(
            f"Advertised vertical rates span {v_min:.3f}–{v_max:.3f} Hz. "
            f"The range descriptor lists {v_low}–{v_high} Hz.{note}{detail}",
            ("range", "vertical"), v_below, v_above,
        )
    h_signals = [s for s in signals if s.h_total]
    if h_signals:
        h_low, h_high = limits.min_h_rate_khz, limits.max_h_rate_khz
        h_vals = [s.h_rate_khz for s in h_signals]
        h_min, h_max = min(h_vals), max(h_vals)
        h_below = max(0.0, h_low - h_min) if not h_rate_within_integer_bounds(h_min, h_low, float("inf")) else 0.0
        h_above = max(0.0, h_max - h_high) if not h_rate_within_integer_bounds(h_max, 0.0, h_high) else 0.0
        if h_below or h_above:
            note = ""
            if document.base.edid_revision < 4 and h_high == 255 and h_max > h_high:
                note = " This EDID revision cannot encode a higher limit."
            offenders = list(dict.fromkeys(
                s.label for s in h_signals if not h_rate_within_integer_bounds(s.h_rate_khz, h_low, h_high)
            ))
            detail = _format_affected_timings(offenders)
            yield _Observation(
                f"Advertised horizontal rates span {h_min:.3f}–{h_max:.3f} kHz. "
                f"The range descriptor lists {h_low}–{h_high} kHz.{note}{detail}",
                ("range", "horizontal"), h_below, h_above,
            )
    maximum = float(max(s.pixel_clock_khz for s in signals) / 1000)
    if limits.max_pixel_clock_mhz and maximum > limits.max_pixel_clock_mhz:
        over = list(dict.fromkeys(
            s.label for s in signals if float(s.pixel_clock_khz / 1000) > limits.max_pixel_clock_mhz
        ))
        yield _Observation(
            f"An advertised {maximum:g} MHz timing exceeds the {limits.max_pixel_clock_mhz:g} MHz range descriptor."
            f"{_format_affected_timings(over)}",
            ("range", "pixel clock"), above=maximum - limits.max_pixel_clock_mhz,
        )


def _format_affected_timings(labels: list[str]) -> str:
    if not labels:
        return ""
    shown = ", ".join(labels[:5])
    if len(labels) > 5:
        shown += f", and {len(labels) - 5} more"
    return f" Affected: {shown}."


def _issue_location(text: str) -> str:
    if text.startswith(("Extension ", "Block ")) and ":" in text:
        return text.split(":", 1)[0]
    return ""


def _classify_observation(item: _Observation) -> ValidationIssue:
    kind = item.issue[0]
    text = item.text
    tier: ValidationTier = item.tier
    scope: ValidationScope = item.scope
    if kind == "message" and any(marker in text for marker in (
        "sRGB flag is clear",
        "No DisplayID 1.x timing is marked preferred",
        "uses product type 0 (extension section)",
        "Legacy DisplayID count",
        "Compact DisplayID 2.x section",
        "Nonstandard DisplayID header",
        "HDMI compatibility profile",
        "DisplayID image size",
        "legacy HDMI TMDS clock",
    )) and "HDMI code pairing" not in text:
        tier, scope = "advisory", "export"
    code = kind.lower().replace(" ", "_").replace("-", "_")
    return ValidationIssue(
        code=code,
        tier=tier,
        scope=scope,
        message=text,
        location=_issue_location(text),
    )


def _observations(document: EdidData, modes: Inventory | None = None) -> list[_Observation]:
    """Collect ordinary parser warnings, cross-record issues and unresolved modes once."""
    modes = modes or inventory(document)
    errors, skipped = drm_mode_issues(document, modes)
    extras = [e for e in declaration_issues(document) if not any(w.endswith(e) for w in document.parse_warnings)]
    # The parser and timing inventory both report unknown DisplayID layouts, possibly with different prefixes.
    def _unprefixed_warning(text: str) -> str:
        return text.rsplit(": ", 1)[-1]

    reported = {w.replace("Extension ", "Block ", 1) for w in document.parse_warnings}
    reported_tails = {_unprefixed_warning(w) for w in document.parse_warnings}
    unresolved = [
        issue for issue in modes.unresolved
        if issue not in reported and _unprefixed_warning(issue) not in reported_tails
    ]
    drm_error_obs = [
        _Observation(msg, ("drm_mode_error", msg), tier="hardware_safety", scope="activation")
        for msg in errors
    ]
    drm_skip_obs = [
        _Observation(
            msg,
            ("drm_420_restriction_dropped" if "4:2:0-only restriction" in msg else "drm_mode_skip", msg),
            tier="spec_profile" if "4:2:0-only restriction" in msg else "advisory",
            scope="activation" if "4:2:0-only restriction" in msg else "export",
        )
        for msg in skipped
    ]
    messages: list[str | _Observation] = [
        *document.parse_warnings, *_base(document), *_extensions(document, modes),
        *_ranges(document, modes), *unresolved, *drm_error_obs, *drm_skip_obs,
        *_drm_differences(document, modes), *extras,
    ]
    unique: dict[str, _Observation] = {}
    for message in messages:
        item = _Observation(message, ("message", message)) if isinstance(message, str) else message
        unique.setdefault(item.text, item)
    return list(unique.values())


def observations(document: EdidData, modes: Inventory | None = None) -> list[str]:
    """Show each warning once at its current location."""
    return [item.text for item in _observations(document, modes)]


def classified_observations(edid: EdidData, modes: Inventory | None = None) -> list[ValidationIssue]:
    """Classify each observation into hardware_safety, spec_profile, or advisory."""
    return [_classify_observation(item) for item in _observations(edid, modes)]


def compare_observations(before: EdidData, after: EdidData) -> tuple[list[str], set[str]]:
    """Return current messages and the subset already present, including moved records."""
    previous, current = _observations(before), _observations(after)
    # Reserve exact matches first, so a new copy cannot claim a later, unchanged record.
    exact = set(previous).intersection(current)
    existing = {item.text for item in exact}
    remaining: defaultdict[tuple[str, str | int | bytes], list[_Observation]] = defaultdict(list)
    for item in previous:
        if item not in exact:
            remaining[item.issue].append(item)
    for item in current:
        if item in exact or not remaining.get(item.issue):
            continue
        prior = remaining[item.issue].pop()
        if item.below <= prior.below and item.above <= prior.above:
            existing.add(item.text)
    # These effects are visible on a parsed draft even if another field
    # prevents a checked export. Keep them separate from link validation.
    warnings = [item.text for item in current]
    if any(ext.tag == 0x70 and ext.error for doc in (before, after) for ext in doc.extensions):
        # An unreadable section does not establish that a declaration disappeared.
        return warnings, existing
    prior_streams, next_streams = drm_mso(before)[0], drm_mso(after)[0]
    if prior_streams != next_streams:
        warnings.append(
            f"Linux DRM sees the DisplayID multi-SST stream count change from {prior_streams} to {next_streams}. "
            "Zero means no active stream declaration. Check the panel’s separate eDP link configuration."
        )
    if drm_tile(before) is not None and drm_tile(after) is None:
        warnings.append(
            "Linux DRM will lose the tile topology. The desktop may show separate regions of one display."
        )
    return warnings, existing


_VBLANK_HARD_FLOOR_US = 150.0
_VBLANK_WARN_FLOOR_US = 300.0


@dataclass(frozen=True, slots=True)
class SignalStressFinding:
    """Physical signal-stress hazard that can trigger GPU PHY or monitor TCON lockup."""

    severity: str
    code: str
    message: str


def _vblank_microseconds(signal: Signal) -> float | None:
    if signal.pixel_clock_khz <= 0 or signal.h_total <= 0 or signal.v_blanking <= 0:
        return None
    # detailed_signal stores full-frame v_total/v_active; interlaced blanking spans two fields.
    v_blank_lines = signal.v_blanking // 2 if signal.interlaced else signal.v_blanking
    if v_blank_lines <= 0:
        return None
    # Horizontal lines in vertical blanking * total pixels per line / pixel clock (kHz) -> ms * 1000 = us.
    return (v_blank_lines * signal.h_total * 1000.0) / float(signal.pixel_clock_khz)


def assess_signal_stress(original: EdidData, candidate: EdidData) -> list[SignalStressFinding]:
    """Identify newly added extreme-blanking or multi-axis link+timing stress hazards."""
    from .validation import link_limits

    old_modes = inventory(original)
    new_modes = inventory(candidate)
    old_signals = [s for m in old_modes.supported() for s in m.signals()]
    new_signals = [s for m in new_modes.supported() for s in m.signals()]
    old_vblanks = [v for s in old_signals if (v := _vblank_microseconds(s)) is not None]
    min_old_vblank = min(old_vblanks) if old_vblanks else None
    max_old_clock = max((s.pixel_clock_khz for s in old_signals), default=0)
    old_keys = {
        (s.width, s.height, s.h_total, s.v_total, s.pixel_clock_khz, s.interlaced)
        for s in old_signals
    }

    findings: list[SignalStressFinding] = []
    tighter_added = False
    higher_clock_added = False
    for signal in new_signals:
        key = (signal.width, signal.height, signal.h_total, signal.v_total, signal.pixel_clock_khz, signal.interlaced)
        if key in old_keys:
            continue
        if signal.pixel_clock_khz > max_old_clock:
            higher_clock_added = True
        vblank_us = _vblank_microseconds(signal)
        if vblank_us is None:
            continue
        if min_old_vblank is not None and vblank_us < min_old_vblank:
            tighter_added = True
        if vblank_us < _VBLANK_HARD_FLOOR_US and (min_old_vblank is None or vblank_us < min_old_vblank):
            if signal.pixel_clock_khz > 600_000:
                blanking_advice = (
                    "Use CVT-RB v1 or >= 96 px horizontal blanking on audio-capable HDMI FRL timings above TMDS "
                    "(CVT-RB2 80 px works on DisplayPort, TMDS, or audio-less sinks) to avoid panel TCON/scaler lockup."
                )
            else:
                blanking_advice = (
                    "Use CVT-RB v1 or wider blanking (CVT-RB2 works on DisplayPort, TMDS, or audio-less sinks) "
                    "to avoid panel TCON/scaler lockup."
                )
            findings.append(SignalStressFinding(
                severity="error",
                code="vblank_below_physical_floor",
                message=(
                    f"New timing {signal.label} has a {vblank_us:.1f} us vertical blanking interval "
                    f"(below the {_VBLANK_HARD_FLOOR_US:.0f} us physical sync floor and tighter than the original). "
                    f"{blanking_advice}"
                ),
            ))
        elif vblank_us < _VBLANK_WARN_FLOOR_US and (min_old_vblank is None or vblank_us < min_old_vblank):
            findings.append(SignalStressFinding(
                severity="warning",
                code="vblank_tight_stress",
                message=(
                    f"New timing {signal.label} uses a tight {vblank_us:.1f} us vertical blanking interval "
                    f"(below {_VBLANK_WARN_FLOOR_US:.0f} us). Test with timed recovery before persisting."
                ),
            ))

    old_link = None
    new_link = None
    old_link_error = ""
    new_link_error = ""
    try:
        old_link = link_limits(original)
    except ValueError as exc:
        old_link_error = str(exc)
    try:
        new_link = link_limits(candidate)
    except ValueError as exc:
        new_link_error = str(exc)
    if new_link_error and new_link_error != old_link_error:
        findings.append(SignalStressFinding(
            severity="warning",
            code="link_limits_conflict",
            message=f"Could not evaluate HDMI link parameters on candidate EDID: {new_link_error}",
        ))
    elif old_link is not None and new_link is not None:
        old_conflicts = set(getattr(old_link, "conflicts", ()))
        new_conflicts = [c for c in getattr(new_link, "conflicts", ()) if c not in old_conflicts]
        if new_conflicts:
            findings.append(SignalStressFinding(
                severity="warning",
                code="link_limits_conflict",
                message=f"Candidate introduced conflicting HDMI link capabilities: {'; '.join(new_conflicts)}",
            ))
        link_expanded = (
            new_link.frl > old_link.frl
            or new_link.dsc_frl > old_link.dsc_frl
            or new_link.forum_mhz > old_link.forum_mhz
            or new_link.tmds_mhz > old_link.tmds_mhz
            or bool(new_link.dsc_flags & ~old_link.dsc_flags)
        )
        if link_expanded and (tighter_added or higher_clock_added):
            findings.append(SignalStressFinding(
                severity="warning",
                code="multi_axis_link_timing_jump",
                message=(
                    "Candidate expands HDMI link/compression parameters together with tighter blanking or a higher "
                    "pixel clock. Test link changes and timing changes separately to reduce link-training lockup risk."
                ),
            ))
    return findings


def check_signal_stress_activation(original: bytes, candidate: bytes) -> None:
    """Reject newly introduced extreme sub-floor blanking intervals before live hardware activation."""
    from .parser import parse_edid

    before = parse_edid(original)
    after = parse_edid(candidate)
    for finding in assess_signal_stress(before, after):
        if finding.severity == "error":
            raise ValueError(finding.message)

