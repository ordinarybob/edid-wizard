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
    drm_reads_vdb,
    hdmi_sink_profile,
    sdr_bound_issues,
)
from .layout import displayid_header_issue, displayid_order_issue
from .modes import CTA_MODES, DMT_MODES, DMT_STANDARD_CODES, VideoMode
from .parser import CtaBlock, DisplayIdBlock, DisplayRangeLimits, EdidData, Y420CapabilityMap
from .parser._common import SRGB_CHROMATICITY
from .parser.displayid import _PRODUCT_TYPES, _TIMING_TYPES, displayid_version_issue
from .parser.models import (
    DisplayIdDisplayParams,
    DisplayIdEnumeratedTiming,
    DisplayIdTiming,
    HdmiAudio,
    HfVsdb,
    NativeVideoResolution,
)
from .signals import (
    HDMI_VICS,
    Inventory,
    Mode,
    Signal,
    _table_signal,
    _timing_descriptor,
    displayid_aspect_code,
    inventory,
    standard_signal,
    video_code,
)
from .timing import TimingParams


@dataclass(frozen=True, slots=True)
class _Observation:
    """A diagnostic stays identifiable when its physical location changes."""

    text: str
    issue: tuple[str, str | int | bytes]
    # Each aggregate range has one observation. Treat its ends independently.
    below: float = 0
    above: float = 0


def _drm_standard(document: EdidData, signal: Signal) -> Signal | None:
    base = document.base
    if signal.width == 1366:  # The inventory already applied drm_mode_std's HDTV fixup.
        return signal
    match = _implicit.standard(signal.width, signal.height, int(signal.rate), base.edid_revision,
                               base.display_range_limits, bool(base.raw[20] & 128), drm=True)
    return _table_signal(match) if match else None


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
            if not _drm_standard(document, signal):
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
        if signal.sync[-1] & 32 or signal.width < 64 or signal.height < (128 if signal.interlaced else 64):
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


def drm_mode_signal(document: EdidData, mode: Mode) -> Signal | None:
    """Interpret one slot as generic DRM does, before deduplication and driver filters."""
    if drm_mode_omission(document, mode):
        return None
    signal = mode.signal
    if mode.source == "Established" and (signal.width, signal.height) == (1152, 870):
        # edid_est_modes substitutes DMT 15h only for EDID byte 37, bit 7.
        return _table_signal(DMT_MODES[0x15])
    if mode.source in ("Standard", "Additional standard"):
        return _drm_standard(document, signal)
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


def _extra_porch_lines(vic: int | None) -> int:
    """Maximum extra front-porch lines accepted by drm_edid.c for a CTA format."""
    return 1 if vic in (8, 9, 12, 13) else 2 if vic in (23, 24, 27, 28) else 0


def _vic_wire_signals(vic: int) -> Iterator[Signal]:
    """Exact CTA clock and porch variants. A longer front porch also adds to the frame total."""
    timing = CTA_MODES[vic]
    for clock in dict.fromkeys((timing.pixel_clock_khz, _alternate_clock(timing))):
        for extra in range(_extra_porch_lines(vic) + 1):
            variant = replace(timing, pixel_clock_khz=clock, v_total=timing.v_total + extra,
                              v_front_porch=timing.v_front_porch + extra)
            yield replace(_table_signal(variant), nominal_hz=None)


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


def _dtd_sync(s: Signal) -> tuple[int, ...]:
    hfp, hsw, vfp, vsw, _, _, flags = s.sync
    fields = 2 if s.interlaced else 1
    return hfp, hsw, vfp * fields, vsw * fields, (flags >> 1) & 1, (flags >> 2) & 1


