"""Validation at export and at every Linux activation boundary.

Always start from two complete serialized buffers. Preserve exact existing
signals if the monitor itself advertises a mode outside a legacy range (for
example, an HDMI 2.1 panel with an 8-bit horizontal-frequency field).
A candidate's wider declarations are never evidence of physical support.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from itertools import chain

from . import _frl, _implicit
from ._capabilities import (
    _rows,
    _svds,
    check_declarations,
    check_displayid_timing,
    check_hardware_claims,
    cta_420_vics,
    displayid_420_limit,
    drm_420_vics,
    drm_reads_vdb,
    stereo_claims,
    stereo_interfaces,
    timing_ranges,
)
from ._invariants import validate_complete_edid
from .diagnostics import (
    _alternate_clock,
    _cta_420_signals,
    _cvt_aspect_code,
    _displayid_420_signals,
    _drm_dtd_signal,
    _dtd_sync,
    _vic_wire_signals,
    drm_mode_issues,
    drm_mode_omission,
    drm_mode_projections,
    drm_mode_signal,
)
from .layout import (
    collections,
    cta_descriptors,
    displayid_chains,
    displayid_header_issue,
    displayid_order_issue,
    displayid_records,
    physical_blocks,
    range_records,
    requires_basic_audio,
    vtb_sections,
)
from .modes import CTA_MODES
from .parser import CtaBlock, DisplayIdBlock, DisplayInfoBlock, DisplayRangeLimits, EdidData, parse_edid
from .parser.cta import AMD_DRM_MAX_LENGTH, _parse_amd_vsdb, _parse_hf_vsdb, forum_selector_issues, link_conflicts
from .parser.cta import DSC_SLICES as DSC_SLICES
from .parser.cta import FRL_GBPS as FRL_GBPS
from .parser.displayid import (
    _opaque_metadata,
    cru_tile_record,
    displayid_tag_issue,
    legacy_field_issues,
    validate_displayid_record,
)
from .parser.displayinfo import DIGITAL_ZERO_CROSSOVER, check_displayinfo_timing, digital_zero_crossover
from .parser.localized import validate_localized
from .parser.models import DisplayIdCtaRecord, HdmiVsdb
from .signals import (
    HDMI_VICS,
    Inventory,
    Mode,
    Signal,
    _formula_signal,
    _table_signal,
    detailed_signal,
    displayid_signals,
    hdmi_codes,
    inventory,
    video_code,
)
from .timing import calculate_cvt_rb3

_DISPLAYID_SINGLETONS = {
    0: "identity", 0x20: "identity", 1: "parameters", 0x21: "parameters",
    0x12: "tile topology", 0x28: "tile topology",
}


@dataclass(frozen=True)
class LinkLimits:
    """Physical field values. A zero or missing field makes no positive claim."""

    hdmi: bool = False
    tmds_mhz: int = 0
    forum_mhz: int = 0
    frl: int = 0
    dsc_frl: int = 0
    dsc_slices: int = 0
    dsc_mhz: int = 0
    dsc_kib: int = 0
    deep_color: int = 0
    deep_420: int = 0
    dsc_flags: int = 0
    vrr_min: int = 0
    vrr_max: int = 0
    amd_min: int = 0
    amd_max: int = 0
    scdc: bool = False
    forum_present: bool = False
    fva: bool = False
    negative_mvrr: bool = False
    dsc_ycbcr: bool = False


def link_limits(edid: EdidData) -> LinkLimits:
    """Read every CTA occurrence including HDMI Forum SCDB as well as VSDB."""
    vendor: dict[str, bytes] = {}
    for records in collections(edid):
        for r in records:
            data = r.payload
            if r.tag == 7 and data[:1] == b"\x79":
                key = "forum"
            elif r.tag == 3:
                key = {b"\x03\x0c\x00": "hdmi", b"\xd8\x5d\xc4": "forum", b"\x1a\0\0": "amd"}.get(data[:3], "")
            else:
                continue
            if not key or (key == "amd" and len(data) > AMD_DRM_MAX_LENGTH):
                continue
            if key in vendor and vendor[key] != data:
                raise ValueError(f"Conflicting {key.upper()} capability blocks")
            vendor[key] = data

    hdmi = vendor.get("hdmi", b"").ljust(8, b"\0")
    forum = vendor.get("forum", b"").ljust(13, b"\0")
    amd = _parse_amd_vsdb(vendor["amd"]) if "amd" in vendor else None
    hf = _parse_hf_vsdb(vendor["forum"], require_v1=True) if "forum" in vendor else None
    frl = hf.max_frl_rate if hf else 0
    dsc_frl = hf.dsc_frl_rate if hf else 0
    if hf and (issues := forum_selector_issues(hf)):
        raise ValueError("; ".join(issues))
    return LinkLimits(
        hdmi="hdmi" in vendor, forum_present=hf is not None,
        tmds_mhz=hdmi[6] * 5, forum_mhz=forum[4] * 5, frl=frl,
        dsc_frl=dsc_frl, dsc_slices=hf.dsc_max_slices if hf else 0,
        dsc_mhz=hf.dsc_clock_per_slice_mhz if hf else 0, dsc_kib=(hf.dsc_max_chunk_kib or 0) if hf else 0,
        deep_color=hdmi[5] & 0x78, deep_420=forum[6] & 7, dsc_flags=forum[10] & 0xCF,
        vrr_min=hf.vrr_min_hz if hf else 0, vrr_max=hf.vrr_max_hz if hf else 0,
        amd_min=amd.min_refresh_rate_hz if amd and amd.freesync_supported else 0,
        amd_max=amd.max_refresh_rate_hz if amd and amd.freesync_supported else 0, scdc=bool(forum[5] & 128),
        fva=hf.fva if hf else False, negative_mvrr=hf.negative_mvrr if hf else False,
        # HDMI 1.3a §8.3.4 pairs the two CTA color indications for YCbCr.
        dsc_ycbcr=any(isinstance(e.decoded, CtaBlock) and e.decoded.ycbcr422 and e.decoded.ycbcr444
                      for e in edid.extensions),
    )


def _fva_issues(link: LinkLimits) -> set[str]:
    """Check our FVA profile dependencies across both HDMI records."""
    issues = set()
    if link.negative_mvrr:
        if not link.fva:
            issues.add("In this editor, HDMI VRR negative MVRR requires Fast Vactive (FVA)")
        if not link.vrr_min:
            issues.add("In this editor, HDMI VRR negative MVRR requires a nonzero VRR minimum")
    if link.fva:
        if link.forum_mhz and link.tmds_mhz != 340:
            issues.add("In this editor, HDMI FVA with a Forum TMDS rate requires a 340 MHz legacy TMDS clock")
        if not link.forum_mhz and not link.tmds_mhz:
            issues.add("In this editor, HDMI FVA requires a nonzero TMDS clock")
    return issues


def _hdmi_timing_variants(mode: Mode) -> Iterable[Signal]:
    """CTA-861-I §4 pairs the two clocks of a listed VIC, including embedded CTA."""
    yield from mode.signals()
    if (mode.code is None or not mode.source.endswith(("VIC", "4:2:0 only"))
            or mode.source.endswith("HDMI VIC")):
        return
    # Keep the listed porches. A driver alias or a rounded nominal rate
    # is insufficient evidence of an additional timing on the display.
    for other in _vic_wire_signals(mode.code):
        if other.v_total == mode.signal.v_total and other.pixel_clock_khz != mode.signal.pixel_clock_khz:
            yield other


def _hdmi_420_timing(signal: Signal) -> bool:
    # Apply the 4:2:0 eligibility policy before FVA or compression.
    # All pixel-repeated CTA timings also fall below this minimum.
    return not signal.interlaced and signal.pixel_clock_khz >= 590_000


_HdmiFormats = frozenset[tuple[Signal, bool]]
_HdmiRoutes = Iterable[tuple[Signal, tuple[bool, ...]]]


def _hdmi_formats(routes: _HdmiRoutes) -> _HdmiFormats:
    """Keep each listed timing paired with its advertised sampling formats."""
    return frozenset((_wire_signal(s), half) for s, options in routes for half in options)


def hdmi_vrr_signals(document: EdidData, modes: Inventory, link: LinkLimits) -> tuple[Signal, ...]:
    """Evaluate the listed timings of one document for a refresh goal."""
    if not link.vrr_min:
        return ()
    routes = tuple(_hdmi_routes(document, modes))
    return _hdmi_transport_signals(routes, link, _hdmi_formats(routes))


def hdmi_vrr_unmodeled(document: EdidData, modes: Inventory, link: LinkLimits) -> set[Signal]:
    """Conservative extra timings for a maximum that follows the active mode.

    A rate above the line model cannot prove an explicit limit. A retained
    mode may still work there and must not silently widen a variable range.
    """
    if not link.hdmi or link.frl <= _frl.MAX_MODELED_RATE or not _can_train_frl(link):
        return set()
    return {signal for signal, options in _hdmi_routes(document, modes)
            if False in options or _hdmi_420_timing(signal)}


def _hdmi_path(signal: Signal, link: LinkLimits, formats: _HdmiFormats, *, half: bool) -> bool:
    if half and (not link.hdmi or not _hdmi_420_timing(signal)):
        return False
    return _fits_link(signal, link, formats, only_420=half) or _can_retain_dsc(signal, link, only_420=half)


def _hdmi_routes(document: EdidData, modes: Inventory) -> _HdmiRoutes:
    """For each timing list permitted sampling options, full rate (False) and/or 4:2:0 (True)."""
    allowed = _cta_420_signals(document)
    if any(mode.ycbcr420 for mode in modes.supported()):
        support = _timing_support(document, modes)
        optional = {wire for feature, wire in support.features if feature == "4:2:0"}
        if support.interface_present:
            optional -= support.unmatched_420 | support.outside_cta_420
        allowed.update(optional)
    for mode in modes.supported():
        only_half = mode.source.endswith("4:2:0 only")
        for signal in _hdmi_timing_variants(mode):
            if not signal.pixel_clock_khz:
                continue
            if only_half:
                yield signal, (True,)
            elif _wire_signal(signal) in allowed:
                yield signal, (False, True)
            else:
                yield signal, (False,)


def _hdmi_transport_signals(
    routes: _HdmiRoutes, link: LinkLimits, formats: _HdmiFormats,
) -> tuple[Signal, ...]:
    """An inherited shortfall cannot support a new claim. Count each timing once across sampling formats."""
    if not (link.hdmi or link.vrr_min):
        return ()
    return tuple(signal for signal, options in routes
                 if any(_hdmi_path(signal, link, formats, half=half) for half in options))


def hdmi_vrr_ceiling(link: LinkLimits, signals: Iterable[Signal], *, by_mode: bool = False) -> float:
    """Ceiling for the supplied timings. VRRmax=0 follows base rates even with FVA (§7.6.3)."""
    budget = 0
    if not by_mode and link.hdmi and link.negative_mvrr and not _fva_issues(link):
        # Assume 24 bits/pixel. In TMDS mode the pixel and character
        # clocks coincide. A factor above one requires an explicit link rate.
        if not link.forum_mhz:
            budget = min(link.tmds_mhz, 340) * 1000
        elif link.scdc and 340 < link.forum_mhz <= 600:
            budget = link.forum_mhz * 1000
        if _can_train_frl(link):
            # Our FVA estimate uses the four-lane overhead (2.184%) for all
            # six original rates. Do not extrapolate beyond 12 Gbit/s per lane.
            rate = FRL_GBPS[min(link.frl, _frl.MAX_MODELED_RATE)]
            frl_khz = rate * 1_000_000 * 16 * 97_816 // (18 * 24 * 100_000)
            budget = max(budget, frl_khz)

    ceiling = 0.0
    for signal in signals:
        if signal.interlaced or signal.hz < 50:  # Eligible base video in this profile.
            continue
        ceiling = max(ceiling, signal.hz)
        if not budget or not signal.pixel_clock_khz or not signal.h_total or not signal.v_total:
            continue
        factor = min(16, budget // signal.pixel_clock_khz)
        if factor > 1:
            # The Xilinx transmitter with negative MVRR can remove the extra active lines,
            # but every vertical blanking interval still scales by the factor.
            lines = signal.v_total + signal.v_blanking * (factor - 1)
            rate_hz = signal.pixel_clock_khz * 1000 * factor / (signal.h_total * lines)
            ceiling = max(ceiling, float(rate_hz))
    return ceiling


def _check_link(
    original: LinkLimits, final: LinkLimits, old: tuple[Signal, ...], new: tuple[Signal, ...],
    old_extra: set[Signal], new_extra: set[Signal],
) -> None:
    # Check the completed document across every CTA collection. An inconsistent
    # original must remain readable so the editor can repair the bad limits.
    if issues := link_conflicts(final.vrr_min, final.vrr_max, final.tmds_mhz, final.forum_mhz):
        raise ValueError("; ".join(issues))
    if added := _fva_issues(final) - _fva_issues(original):
        raise ValueError("; ".join(sorted(added)))
    # Physical units, especially DSC selector 4 vs 5 (eight slices at different clocks).
    for name, label in (
        ("tmds_mhz", "HDMI TMDS clock"), ("forum_mhz", "HDMI Forum TMDS character rate"),
        ("frl", "FRL rate"), ("dsc_frl", "DSC FRL rate"), ("dsc_slices", "DSC slice count"),
        ("dsc_mhz", "DSC slice clock"), ("dsc_kib", "DSC chunk limit"),
    ):
        proposed, limit = getattr(final, name), getattr(original, name)
        if proposed > limit:
            detail = f" (requested code {proposed}, original code {limit})" if name in {"frl", "dsc_frl"} else ""
            raise ValueError(f"{label} exceeds the original display capability{detail}")
    for name, label in (("deep_color", "Deep Color"), ("deep_420", "4:2:0 Deep Color"), ("dsc_flags", "DSC")):
        if getattr(final, name) & ~getattr(original, name):
            raise ValueError(f"{label} capability is absent from the original display")
    if final.scdc and not original.scdc:
        raise ValueError("SCDC support is absent from the original display")
    if final.hdmi and not original.hdmi:
        raise ValueError("Original display has no HDMI capability block")
    # check_declarations compares each selector's SCDC and TMDS requirements
    # independently, preserving an inherited FRL quirk on unrelated edits.
    if final != original and final.dsc_frl > final.frl:
        raise ValueError("DSC link rate exceeds the advertised FRL link")
    # A zero HDMI VRRmax follows the video mode. Switching to zero is not
    # necessarily a reduction, and adding a faster mode can change that limit.
    def vrr_max(link: LinkLimits, modes: tuple[Signal, ...], extra: Iterable[Signal] = ()) -> float:
        if link.vrr_min and not link.vrr_max:
            return hdmi_vrr_ceiling(link, chain(modes, extra), by_mode=True)
        return link.vrr_max

    # DRM aliases and inferred modes can widen the Linux range. They cannot
    # establish display support for a higher explicitly advertised ceiling.
    new_max = vrr_max(final, new)
    old_max = vrr_max(original, old)
    if final.vrr_min and not new_max and old_max:
        raise ValueError("HDMI VRR requires a listed progressive timing of at least 50 Hz that fits the link")
    intervals = [
        ("HDMI VRR", final.vrr_min, new_max, original.vrr_min, old_max),
        ("AMD FreeSync", final.amd_min, final.amd_max, original.amd_min, original.amd_max),
    ]
    if old_extra or new_extra:
        intervals.append(("HDMI VRR", final.vrr_min, vrr_max(final, new, new_extra),
                          original.vrr_min, vrr_max(original, old, old_extra)))
    for label, lo, hi, before_lo, before_hi in intervals:
        if (lo, hi) == (before_lo, before_hi) or not (lo or hi):
            continue
        if not lo or (hi and hi < lo):
            raise ValueError(f"Invalid {label} interval")
        if not before_lo or lo < before_lo or hi > before_hi:
            raise ValueError(f"{label} exceeds the original display range")

    if final.vrr_max:
        # Even an unchanged field can lose its last supporting timing or FVA
        # path. Preserve an inherited discrepancy only while it gets no worse.
        achievable = hdmi_vrr_ceiling(final, new)
        if final.vrr_max > achievable and (
            final.vrr_max != original.vrr_max
            or achievable < hdmi_vrr_ceiling(original, old)
        ):
            raise ValueError(
                f"HDMI VRR maximum of {final.vrr_max} Hz cannot be reached with the advertised timings and link. "
                f"The highest achievable whole rate is {int(achievable)} Hz. "
                "Restore a supporting timing or lower the maximum (zero follows the video mode)."
            )


def _check_range(original: DisplayRangeLimits | None, final: DisplayRangeLimits | None) -> None:
    if final == original or not final:
        return
    if (final.min_v_rate_hz > final.max_v_rate_hz or final.min_h_rate_khz > final.max_h_rate_khz
            or not final.min_v_rate_hz or not final.min_h_rate_khz):
        raise ValueError("The declared display range is not ordered")
    if original is None:
        return
    for name, low in (("min_v_rate_hz", True), ("max_v_rate_hz", False), ("min_h_rate_khz", True),
                      ("max_h_rate_khz", False), ("max_pixel_clock_mhz", False)):
        value, baseline = getattr(final, name), getattr(original, name)
        if baseline and (value < baseline if low else value > baseline):
            raise ValueError(f"{name} expands the original display range")


def checked_display_range(document: EdidData) -> DisplayRangeLimits | None:
    """Return the single well-formed base range if present. Static DisplayID limits are checked separately."""
    records = range_records(document)
    if not records:
        return None
    limits = document.base.display_range_limits
    if len(records) != 1 or limits is None:
        raise ValueError("Expected one unambiguous display range descriptor in the base EDID")
    valid_support = (0, 1, 2, 4) if document.base.edid_revision >= 4 else (0, 2)
    if (not all(records[0][5:10]) or limits.max_pixel_clock_mhz <= 0
            or limits.min_v_rate_hz > limits.max_v_rate_hz or limits.min_h_rate_khz > limits.max_h_rate_khz
            or limits.timing_support not in valid_support):
        raise ValueError("Cannot verify the display range limits or timing formula")
    return limits


def drm_inferred_modes(document: EdidData, modes: Inventory) -> set[Signal]:
    """Return only implicit DRM modes. They have no physical slot to edit."""
    if not document.raw[24] & 1 or document.base.edid_revision < 1:
        return set()
    limits = checked_display_range(document)
    if limits is None:
        return set()
    explicit = set()
    for mode in modes.modes:
        if signal := drm_mode_signal(document, mode):
            explicit.add((signal.width, signal.height, int(signal.hz + 0.5)))
    return {_table_signal(mode) for mode in _implicit.inferred(
        limits, document.base.edid_revision, bool(document.raw[20] & 128), explicit,
    )}


def _check_formula(old: DisplayRangeLimits, new: DisplayRangeLimits, continuous: bool) -> None:
    if old.timing_support != new.timing_support:
        # Clearing frequency inference on a 1.4 display uses range-only
        # signalling. With bit 0 still set this would instead enable DRM VRR.
        if new.timing_support == 1 and not continuous:
            return
        if old.timing_support == 2 and new.timing_support == 0:
            return  # A secondary GTF curve requires default GTF support.
        raise ValueError("Timing formula differs from the original display range")
    a, b = old.formula_data, new.formula_data
    if old.timing_support == 2 and a != b:
        raise ValueError("Secondary GTF parameters differ from the original display")
    if old.timing_support == 4:
        width = _implicit.cvt_width(old)
        if width and not 0 < _implicit.cvt_width(new) <= width:
            raise ValueError("CVT active width expands the original display range")
        if a[0] != b[0] or b[3] & ~a[3] or (b[4] & 0x18) & ~a[4] or b[5] & ~a[5]:
            raise ValueError("CVT capabilities exceed the original display range")


def _wire_signal(signal: Signal, *, drm_transport: bool = False) -> Signal:
    """Match equivalent encodings without dropping sync position, polarity or scan type."""
    sync = signal.sync
    if len(sync) == 7:
        # A separate-sync, borderless, non-stereo EDID DTD can also be
        # represented by a VIC or a DisplayID timing. Its V counts are per field.
        hb, vb, flags = sync[-3:]
        # E-EDID Table 3.22: bits 6–5 = 00 mean no stereo regardless of bit 0.
        equivalent = not hb and not vb and flags & 0x78 == 0x18
        # For transport restrictions only, also match what drm_mode_detailed reads.
        # It skips DTDs with bit 5 set, ignores borders and takes polarity from bits 1–2
        # even for composite sync. Such a match cannot prove sink support.
        if equivalent or (drm_transport and not flags & 0x20):
            signal = _drm_dtd_signal(signal)
            sync = _dtd_sync(signal)
    return replace(signal, nominal_hz=None, sync=sync)


# For mandatory stereo modes each 50/60 Hz family also implies 1080p24.
# Linux stereo_match_mandatory compares only raster, scan and rounded field rate.
_MANDATORY_3D = {
    (1280, 720, False, 50): 19, (1280, 720, False, 60): 4,
    (1920, 1080, True, 50): 20, (1920, 1080, True, 60): 5,
    (1920, 1080, False, 24): 32,
}


def _drm_mandatory_3d(document: EdidData, visible: Iterable[tuple[Mode, Signal]]) -> set[Signal] | None:
    """Which 2D signals get Linux stereo copies? None means no 3D_Present."""
    # add_cea_modes adds every regular VIC first. It adds 4:2:0-only VICs
    # in order, and each 3D VSDB copies only modes already probed at that point.
    rows = sorted(_rows(document), key=lambda r: isinstance(r, DisplayIdCtaRecord))
    last = max((i for i, r in enumerate(rows)
                if isinstance(r.decoded, HdmiVsdb) and r.decoded.three_d_present), default=-1)
    if last < 0:
        return None
    early = {video_code(v) for r in rows[:last] if r.tag == 7 and r.payload[0] == 14 for v in r.payload[1:]}
    result: set[Signal] = set()
    # Native DisplayID and range-inferred modes are added after the CTA pass.
    for mode, signal in visible:
        if mode.source.startswith("DisplayID ") or (mode.source.endswith("4:2:0 only") and mode.code not in early):
            continue
        vic = _MANDATORY_3D.get((signal.width, signal.height, signal.interlaced, int(signal.hz + 0.5)))
        if vic is None:
            continue
        wire = _wire_signal(signal, drm_transport=True)
        if mode.source == "DTD":
            # fixup_detailed_cea_mode_clock snaps only matching geometry and sync.
            wire = next((s for s in _vic_wire_signals(vic) if _transport_key(s) == _transport_key(wire)
                         and abs(s.whole_clock_khz - wire.whole_clock_khz) <= 5), wire)
        result.add(wire)
    return result


def _hdmi_stereo(
    document: EdidData, modes: Inventory, visible: Iterable[tuple[Mode, Signal]],
) -> tuple[set[Signal], set[Signal]]:
    """Return the mandatory 3D signals and all signals that also need a frame-packing link."""
    signals = _drm_mandatory_3d(document, visible)
    if signals is None:
        return set(), set()
    families: set[int] = set()
    for mode in modes.supported():
        if mode.displayid_stereo == 1 or mode.source == "DTD" and mode.signal.sync[-1] & 0x60:
            continue
        for s in mode.signals():
            if not s.pixel_clock_khz:
                continue
            # A named rate or a detailed clock within its encoding precision
            # demonstrates the family. DRM rounding alone cannot authorize it.
            for family, rate in ((50, 50), (60, 60), (60, 60_000 / 1001)):
                expected = rate * s.h_total * s.v_total / (2000 if s.interlaced else 1000)
                tolerance = 5 if mode.source in ("DTD", "DisplayID 03") else 0.5
                if s.nominal_hz == family or abs(expected - s.pixel_clock_khz) <= tolerance:
                    families.add(family)
    if families:
        for key, vic in _MANDATORY_3D.items():
            if key[3] == 24 or key[3] in families:
                signals.update(_vic_wire_signals(vic))

    # The mandatory interlaced format is side-by-side half only. Optional
    # frame packing may apply to other formats under either SVD traversal.
    packed = {s for s in signals if not s.interlaced}
    rows = list(_rows(document))
    orders = [_svds(rows, 16)]
    if drm_reads_vdb(document):
        linux = _svds(sorted(rows, key=lambda r: isinstance(r, DisplayIdCtaRecord)), 16)
        if linux != orders[0]:
            orders.append(linux)
    for r in rows:
        if isinstance(r.decoded, HdmiVsdb) and r.decoded.three_d_present:
            for video in orders:
                for vic, structure, _ in stereo_claims(r.payload, video):
                    if structure == 0 and vic in CTA_MODES:
                        packed.update(_vic_wire_signals(vic))
    return signals, packed


@dataclass
class _TimingSupport:
    interface_present: bool
    features: set[tuple[str, Signal]] = field(default_factory=set)
    without_passthrough: set[tuple[Signal, bool, bool]] = field(default_factory=set)
    mono: set[Signal] = field(default_factory=set)
    stereo_only: set[Signal] = field(default_factory=set)
    unmatched_420: set[Signal] = field(default_factory=set)
    outside_cta_420: set[Signal] = field(default_factory=set)


def _ordinary_paths(
    document: EdidData, mode: Mode, all_stereo: bool, half_vics: set[int],
) -> Iterable[tuple[Signal, bool, bool]]:
    """Expand one declaration into (timing, 4:2:0, stereo) paths without a DSC-only constraint."""
    views: tuple[bool, ...]
    if mode.displayid_stereo == 1:
        views = (True,)
    elif mode.displayid_stereo == 2 or all_stereo:
        views = (False, True)
    else:
        views = (False,)
    half_only = mode.source.endswith("4:2:0 only")
    mapped = mode.source.endswith("VIC") and not mode.source.endswith("HDMI VIC") and mode.code in half_vics
    signals: Iterable[Signal] = (
        _displayid_420_signals(document, mode) if mode.source == "DisplayID 23"
        else _hdmi_timing_variants(mode)
    )
    for signal in signals:
        wire = _wire_signal(signal)
        for stereo in views:
            if not half_only:
                yield wire, False, stereo
            if half_only or mapped:
                yield wire, True, stereo
    if mode.ycbcr420:
        for wire in _displayid_420_signals(document, mode):
            for stereo in views:
                yield wire, True, stereo


def _timing_support(document: EdidData, modes: Inventory, *, paths: bool = False) -> _TimingSupport:
    """Compare transport features on each usable signal, including fractional companions."""
    sections = {e.index: e.decoded for e in document.extensions if isinstance(e.decoded, DisplayIdBlock)}
    all_timings = stereo_interfaces(list(sections.values())).all_timings
    present, minimum = displayid_420_limit(sections.values())
    half_vics = cta_420_vics(document) if paths else set()
    allowed = _cta_420_signals(document) if present else set()
    support = _TimingSupport(present)
    for mode in modes.supported():
        if mode.source == "DTD":
            # E-EDID Table 3.22. Bit 0 alone is still mono.
            flags = mode.signal.sync[-1]
            if flags & 0x60:
                sync = (*mode.signal.sync[:-1], flags & ~0x61)
                wire = _wire_signal(replace(mode.signal, sync=sync))
                support.features.add((f"detailed timing stereo format {flags & 0x61:#04x}", wire))
                support.stereo_only.add(wire)
                # Preserve the restriction when DRM reads this DTD but ignores
                # its borders or interprets composite sync as separate sync.
                if not flags & 0x20:
                    support.stereo_only.add(_wire_signal(wire, drm_transport=True))
                continue
        version = sections[mode.block].version_major if mode.source.startswith("DisplayID ") else None
        if mode.ycbcr420:
            for wire in _displayid_420_signals(document, mode):
                support.features.add(("4:2:0", wire))
                if mode.dsc_passthrough:
                    support.features.add(("4:2:0 with DSC pass-through", wire))
                if version == 2:
                    if minimum is None or wire.pixel_clock_khz < minimum:
                        support.unmatched_420.add(wire)
                    if allowed and wire not in allowed:
                        support.outside_cta_420.add(wire)
        if paths and not mode.dsc_passthrough:
            # Expand before merging: stereo in one record and 4:2:0 in another
            # are not evidence that the combination works on this timing.
            support.without_passthrough.update(_ordinary_paths(document, mode, version in all_timings, half_vics))
        for signal in mode.signals():
            wire = _wire_signal(signal)
            if mode.dsc_passthrough:
                support.features.add(("DSC pass-through", wire))
            if mode.displayid_stereo:
                carrier = f"DisplayID {version}.x" if version else "CTA"
                support.features.add((f"{carrier} stereo code {mode.displayid_stereo}", wire))
                if mode.dsc_passthrough:
                    feature = f"{carrier} stereo code {mode.displayid_stereo} with DSC pass-through"
                    support.features.add((feature, wire))
            if version in all_timings:
                support.features.add((f"DisplayID {version}.x all-timings stereo", wire))
                if mode.dsc_passthrough:
                    feature = f"DisplayID {version}.x all-timings stereo with DSC pass-through"
                    support.features.add((feature, wire))
            if mode.displayid_stereo == 1:
                support.stereo_only.add(wire)
            else:
                support.mono.add(wire)
    return support


def _matches_restriction(wire: Signal, restricted: set[Signal]) -> bool:
    """A Linux alias counts for a refusal, never as evidence of independent support."""
    return wire in restricted or _wire_signal(wire, drm_transport=True) in restricted


def _displayid_rb3_timings(modes: Inventory, *, one_per_rate: bool) -> Iterable[tuple[Signal, int]]:
    """Recognize exact RB3 timings, skipping proven rates when only coverage matters."""
    seen: set[int] = set()
    for s in {_wire_signal(mode.signal) for mode in modes.supported()}:
        blank = s.h_total - s.width
        if (s.interlaced or s.width % 8 or blank not in range(80, 201, 8)
                or s.sync[:2] != (8, 32) or s.sync[3:] != (8, 1, 0)):
            continue
        # CVT 2.1 §4.2 adds 350 ppm, then rounds the clock up to a kHz.
        # Undo the offset before deriving the nominal integer. Verify all
        # fields against the generator, including either sync placement.
        nominal = s.pixel_clock_khz * 1_000_000_000 // (s.h_total * s.v_total * 1_000_350)
        if not 1 <= nominal <= 1024 or nominal in seen:
            continue
        early = s.v_total - s.height - s.sync[2] - 8 != 6
        for minimum in (*range(460, 706, 35), *range(300, 441, 20)):
            try:
                timing = calculate_cvt_rb3(s.width, s.height, nominal, h_blank=blank,
                                           min_vblank_us=minimum, early_vsync=early)
            except ValueError:
                continue
            if _wire_signal(_formula_signal(timing, nominal)) == s:
                if one_per_rate:
                    seen.add(nominal)
                yield s, nominal
                break


def displayid_rb3_rates(modes: Inventory) -> set[int]:
    """Find nominal RB3 rates, including exact detailed equivalents of Type X."""
    return {rate for _, rate in _displayid_rb3_timings(modes, one_per_rate=True)}


_AdaptiveLimit = tuple[int, int, int, int, int, float | None, float]


def displayid_adaptive_ranges(
    modes: Inventory, ranges: Iterable[tuple[int, int]],
) -> dict[tuple[int, int], list[_AdaptiveLimit]]:
    """Pair each DisplayID range with compatible advertised RB3 timings.

    Return width, height, nominal Hz, clock in kHz, horizontal total, calculated
    minimum Hz and descriptor upper Hz. A lower base limits operation to its
    own rate. The descriptor upper bound is independent of that choice.
    """
    result: dict[tuple[int, int], list[_AdaptiveLimit]] = {band: [] for band in ranges}
    if not result:
        return result
    timings = sorted({
        (s.width, s.height, nominal, s.whole_clock_khz, s.h_total)
        for s, nominal in _displayid_rb3_timings(modes, one_per_rate=False)
    })
    rates = {t[2] for t in timings}
    for (minimum, maximum), rows in result.items():
        # DisplayID 2.1a §4.9 requires an RB3 timing at the advertised maximum.
        if maximum not in rates:
            continue
        # Table 4-52 p.114 combines the RB3 offset (+350 ppm) and clock tolerance (+300 ppm).
        upper = maximum * 1_000_350 * 1_000_300 / 1_000_000_000_000
        for width, height, nominal, clock_khz, h_total in timings:
            if not minimum <= nominal <= maximum:
                continue
            # p.113 rounds the 1.001 frame period up to whole lines before
            # applying +300 ppm to line time. A zero base gives no finite period.
            lower = None
            if minimum:
                divisor = minimum * h_total
                lines = (1001 * clock_khz + divisor - 1) // divisor
                lower = 1_000_000_000 * clock_khz / (1_000_300 * h_total * lines)
            rows.append((width, height, nominal, clock_khz, h_total, lower, upper))
    return result


def _unmatched_adaptive(document: EdidData, modes: Inventory) -> Counter[tuple[int, bytes]]:
    """DisplayID 2.1a §4.9 and Table 4-52 require RB3 support at each maximum."""
    bands = [
        (band.max_hz, ext.raw[band.offset:band.offset + 6] + band.extra)
        for ext in document.extensions if isinstance(ext.decoded, DisplayIdBlock)
        for band in ext.decoded.adaptive_sync
    ]
    rates = displayid_rb3_rates(modes) if bands else set()
    return Counter(pair for pair in bands if pair[0] not in rates)


def _advertised(modes: Inventory, *, full_only: bool = False) -> dict[Signal, float]:
    """Keep the highest demonstrated nominal or actual rate for each physical signal."""
    rates: dict[Signal, float] = {}
    for mode in modes.supported():
        if full_only and mode.source.endswith("4:2:0 only"):
            continue
        for claim in mode.signals():
            signal = _wire_signal(claim)
            rates[signal] = max(rates.get(signal, 0), claim.ceiling_hz)
    return rates


def _listed(signal: Signal, rates: dict[Signal, float]) -> bool:
    return rates.get(_wire_signal(signal), -1) >= signal.ceiling_hz


def _retained_vic_partner(document: EdidData, old: Inventory, dtd: Signal, alias: Signal) -> bool:
    """A full-color VIC already supplies both clocks when DRM reads its video block."""
    # VIC 2/3's 27,027 kHz partner equals its nominal 60 Hz. It only shows
    # up as a faster Linux mode when the 27,000 kHz signal is written as a DTD.
    signal = _wire_signal(dtd)
    return any(
        mode.code is not None and mode.source.endswith("VIC") and not mode.source.endswith("HDMI VIC")
        and _wire_signal(mode.signal) == signal and not drm_mode_omission(document, mode)
        and _alternate_clock(CTA_MODES[mode.code]) == alias.pixel_clock_khz
        for mode in old.modes
    )


def _transport_key(signal: Signal) -> Signal:
    return replace(_wire_signal(signal, drm_transport=True), hz=0, pixel_clock_khz=0)


def _restricted_clocks(old: Inventory, full: dict[Signal, float]) -> dict[Signal, set[int]]:
    """Index only 4:2:0-only VICs, including their CTA clock and porch variants.

    This index can reject a promotion. It never gives a new timing permission.
    """
    limited = [m for m in old.modes if m.source.endswith("4:2:0 only")]
    if not limited:
        return {}
    # An ordinary VIC can supply both clocks. A separate detailed timing
    # exempts only its own clock, even if the VIC uses the same primary.
    full_vics = {
        _wire_signal(signal) for m in old.supported() if m.source.endswith("VIC")
        for signal in _hdmi_timing_variants(m)
    }
    result: dict[Signal, set[int]] = {}
    for mode in limited:
        variants = _vic_wire_signals(mode.code) if mode.code is not None else (mode.signal,)
        for signal in variants:
            if signal in full or signal in full_vics:
                continue
            result.setdefault(_transport_key(signal), set()).add(signal.whole_clock_khz)
    return result


def _only_420(signal: Signal, restricted: dict[Signal, set[int]]) -> bool:
    clock = signal.pixel_clock_khz
    if not restricted or not clock:
        return False
    # DRM rounds detailed clocks to the nearest CTA clock within 5 kHz
    # and also matches VICs by the pixel period in integer picoseconds.
    return any(
        other - 5 <= clock <= other + 5 or 1_000_000_000 // clock == 1_000_000_000 // other
        for other in restricted.get(_transport_key(signal), ())
    )


def _ordered_inferred(signals: set[Signal]) -> list[Signal]:
    """Use the full clock and geometry to break ties in rounded refresh labels."""
    return sorted(signals, key=lambda s: (s.label, s.pixel_clock_khz, s.h_total, s.v_total, s.sync))


def _check_range_claims(
    before: EdidData, after: EdidData, old: Inventory, new: Inventory, known: dict[Signal, float],
    *, added_aliases: list[Signal], new_projection: bool, recheck_inferred: bool,
) -> tuple[set[Signal], set[Signal]]:
    """Check range authority and supply implicit signals for the same checks as listed ones."""
    continuous = bool(after.raw[24] & 1)
    if continuous and not before.raw[24] & 1:
        raise ValueError("Original display does not advertise continuous frequency or default GTF support")
    if not continuous and before.raw[24] & 1 and after.base.display_range_limits:
        support = after.base.display_range_limits.timing_support
        if support == 2 or (after.base.edid_revision >= 4 and support != 1):
            raise ValueError("Select range limits only before disabling continuous frequency or secondary GTF")
    # Every advertised signal needs display support, even if generic DRM skips
    # its carrier. Explicit fractional companions count as separate signals.
    additions = dict.fromkeys(
        signal for mode in new.supported() for signal in mode.signals() if not _listed(signal, known)
    )
    additions.update(dict.fromkeys(added_aliases))
    changed = (before.base.display_range_limits != after.base.display_range_limits
               or range_records(before) != range_records(after))
    # A previously hidden timing can be listed on a discrete display. Check
    # any declared limits for ambiguity without requiring a range to exist.
    if (not changed and not additions and not new_projection
            and not (continuous and (old.modes != new.modes or recheck_inferred))):
        return set(), set()  # Preserve an untouched manufacturer quirk.
    original = checked_display_range(before)
    final = checked_display_range(after)
    if changed:
        if original is None:
            raise ValueError("Original display has no range to support the new display range descriptor")
        if final is None:
            if continuous or after.base.edid_revision == 3:
                raise ValueError("The EDID revision or continuous frequency flag requires display range limits")
        else:
            _check_formula(original, final, continuous)
    prior, inferred = drm_inferred_modes(before, old), drm_inferred_modes(after, new)
    additions.update(dict.fromkeys(s for s in _ordered_inferred(inferred - prior) if not _listed(s, known)))
    spans = timing_ranges(before)
    for signal in additions:
        if original is None and not spans:
            raise ValueError(f"Timing {signal.label} has no original display range to verify")
        if original and before.base.edid_revision >= 4 and not before.raw[24] & 1:
            raise ValueError(f"Timing {signal.label} is absent from the original discrete display modes")
        if signal.interlaced and not spans and not any(s.interlaced for s in known):
            raise ValueError("Original display does not advertise interlaced operation")
        check_displayid_timing(signal, spans, added=True)
    # E-EDID A2 Tables 3.26, 3.28 and 5.1, VTB-EXT §2.5. A new three-byte
    # CVT code needs the indicated formula support when the original FD
    # range is its sole authority, even if generic DRM skips this code.
    if original and original.timing_support == 4 and not spans:
        aspects = original.formula_data[3] & 0xF8
        for mode in new.supported():
            if mode.source not in ("CVT", "VTB CVT") or mode.signal not in additions:
                continue
            # Both carriers use rate bit 0 for reduced blanking at 60 Hz.
            reduced = mode.slot % 8 == 0
            if not original.formula_data[4] & (0x10 if reduced else 0x08):
                kind = "reduced" if reduced else "standard"
                raise ValueError(f"Original range does not support {kind} CVT blanking for {mode.signal.label}")
            aspect = _cvt_aspect_code(after, mode)
            if aspects and not aspects & (0x80, 0x40, 0x20, 0x08)[aspect]:
                raise ValueError(f"Original display range does not list the CVT aspect ratio for {mode.signal.label}")
    return prior, inferred


def _can_train_frl(link: LinkLimits) -> bool:
    # This editor models FRL training with SCDC and limits selectors 2–9 to 600 MHz TMDS.
    return (link.scdc and 340 < link.forum_mhz <= 600 and 0 < link.frl < len(FRL_GBPS)
            and (link.frl == 1 or link.forum_mhz == 600))


# Sampling and the exact CTA signal determine
# the minimum FRL selector. A feasible TMDS path remains independent.
_FRL_8BPC = {
    (wire, half): minimum
    for codes, half, minimum in (
        ((63, 64, 77, 78, 93, 94, 95, 98, 99, 100, 103, 104, 105), False, 1),
        ((96, 97, 101, 102, 106, 107, 114, 115, 116, 121, 122, 123), False, 2),
        ((124, 125, 126), False, 3),
        ((117, 118, 119, 120, 194, 195, 196, 202, 203, 204, 218, 219), False, 4),
        ((127, 193, 210, 211, 212), False, 5),
        ((96, 97, 101, 102, 106, 107, 114, 115, 116), True, 1),
        ((117, 118, 119, 120, 124, 125, 126, 194, 195, 196, 202, 203, 204, 218, 219), True, 2),
        ((127, 193, 210, 211, 212), True, 3),
        ((197, 198, 199, 205, 206, 207), True, 4),
        ((213, 214, 215), True, 5),
    )
    for code in codes
    for wire in _vic_wire_signals(code)
}
# The following six have no uncompressed configuration in either column.
_FRL_TABLE = frozenset(wire for wire, _ in _FRL_8BPC) | frozenset(
    wire for code in (200, 201, 208, 209, 216, 217) for wire in _vic_wire_signals(code)
)


def _clock_limits(s: Signal, link: LinkLimits, half: bool) -> tuple[int, int]:
    """TMDS limit and nominal 8 bpc ceiling, also used to compare inherited shortfalls."""
    divisor = 2 if half else 1
    # The Forum field above 340 Mcsc cannot fill a gap below it.
    tmds = min(link.tmds_mhz or 165, 340)
    if s.pixel_clock_khz > 340_000 * divisor and link.scdc and 340 < link.forum_mhz <= 600:
        tmds = link.forum_mhz
    tmds *= 1000 * divisor
    frl = FRL_GBPS[link.frl] * 1_000_000 * 16 * divisor // (24 * 18) if _can_train_frl(link) else 0
    return tmds, max(tmds, frl)


def _fits_link(s: Signal, link: LinkLimits, formats: _HdmiFormats | None = None, *, only_420: bool = False) -> bool:
    """Compare a timing with the sink's uncompressed 8 bpc transport options."""
    if not link.hdmi:
        # Linux cannot establish HDMI support from an orphan Forum record.
        return not link.forum_present or s.pixel_clock_khz <= 165_000
    tmds, nominal = _clock_limits(s, link, only_420)
    if s.pixel_clock_khz <= tmds:
        return True
    if not _can_train_frl(link):
        return False
    if not s.h_total:
        # A clock-only estimate cannot authorize a new FRL signal.
        return formats is None and s.pixel_clock_khz <= nominal
    if link.frl > _frl.MAX_MODELED_RATE:
        # Prove a route at a modeled rate. Retain the actual selectors in
        # both inventories for reductions and comparisons of inherited modes.
        link = replace(link, frl=_frl.MAX_MODELED_RATE)
        _, nominal = _clock_limits(s, link, only_420)
    wire = _wire_signal(s)
    key = (wire, only_420)
    if s.pixel_clock_khz > nominal:
        # Savings from control-period compression cannot establish original
        # support for a new signal or a different sampling of the same timing.
        if formats is not None and key not in formats:
            return False
        if formats is None and wire not in _FRL_TABLE:
            return False
    if wire in _FRL_TABLE:
        minimum = _FRL_8BPC.get(key)
        return minimum is not None and minimum <= link.frl
    return _frl.uncompressed_fits(s, link.frl, only_420=only_420)