def _matched_cea_clocks(
    s: Signal, has_cta: bool, *, detailed: bool, include_lower: bool,
) -> Iterator[Signal]:
    """DRM snaps DTD clocks, then pairs exact CEA modes before adding DisplayID or inferred modes."""
    sync = _dtd_sync(s) if detailed else s.sync
    for timing in CTA_MODES.values():
        # An EDID DTD never carries DRM_MODE_FLAG_DBLCLK.
        if (timing.pixel_repetition != 1 or s.width != timing.width or s.height != timing.height
                or s.h_total != timing.h_total or s.interlaced != timing.interlaced):
            continue
        extra = s.v_total - timing.v_total
        if not 0 <= extra <= _extra_porch_lines(timing.code):
            continue
        base = _table_signal(timing)
        if sync != (*base.sync[:2], base.sync[2] + extra, *base.sync[3:]):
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
                f"Block {mode.block}: Generic Linux DRM reads the {mode.source.lower()} timing {change}.",
                ("Linux timing interpretation", change),
            )
    except ValueError as error:
        # An unusable fallback formula must remain inspectable. Validation
        # calls drm_mode_aliases directly and refuses an unverifiable signal.
        yield _Observation(f"Cannot predict a Linux standard timing. {error}", ("Linux timing formula", str(error)))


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
            warnings.append(f"{location}: The generic Linux DRM EDID reader skips {ignored}.")
        elif name.endswith("4:2:0 only") and not drm_reads_vdb(document):
            # add_cea_modes reads this list directly, independently of update_display_info.
            warnings.append(f"{location}: Linux DRM reads the timings without recording the 4:2:0-only restriction.")
        elif name == "DTD":
            w, h = signal.width, signal.height
            if signal.interlaced and not ((w, h) == (1920, 1080) or (w in (720, 1440, 2880) and h in (480, 576))):
                errors.append(f"{location}: Linux DRM reads the field height of {signal.label} as the frame height.")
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
                errors.append(f"{location}: Linux DRM misreads this extended Type VII record in 20-byte units.")
            elif row.tag in (3, 0x22) and signal.interlaced:
                errors.append(f"{location}: Linux DRM treats interlaced DisplayID {kind} timings as progressive.")
            if max(signal.h_total, signal.v_total) > 65535:
                errors.append(f"{location}: DisplayID {kind} totals exceed Linux DRM's 16-bit mode fields.")
    if modes.modes and skipped == len(modes.modes):
        errors.append("No advertised video mode remains usable by the generic Linux DRM EDID reader.")
    return list(dict.fromkeys(errors)), list(dict.fromkeys(warnings))


def _base(document: EdidData) -> Iterator[str]:
    b = document.base.raw
    if b[18] != 1 or b[19] > 4:
        yield f"Unrecognized EDID version {b[18]}.{b[19]}."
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
        yield "Nonstandard DisplayID header. Editions 1.3 and 2.1a use structure bytes 12h and 20h."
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
    elif any(s.tiled_topology for s in sections) and not any(s.product_identity for s in sections):
        yield "A tiled DisplayID layout requires a product identification record."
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
        # Embedded CTA timings follow CTA rules.
        explicit = {
            wire for mode in modes.supported() if mode.ycbcr420 and mode.source.startswith("DisplayID ")
            for wire in _displayid_420_signals(document, mode)
        }
        if not explicit:
            return
        present, minimum = displayid_420_limit(sections)
        if not present:
            yield "DisplayID declares 4:2:0 timings without display interface features."
        elif minimum is None:
            yield "DisplayID declares 4:2:0 timings but no interface specifies a 4:2:0 color depth."
        elif any(s.pixel_clock_khz < minimum for s in explicit):
            yield "DisplayID declares a 4:2:0 timing below the minimum interface pixel rate."
        if present and (allowed := _cta_420_signals(document)) and explicit - allowed:
            yield "DisplayID declares a 4:2:0 timing outside the restricted CTA timing set."


_STANDARD_PAIRS = {_table_signal(DMT_MODES[code]): pair for code, pair in DMT_STANDARD_CODES.items()}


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
        if declared != signal or _drm_standard(document, signal) != signal:
            return None
    return pair


def _type_i_fits_dtd(t: DisplayIdTiming) -> bool:
    """Compare the signal only. DisplayID preference is a separate declaration."""
    if t.interlaced or t.stereo or t.aspect_code not in (8, displayid_aspect_code(t.h_active, t.v_active)):
        return False
    timing = TimingParams(
        t.pixel_clock_khz, t.h_active, t.h_blank, t.h_front_porch, t.h_sync_width,
        t.v_active, t.v_blank, t.v_front_porch, t.v_sync_width,
        t.h_sync_positive, t.v_sync_positive, t.interlaced,
    )
    try:
        return timing.as_dtd()["pixel_clock_khz"] == t.pixel_clock_khz
    except ValueError:
        return False