# Group the AMD primary timings by the minimum
# FRL selector and target bits/pixel in sixteenths for RGB and YCbCr 4:2:2.
# Match the exact timing, including clock partners, not just the raster.
_DSC_PRIMARY = {
    wire: (rgb, y422)
    for codes, rgb, y422 in (
        ((96, 97, 101, 102, 106, 107, 114, 115, 116, 124, 125), (1, 192), (1, 192)),
        ((117, 119), (2, 192), (1, 137)),
        ((118, 120), (2, 192), (1, 113)),
        ((126,), (1, 173), (1, 173)),
        ((127, 218, 219), (2, 192), (2, 192)),
        ((193,), (2, 175), (2, 175)),
        ((194, 195, 202, 203), (2, 192), (1, 123)),
        ((196, 204), (2, 192), (1, 118)),
        ((197, 198, 205, 206), (3, 157), (2, 123)),
        ((199, 207), (3, 159), (2, 119)),
        ((200, 208), (5, 134), (5, 134)),
        ((201, 209), (5, 130), (5, 130)),
        ((210,), (2, 182), (2, 182)),
        ((211,), (2, 181), (2, 181)),
        ((212,), (2, 177), (2, 177)),
        ((213,), (4, 163), (3, 126)),
        ((214,), (4, 162), (3, 125)),
        ((215,), (4, 157), (3, 117)),
        ((216,), None, (6, 125)),
        ((217,), None, (6, 117)),
    )
    for code in codes
    for wire in _vic_wire_signals(code)
}


# Linux 141b164bbe18, amd/display/dc/dsc/dc_dsc.c:266–312, 549–554, 683–692
# selects a native 4:2:0 target in sixteenths of a bit per pixel when All_bpp
# is clear. Pair each with the FRL rate in dml/dml1_frl_cap_chk.c:166–212.
_DSC_PRIMARY_420 = {
    wire: target
    for codes, target in (
        ((96, 97, 101, 102, 106, 107, 114, 115, 116, 124, 125), (1, 192)),
        ((117, 119), (1, 137)),
        ((118, 120), (1, 113)),
        ((126,), (1, 173)),
        ((127,), (2, 192)),
        ((193,), (2, 175)),
        ((194, 195, 202, 203), (1, 123)),
        ((196, 204), (1, 118)),
        ((197, 198, 205, 206), (2, 123)),
        ((199, 207), (2, 119)),
        ((200, 208), (4, 112)),
        ((201, 209), (4, 103)),
        ((210, 211), (1, 98)),
        ((212,), (2, 177)),
        ((213,), (2, 98)),
        ((214,), (3, 125)),
        ((215,), (3, 117)),
        ((216,), (5, 107)),
        ((217,), (5, 97)),
        ((218,), (1, 129)),
        ((219,), (1, 106)),
    )
    for code in codes
    for wire in _vic_wire_signals(code)
}