def _hdmi_profile_notes(document: EdidData) -> Iterator[str | _Observation]:
    """HDMI 2.1b Amendment A2 §10.3.11. Check physical extensions, not CTA timing records."""
    if not hdmi_sink_profile(document):
        return
    other = {ext.tag for ext in document.extensions} - {2, 0x70, 0xF0}
    if other:
        labels = ", ".join(f"{tag:02X}h" for tag in sorted(other))
        yield (
            "HDMI 2.1b A2 allows only CTA, block map and DisplayID extensions. "
            f"HDMI sources may ignore other extension tags ({labels})."
        )

    unsupported: set[int] = set()
    simple: list[int] = []
    for ext in document.extensions:
        block = ext.decoded
        if not isinstance(block, DisplayIdBlock):
            continue
        tags = {record.tag for record in block.data_blocks}
        unsupported.update(tags - {3, 7})
        if (tags == {3} and block.timings and not block.parse_warnings
                and all(_type_i_fits_dtd(t) for t in block.timings)):
            simple.append(ext.index)
    if unsupported:
        labels = ", ".join(f"{tag:02X}h" for tag in sorted(unsupported))
        yield (
            "HDMI 2.1b A2 limits DisplayID extensions to Type I timings (03h) and VESA timing bitmaps (07h). "
            f"HDMI sources may ignore other DisplayID tags ({labels})."
        )
    if simple:
        label = "extension" if len(simple) == 1 else "extensions"
        locations = ", ".join(map(str, simple))
        yield _Observation(
            f"All Type I timings in DisplayID {label} {locations} fit 18-byte detailed timing descriptors. "
            "HDMI 2.1b A2 calls for listing them in CTA. Review any timing preference separately.",
            ("HDMI Type I timings fit CTA", 0), above=len(simple),
        )