# First of six original FRL selectors reaching 8, 7 or 6 bpp
# respectively for each timing at the reference audio load. A zero means
# the floor is unreachable. The primary tables above use their own rates.
_DSC_MIN_FRL = {
    wire: (rgb, y422, y420)
    for codes, rgb, y422, y420 in (
        ((96, 97, 101, 102, 106, 107, 114, 115, 116, 117, 119, 124, 125, 126, 218), 1, 1, 1),
        ((118, 120, 194, 195, 196, 202, 203, 204), 2, 1, 1),
        ((127, 210, 211, 219), 2, 2, 1),
        ((193, 212), 2, 2, 2),
        ((197, 198, 199, 205, 206, 207), 3, 2, 2),
        ((200, 208), 5, 4, 4),
        ((201, 209), 5, 5, 4),
        ((213, 214), 4, 3, 2),
        ((215,), 4, 3, 3),
        ((216, 217), 0, 6, 5),
    )
    for code in codes
    for wire in _vic_wire_signals(code)
}


def _dsc_targets(s: Signal, link: LinkLimits, *, only_420: bool) -> Iterable[tuple[int | None, bool]]:
    """Yield bpp × 16 and paired sampling. None requests a calculated primary."""
    wire = _wire_signal(s)
    minimum = _DSC_MIN_FRL.get(wire)
    if only_420:
        # A listed native primary cannot be lowered to fit a smaller buffer.
        if not link.dsc_flags & 8 and (native := _DSC_PRIMARY_420.get(wire)):
            if native[0] <= link.dsc_frl:
                yield native[1], True
        elif minimum is None or minimum[2] <= link.dsc_frl:
            yield 6 * 16, True
    elif link.dsc_flags & 8:
        # Apply the 8 bpc floors. Deep color is independent.
        if minimum is None or 0 < minimum[0] <= link.dsc_frl:
            yield 8 * 16, False
        if link.dsc_ycbcr and (minimum is None or minimum[1] <= link.dsc_frl):
            yield 7 * 16, True
    elif primary := _DSC_PRIMARY.get(wire):
        rgb, y422 = primary
        if rgb is not None and rgb[0] <= link.dsc_frl:
            yield rgb[1], False
        if link.dsc_ycbcr and y422[0] <= link.dsc_frl:
            yield y422[1], True
    elif not _frl.uncompressed_fits(s, 1):
        # An unlisted signal can use a modeled lower rate even when
        # the declared maximum is higher than our last modeled rate.
        yield None, False
        if link.dsc_ycbcr:
            yield None, True


def _can_retain_dsc(s: Signal, link: LinkLimits, *, only_420: bool) -> bool:
    """Check necessary sink limits for an existing progressive mode with unchanged DSC."""
    required = 0xC0 if only_420 else 0x80  # DSC 1.2 and native 4:2:0 when needed.
    if (s.interlaced or not link.hdmi or not _can_train_frl(link) or not 0 < link.dsc_frl <= link.frl
            or link.dsc_flags & required != required or not s.h_total or not s.pixel_clock_khz):
        return False
    if link.dsc_frl > _frl.MAX_MODELED_RATE:
        link = replace(link, dsc_frl=_frl.MAX_MODELED_RATE)
    line_limit = link.dsc_kib * 1024
    for bpp_x16, paired in _dsc_targets(s, link, only_420=only_420):
        # Select the first supported slice count for this format.
        divisor = 2 if paired else 1
        mhz = 340 if s.pixel_clock_khz <= 2_720_000 * divisor else 400
        per_slice_khz = min(mhz, link.dsc_mhz) * 1000 * divisor
        for count, _ in DSC_SLICES[1:]:
            if count > link.dsc_slices:
                break
            if s.pixel_clock_khz > count * per_slice_khz:
                continue
            width = (s.transmitted_width + count - 1) // count
            if paired:
                width += width % 2
            if width > 2720:
                continue
            # Selector 7 is the only 16-slice code. NVIDIA 615.71.09
            # limits PPS generation to 12 slices at 340 (native 422/420
            # at 680). Check the selected count without substituting more.
            if link.dsc_slices == 16 and (count > 12 or s.pixel_clock_khz > count * 340_000 * divisor):
                break
            if bpp_x16 is None:
                choice = _frl.primary(s, link.dsc_frl, count, width, (7 if paired else 8) * 16)
                if choice is None:
                    break
                _, bpp_x16 = choice
            elif not _frl.dsc_fits(s, link.dsc_frl, count, width, bpp_x16):
                break
            if _frl.chunk_bytes(count, width, bpp_x16) <= line_limit:
                return True
            break
    return False


def _check_declared_range(s: Signal, limits: DisplayRangeLimits, known: set[Signal], revision: int) -> None:
    context = f"Timing {s.label}"
    max_h = float(limits.max_h_rate_khz)
    max_v = float(limits.max_v_rate_hz)
    # EDID 1.3 saturates at 255. Only extend a saturated field to the
    # maximum actually demonstrated by this display's own known timings.
    if revision < 4 and max_h == 255:
        max_h = max([max_h, *(v.h_rate_khz for v in known)])
    if revision < 4 and max_v == 255:
        max_v = max([max_v, *(v.ceiling_hz for v in known)])
    if s.floor_hz < limits.min_v_rate_hz or s.ceiling_hz > max_v:
        raise ValueError(f"{context} outside vertical range {limits.min_v_rate_hz}–{max_v:g} Hz")
    if limits.max_pixel_clock_mhz and s.pixel_clock_khz > limits.max_pixel_clock_mhz * 1000:
        raise ValueError(f"{context} exceeds the {limits.max_pixel_clock_mhz:g} MHz pixel clock limit")
    width = _implicit.cvt_width(limits)
    if width and s.width > width:
        raise ValueError(f"{context} exceeds the {width} pixel CVT active width")
    if s.h_rate_khz and not limits.min_h_rate_khz <= s.h_rate_khz <= max_h:
        raise ValueError(f"{context} outside horizontal range {limits.min_h_rate_khz}–{max_h:g} kHz")
    if not s.pixel_clock_khz:
        raise ValueError(f"{context} lacks verified blanking and clock information")


def _check_signal(
    s: Signal, limits: DisplayRangeLimits | None, link: LinkLimits, known: set[Signal],
    formats: _HdmiFormats, *, only_420: bool, revision: int, static_range: bool,
) -> None:
    context = f"Timing {s.label}"
    if limits is None and not static_range:
        if not known or not s.pixel_clock_khz:
            raise ValueError(f"{context} has no original timing limits to verify")
        if (s.width > max(v.width for v in known) or s.height > max(v.height for v in known)
                or s.ceiling_hz > max(v.ceiling_hz for v in known)
                or s.pixel_clock_khz > max(v.pixel_clock_khz for v in known)):
            raise ValueError(f"{context} exceeds the modes of a display with no declared range")
    elif limits:
        _check_declared_range(s, limits, known, revision)
    if not _fits_link(s, link, formats, only_420=only_420):
        detail = " verified through 48 Gbit/s" if link.frl > _frl.MAX_MODELED_RATE else ""
        raise ValueError(f"{context} exceeds the uncompressed HDMI link budget{detail}")