def _extensions(document: EdidData, modes: Inventory) -> Iterator[str | _Observation]:
    displayid: dict[int, list[DisplayIdBlock]] = defaultdict(list)
    svds: dict[int, tuple[int, int]] = {}
    maps: list[tuple[int, int, Y420CapabilityMap]] = []
    slots = 0
    first_vic = 0
    has_vfpdb = has_nvrdb = False
    native = 0
    total = len(document.base.detailed_timings)
    for section in document.extensions:
        block = section.decoded
        if isinstance(block, DisplayIdBlock):
            displayid[block.version_major].append(block)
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
                        )
            if isinstance(r.decoded, HfVsdb) and r.decoded.dsc_1p2 and r.decoded.dsc_max_chunk_code == 0:
                yield _Observation(
                    f"Extension {section.index}, byte {r.offset} uses HDMI DSC chunk code 0. "
                    "HDMI 2.1 (2017) gives 1 KiB per line. NVIDIA 620.85.02 records zero. "
                    "Verify compressed modes with the target driver.",
                    ("HDMI DSC chunk code", 0),
                )
            if isinstance(r.decoded, HfVsdb) and r.decoded.dsc_1p2 and r.decoded.dsc_max_slices_code == 7:
                yield _Observation(
                    f"Extension {section.index}, byte {r.offset} uses HDMI DSC slice selector 7. "
                    "HDMI 2.1 (2017) specifies 16 slices at 400 MHz. "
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
                    "Multistream support alone does not require them.", ("legacy HDMI 3D audio", r.payload[2:]),
                )
            if isinstance(r.decoded, Y420CapabilityMap):
                maps.append((section.index, r.offset, r.decoded))
            if r.tag == 4:
                mask = int.from_bytes(r.payload, "little")
                if mask & 0x40:
                    yield _Observation(
                        f"Extension {section.index}, byte {r.offset} sets speaker bit 6. "
                        "CTA-861.7 treats it as a legacy alias for BL/BR. The corrected edid-decode "
                        "CTA-861-J map uses bit 3 for LS/RS and bit 6 for BL/BR.",
                        ("speaker bit 6", 6),
                    )
                if deprecated := mask & ~0x7F:
                    yield _Observation(
                        f"Extension {section.index}, byte {r.offset} uses deprecated speaker assignments "
                        "in the edid-decode CTA-861-J check. Use Room Configuration for extended speaker positions.",
                        ("speaker assignments", deprecated),
                    )
            if r.tag == 7 and len(r.payload) >= 3 and r.payload[0] == 5 and r.payload[2] & 0x0E:
                yield _Observation(
                    f"Extension {section.index}, byte {r.offset}: CTA-861.7 reserves the former MD1–3 "
                    "colorimetry bits. Review them in the Colorimetry editor.",
                    ("reserved colorimetry", r.payload[2] & 0x0E),
                )
    # A regular SVD can describe a raster beyond the 12-bit active fields in an 18-byte DTD.
    first = CTA_MODES.get(first_vic)
    if first and max(first.width, first.height) >= 4096 and not has_vfpdb:
        message = (f"The first regular CTA VIC {first_vic} is {first.width} × {first.height}, too large for an "
                   "18-byte detailed timing. Consider a Video Format Preference Data Block (VFPDB).")
        if not has_nvrdb:
            message += " A Native Video Resolution Data Block (NVRDB) can identify native resolution separately."
        yield _Observation(message, ("large first VIC", first_vic), above=int(not has_nvrdb))
    if native > total:
        yield f"CTA marks {native} native detailed timings, but the document has only {total}."
    for index, offset, mapping in maps:
        highest = max(mapping.svd_indices, default=-1) + 1
        if not slots:
            yield _Observation(
                f"Extension {index}, byte {offset} has a 4:2:0 capability map without any regular CTA video entries.",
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
                "has a predicted horizontal front porch of zero pixels.", ("zero porch", mode.signal.label),
            )
    limits = document.base.display_range_limits
    if not limits or not modes.modes:
        return
    signals = [s for m in modes.modes for s in m.signals()]
    for name, unit, values, low, high in (
        ("vertical", "Hz", [s.rate for s in signals], limits.min_v_rate_hz, limits.max_v_rate_hz),
        ("horizontal", "kHz", [s.h_rate_khz for s in signals if s.h_total],
         limits.min_h_rate_khz, limits.max_h_rate_khz),
    ):
        if not values:
            continue
        minimum, maximum = min(values), max(values)
        below = low - minimum if minimum < low - 0.5 else 0
        above = maximum - high if maximum > high + 0.5 else 0
        if below or above:
            note = ""
            if document.base.edid_revision < 4 and high == 255 and maximum > high:
                note = " This EDID revision cannot encode a higher limit."
            yield _Observation(
                f"Advertised {name} rates span {minimum:.3f}–{maximum:.3f} {unit}. "
                f"The range descriptor lists {low}–{high} {unit}.{note}", ("range", name), below, above,
            )
    maximum = float(max(s.pixel_clock_khz for s in signals) / 1000)
    if limits.max_pixel_clock_mhz and maximum > limits.max_pixel_clock_mhz:
        yield _Observation(
            f"An advertised {maximum:g} MHz timing exceeds the {limits.max_pixel_clock_mhz:g} MHz range descriptor.",
            ("range", "pixel clock"), above=maximum - limits.max_pixel_clock_mhz,
        )


def _observations(document: EdidData, modes: Inventory | None = None) -> list[_Observation]:
    """Collect ordinary parser warnings, cross-record issues and unresolved modes once."""
    modes = modes or inventory(document)
    errors, skipped = drm_mode_issues(document, modes)
    extras = [e for e in declaration_issues(document) if not any(w.endswith(e) for w in document.parse_warnings)]
    # The parser and timing inventory both report unknown DisplayID layouts.
    reported = {w.replace("Extension ", "Block ", 1) for w in document.parse_warnings}
    unresolved = [issue for issue in modes.unresolved if issue not in reported]
    messages: list[str | _Observation] = [
        *document.parse_warnings, *_base(document), *_extensions(document, modes),
        *_ranges(document, modes), *unresolved, *errors, *skipped, *_drm_differences(document, modes), *extras,
    ]
    unique: dict[str, _Observation] = {}
    for message in messages:
        item = _Observation(message, ("message", message)) if isinstance(message, str) else message
        unique.setdefault(item.text, item)
    return list(unique.values())


def observations(document: EdidData, modes: Inventory | None = None) -> list[str]:
    """Show each warning once at its current location."""
    return [item.text for item in _observations(document, modes)]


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
    return [item.text for item in current], existing