def _check_references(edid: EdidData, *, draft: bool = False, repair_source: bool = False) -> None:
    """Resolve video indices across CTA and embedded CTA collections in EDID order."""
    records = [r for group in collections(edid) for r in group]
    video = [video_code(v) for r in records if r.tag == 2 for v in r.payload]
    only_420 = {video_code(v) for r in records if r.tag == 7 and r.payload[0] == 14 for v in r.payload[1:]}
    if only_420.intersection(video):
        raise ValueError("A 4:2:0-only video code also appears as an ordinary TV resolution")
    from .modifier.cta import check_reference

    checked: set[int] = set()
    for r in records:
        p = r.payload
        if r.tag == 3 and p[:3] == b"\x03\x0c\x00":
            stereo_claims(p, video[:16])
            codes = hdmi_codes(p)
            if not (draft or repair_source) and len(set(codes)) != len(codes):
                raise ValueError("Duplicate HDMI VIC")
            for code in codes:
                # An opaque draft byte has no CTA alias. Check every defined
                # VIC even in a mixed list, and never substitute CTA code 0.
                alias = HDMI_VICS.get(code)
                if alias is None:
                    if not (draft or repair_source):
                        raise ValueError(f"Unknown HDMI VIC {code}")
                elif alias not in video:
                    raise ValueError("HDMI resolutions need matching CTA video codes")
        if r.tag != 7:
            continue
        if p[0] == 0x0F and (not video or int.from_bytes(p[1:], "little") >> len(video)):
            raise ValueError("4:2:0 capability map references a missing video code")
        if p[0] in (8, 13):
            for ref in p[1:2] if p[0] == 8 else p[1:]:
                if ref not in checked:
                    check_reference(edid, ref)
                    checked.add(ref)


def _native_tile_rows(block: bytes) -> tuple[bytes, ...]:
    """Identify a section's tile list independently of its position and other records."""
    return tuple(
        r.wire for r in displayid_records(block)
        if r.tag in (0x12, 0x28) and not displayid_tag_issue(block[1], r.tag)
    )


def _edited_vtb_standards(edid: EdidData, original: bytes | None) -> bool:
    """Only newly drafted standard lists may precede completion of the eight base slots."""
    if original is None or len(edid.base.standard_timings) == 8:
        return False
    rows = {vtb_sections(e.raw)[2] for e in edid.extensions if e.tag == 0x10 and e.raw[4]}
    if not rows:
        return False
    before = parse_edid(original)
    # A reset can restore a formerly valid list after the base was shortened.
    # Moving an already invalid list or changing its neighbors cannot authorize it.
    return len(before.base.standard_timings) == 8 or all(
        vtb_sections(e.raw)[2] not in rows for e in before.extensions if e.tag == 0x10 and e.raw[4]
    )


def validated_document(
    data: bytes, *, draft: bool = False, repair_source: bool = False, draft_origin: bytes | None = None,
) -> EdidData:
    """Check the complete document. A file repair may start with misplaced records."""
    validate_complete_edid(data)
    result = parse_edid(data)
    _check_records(result, draft=draft, repair_source=repair_source, draft_origin=draft_origin)
    return result


def _check_records(
    result: EdidData, *, draft: bool, repair_source: bool = False, draft_origin: bytes | None = None,
    missing_sections: tuple[int, ...] = (),
) -> None:
    """Check the supplied records. Only an indexed file draft can have missing sections."""
    if result.base.edid_version != 1 or result.base.edid_revision > 4:
        raise ValueError("Unsupported EDID version for export or activation")
    validate_localized(result)
    headers = []
    previous_tiles: set[tuple[bytes, ...]] | None = None
    dtds = len(result.base.detailed_timings)
    for ext in result.extensions:
        if ext.error:
            raise ValueError(f"Extension {ext.index}: {ext.error}")
        if isinstance(ext.decoded, DisplayInfoBlock) and not draft and ext.decoded.parse_warnings:
            raise ValueError(f"Extension {ext.index}: {ext.decoded.parse_warnings[0]}")
        if isinstance(ext.decoded, CtaBlock):
            if ext.raw[1] >= 2:
                headers.append(ext.raw[3])
            dtds += len(ext.decoded.detailed_timings)
            for r in ext.decoded.records:
                if r.error:
                    raise ValueError(f"Extension {ext.index} at byte {r.offset}: {r.error}")
        elif isinstance(ext.decoded, DisplayIdBlock):
            # Inspection retains invalid records even if their decoded objects
            # are absent. A missing object must not conceal a changed identity,
            # timing range or adaptive-sync declaration during delivery.
            seen: set[str] = set()
            for record in displayid_records(ext.raw):
                if issue := displayid_tag_issue(ext.raw[1], record.tag):
                    if repair_source or draft:
                        # Keep the physical row for removal. Only native records
                        # occupy singleton slots in this section.
                        continue
                    raise ValueError(
                        f"Extension {ext.index} at byte {record.offset}, DisplayID 0x{record.tag:02X}: {issue}"
                    )
                # An unknown tile revision still occupies the section's topology slot.
                opaque = _opaque_metadata(record.tag, record.revision or 0)
                if opaque and record.tag not in (0x12, 0x28):
                    continue
                name = _DISPLAYID_SINGLETONS.get(record.tag)
                if name:
                    if name in seen:
                        issue = f"Duplicate DisplayID {name} in extension {ext.index}"
                        if not draft or draft_origin is None or record.tag not in (0x12, 0x28):
                            raise ValueError(issue)
                        # A new or edited tile list may be kept offline. Moving a section
                        # or editing its other records cannot turn an inherited repeat into an edit.
                        if previous_tiles is None:
                            previous_tiles = {
                                _native_tile_rows(block) for block in physical_blocks(draft_origin)[1:]
                                if block[0] == 0x70
                            }
                        if _native_tile_rows(ext.raw) in previous_tiles:
                            raise ValueError(issue)
                    seen.add(name)
                if opaque:
                    continue
                try:
                    # A supplier tile can need normalization before CRU can write it.
                    # Keep the 22-byte framing check and validate all delivered and live data.
                    repair_tile = repair_source and record.tag in (0x12, 0x28) and record.revision == 0
                    editable_tile = repair_tile or (draft and cru_tile_record(record))
                    validate_displayid_record(record, content=not editable_tile)
                except ValueError as exc:
                    raise ValueError(f"Extension {ext.index} at byte {record.offset}: {exc}") from exc
            for child in ext.decoded.nested_cta_records:
                if child.error:
                    raise ValueError(f"Extension {ext.index} at byte {child.offset}: {child.error}")
    if len(set(headers)) > 1:
        raise ValueError("Conflicting CTA extension headers")
    if headers and headers[0] & 15 > dtds:
        raise ValueError("CTA native count exceeds the number of detailed timings")
    if headers and not headers[0] & 64 and any(
        requires_basic_audio(r.tag, r.payload) for group in collections(result) for r in group
    ):
        raise ValueError("CTA audio records require the Basic Audio flag")
    blocks = [e.raw for e in result.extensions]
    if issue := displayid_order_issue(blocks):
        raise ValueError(issue)
    groups = displayid_chains(blocks)
    ordered = 1 in groups and 2 in groups
    # Count possible continuation slots after each first section. In a
    # mixed file, all 1.x sections must also precede the first 2.x section.
    chains = list(groups.values())
    if missing_sections:
        chains.reverse()
    for sections in chains:
        available = 0
        if missing_sections:
            first = blocks.index(sections[0]) + 1
            available = sum(i > first for i in missing_sections)
            needed = sections[0][4] + 1 - len(sections)
            if ordered:
                missing_sections = tuple(i for i in missing_sections if i < first)
            elif 0 < needed <= available:
                missing_sections = missing_sections[:-needed]
        if issue := displayid_header_issue(sections, missing=available):
            raise ValueError(issue)
    from .modifier._descriptors import validate_vtb_links
    from .modifier.cta import validate_audio_links

    # A CRU file can have an empty rate or depth mask. Allow a repaired
    # file to be compared with it, never a checked result or live baseline.
    validate_audio_links(result, draft=draft or repair_source)
    partial_base = repair_source or (draft and _edited_vtb_standards(result, draft_origin))
    validate_vtb_links(result, allow_partial_base=partial_base)
    _check_references(result, draft=draft, repair_source=repair_source)


def _check_edited_range(s: Signal, old: DisplayRangeLimits, new: DisplayRangeLimits) -> None:
    width = _implicit.cvt_width(new)
    if width and width != _implicit.cvt_width(old) and s.width > width:
        raise ValueError(f"Existing timing {s.label} conflicts with the edited CVT active width")
    for name, value, is_min in (
        ("max_v_rate_hz", s.ceiling_hz, False), ("min_v_rate_hz", s.floor_hz, True),
        ("max_h_rate_khz", s.h_rate_khz, False), ("min_h_rate_khz", s.h_rate_khz, True),
        ("max_pixel_clock_mhz", s.pixel_clock_khz / 1000, False),
    ):
        bound = getattr(new, name)
        if value and bound and bound != getattr(old, name) and (value < bound if is_min else value > bound):
            raise ValueError(f"Existing timing {s.label} conflicts with the edited display range")


# DRM uses drm_match_cea_mode for both 4:2:0 bitmaps. Without a picture
# aspect (DTD or native DisplayID), the first VIC matching the timing,
# polarity and integer picosecond period wins. Keep both CTA clocks.
_DRM_420_MATCH = {
    (_transport_key(s), 1_000_000_000 // s.pixel_clock_khz): vic
    for vic in sorted(CTA_MODES, reverse=True)
    for s in _vic_wire_signals(vic) if _hdmi_420_timing(s)
}


def _drm_420_routes(document: EdidData, modes: Inventory) -> set[int]:
    """Linux records both the effective capability map and the 4:2:0-only list by VIC."""
    allowed = drm_420_vics(document)
    if drm_reads_vdb(document):
        allowed.update(m.code for m in modes.supported()
                       if m.code is not None and m.source.endswith("4:2:0 only"))
    return allowed


def _drm_unusable_vics(
    visible: Iterable[tuple[Mode, Signal]], limits: LinkLimits, routes: set[int], formats: _HdmiFormats,
) -> set[int]:
    """Check the Linux 4:2:0 route for each picture aspect that needs it."""
    missing: set[int] = set()
    for mode, signal in visible:
        if not _hdmi_420_timing(signal) or _hdmi_path(signal, limits, formats, half=False):
            continue
        # Equal timing geometry can carry different VICs (118 and 120).
        # Without a signalled aspect DRM matches the first eligible VIC.
        if mode.source.endswith(("VIC", "4:2:0 only")) and not mode.source.endswith("HDMI VIC"):
            vic = mode.code
        else:
            vic = _DRM_420_MATCH.get((_transport_key(signal), 1_000_000_000 // signal.pixel_clock_khz))
        if vic is not None and (vic not in routes or not _hdmi_path(signal, limits, formats, half=True)):
            missing.add(vic)
    return missing


def _drm_link_excess(
    visible: Iterable[tuple[Mode, Signal]], limits: LinkLimits, inferred: set[Signal], formats: _HdmiFormats,
) -> set[tuple[Signal, bool]]:
    """Identify over-budget Linux modes by signal and transport, independent of their carrier."""
    claims = {(s, mode.source.endswith("4:2:0 only")) for mode, s in visible}
    claims.update((s, False) for s in inferred)
    return {
        (_wire_signal(signal), half) for signal, half in claims
        if not _fits_link(signal, limits, formats, only_420=half)
    }


def _check_modes(before: EdidData, after: EdidData, old: Inventory, new: Inventory, *, activation: bool) -> None:
    known = {s for m in old.supported() for s in m.signals()}
    old_link = link_limits(before)
    new_link = link_limits(after)
    old_range = before.base.display_range_limits
    new_range = after.base.display_range_limits
    original_info, final_info = (tuple(ext.raw for ext in doc.extensions if ext.tag == 0x40)
                                 for doc in (before, after))
    if activation and original_info != final_info:
        raise ValueError("Display information (DI-EXT) differs from the original display")
    # Preserve the digital zero seen in DI-EXT examples 2 and 4 only on an
    # inherited interface and mapping. Moving a block cannot multiply it.
    if original_info != final_info:
        old_zero, new_zero = (
            Counter((raw[2], raw[8]) for raw in items if digital_zero_crossover(raw))
            for items in (original_info, final_info)
        )
        if new_zero - old_zero:
            raise ValueError(DIGITAL_ZERO_CROSSOVER)
    # A DPVL device uses its packet capability block in preference to conflicting
    # base values (§5.2.1.1). Never infer new packet capabilities from a raster edit.
    original_dpvl, final_dpvl = (tuple(ext.raw for ext in doc.extensions if ext.tag == 0x60)
                                 for doc in (before, after))
    if original_dpvl != final_dpvl and (activation or Counter(final_dpvl) - Counter(original_dpvl)):
        raise ValueError("DPVL-EXT packet capabilities differ from the original display")
    original_spans = timing_ranges(before)
    final_spans = timing_ranges(after)
    check_declarations(before, after, activation=activation)
    if Counter(new.reserved_stereo.values()) - Counter(old.reserved_stereo.values()):
        raise ValueError("Reserved DisplayID timing stereo code")
    if (Counter(new.invalid_lists.values()) - Counter(old.invalid_lists.values())
            or Counter(new.misplaced.values()) - Counter(old.misplaced.values())):
        raise ValueError("Cannot change a timing in an unsupported carrier layout")
    unsupported = _unmatched_adaptive(after, new)
    if unsupported and (added := unsupported - _unmatched_adaptive(before, old)):
        maximum, _ = min(added)
        raise ValueError(f"DisplayID adaptive sync maximum {maximum} Hz requires a matching CVT-RB3 timing")
    _check_range(old_range, new_range)
    if (old.modes and not new.modes) or (known and not any(new.supported())):
        raise ValueError("The candidate removes every advertised mode")
    if all(e.base.edid_revision >= 4 and e.base.raw[20] & 128 for e in (before, after)):
        old_bpc, new_bpc = (e.base.raw[20] >> 4 & 7 for e in (before, after))
        # A reserved source is no stronger evidence than undefined depth.
        # Reject a newly reserved destination with the field-specific checks.
        if new_bpc != 7 and new_bpc > (2 if old_bpc in (0, 7) else old_bpc):
            raise ValueError("Digital color depth exceeds the original display capability")
    listed = _advertised(old)
    old_full = _advertised(old, full_only=True)
    restricted = _restricted_clocks(old, old_full) if activation else {}
    signals: dict[tuple[Signal, bool], bool] = {}
    added_aliases: list[Signal] = []
    prior: set[Signal] = set()
    inferred: set[Signal] = set()
    newly_visible: set[Signal] = set()
    prior_half = {m.code for m in old.supported() if m.source.endswith("4:2:0 only")}
    for mode in new.modes:
        half = mode.source.endswith("4:2:0 only")
        # Preserve an inherited restriction outside our authoring profile.
        # An optional map entry cannot justify removing the full-rate path.
        if (half and new_link.hdmi and mode not in new.misplaced and mode.code not in prior_half
                and not _hdmi_420_timing(mode.signal)):
            raise ValueError(
                f"In this editor, HDMI 4:2:0-only VIC {mode.code} requires "
                "a progressive base timing of at least 590 MHz"
            )
        rates = listed if half else old_full
        for claim in mode.signals():
            if mode in new.reserved_stereo or mode in new.misplaced:
                signals.setdefault((claim, half), True)  # Only a byte-identical descriptor can reach here.
                continue
            # A generic frequency range does not establish interface support
            # for the optional 300 us base. Check both rates before deduplicating.
            if (activation and mode.requested_vblank_us is not None and mode.requested_vblank_us < 460
                    and _wire_signal(claim) not in rates):
                raise ValueError(
                    f"Timing {claim.label} uses alternate Type X blanking "
                    "without a matching signal in the original display"
                )
            signals[claim, half] = _listed(claim, rates)

    def check_extension_limits(signal: Signal) -> None:
        if original_info:
            check_displayinfo_timing(signal, before)
        if final_info and final_info != original_info:
            check_displayinfo_timing(signal, after)
        check_displayid_timing(signal, original_spans)
        if final_spans != original_spans:
            check_displayid_timing(signal, final_spans)

    def outside_range(signal: Signal) -> bool:
        # Surface a lower companion for comparison only when a limit is
        # crossed. An inherited discrepancy is handled by the comparison.
        try:
            check_extension_limits(signal)
        except ValueError:
            return True
        return False

    # Compare both inventories against the same floors. An unchanged range
    # must also cover any newly exposed lower clock.
    scan_limits = new_range or old_range
    extra_limits = outside_range if activation and (original_info or original_spans or final_spans) else None
    old_visible = list(drm_mode_projections(before, old, scan_limits=scan_limits, outside_range=extra_limits))
    new_visible = list(drm_mode_projections(after, new, scan_limits=scan_limits, outside_range=extra_limits))
    old_wires: set[Signal] = {_wire_signal(s) for _, s in old_visible} if activation else set()
    retained = {(s, m.source.endswith("4:2:0 only")) for m, s in old_visible if s != m.signal}
    for mode, alias in new_visible:
        if alias == mode.signal:
            continue
        # An unchanged interpretation cannot authorize a new explicit timing.
        # A retained pair may have been suppressed by a since-removed DTD.
        half = mode.source.endswith("4:2:0 only")
        retained_alias = (alias, False) in retained or (alias, half) in retained
        if not retained_alias and mode.source == "DTD" and _retained_vic_partner(before, old, mode.signal, alias):
            # VIC 2/3 already provides 27.027 MHz even when only its DTD
            # encoding needs a separate projection for the faster clock.
            old_wires.add(_wire_signal(alias))
            retained_alias = True
        existing = retained_alias or _listed(alias, listed if half else old_full)
        signals.setdefault((alias, half), existing)
        if not existing:
            added_aliases.append(alias)
    if activation:
        # A listed timing may have been skipped or suppressed by DRM. Compare
        # actual wire signals across carriers, including range-based modes
        # that become explicit when this edit switches off inference.
        newly_visible = {s for _, s in new_visible if _wire_signal(s) not in old_wires}
        prior, inferred = _check_range_claims(
            before, after, old, new, listed, added_aliases=added_aliases, new_projection=bool(newly_visible),
            recheck_inferred=old_link != new_link or original_spans != final_spans,
        )
        if prior:
            old_wires.update(_wire_signal(s) for s in prior)
            newly_visible = {s for s in newly_visible if _wire_signal(s) not in old_wires}
        for signal in _ordered_inferred(inferred):
            if _wire_signal(signal) not in old_wires:
                newly_visible.add(signal)
            # A prior Linux inference must not authorize a newly listed timing.
            signals.setdefault((signal, False), signal in prior or _listed(signal, old_full))
    # Both inventories must use the original's exact timing and sampling evidence.
    old_routes = tuple(_hdmi_routes(before, old)) if old_link.hdmi or old_link.vrr_min else ()
    formats = _hdmi_formats(old_routes)
    old_paths = _hdmi_transport_signals(old_routes, old_link, formats)
    new_paths = _hdmi_transport_signals(_hdmi_routes(after, new), new_link, formats)
    old_extra, new_extra = prior, inferred
    if activation and new_link.vrr_min and not new_link.vrr_max:
        # Switching to a mode-dependent maximum also exposes unchanged aliases.
        old_extra = prior | {s for s, _ in retained}
        new_extra = inferred | {s for m, s in new_visible if s != m.signal}
    if new_link.vrr_min and not new_link.vrr_max:
        old_extra = old_extra | hdmi_vrr_unmodeled(before, old, old_link)
        new_extra = new_extra | hdmi_vrr_unmodeled(after, new, new_link)
    _check_link(old_link, new_link, old_paths if old_link.vrr_min else (),
                new_paths if new_link.vrr_min else (), old_extra, new_extra)
    if new_link.hdmi:
        mandatory, packed = _hdmi_stereo(after, new, new_visible)
        if mandatory or packed:
            earlier, previous_packed = _hdmi_stereo(before, old, old_visible)
            if activation and mandatory - earlier:
                raise ValueError("Original display does not advertise mandatory HDMI 3D for this timing")
            # intel_hdmi_mode_valid doubles the frame-packing clock. Preserve
            # an existing shortfall only when the edit does not make it worse.
            for signal in packed:
                doubled = replace(signal, pixel_clock_khz=signal.pixel_clock_khz * 2)
                # The doubled frame-packing clock is not a listed 2D format.
                if not _fits_link(doubled, new_link, frozenset()) and (
                    signal not in previous_packed or _fits_link(doubled, old_link, frozenset())
                    or _clock_limits(doubled, new_link, False)[1] < _clock_limits(doubled, old_link, False)[1]
                ):
                    raise ValueError("HDMI 3D frame packing exceeds the edited HDMI link budget")
    old_usable = {_wire_signal(s) for s in old_paths}
    new_usable = {_wire_signal(s) for s in new_paths}

    def loses_transport(signal: Signal, half: bool) -> bool:
        # Both uncompressed checks failed. Dropping 4:2:2 can remove a DSC
        # primary even when the clock limits stay the same.
        reduced = _clock_limits(signal, new_link, half)[1] < _clock_limits(signal, old_link, half)[1]
        lost_422 = not half and old_link.dsc_ycbcr and not new_link.dsc_ycbcr
        if not (reduced or lost_422) or _can_retain_dsc(signal, new_link, only_420=half):
            return False
        wire = _wire_signal(signal)
        if not half and wire in old_usable and wire in new_usable:
            # Only 4:2:0 survives. Allow it if it was already the only route.
            return _can_retain_dsc(signal, old_link, only_420=False)
        # At unchanged limits, diagnose a missing last route below.
        return reduced

    for (signal, half), existing in signals.items():
        # Re-encoding a 4:2:0-only VIC as a DTD or DisplayID timing
        # must not turn its half-rate transport into a full-rate claim.
        if not existing and not half and _only_420(signal, restricted):
            raise ValueError(f"Original display advertises {signal.label} only in 4:2:0")
        if not existing or signal in newly_visible:
            check_extension_limits(signal)
        elif final_spans != original_spans:
            check_displayid_timing(signal, final_spans, previous=original_spans)
        if not existing:
            _check_signal(signal, old_range, old_link, known, formats, only_420=half,
                          revision=before.base.edid_revision, static_range=bool(original_spans))
            if old_link != new_link or old_range != new_range:
                _check_signal(signal, new_range or old_range, new_link, known, formats,
                              only_420=half, revision=after.base.edid_revision, static_range=bool(original_spans))
            continue
        if signal in newly_visible and old_range:
            _check_declared_range(signal, old_range, known, before.base.edid_revision)
        if old_range and new_range and old_range != new_range:
            _check_edited_range(signal, old_range, new_range)
        if not (old_link.hdmi or old_link.forum_present):
            continue
        if not new_link.hdmi and (old_link.hdmi or not new_link.forum_present):
            if signal.pixel_clock_khz > 165_000:
                raise ValueError(f"Existing timing {signal.label} requires HDMI capability information")
            continue
        if _fits_link(signal, new_link, formats, only_420=half):
            continue
        # DSC 1.2, the supported compressed bpp range, and native 4:2:0 when needed.
        dsc = 0xC8 if half else 0x88
        changed_dsc_rate = old_link.dsc_frl != new_link.dsc_frl
        if (changed_dsc_rate and new_link.dsc_frl >= _frl.MAX_MODELED_RATE
                and _can_retain_dsc(signal, old_link, only_420=half)
                and _can_retain_dsc(signal, new_link, only_420=half)):
            # Both limits still include the same verified lower-rate route.
            changed_dsc_rate = False
        if (_fits_link(signal, old_link, formats, only_420=half) or (old_link.scdc and not new_link.scdc)
                or loses_transport(signal, half)
                or changed_dsc_rate or old_link.dsc_slices != new_link.dsc_slices
                or old_link.dsc_mhz != new_link.dsc_mhz or old_link.dsc_kib != new_link.dsc_kib
                or old_link.dsc_flags & dsc != new_link.dsc_flags & dsc):
            raise ValueError(f"Existing timing {signal.label} conflicts with the edited HDMI link budget")

    if old_link.hdmi and new_link.hdmi:
        # A retained full-rate claim can depend on optional 4:2:0 even with
        # VRR disabled. Preserve only discrepancies that already existed.
        lost = old_usable - new_usable
        if lost:
            for mode in new.supported():
                for signal in mode.signals():
                    if _wire_signal(signal) in lost:
                        raise ValueError(f"Existing timing {signal.label} loses its last usable HDMI transport")

    if activation and (new_link.hdmi or new_link.forum_present):
        # A Type VII record inside CTA is skipped by generic DRM. Copying the
        # same bytes to native DisplayID can expose a previously unusable mode.
        # Compare both inventories against the same budget. Changes to that
        # budget still have to pass the transport and DSC checks below.
        exposed = _drm_link_excess(new_visible, new_link, inferred, formats)
        if exposed:
            previous = _drm_link_excess(old_visible, new_link, prior, formats)
            for signal, half in sorted(exposed - previous, key=lambda item: item[0].label):
                if half and (signal, False) in previous:
                    continue
                raise ValueError(f"New Linux timing {signal.label} exceeds the uncompressed HDMI link budget")
            # A new VIC may need a route even when the map did not change.
            # Preserve an inherited shortfall only for the same Linux VIC.
            if old_link.hdmi and new_link.hdmi:
                missing = _drm_unusable_vics(new_visible, new_link, _drm_420_routes(after, new), formats)
                if missing:
                    routes = _drm_420_routes(before, old)
                    if added_vics := missing - _drm_unusable_vics(old_visible, old_link, routes, formats):
                        vic = min(added_vics)
                        reason = "loses the only" if vic in routes else "has no"
                        raise ValueError(f"Linux {reason} usable HDMI transport for CTA VIC {vic}")


def validate_draft(candidate: bytes, *, edited_from: bytes | None = None) -> None:
    """Permit an explicitly offline design, checking wire integrity and references.

    A draft may target a different display or describe hypothetical capabilities.
    It does not prove the display has those capabilities. Activation always uses
    validate_candidate with an independently read original. Supply edited_from
    only for reviewed edits. Plain captures and repairs must reject duplicate tiles.
    """
    validate_complete_edid(candidate)
    _check_draft_document(parse_edid(candidate), edited_from=edited_from)


def _check_draft_document(
    document: EdidData, *, edited_from: bytes | None = None, missing_sections: tuple[int, ...] = (),
) -> None:
    """Check a parsed draft after the caller has verified the supplied blocks' framing."""
    _check_records(document, draft=True, draft_origin=edited_from, missing_sections=missing_sections)
    candidate = document.raw
    # A design may contain opaque extensions that cannot be inventoried.
    # Check concrete timing geometry independently of support for other codes.
    for offset in range(54, 126, 18):
        if candidate[offset:offset + 2] != bytes(2):
            detailed_signal(candidate[offset:offset + 18], base=document.base.raw)
    for ext in document.extensions:
        if ext.tag in (2, 0x10):
            rows = cta_descriptors(ext.raw) if ext.tag == 2 else vtb_sections(ext.raw)[0]
            for row in rows:
                if row[:2] != bytes(2):
                    detailed_signal(row)
        elif isinstance(ext.decoded, DisplayIdBlock):
            for record in ext.decoded.data_blocks:
                if record.tag in (3, 4, 0x13, 0x22):
                    tuple(displayid_signals(record.tag, record.revision, record.payload))


def _tile_wires(document: EdidData, *, revision_zero: bool) -> Counter[bytes]:
    return Counter(
        r.wire for ext in document.extensions if ext.tag == 0x70
        for r in displayid_records(ext.raw) if r.tag in (0x12, 0x28) and (r.revision == 0) == revision_zero
    )


_LegacyFault = tuple[str, bytes]


def _legacy_displayid_issues(
    document: EdidData,
) -> tuple[Counter[_LegacyFault], dict[bytes, tuple[int, Counter[_LegacyFault]]]]:
    # An unrelated identity edit may retain a quirk, but repairing one
    # topology cannot transfer its exception to a different retained ID.
    total: Counter[_LegacyFault] = Counter()
    tiles: dict[bytes, tuple[int, Counter[_LegacyFault]]] = {}
    for ext in document.extensions:
        if ext.tag != 0x70 or ext.raw[1] >= 0x20:
            continue
        for record in displayid_records(ext.raw):
            if record.revision != 0:
                continue
            issues = tuple(legacy_field_issues(ext.raw[1], record.tag, record.payload))
            total.update(issues)
            if record.tag == 0x12:
                identity = record.payload[13:22]
                count, faults = tiles.get(identity, (0, Counter()))
                faults.update(issues)
                tiles[identity] = count + 1, faults
    return total, tiles


def _comparison(
    original: bytes, candidate: bytes, *, activation: bool = False,
) -> tuple[EdidData, EdidData, Inventory, Inventory]:
    before = validated_document(original, repair_source=not activation)
    after = validated_document(candidate)
    # A future tile can be retained unchanged. A guessed conversion to revision 0 is only a draft.
    if (_tile_wires(before, revision_zero=False) - _tile_wires(after, revision_zero=False)
            and _tile_wires(after, revision_zero=True) - _tile_wires(before, revision_zero=True)):
        raise ValueError("Rewriting a tile with an unknown header requires an offline draft")
    inherited, prior_tiles = _legacy_displayid_issues(before)
    issues, tiles = _legacy_displayid_issues(after)
    added = issues - inherited
    for identity, (count, faults) in tiles.items():
        if identity in prior_tiles:
            prior_count, previous = prior_tiles[identity]
            # Renaming a tile can merge two groups. Only new occurrences
            # beyond the number of incoming records imply a transfer.
            incoming = max(0, count - prior_count)
            for fault, delta in (faults - previous).items():
                if delta > incoming:
                    added[fault] += delta - incoming
    if added:
        issue, _ = next(iter(added))
        raise ValueError(f"DisplayID 1.x: {issue}")
    old, new = inventory(before), inventory(after)
    new.require_complete()
    _check_modes(before, after, old, new, activation=activation)
    return before, after, old, new


def validate_export(original: bytes, candidate: bytes) -> None:
    """Validate the candidate as a file, allowing explicit offline identity edits."""
    _comparison(original, candidate)


def validate_candidate(original: bytes, candidate: bytes) -> None:
    """Require a compatible, known display and a complete timing inventory."""
    before, after, old, new = _comparison(original, candidate, activation=True)
    old.require_complete()
    if original[8:16] != candidate[8:16]:
        raise ValueError("Display manufacturer, product or serial differs from the target")
    if original[18:20] != candidate[18:20] or (original[20] ^ candidate[20]) & 128:
        raise ValueError("EDID version or analog/digital interface differs from the target")
    check_hardware_claims(before, after)
    restricted = any(mode.dsc_passthrough for mode in old.supported())
    prior = _timing_support(before, old, paths=restricted)
    proposed = _timing_support(after, new, paths=restricted)
    if added := proposed.features - prior.features:
        feature = min(name for name, _ in added)
        raise ValueError(f"Original display does not advertise {feature} for this timing")
    # Section 4.5.2 applies to each retained clock. If neither document
    # declares interface features, preserve equivalent transport evidence
    # from a CTA timing instead of inferring an interface from a missing 26h.
    if (prior.interface_present or proposed.interface_present) and proposed.unmatched_420 - prior.unmatched_420:
        raise ValueError("DisplayID 4:2:0 timing lacks a compatible interface depth or minimum pixel rate")
    # A retained depth or clock conflict cannot excuse a new loss of CTA coverage.
    if proposed.outside_cta_420 - prior.outside_cta_420:
        raise ValueError("DisplayID 4:2:0 timing falls outside the restricted CTA timing set")
    # DisplayID 2.1a Table 4-17 restricts the whole Type VII block. An
    # unchanged target or a second copy of the flag cannot authorize clearing it.
    passthrough = {wire for feature, wire in prior.features if feature == "DSC pass-through"}
    if passthrough and any(
        _matches_restriction(wire, passthrough)
        for wire, _, _ in proposed.without_passthrough - prior.without_passthrough
    ):
        raise ValueError("The original display advertises this timing only with DSC pass-through "
                         "for the requested stereo and color sampling options")
    stereo_only = prior.stereo_only - prior.mono
    if stereo_only and any(_matches_restriction(wire, stereo_only) for wire in proposed.mono - prior.mono):
        raise ValueError("The original display advertises this timing only in stereo")
    if not any(new.supported()):
        raise ValueError("Display override contains no usable video modes")
    errors, _ = drm_mode_issues(after, new)
    if errors:
        raise ValueError(" | ".join(errors))
