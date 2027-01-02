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
from fractions import Fraction
from itertools import chain

from . import _frl, _implicit
from ._capabilities import (
    _rows,
    _svds,
    _vic_text,
    check_displayid_timing,
    check_hardware_claims_report,
    cta_420_vics,
    declaration_report_issues,
    displayid_420_limit,
    drm_420_vics,
    drm_reads_vdb,
    stereo_claims,
    stereo_interfaces,
    timing_ranges,
)
from ._errors import ValidationError
from ._invariants import framing_errors, validate_complete_edid
from ._validation_contract import (
    NOMINAL_RATE_TOLERANCE_HZ,
    ValidationIssue,
    ValidationReport,
    ValidationScope,
    h_rate_within_integer_bounds,
    nominal_hz_rounded,
    rate_within_integer_bounds,
)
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
    record_groups,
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
    tile_fields,
    validate_displayid_record,
)
from .parser.displayinfo import DIGITAL_ZERO_CROSSOVER, check_displayinfo_timing, digital_zero_crossover
from .parser.localized import localized_issues
from .parser.models import AmdVsdb, DisplayIdCtaRecord, HdmiVsdb, HfVsdb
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
    dsc_kib: int | None = None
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
    conflicts: tuple[str, ...] = ()
    selector_issues: tuple[str, ...] = ()


_DEEP_COLOR_BITS = {0x40: "Deep Color 48-bit", 0x20: "Deep Color 36-bit", 0x10: "Deep Color 30-bit", 0x08: "DC Y444"}
_DEEP_420_BITS = {0x04: "4:2:0 48-bit", 0x02: "4:2:0 36-bit", 0x01: "4:2:0 30-bit"}
_DSC_FLAG_BITS = {
    0x80: "DSC 1.2", 0x40: "DSC Native 4:2:0", 0x08: "DSC All bpp",
    0x04: "DSC 16 bpc", 0x02: "DSC 12 bpc", 0x01: "DSC 10 bpc",
}
_RANGE_FIELD_LABELS = {
    "min_v_rate_hz": ("minimum vertical refresh rate", "Hz"),
    "max_v_rate_hz": ("maximum vertical refresh rate", "Hz"),
    "min_h_rate_khz": ("minimum horizontal scan rate", "kHz"),
    "max_h_rate_khz": ("maximum horizontal scan rate", "kHz"),
    "max_pixel_clock_mhz": ("maximum pixel clock", "MHz"),
}
_FORMULA_NAMES = {
    0: "default GTF",
    1: "range limits only",
    2: "secondary GTF",
    4: "CVT",
}
_BLOCK_LABELS = {
    "hdmi": "HDMI",
    "forum": "HDMI Forum",
}
_DIGITAL_BPC_MAP = {0: 0, 1: 6, 2: 8, 3: 10, 4: 12, 5: 14, 6: 16}


def _frl_text(code: int) -> str:
    if 0 < code < len(FRL_GBPS):
        return f"FRL{code} ({FRL_GBPS[code]} Gbit/s)"
    if code == 0:
        return "none (0 Gbit/s)"
    return f"reserved FRL selector {code}"


def _flag_diff_names(bits: int, table: dict[int, str]) -> str:
    return ", ".join(label for mask, label in table.items() if bits & mask) or f"0x{bits:X}"


def _vendor_diff_summary(key: str, first: bytes, second: bytes) -> str:
    diffs: list[str] = []
    if key == "hdmi":
        a, b = first.ljust(8, b"\0"), second.ljust(8, b"\0")
        if a[6] != b[6]:
            diffs.append(f"TMDS {a[6] * 5} MHz vs {b[6] * 5} MHz")
        if a[5] != b[5]:
            diffs.append(f"Deep Color flags 0x{a[5]:02X} vs 0x{b[5]:02X}")
    elif key == "forum":
        a, b = first.ljust(13, b"\0"), second.ljust(13, b"\0")
        if a[4] != b[4]:
            diffs.append(f"TMDS char rate {a[4] * 5} MHz vs {b[4] * 5} MHz")
        if (a[6] >> 4) != (b[6] >> 4):
            diffs.append(f"FRL {_frl_text(a[6] >> 4)} vs {_frl_text(b[6] >> 4)}")
        if a[5] != b[5]:
            diffs.append(f"Forum flags 0x{a[5]:02X} vs 0x{b[5]:02X}")
        if (a[6] & 0x0F) != (b[6] & 0x0F):
            diffs.append(f"4:2:0 deep color 0x{a[6] & 0x0F:X} vs 0x{b[6] & 0x0F:X}")
        if a[8:10] != b[8:10]:
            diffs.append(f"VRR bytes {a[8:10].hex()} vs {b[8:10].hex()}")
        if a[10:13] != b[10:13]:
            diffs.append(f"DSC bytes {a[10:13].hex()} vs {b[10:13].hex()}")
    elif key.startswith("amd_v"):
        diffs.append(f"FreeSync bytes {first.hex()} vs {second.hex()}")
    return ", ".join(diffs) or f"payload bytes {first.hex()} vs {second.hex()}"


def _range_records_located(document: EdidData) -> list[tuple[bytes, str]]:
    rows: list[tuple[bytes, str]] = []
    base = document.base.raw
    for slot, offset in enumerate(range(54, 126, 18)):
        row = base[offset:offset + 18]
        if row[:2] == b"\0\0" and row[3] == 0xFD:
            rows.append((row, f"base block slot {slot} (byte {offset})"))
    for ext in document.extensions:
        if ext.tag == 2:
            start = ext.raw[2]
            for slot, row in enumerate(cta_descriptors(ext.raw)):
                if row[:2] == b"\0\0" and row[3] == 0xFD:
                    rows.append((row, f"CTA extension {ext.index} (byte {start + slot * 18})"))
        elif ext.tag == 0x10:
            for slot, row in enumerate(vtb_sections(ext.raw)[0]):
                if row[:2] == b"\0\0" and row[3] == 0xFD:
                    rows.append((row, f"VTB extension {ext.index} (byte {5 + slot * 18})"))
    return rows


def link_limits(
    edid: EdidData,
    *,
    strict: bool = False,
    tolerate_malformed: bool = False,
) -> LinkLimits:
    """Read every CTA occurrence including HDMI Forum SCDB as well as VSDB.

    AMD FreeSync VSDBs are keyed by version (matching _capabilities.py). Conflicting
    factory blocks, unreadable extensions, and unmodeled selectors are recorded in
    conflicts/selector_issues with conservative fallbacks instead of crashing when
    strict=False. When tolerate_malformed=True (and strict=False), truncated or
    non-v1 HDMI Forum blocks are also recorded in conflicts instead of raising.
    """
    vendor: dict[str, bytes] = {}
    vendor_all: dict[str, list[bytes]] = {}
    locations: dict[str, str] = {}
    amd_by_version: dict[int, AmdVsdb] = {}
    conflicts: list[str] = []
    for ext in edid.extensions:
        if ext.error:
            if strict:
                raise ValueError(f"Extension {ext.index} (0x{ext.tag:02X}): {ext.error}")
            conflicts.append(f"Extension {ext.index} (0x{ext.tag:02X}) skipped: {ext.error}")
            continue
        try:
            groups = list(record_groups(ext.raw))
        except ValueError as exc:
            if strict:
                raise
            conflicts.append(f"Extension {ext.index} (0x{ext.tag:02X}) skipped: {exc}")
            continue
        for records in groups:
            for r in records:
                data = r.payload
                loc = f"extension {ext.index} byte {r.offset}"
                parsed_amd = None
                if r.tag == 7 and data[:1] == b"\x79":
                    key = "forum"
                elif r.tag == 3:
                    if data[:3] == b"\x03\x0c\x00":
                        key = "hdmi"
                    elif data[:3] == b"\xd8\x5d\xc4":
                        key = "forum"
                    elif data[:3] == b"\x1a\0\0":
                        if len(data) > AMD_DRM_MAX_LENGTH:
                            continue
                        try:
                            parsed_amd = _parse_amd_vsdb(data)
                        except ValueError:
                            key = "amd_raw"
                        else:
                            key = f"amd_v{parsed_amd.version}"
                    else:
                        continue
                else:
                    continue
                if key in vendor and vendor[key] != data:
                    label = _BLOCK_LABELS.get(key) or (
                        f"AMD FreeSync v{parsed_amd.version}" if parsed_amd is not None else "AMD FreeSync"
                    )
                    detail = _vendor_diff_summary(key, vendor[key], data)
                    conflicts.append(
                        f"Conflicting {label} capability blocks ({locations[key]} vs {loc}: {detail}). "
                        "Remove or reconcile the duplicate block."
                    )
                    vendor_all.setdefault(key, [vendor[key]]).append(data)
                    continue
                vendor[key] = data
                vendor_all.setdefault(key, [data])
                locations[key] = loc
                if parsed_amd is not None:
                    amd_by_version[parsed_amd.version] = parsed_amd

    hdmi = vendor.get("hdmi", b"").ljust(8, b"\0")
    amd = None
    if amd_by_version:
        supported = [ver for ver, obj in amd_by_version.items() if obj.freesync_supported]
        chosen_ver = max(supported) if supported else max(amd_by_version)
        amd = amd_by_version[chosen_ver]
    valid_forums: list[tuple[bytes, HfVsdb]] = []
    if "forum" in vendor:
        for idx, payload in enumerate(vendor_all["forum"]):
            try:
                valid_forums.append((payload, _parse_hf_vsdb(payload, require_v1=True)))
            except ValueError as exc:
                if strict or not tolerate_malformed:
                    raise
                loc_note = f" ({locations['forum']})" if idx == 0 and "forum" in locations else ""
                conflicts.append(f"Unusable HDMI Forum capability block{loc_note}: {exc}")
    hf: HfVsdb | None = valid_forums[0][1] if valid_forums else None
    forum = valid_forums[0][0].ljust(13, b"\0") if valid_forums else bytes(13)
    selector_issues = tuple(forum_selector_issues(hf)) if hf else ()
    raw_frl = hf.max_frl_rate if hf else 0
    raw_dsc_frl = hf.dsc_frl_rate if hf else 0
    frl = raw_frl if raw_frl < len(FRL_GBPS) else 0
    dsc_frl = raw_dsc_frl if raw_dsc_frl < len(FRL_GBPS) else 0
    tmds_mhz = hdmi[6] * 5
    forum_mhz = forum[4] * 5
    if len(vendor_all.get("hdmi", ())) > 1:
        tmds_mhz = min(b.ljust(8, b"\0")[6] * 5 for b in vendor_all["hdmi"])
    if len(valid_forums) > 1:
        forum_mhz = min(b.ljust(13, b"\0")[4] * 5 for b, _ in valid_forums)
        frl = min(f.max_frl_rate if f.max_frl_rate < len(FRL_GBPS) else 0 for _, f in valid_forums)
        dsc_frl = min(f.dsc_frl_rate if f.dsc_frl_rate < len(FRL_GBPS) else 0 for _, f in valid_forums)
    if strict and (conflicts or selector_issues):
        raise ValueError("; ".join((*conflicts, *selector_issues)))
    return LinkLimits(
        hdmi="hdmi" in vendor,
        forum_present=hf is not None,
        tmds_mhz=tmds_mhz,
        forum_mhz=forum_mhz,
        frl=frl,
        dsc_frl=dsc_frl,
        dsc_slices=hf.dsc_max_slices if hf else 0,
        dsc_mhz=hf.dsc_clock_per_slice_mhz if hf else 0,
        dsc_kib=hf.dsc_max_chunk_kib if hf else None,
        deep_color=hdmi[5] & 0x78,
        deep_420=forum[6] & 7,
        dsc_flags=forum[10] & 0xCF,
        vrr_min=hf.vrr_min_hz if hf else 0,
        vrr_max=hf.vrr_max_hz if hf else 0,
        amd_min=amd.min_refresh_rate_hz if amd and amd.freesync_supported else 0,
        amd_max=amd.max_refresh_rate_hz if amd and amd.freesync_supported else 0,
        scdc=bool(forum[5] & 128),
        fva=hf.fva if hf else False,
        negative_mvrr=hf.negative_mvrr if hf else False,
        # HDMI 1.3a §8.3.4 pairs the two CTA color indications for YCbCr.
        dsc_ycbcr=any(
            isinstance(e.decoded, CtaBlock) and e.decoded.ycbcr422 and e.decoded.ycbcr444
            for e in edid.extensions
        ),
        conflicts=tuple(conflicts),
        selector_issues=selector_issues,
    )


def _fva_issue_entries(link: LinkLimits) -> list[tuple[str, str, str]]:
    """Return (code, message, remediation) for editor FVA/negative-MVRR profile checks."""
    entries: list[tuple[str, str, str]] = []
    if link.negative_mvrr:
        if not link.fva:
            entries.append((
                "hdmi_negative_mvrr_requires_fva",
                "HDMI Forum Negative MVRR (variable refresh below the nominal frame rate) "
                "requires Fast Vactive (FVA, which trims idle blanking for lower latency).",
                "Enable FVA or clear Negative MVRR in the HF-VSDB/SCDB.",
            ))
        if not link.vrr_min:
            entries.append((
                "hdmi_negative_mvrr_requires_vrr_min",
                "HDMI Forum Negative MVRR (variable refresh below the nominal frame rate) "
                "requires a nonzero VRR minimum Hz (currently 0).",
                "Set a nonzero VRR minimum Hz or clear Negative MVRR in the HF-VSDB/SCDB.",
            ))
    if link.fva:
        if link.forum_mhz and link.tmds_mhz != 340:
            entries.append((
                "hdmi_fva_tmds_clock",
                f"Fast Vactive (FVA) requires a 340 MHz legacy TMDS clock "
                f"(got {link.tmds_mhz} MHz with HDMI Forum TMDS character rate {link.forum_mhz} MHz).",
                "Set legacy HDMI VSDB max TMDS clock to 340 MHz or disable FVA.",
            ))
        if not link.forum_mhz and not link.tmds_mhz:
            entries.append((
                "hdmi_fva_missing_tmds",
                "Fast Vactive (FVA) requires a nonzero TMDS clock in HDMI VSDB or HF-VSDB/SCDB.",
                "Set a nonzero TMDS clock or disable FVA in the HF-VSDB/SCDB.",
            ))
    return entries


def _fva_issues(link: LinkLimits) -> set[str]:
    """Check our FVA profile dependencies across both HDMI records."""
    return {message for _, message, _ in _fva_issue_entries(link)}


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


def hdmi_vrr_signals(
    document: EdidData,
    modes: Inventory,
    link: LinkLimits,
    *,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
) -> tuple[Signal, ...]:
    """Evaluate the listed timings of one document for a refresh goal."""
    if not link.vrr_min:
        return ()
    routes = tuple(_hdmi_routes(document, modes))
    return _hdmi_transport_signals(
        routes, link, _hdmi_formats(routes), audio_hz=audio_hz, packets_per_sample=packets_per_sample,
    )


def hdmi_vrr_unmodeled(document: EdidData, modes: Inventory, link: LinkLimits) -> set[Signal]:
    """Conservative extra timings for a maximum that follows the active mode.

    A rate above the line model cannot prove an explicit limit. A retained
    mode may still work there and must not silently widen a variable range.
    """
    if not link.hdmi or link.frl <= _frl.MAX_MODELED_RATE or not _can_train_frl(link):
        return set()
    return {signal for signal, options in _hdmi_routes(document, modes)
            if False in options or _hdmi_420_timing(signal)}


def _hdmi_path(
    signal: Signal,
    link: LinkLimits,
    formats: _HdmiFormats,
    *,
    half: bool,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
) -> bool:
    if half and (not link.hdmi or not _hdmi_420_timing(signal)):
        return False
    return (
        _fits_link(signal, link, formats, only_420=half, audio_hz=audio_hz, packets_per_sample=packets_per_sample)
        or _can_retain_dsc(signal, link, only_420=half, audio_hz=audio_hz, packets_per_sample=packets_per_sample)
    )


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
    routes: _HdmiRoutes,
    link: LinkLimits,
    formats: _HdmiFormats,
    *,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
) -> tuple[Signal, ...]:
    """An inherited shortfall cannot support a new claim. Count each timing once across sampling formats."""
    if not (link.hdmi or link.vrr_min):
        return ()
    return tuple(
        signal
        for signal, options in routes
        if any(
            _hdmi_path(signal, link, formats, half=half, audio_hz=audio_hz, packets_per_sample=packets_per_sample)
            for half in options
        )
    )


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


def _check_link_issues(
    original: LinkLimits,
    final: LinkLimits,
    old: tuple[Signal, ...],
    new: tuple[Signal, ...],
    old_extra: set[Signal],
    new_extra: set[Signal],
    *,
    scope: ValidationScope = "export",
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    def add(code: str, message: str, *, tier: str = "hardware_safety", remediation: str = "") -> None:
        issues.append(ValidationIssue(
            code=code,
            tier=tier,  # type: ignore[arg-type]
            scope=scope,
            message=message,
            remediation=remediation,
        ))

    for conflict in Counter(final.conflicts) - Counter(original.conflicts):
        add("link_block_conflict", conflict, tier="structural_integrity")
    orig_sel_counts = Counter(original.selector_issues)
    emitted_sel: Counter[str] = Counter()
    for sel_issue in final.selector_issues:
        # Keep reserved FRL selectors (10..15) hard-blocking even when untouched;
        # keep unsupported DSC slice selectors (e.g. selector 8) diffed per D3.6.
        if sel_issue.startswith(("Reserved FRL selector", "Reserved DSC FRL selector")):
            add("reserved_frl_selector", sel_issue, tier="structural_integrity")
        elif emitted_sel[sel_issue] < orig_sel_counts.get(sel_issue, 0):
            emitted_sel[sel_issue] += 1
        else:
            add("unsupported_hf_selector", sel_issue, tier="structural_integrity")
    for existing_conflict in original.conflicts:
        if existing_conflict in final.conflicts:
            add("existing_link_conflict", existing_conflict, tier="advisory")
    for existing_sel in original.selector_issues:
        if existing_sel in final.selector_issues and not existing_sel.startswith(
            ("Reserved FRL selector", "Reserved DSC FRL selector")
        ):
            add("existing_hf_selector", existing_sel, tier="advisory")

    # Check the completed document across every CTA collection. An inconsistent
    # original must remain readable so the editor can repair the bad limits.
    for msg in link_conflicts(final.vrr_min, final.vrr_max, final.tmds_mhz, final.forum_mhz):
        add("link_limit_conflict", msg, tier="structural_integrity",
            remediation="Fix the conflicting VRR or TMDS limits in the HDMI VSDB / HF-VSDB.")
    old_fva = {code for code, _, _ in _fva_issue_entries(original)}
    for code, msg, rem in _fva_issue_entries(final):
        if code not in old_fva:
            # D3.16: editor-only FVA authoring profile is a spec_profile warning.
            add(code, msg, tier="spec_profile", remediation=rem)

    for name, label, unit in (
        ("tmds_mhz", "HDMI TMDS clock", "MHz"),
        ("forum_mhz", "HDMI Forum TMDS character rate", "MHz"),
        ("frl", "HDMI FRL rate", ""),
        ("dsc_frl", "DSC FRL rate", ""),
        ("dsc_slices", "DSC slice count", "slices"),
        ("dsc_mhz", "DSC slice clock", "MHz"),
        ("dsc_kib", "DSC chunk limit", "KiB"),
    ):
        proposed, limit = getattr(final, name), getattr(original, name)
        if name == "dsc_kib":
            if proposed is not None and proposed > 0 and limit is None:
                add(
                    "dsc_kib_unverified",
                    f"DSC chunk limit ({proposed} KiB) added, but the original HF-VSDB/SCDB omits byte 12 "
                    "(DSC max chunk bytes).",
                    remediation="Omit byte 12 or keep the original DSC chunk configuration.",
                )
            elif proposed is not None and limit is not None and proposed > limit:
                add(
                    "dsc_kib_exceeded",
                    f"DSC chunk limit ({proposed} KiB) exceeds the original display capability ({limit} KiB).",
                    remediation=f"Lower DSC max chunk size to {limit} KiB or less.",
                )
            continue
        if proposed > limit:
            if name == "frl":
                add(
                    "frl_exceeded",
                    f"HDMI FRL rate exceeds the original display capability "
                    f"(requested {_frl_text(proposed)}, original {_frl_text(limit)}; "
                    f"requested code {proposed}, original code {limit}).",
                    remediation=f"Lower {label} to {_frl_text(limit)} or less.",
                )
            elif name == "dsc_frl":
                add(
                    "dsc_frl_exceeded",
                    f"DSC FRL rate exceeds the original display capability "
                    f"(requested {_frl_text(proposed)}, original {_frl_text(limit)}; "
                    f"requested code {proposed}, original code {limit}).",
                    remediation=f"Lower {label} to {_frl_text(limit)} or less.",
                )
            else:
                add(
                    f"{name}_exceeded",
                    f"{label} ({proposed} {unit}) exceeds the original display capability ({limit} {unit}).",
                    remediation=f"Lower {label} to {limit} {unit} or less.",
                )
    for name, label, table in (
        ("deep_color", "Deep Color", _DEEP_COLOR_BITS),
        ("deep_420", "4:2:0 Deep Color", _DEEP_420_BITS),
        ("dsc_flags", "DSC", _DSC_FLAG_BITS),
    ):
        added_bits = getattr(final, name) & ~getattr(original, name)
        if added_bits:
            add(
                f"{name}_unsupported",
                f"{label} capability is absent from the original display ({_flag_diff_names(added_bits, table)}).",
                remediation=f"Clear the newly added {label} flag(s).",
            )
    if final.scdc and not original.scdc:
        add(
            "scdc_unsupported",
            "SCDC support (required for >340 MHz TMDS scrambling and FRL) is absent from the original display.",
            remediation="Clear the SCDC Present flag in the HF-VSDB/SCDB.",
        )
    if final.hdmi and not original.hdmi:
        add(
            "hdmi_vsdb_unsupported",
            "Original display has no HDMI capability block (HDMI VSDB).",
            remediation="Remove the newly added HDMI VSDB or save as an offline draft.",
        )
    if final != original and final.dsc_frl > final.frl:
        add(
            "dsc_frl_exceeds_frl",
            f"DSC link rate exceeds the advertised FRL link "
            f"(DSC {_frl_text(final.dsc_frl)} > {_frl_text(final.frl)}).",
            remediation=f"Lower DSC FRL rate to {_frl_text(final.frl)} or less.",
        )

    def vrr_max_with_mode(
        link: LinkLimits, modes: tuple[Signal, ...], extra: Iterable[Signal] = (),
    ) -> tuple[float, Signal | None]:
        if link.vrr_min and not link.vrr_max:
            best_sig: Signal | None = None
            best_hz = 0.0
            for sig in chain(modes, extra):
                if not sig.interlaced and sig.hz >= 50 and sig.hz > best_hz:
                    best_hz = sig.hz
                    best_sig = sig
            return hdmi_vrr_ceiling(link, chain(modes, extra), by_mode=True), best_sig
        return float(link.vrr_max), None

    new_max, new_mode = vrr_max_with_mode(final, new)
    old_max, old_mode = vrr_max_with_mode(original, old)
    if final.vrr_min and not new_max and old_max:
        add(
            "hdmi_vrr_no_timing",
            "HDMI VRR requires a listed progressive timing of at least 50 Hz that fits the link.",
            remediation="Restore a progressive >=50 Hz timing or disable HDMI VRR.",
        )
    intervals: list[tuple[str, int, float, int, float, Signal | None, bool]] = [
        (
            "HDMI VRR",
            final.vrr_min,
            new_max,
            original.vrr_min,
            old_max,
            new_mode,
            bool(final.vrr_min and not final.vrr_max),
        ),
        ("AMD FreeSync", final.amd_min, float(final.amd_max), original.amd_min, float(original.amd_max), None, False),
    ]
    if old_extra or new_extra:
        nm, nmod = vrr_max_with_mode(final, new, new_extra)
        om, _ = vrr_max_with_mode(original, old, old_extra)
        intervals.append((
            "HDMI VRR",
            final.vrr_min,
            nm,
            original.vrr_min,
            om,
            nmod,
            bool(final.vrr_min and not final.vrr_max),
        ))
    for label, lo, hi, before_lo, before_hi, ceiling_sig, is_mode_dep in intervals:
        if (lo, hi) == (before_lo, before_hi) or not (lo or hi):
            continue
        if not lo or (hi and hi < lo):
            add(
                f"{label.lower().replace(' ', '_')}_invalid_interval",
                f"Invalid {label} interval ({lo}–{hi:g} Hz). Minimum must be nonzero and no greater than maximum.",
                remediation=f"Set a valid {label} range where 1 <= min <= max (or max=0 for mode-dependent VRR).",
            )
            continue
        # D3.2: apply nominal rounding tolerance only when hi is derived from a timing (vrr_max=0).
        tol = NOMINAL_RATE_TOLERANCE_HZ if is_mode_dep else 0.0
        if not before_lo or lo < before_lo or hi > before_hi + tol:
            if is_mode_dep:
                sig_note = f" (fastest qualifying mode: {ceiling_sig.label})" if ceiling_sig else ""
                message = (
                    f"{label} exceeds the original display range ({before_lo}–{before_hi:g} Hz): "
                    f"maximum 0 follows the fastest qualifying progressive timing >=50 Hz{sig_note}, "
                    f"giving {hi:.3f} Hz."
                )
            else:
                message = (
                    f"{label} exceeds the original display range ({before_lo}–{before_hi:g} Hz): "
                    f"requested {lo}–{hi:g} Hz."
                )
            add(
                f"{label.lower().replace(' ', '_')}_exceeds_range",
                message,
                remediation=f"Keep {label} within {before_lo}–{before_hi:g} Hz or remove the faster timing.",
            )

    if final.vrr_max:
        achievable = hdmi_vrr_ceiling(final, new)
        old_achievable = hdmi_vrr_ceiling(original, old)
        if final.vrr_max > nominal_hz_rounded(achievable) and (
            final.vrr_max != original.vrr_max or achievable < old_achievable
        ):
            add(
                "hdmi_vrr_max_unreachable",
                f"HDMI VRR maximum of {final.vrr_max} Hz exceeds what the advertised timings and link can reach "
                f"(highest achievable whole rate is {nominal_hz_rounded(achievable)} Hz / {achievable:.3f} Hz). "
                "Restore a supporting timing or lower the maximum (zero follows the video mode).",
                remediation=f"Lower VRR maximum to {nominal_hz_rounded(achievable)} Hz or 0, or restore a faster mode.",
            )
    return issues


def _check_link(
    original: LinkLimits,
    final: LinkLimits,
    old: tuple[Signal, ...],
    new: tuple[Signal, ...],
    old_extra: set[Signal],
    new_extra: set[Signal],
) -> None:
    issues = _check_link_issues(original, final, old, new, old_extra, new_extra)
    blocking = [i.message for i in issues if i.tier in ("structural_integrity", "hardware_safety")]
    if blocking:
        raise ValueError("\n".join(blocking))


def _check_range_issues(
    original: DisplayRangeLimits | None,
    final: DisplayRangeLimits | None,
    *,
    scope: ValidationScope = "export",
) -> list[ValidationIssue]:
    if final == original or not final:
        return []
    issues: list[ValidationIssue] = []
    if not final.min_v_rate_hz:
        issues.append(ValidationIssue(
            code="range_min_v_zero",
            tier="structural_integrity",
            scope=scope,
            message="The declared display range minimum vertical refresh rate must be greater than 0 Hz.",
            remediation="Set a positive minimum vertical refresh rate.",
        ))
    if not final.min_h_rate_khz:
        issues.append(ValidationIssue(
            code="range_min_h_zero",
            tier="structural_integrity",
            scope=scope,
            message="The declared display range minimum horizontal scan rate must be greater than 0 kHz.",
            remediation="Set a positive minimum horizontal scan rate.",
        ))
    if final.min_v_rate_hz > final.max_v_rate_hz:
        issues.append(ValidationIssue(
            code="range_v_inverted",
            tier="structural_integrity",
            scope=scope,
            message=(
                f"The declared display range vertical limits are not ordered "
                f"(minimum {final.min_v_rate_hz} Hz > maximum {final.max_v_rate_hz} Hz)."
            ),
            remediation="Ensure minimum vertical refresh rate <= maximum.",
        ))
    if final.min_h_rate_khz > final.max_h_rate_khz:
        issues.append(ValidationIssue(
            code="range_h_inverted",
            tier="structural_integrity",
            scope=scope,
            message=(
                f"The declared display range horizontal limits are not ordered "
                f"(minimum {final.min_h_rate_khz} kHz > maximum {final.max_h_rate_khz} kHz)."
            ),
            remediation="Ensure minimum horizontal scan rate <= maximum.",
        ))
    if original is None:
        return issues
    for name, low in (
        ("min_v_rate_hz", True),
        ("max_v_rate_hz", False),
        ("min_h_rate_khz", True),
        ("max_h_rate_khz", False),
        ("max_pixel_clock_mhz", False),
    ):
        value, baseline = getattr(final, name), getattr(original, name)
        if baseline and (value < baseline if low else value > baseline):
            label, unit = _RANGE_FIELD_LABELS[name]
            issues.append(ValidationIssue(
                code=f"range_expands_{name}",
                tier="hardware_safety",
                scope=scope,
                message=(
                    f"Display range {label} ({name} expands original {baseline:g} {unit} to {value:g} {unit})."
                ),
                remediation=f"Keep {label} {'at least' if low else 'at most'} {baseline:g} {unit}.",
            ))
    return issues


def _check_range(original: DisplayRangeLimits | None, final: DisplayRangeLimits | None) -> None:
    issues = _check_range_issues(original, final)
    blocking = [i.message for i in issues if i.tier in ("structural_integrity", "hardware_safety")]
    if blocking:
        raise ValueError("\n".join(blocking))


def checked_display_range(document: EdidData) -> DisplayRangeLimits | None:
    """Return the single well-formed range if present. Static DisplayID limits are checked separately."""
    located = _range_records_located(document)
    if not located:
        return None
    limits = document.base.display_range_limits
    if len(located) != 1:
        places = ", ".join(loc for _, loc in located)
        raise ValueError(
            f"Expected one unambiguous display range descriptor (0xFD), found {len(located)}: {places}. "
            "Remove duplicate 0xFD descriptors so drivers agree on one range."
        )
    if limits is None:
        _, loc = located[0]
        raise ValueError(
            f"Expected one unambiguous display range descriptor (0xFD) in the base block, "
            f"but found one at {loc}. Move or copy the range descriptor into the base block."
        )
    raw = located[0][0]
    if not all(raw[5:10]):
        raise ValueError(
            "Cannot verify the display range limits: "
            f"Display range descriptor at {located[0][1]} contains a zero byte in its min/max limits (bytes 5–9)."
        )
    if limits.max_pixel_clock_mhz <= 0:
        raise ValueError(
            "Cannot verify the display range limits: "
            f"Display range descriptor at {located[0][1]} has a non-positive maximum pixel clock "
            f"({limits.max_pixel_clock_mhz:g} MHz)."
        )
    if limits.min_v_rate_hz > limits.max_v_rate_hz:
        raise ValueError(
            "Cannot verify the display range limits: "
            f"Display range descriptor at {located[0][1]} has inverted vertical limits "
            f"({limits.min_v_rate_hz}–{limits.max_v_rate_hz} Hz)."
        )
    if limits.min_h_rate_khz > limits.max_h_rate_khz:
        raise ValueError(
            "Cannot verify the display range limits: "
            f"Display range descriptor at {located[0][1]} has inverted horizontal limits "
            f"({limits.min_h_rate_khz}–{limits.max_h_rate_khz} kHz)."
        )
    valid_support = (0, 1, 2, 4) if document.base.edid_revision >= 4 else (0, 2)
    if limits.timing_support not in valid_support:
        raise ValueError(
            "Cannot verify the display range limits: "
            f"Display range descriptor at {located[0][1]} has unsupported timing formula code "
            f"{limits.timing_support} for EDID 1.{document.base.edid_revision}."
        )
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
        old_name = _FORMULA_NAMES.get(old.timing_support, f"code {old.timing_support}")
        new_name = _FORMULA_NAMES.get(new.timing_support, f"code {new.timing_support}")
        raise ValueError(
            f"Timing formula differs from the original display range "
            f"(requested {new_name}, original {old_name})."
        )
    a, b = old.formula_data, new.formula_data
    if old.timing_support == 2 and a != b:
        diffs = [f"byte {i}: 0x{b[i]:02X} vs original 0x{a[i]:02X}" for i in range(min(len(a), len(b))) if a[i] != b[i]]
        detail = f" ({', '.join(diffs)})" if diffs else ""
        raise ValueError(f"Secondary GTF parameters differ from the original display{detail}.")
    if old.timing_support == 4:
        old_width = _implicit.cvt_width(old)
        new_width = _implicit.cvt_width(new)
        if old_width and not 0 < new_width <= old_width:
            raise ValueError(
                f"CVT active width ({new_width} px) expands the original display range ({old_width} px)."
            )
        details: list[str] = []
        if a[0] != b[0]:
            details.append(f"CVT version byte 0x{b[0]:02X} vs original 0x{a[0]:02X}")
        if b[3] & ~a[3]:
            details.append(f"added aspect ratio bits 0x{b[3] & ~a[3]:02X}")
        if (b[4] & 0x18) & ~a[4]:
            added_blank = (b[4] & 0x18) & ~a[4]
            names = [n for bit, n in ((0x10, "reduced blanking"), (0x08, "standard blanking")) if added_blank & bit]
            details.append(f"added CVT blanking: {', '.join(names)}")
        if b[5] & ~a[5]:
            details.append(f"added preferred refresh/blanking bits 0x{b[5] & ~a[5]:02X}")
        if details:
            raise ValueError(f"CVT capabilities exceed the original display range ({'; '.join(details)}).")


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


def _advertised(document: EdidData, modes: Inventory, *, full_only: bool = False) -> dict[Signal, float]:
    """Keep the highest demonstrated nominal or actual rate for each physical signal."""
    rates: dict[Signal, float] = {}
    for mode in modes.supported():
        if full_only and mode.source.endswith("4:2:0 only"):
            continue
        claims = _hdmi_timing_variants(mode) if drm_mode_omission(document, mode) is None else mode.signals()
        for claim in claims:
            signal = _wire_signal(claim)
            rates[signal] = max(rates.get(signal, 0), claim.ceiling_hz)
    return rates


def _listed(signal: Signal, rates: dict[Signal, float]) -> bool:
    return rates.get(_wire_signal(signal), -1) >= signal.ceiling_hz


def _retained_vic_partner(document: EdidData, old: Inventory, dtd: Signal, alias: Signal) -> bool:
    """A full-color VIC already supplies both clocks when DRM reads its video block."""
    # VIC 2/3's 27,027 kHz partner equals its nominal 60 Hz. A 10 kHz-quantized
    # DTD (e.g. 148,350 vs VIC 16's 148,352, or 593,410 vs VIC 97's 593,407,
    # or 27,030 vs VIC 2/3's 27,027) snaps to the VIC partner within 5 kHz.
    signal = _wire_signal(dtd)
    key = _transport_key(dtd)
    for mode in old.modes:
        if mode.code is None or not mode.source.endswith("VIC") or mode.source.endswith("HDMI VIC"):
            continue
        if drm_mode_omission(document, mode):
            continue
        partner = _alternate_clock(CTA_MODES[mode.code])
        if _wire_signal(mode.signal) == signal and partner == alias.pixel_clock_khz:
            return True
        if (
            _transport_key(mode.signal) == key
            and partner == alias.pixel_clock_khz
            and abs(float(alias.pixel_clock_khz - dtd.pixel_clock_khz)) <= 5
        ):
            return True
    return False


def _listed_vic_dtd_partner(before: EdidData, old: Inventory, signal: Signal) -> bool:
    """Match a 10 kHz-quantized DTD against a listed full-rate CTA VIC clock partner (<=5 kHz)."""
    if not signal.pixel_clock_khz:
        return False
    target = replace(_wire_signal(signal), hz=0, pixel_clock_khz=0)
    for mode in old.supported():
        if (
            mode.code is None
            or not mode.source.endswith("VIC")
            or mode.source.endswith("HDMI VIC")
            or mode.source.endswith("4:2:0 only")
        ):
            continue
        if drm_mode_omission(before, mode):
            continue
        for variant in _vic_wire_signals(mode.code):
            if (
                replace(_wire_signal(variant), hz=0, pixel_clock_khz=0) == target
                and abs(float(variant.pixel_clock_khz - signal.pixel_clock_khz)) <= 5
            ):
                return True
    return False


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


def _check_range_claims_issues(
    before: EdidData,
    after: EdidData,
    old: Inventory,
    new: Inventory,
    known: dict[Signal, float],
    *,
    added_aliases: list[Signal],
    new_projection: bool,
    recheck_inferred: bool,
    scope: ValidationScope = "activation",
    export_only: bool = False,
) -> tuple[set[Signal], set[Signal], set[Signal], list[ValidationIssue]]:
    """Check range authority and return (prior, inferred, inferred_additions, issues)."""
    issues: list[ValidationIssue] = []

    def add(
        code: str,
        message: str,
        *,
        tier: str = "hardware_safety",
        confirmable: bool = False,
        remediation: str = "",
    ) -> None:
        issues.append(ValidationIssue(
            code=code,
            tier=tier,  # type: ignore[arg-type]
            scope=scope,
            message=message,
            remediation=remediation,
            confirmable_for_trial=confirmable,
        ))

    continuous = bool(after.raw[24] & 1)
    if continuous and not before.raw[24] & 1:
        add(
            "continuous_frequency_enabled",
            "Original display does not advertise continuous frequency or default GTF support.",
            remediation="Clear base byte 24 bit 0 (continuous frequency) or save as an offline draft.",
        )
    if not continuous and before.raw[24] & 1 and after.base.display_range_limits:
        support = after.base.display_range_limits.timing_support
        if support == 2 or (after.base.edid_revision >= 4 and support != 1):
            add(
                "formula_with_discrete_flag",
                "Select range limits only before disabling continuous frequency or secondary GTF.",
                remediation="Set the 0xFD range timing support byte to range-limits-only (0x01) first.",
            )

    additions = dict.fromkeys(
        signal
        for mode in new.supported()
        for signal in mode.signals()
        if not _listed(signal, known) and not (mode.source == "DTD" and _listed_vic_dtd_partner(before, old, signal))
    )
    additions.update(dict.fromkeys(added_aliases))
    changed = (
        before.base.display_range_limits != after.base.display_range_limits
        or range_records(before) != range_records(after)
    )
    if (
        not changed
        and not additions
        and not new_projection
        and not (continuous and (old.modes != new.modes or recheck_inferred))
    ):
        return set(), set(), set(), issues

    original: DisplayRangeLimits | None = None
    final: DisplayRangeLimits | None = None
    range_ok = True
    try:
        original = checked_display_range(before)
    except ValueError as exc:
        add("invalid_original_display_range", str(exc), tier="structural_integrity")
        range_ok = False
    try:
        final = checked_display_range(after)
    except ValueError as exc:
        add("invalid_display_range", str(exc), tier="structural_integrity")
        range_ok = False

    if range_ok and changed:
        if original is None:
            add(
                "new_display_range_without_original",
                "Original display has no range to support the new display range descriptor.",
                remediation="Remove the newly added 0xFD descriptor or save as an offline draft.",
            )
        elif final is None:
            if continuous or after.base.edid_revision == 3:
                add(
                    "missing_required_display_range",
                    "The EDID revision or continuous frequency flag requires display range limits.",
                    remediation="Restore a base 0xFD display range descriptor.",
                )
        else:
            try:
                _check_formula(original, final, continuous)
            except ValueError as exc:
                add("display_range_formula_mismatch", str(exc))

    prior: set[Signal] = set()
    inferred: set[Signal] = set()
    if range_ok:
        prior = drm_inferred_modes(before, old)
        inferred = drm_inferred_modes(after, new)
    inferred_additions = {s for s in _ordered_inferred(inferred - prior) if not _listed(s, known)}
    additions.update(dict.fromkeys(s for s in _ordered_inferred(inferred - prior) if not _listed(s, known)))

    spans = timing_ranges(before)
    static_spans = [r for r in spans if r.min_h_khz is not None]
    dynamic_2x_spans = [r for r in spans if r.min_h_khz is None]
    old_known = {s for m in old.supported() for s in m.signals()}
    raw_ranges = range_records(before)
    old_raw_range = raw_ranges[0] if len(raw_ranges) == 1 else None
    has_continuous_static = any(not s.discrete for s in static_spans)

    for signal in additions:
        is_inferred = signal in inferred_additions
        if original is None and not static_spans:
            if dynamic_2x_spans:
                try:
                    check_displayid_timing(signal, dynamic_2x_spans, added=True)
                except ValueError as exc:
                    add("displayid_2x_range_exceeded", str(exc))
                else:
                    if export_only:
                        add(
                            "displayid_2x_only_range_addition",
                            f"Timing {signal.label} has no base 0xFD or static DisplayID 1.x range; "
                            "it fits only the DisplayID 2.x dynamic range (0x25). "
                            "Live activation will require supervised trial confirmation.",
                            tier="spec_profile",
                        )
                    else:
                        add(
                            "displayid_2x_only_range_addition",
                            f"Timing {signal.label} has no original display range descriptor (0xFD) or static "
                            "DisplayID 1.x range, though it fits the DisplayID 2.x dynamic range (0x25). "
                            "Confirm explicitly for a supervised timed trial, or save as an offline draft.",
                            tier="trial_confirmable",
                            confirmable=True,
                            remediation="Confirm supervised trial override or keep only originally listed modes.",
                        )
            else:
                add(
                    "no_original_display_range",
                    f"Timing {signal.label} has no original display range to verify. "
                    "Edit within advertised modes or save as an offline draft.",
                    remediation="Remove the new timing or save as an offline draft.",
                )
            continue

        if original and before.base.edid_revision >= 4 and not before.raw[24] & 1 and not has_continuous_static:
            in_declared_range = True
            range_err: str | None = None
            try:
                _check_declared_range(signal, original, old_known, before.base.edid_revision, raw_range=old_raw_range)
                if static_spans:
                    check_displayid_timing(signal, static_spans, added=True)
            except ValueError as exc:
                in_declared_range = False
                range_err = str(exc)
            if signal.interlaced and not static_spans and not any(s.interlaced for s in known):
                add(
                    "interlaced_unsupported",
                    f"Original display does not advertise interlaced operation for {signal.label}.",
                    remediation="Use a progressive timing instead.",
                )
            elif not in_declared_range and range_err:
                add("discrete_addition_out_of_range", f"Timing {signal.label} is absent from the original discrete "
                    f"display modes and outside advertised limits: {range_err}")
            elif export_only:
                add(
                    "discrete_edid14_addition",
                    f"Timing {signal.label} is absent from the original discrete EDID 1.4 display modes "
                    "(within declared bounds). Live activation will require supervised trial confirmation.",
                    tier="spec_profile",
                    remediation="Keep originally listed modes for strict permanent writes, or test via timed trial.",
                )
            else:
                add(
                    "discrete_edid14_addition",
                    f"Timing {signal.label} is absent from the original discrete display modes (EDID 1.4 "
                    "continuous-frequency bit is clear). Because it stays inside advertised H/V/clock bounds, "
                    "you may confirm it for a supervised timed trial, or save as an offline draft.",
                    tier="trial_confirmable",
                    confirmable=True,
                    remediation="Confirm supervised trial override, use an existing mode, or save as an offline draft.",
                )
            continue

        if signal.interlaced and not static_spans and not any(s.interlaced for s in known):
            add(
                "interlaced_unsupported",
                f"Original display does not advertise interlaced operation for {signal.label}.",
                remediation="Use a progressive timing instead.",
            )
        if static_spans and not is_inferred:
            try:
                check_displayid_timing(signal, static_spans, added=True)
            except ValueError as exc:
                add("displayid_range_exceeded", str(exc))
        elif static_spans and is_inferred:
            try:
                check_displayid_timing(signal, static_spans, added=True)
            except ValueError as exc:
                add(
                    "drm_inferred_mode_outside_displayid_range",
                    f"Linux DRM continuous-frequency range inference synthesizes {signal.label}, "
                    f"which falls outside DisplayID timing ranges ({exc}). "
                    "Disable continuous frequency if this inferred mode is unintended.",
                    tier="spec_profile",
                )

    if original and original.timing_support == 4 and not static_spans:
        aspects = original.formula_data[3] & 0xF8
        for mode in new.supported():
            if mode.source not in ("CVT", "VTB CVT") or mode.signal not in additions:
                continue
            reduced = mode.slot % 8 == 0
            if not original.formula_data[4] & (0x10 if reduced else 0x08):
                kind = "reduced" if reduced else "standard"
                add(
                    "cvt_blanking_unsupported",
                    f"Original range does not support {kind} CVT blanking for {mode.signal.label}.",
                    remediation=f"Use a CVT timing with {'standard' if reduced else 'reduced'} blanking or a DTD.",
                )
            aspect = _cvt_aspect_code(after, mode)
            if aspects and not aspects & (0x80, 0x40, 0x20, 0x08)[aspect]:
                add(
                    "cvt_aspect_unsupported",
                    f"Original display range does not list the CVT aspect ratio for {mode.signal.label}.",
                    remediation="Select a supported CVT aspect ratio or encode the mode as a DTD.",
                )
    return prior, inferred, inferred_additions, issues


def _check_range_claims(
    before: EdidData,
    after: EdidData,
    old: Inventory,
    new: Inventory,
    known: dict[Signal, float],
    *,
    added_aliases: list[Signal],
    new_projection: bool,
    recheck_inferred: bool,
) -> tuple[set[Signal], set[Signal]]:
    prior, inferred, _, issues = _check_range_claims_issues(
        before, after, old, new, known,
        added_aliases=added_aliases, new_projection=new_projection, recheck_inferred=recheck_inferred,
    )
    blocking = [i.message for i in issues if i.tier in ("structural_integrity", "hardware_safety", "trial_confirmable")]
    if blocking:
        raise ValueError("\n".join(blocking))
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


def _fits_link(
    s: Signal,
    link: LinkLimits,
    formats: _HdmiFormats | None = None,
    *,
    only_420: bool = False,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
) -> bool:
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
    return _frl.uncompressed_fits(
        s, link.frl, only_420=only_420, audio_hz=audio_hz, packets_per_sample=packets_per_sample,
    )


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


def _dsc_targets(
    s: Signal,
    link: LinkLimits,
    *,
    only_420: bool,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
) -> Iterable[tuple[int | None, bool]]:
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
    elif not _frl.uncompressed_fits(s, 1, audio_hz=audio_hz, packets_per_sample=packets_per_sample):
        # An unlisted signal can use a modeled lower rate even when
        # the declared maximum is higher than our last modeled rate.
        yield None, False
        if link.dsc_ycbcr:
            yield None, True


def _dsc_retention_check(
    s: Signal,
    link: LinkLimits,
    *,
    only_420: bool,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
) -> tuple[bool, str]:
    """Check sink DSC limits and return (fits, reason_if_failed)."""
    required = 0xC0 if only_420 else 0x80
    if s.interlaced:
        return False, "DSC is not supported for interlaced timings."
    if not link.hdmi or not _can_train_frl(link):
        return False, "DSC requires HDMI FRL training with SCDC enabled."
    if not 0 < link.dsc_frl <= link.frl:
        return False, f"DSC FRL rate {_frl_text(link.dsc_frl)} is unavailable for link {_frl_text(link.frl)}."
    if link.dsc_flags & required != required:
        missing = "DSC 1.2 and Native 4:2:0" if only_420 else "DSC 1.2"
        return False, f"HF-VSDB/SCDB does not advertise {missing}."
    if not s.h_total or not s.pixel_clock_khz:
        return False, "Timing lacks blanking/clock geometry required to verify DSC."
    dsc_kib = link.dsc_kib
    if dsc_kib is None:
        return (
            False,
            "HF-VSDB/SCDB omits byte 12 (DSC max chunk bytes), so the DSC line-buffer ceiling cannot be verified. "
            "Add byte 12 or keep DSC limits unchanged.",
        )
    if link.dsc_frl > _frl.MAX_MODELED_RATE:
        link = replace(link, dsc_frl=_frl.MAX_MODELED_RATE)
    line_limit = dsc_kib * 1024
    last_reason = "No advertised DSC slice/bpp target fits this timing."
    for bpp_x16, paired in _dsc_targets(
        s, link, only_420=only_420, audio_hz=audio_hz, packets_per_sample=packets_per_sample,
    ):
        divisor = 2 if paired else 1
        mhz = 340 if s.pixel_clock_khz <= 2_720_000 * divisor else 400
        per_slice_khz = min(mhz, link.dsc_mhz) * 1000 * divisor
        for count, _ in DSC_SLICES[1:]:
            if count > link.dsc_slices:
                last_reason = f"Timing needs more than {link.dsc_slices} DSC slices at {link.dsc_mhz} MHz/slice."
                break
            if s.pixel_clock_khz > count * per_slice_khz:
                continue
            width = (s.transmitted_width + count - 1) // count
            if paired:
                width += width % 2
            if width > 2720:
                continue
            # Selector 7 is the only 16-slice code. Keep conservative 12x340 MHz cap (owner decision D3.11).
            if link.dsc_slices == 16:
                if count > 12:
                    last_reason = (
                        "DSC slice selector 7 is conservatively capped at 12 slices x 340 MHz/slice "
                        f"({12 * 340 * divisor} MHz)."
                    )
                    break
                if s.pixel_clock_khz > count * 340_000 * divisor:
                    last_reason = (
                        "DSC slice selector 7 is conservatively capped at 12 slices x 340 MHz/slice "
                        f"({12 * 340 * divisor} MHz)."
                    )
                    break
            if bpp_x16 is None:
                choice = _frl.primary(
                    s, link.dsc_frl, count, width, (7 if paired else 8) * 16,
                    audio_hz=audio_hz, packets_per_sample=packets_per_sample,
                )
                if choice is None:
                    last_reason = f"No primary DSC bpp fits within {_frl_text(link.dsc_frl)} ({count} slices)."
                    break
                _, bpp_x16 = choice
            else:
                fit = _frl.diagnose_dsc_fit(
                    s, link.dsc_frl, count, width, bpp_x16,
                    audio_hz=audio_hz, packets_per_sample=packets_per_sample,
                )
                if not fit.fits:
                    last_reason = fit.detail or f"DSC fit failed ({fit.reason}) at {_frl_text(link.dsc_frl)}."
                    break
            needed = _frl.chunk_bytes(count, width, bpp_x16)
            if needed <= line_limit:
                return True, (
                    f"DSC 1.2 fits at {_frl_text(link.dsc_frl)} with {count} slices "
                    f"({needed} B chunk <= {line_limit} B buffer)"
                )
            last_reason = f"DSC chunk size {needed} B exceeds sink buffer {line_limit} B ({link.dsc_kib} KiB)."
            break
    return False, last_reason


def _can_retain_dsc(
    s: Signal,
    link: LinkLimits,
    *,
    only_420: bool,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
) -> bool:
    """Check necessary sink limits for an existing progressive mode with unchanged DSC."""
    fits, _ = _dsc_retention_check(
        s, link, only_420=only_420, audio_hz=audio_hz, packets_per_sample=packets_per_sample,
    )
    return fits


def _check_declared_range(
    s: Signal,
    limits: DisplayRangeLimits,
    known: set[Signal],
    revision: int,
    *,
    raw_range: bytes | None = None,
) -> None:
    context = f"Timing {s.label}"
    max_h = float(limits.max_h_rate_khz)
    max_v = float(limits.max_v_rate_hz)
    # EDID 1.3 saturates at 255. Only extend a saturated field to the
    # maximum actually demonstrated by this display's own known timings.
    if revision < 4 and max_h == 255:
        max_h = max([max_h, *(v.h_rate_khz for v in known)])
    if revision < 4 and max_v == 255:
        max_v = max([max_v, *(v.ceiling_hz for v in known)])
    if not rate_within_integer_bounds(s.floor_hz, s.ceiling_hz, limits.min_v_rate_hz, max_v):
        raise ValueError(f"{context} outside vertical range {limits.min_v_rate_hz}–{max_v:g} Hz")
    max_clock_khz = limits.max_pixel_clock_mhz * 1000
    # D3.18: byte 9 == 0xFF (2550 MHz, excluding CVT quarter-MHz reductions below 2550) is saturated.
    if raw_range is not None and len(raw_range) >= 10 and raw_range[9] == 0xFF and limits.max_pixel_clock_mhz >= 2550:
        max_clock_khz = max([2_550_000.0, *(float(v.pixel_clock_khz) for v in known)])
    if limits.max_pixel_clock_mhz and s.pixel_clock_khz > max_clock_khz:
        raise ValueError(f"{context} exceeds the {max_clock_khz / 1000:g} MHz pixel clock limit")
    width = _implicit.cvt_width(limits)
    if width and s.width > width:
        raise ValueError(f"{context} exceeds the {width} pixel CVT active width")
    if s.h_rate_khz and not h_rate_within_integer_bounds(s.h_rate_khz, limits.min_h_rate_khz, max_h):
        raise ValueError(f"{context} outside horizontal range {limits.min_h_rate_khz}–{max_h:g} kHz")
    if not s.pixel_clock_khz:
        raise ValueError(f"{context} lacks verified blanking and clock information")


def _link_ceiling_summary(s: Signal, link: LinkLimits, only_420: bool) -> str:
    tmds, nominal = _clock_limits(s, link, only_420)
    parts = [f"TMDS {tmds / 1000:g} MHz"]
    if _can_train_frl(link):
        capped_frl = min(link.frl, _frl.MAX_MODELED_RATE)
        parts.append(f"FRL{_frl_text(capped_frl)[3:]} (~{nominal / 1000:.1f} MHz nominal 8 bpc)")
    elif link.frl:
        parts.append("FRL unavailable without SCDC and 345–600 MHz Forum TMDS")
    return ", ".join(parts)


def _format_frl_failure(
    s: Signal,
    link: LinkLimits,
    only_420: bool,
    *,
    audio_hz: int,
    packets_per_sample: int | Fraction,
) -> tuple[str, str]:
    capped_frl = min(link.frl, _frl.MAX_MODELED_RATE)
    fit = _frl.diagnose_uncompressed_fit(
        s, capped_frl, only_420=only_420, audio_hz=audio_hz, packets_per_sample=packets_per_sample,
    )
    if fit.reason == "audio_blanking_shortfall":
        min_px = fit.required_blank_tribytes * (2 if only_420 else 1)
        audio_desc = (
            f"{audio_hz} Hz audio ({fit.audio_packets} packet(s)/line)"
            if audio_hz > 0 and packets_per_sample > 0
            else "no declared audio (fixed control reserve)"
        )
        cause = (
            f"horizontal blanking {s.h_blanking} px ({fit.blank_tribytes} tri-bytes) is below the "
            f"{fit.required_blank_tribytes} tri-byte audio/control minimum for {audio_desc}"
        )
        remedy = (
            f"Use CVT-RB v1 (160 px blanking) or >= {min_px} px horizontal blanking, or lower refresh rate."
        )
    elif fit.reason == "line_capacity_exceeded":
        cause = (
            f"line payload needs {fit.used_tribytes} tri-bytes, exceeding "
            f"{fit.available_tribytes} available tri-bytes on {_frl_text(capped_frl)}"
        )
        extra = " or mark 4:2:0-only (>= 590 MHz)" if (not only_420 and _hdmi_420_timing(s)) else ""
        remedy = f"Lower refresh rate, use tighter blanking{extra}."
    elif fit.reason == "metering_overflow":
        cause = (
            f"line data-flow metering borrows {fit.borrow_tribytes} tri-bytes (limit: 400 tri-bytes) "
            f"on {_frl_text(capped_frl)}"
        )
        remedy = "Lower refresh rate or adjust horizontal blanking."
    else:
        cause = fit.detail or f"FRL fit failed ({fit.reason})"
        remedy = fit.remediation or "Lower refresh rate or adjust blanking."
    return cause, remedy


def _check_signal_issues(
    s: Signal,
    limits: DisplayRangeLimits | None,
    link: LinkLimits,
    known: set[Signal],
    formats: _HdmiFormats,
    *,
    only_420: bool,
    revision: int,
    static_range: bool,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
    raw_range: bytes | None = None,
    is_inferred: bool = False,
    optional_420: bool = False,
    scope: ValidationScope = "export",
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    context = f"Timing {s.label}"
    if limits is None and not static_range:
        if not known or not s.pixel_clock_khz:
            issues.append(ValidationIssue(
                code="timing_no_limits",
                tier="hardware_safety",
                scope=scope,
                message=f"{context} has no original timing limits to verify.",
                remediation="Edit within existing modes or save as an offline draft.",
            ))
        else:
            exceeded = []
            max_w = max(v.width for v in known)
            max_h = max(v.height for v in known)
            max_v = max(v.ceiling_hz for v in known)
            max_clk = max(v.pixel_clock_khz for v in known)
            if s.width > max_w:
                exceeded.append(f"width {s.width} > {max_w} px")
            if s.height > max_h:
                exceeded.append(f"height {s.height} > {max_h} px")
            if s.ceiling_hz > max_v + NOMINAL_RATE_TOLERANCE_HZ:
                exceeded.append(f"refresh {s.ceiling_hz:.3f} > {max_v:.3f} Hz")
            if s.pixel_clock_khz > max_clk:
                exceeded.append(f"clock {float(s.pixel_clock_khz) / 1000:.3f} > {float(max_clk) / 1000:.3f} MHz")
            if exceeded:
                issues.append(ValidationIssue(
                    code="timing_exceeds_rangeless_display",
                    tier="hardware_safety",
                    scope=scope,
                    message=(
                        f"{context} exceeds the modes of a display with no declared range "
                        f"({', '.join(exceeded)})."
                    ),
                    remediation="Stay within the original display's maximum resolution, refresh rate, and clock.",
                ))
    elif limits:
        try:
            _check_declared_range(s, limits, known, revision, raw_range=raw_range)
        except ValueError as exc:
            if is_inferred:
                # D3.5: non-rounding DRM inference exceedances (e.g. GTF +5.001 MHz) warn clearly.
                issues.append(ValidationIssue(
                    code="drm_inferred_mode_exceeds_range",
                    tier="spec_profile",
                    scope=scope,
                    message=(
                        f"Linux DRM continuous-frequency range inference synthesizes {s.label} "
                        f"({exc}). Disable continuous frequency (base byte 24 bit 0) if unintended."
                    ),
                    remediation="Disable continuous frequency in base byte 24 if you do not want this inferred mode.",
                ))
            else:
                issues.append(ValidationIssue(
                    code="timing_outside_declared_range",
                    tier="hardware_safety",
                    scope=scope,
                    message=str(exc),
                    remediation="Lower the refresh rate/resolution or choose tighter blanking to fit the range.",
                ))

    if not _fits_link(
        s, link, formats, only_420=only_420, audio_hz=audio_hz, packets_per_sample=packets_per_sample,
    ):
        clock_mhz = float(s.pixel_clock_khz) / 1000
        ceiling = _link_ceiling_summary(s, link, only_420)
        unmodeled_note = (
            f" (HDMI 2.2 {_frl_text(link.frl)} exceeds the 48 Gbit/s FRL6 modeling cap)"
            if link.frl > _frl.MAX_MODELED_RATE
            else ""
        )
        wire = _wire_signal(s)
        key = (wire, only_420)
        tmds, nominal = _clock_limits(s, link, only_420)
        opt_420_note = ""
        if optional_420 and not only_420:
            half_fits = _hdmi_420_timing(s) and _fits_link(
                s, link, formats, only_420=True, audio_hz=audio_hz, packets_per_sample=packets_per_sample,
            )
            opt_420_note = (
                " Note: ycbcr420=True marks optional 4:2:0 alongside RGB, so full-rate RGB must still fit"
                + (" (4:2:0 alone would fit)." if half_fits else " (and 4:2:0 also does not fit).")
            )

        # D3.19: 26 documented HDMI 2.1 VIC+sampling pairs on FRL4/FRL5 minimum rates.
        vic_min = _FRL_8BPC.get(key) if wire in _FRL_TABLE else None
        if (
            _can_train_frl(link)
            and s.pixel_clock_khz > nominal
            and vic_min is not None
            and vic_min <= min(link.frl, _frl.MAX_MODELED_RATE)
        ):
            issues.append(ValidationIssue(
                code="hdmi_21_vic_min_frl_trial",
                tier="trial_confirmable",
                scope=scope,
                message=(
                    f"{context} ({clock_mhz:.3f} MHz) exceeds the nominal uncompressed HDMI link budget "
                    f"({ceiling}){unmodeled_note}, using control-period savings on a standard HDMI 2.1 VIC "
                    f"(minimum {_frl_text(vic_min)}). Allowed on supervised timed trials only.{opt_420_note}"
                ),
                remediation="Confirm supervised trial override, or enable a higher FRL rate.",
                confirmable_for_trial=True,
            ))
            return issues

        cause = ""
        remedy = "Lower refresh rate, adjust blanking, or use 4:2:0-only if >= 590 MHz."
        if _can_train_frl(link) and s.h_total and s.pixel_clock_khz > tmds:
            cause, remedy = _format_frl_failure(
                s, link, only_420, audio_hz=audio_hz, packets_per_sample=packets_per_sample,
            )
        else:
            cause = f"pixel clock {clock_mhz:.3f} MHz exceeds active limit ({ceiling})"
            if not _can_train_frl(link) and link.frl:
                remedy = "Ensure SCDC is enabled and HDMI Forum TMDS char rate is 345–600 MHz (600 MHz for FRL2+)."
            elif not only_420 and _hdmi_420_timing(s):
                remedy = "Lower refresh rate or place this mode (>= 590 MHz) in a 4:2:0-only Video Data Block."

        # D3.15: Consult advertised DSC 1.2 capabilities for new timings exceeding uncompressed FRL.
        dsc_fits, dsc_detail = _dsc_retention_check(
            s, link, only_420=only_420, audio_hz=audio_hz, packets_per_sample=packets_per_sample,
        )
        if dsc_fits:
            issues.append(ValidationIssue(
                code="hdmi_requires_dsc_1p2",
                tier="trial_confirmable",
                scope=scope,
                message=(
                    f"{context} ({clock_mhz:.3f} MHz) exceeds the uncompressed HDMI link budget "
                    f"(tested as uncompressed 8-bit {'4:2:0' if only_420 else 'RGB/4:4:4'}, no DSC assumed; "
                    f"limit: {ceiling}; {cause}){unmodeled_note}. Requires DSC 1.2 — {dsc_detail}. "
                    f"Supervised timed trial confirmation is required.{opt_420_note}"
                ),
                remediation=f"Confirm supervised trial override to test with DSC 1.2, or: {remedy}",
                confirmable_for_trial=True,
            ))
            return issues

        dsc_note = (
            f" DSC 1.2 check: {dsc_detail}."
            if link.dsc_flags & 0x80
            else ""
        )
        issues.append(ValidationIssue(
            code="hdmi_uncompressed_link_exceeded",
            tier="hardware_safety",
            scope=scope,
            message=(
                f"{context} ({clock_mhz:.3f} MHz) exceeds the uncompressed HDMI link budget "
                f"(tested as uncompressed 8-bit {'4:2:0' if only_420 else 'RGB/4:4:4'}, no DSC assumed; "
                f"limit: {ceiling}; {cause}){unmodeled_note}.{dsc_note}{opt_420_note} {remedy}"
            ),
            remediation=remedy,
        ))
    return issues


def _check_signal(
    s: Signal,
    limits: DisplayRangeLimits | None,
    link: LinkLimits,
    known: set[Signal],
    formats: _HdmiFormats,
    *,
    only_420: bool,
    revision: int,
    static_range: bool,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
) -> None:
    issues = _check_signal_issues(
        s, limits, link, known, formats,
        only_420=only_420, revision=revision, static_range=static_range,
        audio_hz=audio_hz, packets_per_sample=packets_per_sample,
    )
    blocking = [i.message for i in issues if i.tier in ("structural_integrity", "hardware_safety", "trial_confirmable")]
    if blocking:
        raise ValueError("\n".join(blocking))


def _reference_issues(edid: EdidData, *, draft: bool = False, repair_source: bool = False) -> list[str]:
    """Collect video reference issues across CTA and embedded CTA collections in EDID order."""
    issues: list[str] = []
    records = [r for group in collections(edid) for r in group]
    video = [video_code(v) for r in records if r.tag == 2 for v in r.payload]
    only_420 = {video_code(v) for r in records if r.tag == 7 and r.payload[0] == 14 for v in r.payload[1:]}
    if overlap := sorted(only_420.intersection(video)):
        labels = ", ".join(_vic_text(v) for v in overlap)
        issues.append(
            f"4:2:0-only video code(s) also appear as ordinary TV resolutions: {labels}. "
            "Keep each VIC in only one list."
        )
    from .modifier.cta import check_reference

    checked: set[int] = set()
    for r in records:
        p = r.payload
        if r.tag == 3 and p[:3] == b"\x03\x0c\x00":
            try:
                stereo_claims(p, video[:16])
            except ValueError as exc:
                issues.append(str(exc))
            try:
                codes = hdmi_codes(p)
            except ValueError as exc:
                issues.append(str(exc))
                continue
            if not (draft or repair_source) and len(set(codes)) != len(codes):
                dupes = sorted({c for c in codes if codes.count(c) > 1})
                issues.append(
                    f"Duplicate HDMI VIC(s) {', '.join(str(c) for c in dupes)} in HDMI VSDB. "
                    "Remove duplicate entries."
                )
            for code in codes:
                alias = HDMI_VICS.get(code)
                if alias is None:
                    if not (draft or repair_source):
                        issues.append(
                            f"Unknown HDMI VIC {code} in HDMI VSDB (defined codes are 1–4)."
                        )
                elif alias not in video:
                    issues.append(
                        f"HDMI VIC {code} needs matching {_vic_text(alias)} in a regular Video Data Block."
                    )
        if r.tag != 7:
            continue
        if p[0] == 0x0F and (not video or int.from_bytes(p[1:], "little") >> len(video)):
            mask = int.from_bytes(p[1:], "little")
            highest = mask.bit_length() - 1 if mask else -1
            issues.append(
                f"4:2:0 capability map references missing video code at slot {highest} "
                f"(past {len(video)} regular SVD(s)). Update or clear the 4:2:0 map."
            )
        if p[0] in (8, 13):
            for ref in p[1:2] if p[0] == 8 else p[1:]:
                if ref not in checked:
                    try:
                        check_reference(edid, ref)
                    except ValueError as exc:
                        issues.append(str(exc))
                    checked.add(ref)
    return issues


def _check_references(edid: EdidData, *, draft: bool = False, repair_source: bool = False) -> None:
    issues = _reference_issues(edid, draft=draft, repair_source=repair_source)
    if issues:
        raise ValueError("\n".join(issues))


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


def _record_issues(
    result: EdidData,
    *,
    draft: bool,
    repair_source: bool = False,
    compare_quirks: bool = False,
    draft_origin: bytes | None = None,
    missing_sections: tuple[int, ...] = (),
    scope: ValidationScope = "export",
) -> list[ValidationIssue]:
    """Collect all record, layout, audio, VTB, localized, and reference issues."""
    issues: list[ValidationIssue] = []

    def add(
        code: str,
        message: str,
        *,
        tier: str = "structural_integrity",
        location: str = "",
        remediation: str = "",
    ) -> None:
        issues.append(ValidationIssue(
            code=code,
            tier=tier,  # type: ignore[arg-type]
            scope=scope,
            message=message,
            location=location,
            remediation=remediation,
        ))

    if result.base.edid_version != 1 or result.base.edid_revision > 4:
        add(
            "unsupported_edid_version",
            f"Unsupported EDID version {result.base.edid_version}.{result.base.edid_revision} "
            "(expected EDID 1.0–1.4).",
            location="Base block bytes 18-19",
        )
    for ext in result.extensions:
        if ext.tag == 0x50 and (ext.error or ext.decoded is None):
            add("localized_unreadable", f"Extension {ext.index}: {ext.error or 'Unreadable LS-EXT'}",
                location=f"Extension {ext.index}")
    for msg in localized_issues(result):
        add("localized_issue", msg)
    headers = []
    previous_tiles: set[tuple[bytes, ...]] | None = None
    dtds = len(result.base.detailed_timings)
    for ext in result.extensions:
        if ext.error:
            add("extension_error", f"Extension {ext.index}: {ext.error}", location=f"Extension {ext.index}")
        if isinstance(ext.decoded, DisplayInfoBlock) and not draft and ext.decoded.parse_warnings:
            for warn in ext.decoded.parse_warnings:
                add("di_ext_warning", f"Extension {ext.index}: {warn}", location=f"Extension {ext.index}")
        if isinstance(ext.decoded, CtaBlock):
            if ext.raw[1] >= 2:
                headers.append(ext.raw[3])
            dtds += len(ext.decoded.detailed_timings)
            for r in ext.decoded.records:
                if r.error:
                    add(
                        "cta_record_error",
                        f"Extension {ext.index} at byte {r.offset}: {r.error}",
                        location=f"Extension {ext.index}, byte {r.offset}",
                    )
        elif isinstance(ext.decoded, DisplayIdBlock):
            seen: set[str] = set()
            for record in displayid_records(ext.raw):
                if issue := displayid_tag_issue(ext.raw[1], record.tag):
                    if repair_source or draft:
                        continue
                    add(
                        "displayid_tag_issue",
                        f"Extension {ext.index} at byte {record.offset}, DisplayID 0x{record.tag:02X}: {issue}",
                        location=f"Extension {ext.index}, byte {record.offset}",
                    )
                    continue
                opaque = _opaque_metadata(record.tag, record.revision or 0)
                if opaque and record.tag not in (0x12, 0x28):
                    continue
                name = _DISPLAYID_SINGLETONS.get(record.tag)
                if name:
                    if name in seen:
                        issue_msg = f"Duplicate DisplayID {name} in extension {ext.index}"
                        skip_dup = False
                        if draft and draft_origin is not None and record.tag in (0x12, 0x28):
                            if previous_tiles is None:
                                previous_tiles = {
                                    _native_tile_rows(block) for block in physical_blocks(draft_origin)[1:]
                                    if block[0] == 0x70
                                }
                            if _native_tile_rows(ext.raw) not in previous_tiles:
                                skip_dup = True
                        if not skip_dup:
                            add(
                                "displayid_duplicate_singleton",
                                issue_msg,
                                location=f"Extension {ext.index}, byte {record.offset}",
                            )
                    seen.add(name)
                if opaque:
                    continue
                try:
                    repair_tile = repair_source and record.tag in (0x12, 0x28) and record.revision == 0
                    editable_tile = repair_tile or (draft and cru_tile_record(record))
                    validate_displayid_record(record, content=not editable_tile)
                    # When compare_quirks=True, record untouched DisplayID 2.x tile zero serial so it
                    # cancels out in diff without masking malformed tile capability/grid/bezel bytes.
                    if (
                        compare_quirks
                        and repair_tile
                        and record.tag == 0x28
                        and len(record.payload) == 22
                        and tile_fields(record.payload, True).serial_number == 0
                    ):
                        add(
                            "displayid_record_error",
                            f"Extension {ext.index} at byte {record.offset}: "
                            "Tiled display serial number must be nonzero (got 0)",
                            location=f"Extension {ext.index}, byte {record.offset}",
                        )
                except ValueError as exc:
                    add(
                        "displayid_record_error",
                        f"Extension {ext.index} at byte {record.offset}: {exc}",
                        location=f"Extension {ext.index}, byte {record.offset}",
                    )
            for child in ext.decoded.nested_cta_records:
                if child.error:
                    add(
                        "nested_cta_record_error",
                        f"Extension {ext.index} at byte {child.offset}: {child.error}",
                        location=f"Extension {ext.index}, byte {child.offset}",
                    )
    if len(set(headers)) > 1:
        add(
            "conflicting_cta_headers",
            f"Conflicting CTA extension headers ({', '.join(f'0x{h:02X}' for h in sorted(set(headers)))}). "
            "Make byte 3 consistent across CTA revision 2/3 extensions.",
        )
    if headers and headers[0] & 15 > dtds:
        add(
            "cta_native_count_mismatch",
            f"CTA native count exceeds the number of detailed timings "
            f"(native DTD count {headers[0] & 15}, detailed timings {dtds}). "
            "Lower the native DTD count in CTA byte 3 or restore the missing DTD.",
        )
    if headers and not headers[0] & 64:
        audio_locs = [
            f"extension {ext.index} byte {r.offset}"
            for ext in result.extensions
            for group in record_groups(ext.raw)
            for r in group
            if requires_basic_audio(r.tag, r.payload)
        ]
        if audio_locs:
            add(
                "cta_missing_basic_audio",
                f"CTA audio record(s) at {', '.join(audio_locs)} require the Basic Audio flag (CTA byte 3 bit 6).",
                remediation="Set the Basic Audio flag in CTA extension byte 3.",
            )
    blocks = [e.raw for e in result.extensions]
    if issue := displayid_order_issue(blocks):
        add("displayid_order_issue", issue)
    groups = displayid_chains(blocks)
    ordered = 1 in groups and 2 in groups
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
            add("displayid_header_issue", issue)
    from .modifier._descriptors import validate_vtb_links
    from .modifier.cta import validate_audio_links

    try:
        validate_audio_links(result, draft=draft or (repair_source and not compare_quirks))
    except ValueError as exc:
        add("cta_audio_link_issue", str(exc))
    partial_base = (repair_source and not compare_quirks) or (draft and _edited_vtb_standards(result, draft_origin))
    try:
        validate_vtb_links(result, allow_partial_base=partial_base)
    except ValueError as exc:
        msg = str(exc)
        add("vtb_link_issue", msg, tier="structural_integrity")
    for ref_msg in _reference_issues(result, draft=draft, repair_source=repair_source and not compare_quirks):
        add("cta_reference_issue", ref_msg)
    return issues


def _check_records(
    result: EdidData, *, draft: bool, repair_source: bool = False, draft_origin: bytes | None = None,
    missing_sections: tuple[int, ...] = (),
) -> None:
    """Check the supplied records. Only an indexed file draft can have missing sections."""
    issues = _record_issues(
        result, draft=draft, repair_source=repair_source, draft_origin=draft_origin,
        missing_sections=missing_sections,
    )
    blocking = [i.message for i in issues if i.tier in ("structural_integrity", "hardware_safety")]
    if blocking:
        raise ValueError("\n".join(blocking))


_DIFFABLE_RECORD_CODES = frozenset({
    "di_ext_warning",
    "cta_native_count_mismatch",
    "cta_missing_basic_audio",
    "cta_reference_issue",
    "localized_issue",
    "vtb_link_issue",
    "cta_audio_link_issue",
})


def _is_diffable_record_issue(issue: ValidationIssue) -> bool:
    """Allow diffing only known benign factory quirks; never mask hard structural defects."""
    if issue.code == "di_ext_warning" and "EDID 1.3" in issue.message:
        return False
    if issue.code in _DIFFABLE_RECORD_CODES:
        return True
    if issue.code == "displayid_record_error" and "serial number must be nonzero" in issue.message:
        return True
    return issue.code in ("cta_record_error", "nested_cta_record_error") and "Video Format" in issue.message


def _record_diff_key(issue: ValidationIssue, doc: EdidData) -> tuple[str, str, object]:
    """Normalize extension/offset prefixes while keeping VTB and HDMI VSDB edits distinct."""
    msg = issue.message
    if (msg.startswith("Extension ") or msg.startswith("LS-EXT ")) and ": " in msg:
        msg = msg.split(": ", 1)[1]
    extra: object = None
    if issue.code == "vtb_link_issue":
        extra = tuple(vtb_sections(e.raw)[2] for e in doc.extensions if e.tag == 0x10 and e.raw[4])
    elif issue.code == "cta_reference_issue" and "HDMI VIC" in issue.message:
        extra = tuple(sorted(
            r.payload for g in collections(doc) for r in g if r.tag == 3 and r.payload[:3] == b"\x03\x0c\x00"
        ))
    return (issue.code, msg, extra)


def _check_edited_range_issues(
    s: Signal,
    old: DisplayRangeLimits,
    new: DisplayRangeLimits,
    *,
    scope: ValidationScope = "export",
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    width = _implicit.cvt_width(new)
    if width and width != _implicit.cvt_width(old) and s.width > width:
        issues.append(ValidationIssue(
            code="edited_cvt_width_conflict",
            tier="hardware_safety",
            scope=scope,
            message=(
                f"Existing timing {s.label} ({s.width} px wide) conflicts with the edited CVT active width "
                f"({width} px)."
            ),
            remediation=f"Set CVT active width to at least {s.width} px or remove {s.label}.",
        ))
    checks = (
        ("max_v_rate_hz", s.ceiling_hz, False, True),
        ("min_v_rate_hz", s.floor_hz, True, True),
        ("max_h_rate_khz", s.h_rate_khz, False, False),
        ("min_h_rate_khz", s.h_rate_khz, True, False),
        ("max_pixel_clock_mhz", s.pixel_clock_khz / 1000, False, None),
    )
    for name, value, is_min, is_v_rate in checks:
        bound = getattr(new, name)
        if not (value and bound and bound != getattr(old, name)):
            continue
        if is_v_rate is True:
            val_f = float(value)
            ok = (
                rate_within_integer_bounds(val_f, val_f, bound, float("inf"))
                if is_min
                else rate_within_integer_bounds(val_f, val_f, 0.0, bound)
            )
        elif is_v_rate is False:
            val_f = float(value)
            ok = (
                h_rate_within_integer_bounds(val_f, bound, float("inf"))
                if is_min
                else h_rate_within_integer_bounds(val_f, 0.0, bound)
            )
        else:
            ok = value >= bound if is_min else value <= bound
        if not ok:
            label, unit = _RANGE_FIELD_LABELS[name]
            issues.append(ValidationIssue(
                code=f"edited_range_{name}_conflict",
                tier="hardware_safety",
                scope=scope,
                message=(
                    f"Existing timing {s.label} ({value:.3f} {unit}) conflicts with the edited display range "
                    f"({label}: {bound:g} {unit})."
                ),
                remediation=f"Adjust {label} to cover {value:.3f} {unit} or remove {s.label}.",
            ))
    return issues


def _check_edited_range(s: Signal, old: DisplayRangeLimits, new: DisplayRangeLimits) -> None:
    issues = _check_edited_range_issues(s, old, new)
    blocking = [i.message for i in issues if i.tier in ("structural_integrity", "hardware_safety")]
    if blocking:
        raise ValueError("\n".join(blocking))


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
    visible: Iterable[tuple[Mode, Signal]],
    limits: LinkLimits,
    inferred: set[Signal],
    formats: _HdmiFormats,
    *,
    audio_hz: int = 48_000,
    packets_per_sample: int | Fraction = 4,
) -> set[tuple[Signal, bool]]:
    """Identify over-budget Linux modes by signal and transport, independent of their carrier."""
    claims = {(s, mode.source.endswith("4:2:0 only")) for mode, s in visible}
    claims.update((s, False) for s in inferred)
    return {
        (_wire_signal(signal), half)
        for signal, half in claims
        if not _fits_link(
            signal, limits, formats, only_420=half, audio_hz=audio_hz, packets_per_sample=packets_per_sample,
        )
    }


def _old_bpc_supports(before: EdidData, new_bpc_code: int) -> bool:
    """D3.17: when EDID 1.4 byte 20 depth is undefined (0), defer to original CTA/DisplayID deep color."""
    target_bpc = _DIGITAL_BPC_MAP.get(new_bpc_code, 0)
    if target_bpc <= 8:
        return True
    for ext in before.extensions:
        block = ext.decoded
        if isinstance(block, CtaBlock):
            hdmi = block.hdmi_vsdb
            if hdmi and (
                (target_bpc <= 10 and hdmi.dc_30bit)
                or (target_bpc <= 12 and hdmi.dc_36bit)
                or (target_bpc <= 16 and hdmi.dc_48bit)
            ):
                return True
        elif isinstance(block, DisplayIdBlock):
            for iface in block.interfaces:
                depths = (*iface.rgb, *iface.ycbcr444, *iface.ycbcr422, *iface.ycbcr420)
                if any(d >= target_bpc for d in depths):
                    return True
    return False


def _changed_link_fields(old: LinkLimits, new: LinkLimits, dsc_mask: int) -> list[str]:
    changed: list[str] = []
    if old.tmds_mhz != new.tmds_mhz:
        changed.append(f"TMDS clock {old.tmds_mhz} → {new.tmds_mhz} MHz")
    if old.forum_mhz != new.forum_mhz:
        changed.append(f"HDMI Forum TMDS char rate {old.forum_mhz} → {new.forum_mhz} MHz")
    if old.frl != new.frl:
        changed.append(f"FRL {_frl_text(old.frl)} → {_frl_text(new.frl)}")
    if old.scdc != new.scdc:
        changed.append(f"SCDC {old.scdc} → {new.scdc}")
    if old.dsc_frl != new.dsc_frl:
        changed.append(f"DSC FRL {_frl_text(old.dsc_frl)} → {_frl_text(new.dsc_frl)}")
    if old.dsc_slices != new.dsc_slices:
        changed.append(f"DSC slices {old.dsc_slices} → {new.dsc_slices}")
    if old.dsc_mhz != new.dsc_mhz:
        changed.append(f"DSC slice clock {old.dsc_mhz} → {new.dsc_mhz} MHz")
    if old.dsc_kib != new.dsc_kib:
        old_kib = f"{old.dsc_kib} KiB" if old.dsc_kib is not None else "omitted"
        new_kib = f"{new.dsc_kib} KiB" if new.dsc_kib is not None else "omitted"
        changed.append(f"DSC chunk limit {old_kib} → {new_kib}")
    if (old.dsc_flags & dsc_mask) != (new.dsc_flags & dsc_mask):
        changed.append(
            f"DSC flags 0x{old.dsc_flags & dsc_mask:02X} → 0x{new.dsc_flags & dsc_mask:02X}"
        )
    if old.dsc_ycbcr != new.dsc_ycbcr:
        changed.append(f"CTA YCbCr 4:2:2+4:4:4 {old.dsc_ycbcr} → {new.dsc_ycbcr}")
    return changed


def _check_modes_issues(
    before: EdidData,
    after: EdidData,
    old: Inventory,
    new: Inventory,
    *,
    activation: bool,
) -> list[ValidationIssue]:
    scope: ValidationScope = "activation" if activation else "export"
    issues: list[ValidationIssue] = []

    def add(
        code: str,
        message: str,
        *,
        tier: str = "hardware_safety",
        location: str = "",
        remediation: str = "",
        confirmable: bool = False,
    ) -> None:
        issues.append(ValidationIssue(
            code=code,
            tier=tier,  # type: ignore[arg-type]
            scope=scope,
            message=message,
            location=location,
            remediation=remediation,
            confirmable_for_trial=confirmable,
        ))

    known = {s for m in old.supported() for s in m.signals()}
    old_audio_hz, old_pps = _frl.audio_stream_for_edid(before)
    new_audio_hz, new_pps = _frl.audio_stream_for_edid(after)
    old_link: LinkLimits | None = None
    new_link: LinkLimits | None = None
    try:
        old_link = link_limits(before)
    except ValueError as exc:
        add("invalid_original_link_limits", str(exc), tier="structural_integrity")
    try:
        new_link = link_limits(after)
    except ValueError as exc:
        add("invalid_link_limits", str(exc), tier="structural_integrity")
    old_range = before.base.display_range_limits
    new_range = after.base.display_range_limits
    old_raw_ranges = range_records(before)
    new_raw_ranges = range_records(after)
    old_raw_range = old_raw_ranges[0] if len(old_raw_ranges) == 1 else None
    new_raw_range = new_raw_ranges[0] if len(new_raw_ranges) == 1 else None
    original_info, final_info = (
        tuple(ext.raw for ext in doc.extensions if ext.tag == 0x40) for doc in (before, after)
    )
    if activation and original_info != final_info:
        di_locs = [f"extension {e.index}" for e in after.extensions if e.tag == 0x40]
        add(
            "di_ext_changed",
            f"Display information (DI-EXT at {', '.join(di_locs) or 'extension'}) differs from the original display.",
            remediation="Restore the original DI-EXT extension bytes.",
        )
    if original_info != final_info:
        old_zero, new_zero = (
            Counter((raw[2], raw[8]) for raw in items if digital_zero_crossover(raw))
            for items in (original_info, final_info)
        )
        if new_zero - old_zero:
            add("di_ext_digital_zero_crossover", DIGITAL_ZERO_CROSSOVER)
    original_dpvl, final_dpvl = (
        tuple(ext.raw for ext in doc.extensions if ext.tag == 0x60) for doc in (before, after)
    )
    if original_dpvl != final_dpvl and (activation or Counter(final_dpvl) - Counter(original_dpvl)):
        dpvl_locs = [f"extension {e.index}" for e in after.extensions if e.tag == 0x60]
        add(
            "dpvl_ext_changed",
            f"DPVL-EXT packet capabilities ({', '.join(dpvl_locs) or 'extension'}) differ from the original display.",
            remediation="Restore the original DPVL-EXT extension bytes.",
        )
    original_spans = timing_ranges(before)
    final_spans = timing_ranges(after)
    static_original_spans = [r for r in original_spans if r.min_h_khz is not None]
    issues.extend(declaration_report_issues(before, after, activation=activation, scope=scope))
    if Counter(new.reserved_stereo.values()) - Counter(old.reserved_stereo.values()):
        bad_stereo = [m for m in new.reserved_stereo if new.reserved_stereo[m] not in old.reserved_stereo.values()]
        labels = ", ".join(f"{m.signal.label} (block {m.block})" for m in bad_stereo) or "unknown timing"
        add(
            "reserved_displayid_stereo",
            f"Reserved DisplayID timing stereo code (3) used by: {labels}.",
            remediation="Set the stereo code to 0 (mono) or a defined stereo value (1 or 2).",
        )
    if (
        Counter(new.invalid_lists.values()) - Counter(old.invalid_lists.values())
        or Counter(new.misplaced.values()) - Counter(old.misplaced.values())
    ):
        locs = [
            f"{m.signal.label} (block {m.block}, {m.source})"
            for m in new.misplaced
            if new.misplaced[m] not in old.misplaced.values()
        ]
        detail = f": {', '.join(locs)}" if locs else ""
        add(
            "unsupported_carrier_layout",
            f"Cannot change a timing in an unsupported carrier layout{detail}.",
            remediation="Move the timing into a valid DTD, CTA, or DisplayID descriptor.",
        )
    unsupported = _unmatched_adaptive(after, new)
    if unsupported and (added := unsupported - _unmatched_adaptive(before, old)):
        for maximum, _ in sorted(added):
            add(
                "displayid_adaptive_sync_missing_rb3",
                f"DisplayID Adaptive-Sync maximum {maximum} Hz requires an exact CVT-RB3 timing at {maximum} Hz "
                "(DisplayID 2.1a §4.9).",
                remediation=f"Add a CVT-RB3 timing at {maximum} Hz or lower Adaptive-Sync max Hz.",
            )
    issues.extend(_check_range_issues(old_range, new_range, scope=scope))
    if (old.modes and not new.modes) or (known and not any(new.supported())):
        add(
            "all_modes_removed",
            "The candidate removes every advertised mode.",
            remediation="Retain at least one valid video timing.",
        )
    if all(e.base.edid_revision >= 4 and e.base.raw[20] & 128 for e in (before, after)):
        old_bpc, new_bpc = (e.base.raw[20] >> 4 & 7 for e in (before, after))
        old_depth = _DIGITAL_BPC_MAP.get(old_bpc, 0)
        new_depth = _DIGITAL_BPC_MAP.get(new_bpc, 0)
        if new_bpc != 7:
            # D3.17: when old_bpc == 0 (undefined), allow deferring to CTA Deep Color / DisplayID interface depths.
            if old_bpc == 0 and new_bpc > 2 and _old_bpc_supports(before, new_bpc):
                add(
                    "digital_bpc_from_extension",
                    f"Base block color depth changed from undefined (0) to {new_depth}-bit, "
                    "backed by CTA Deep Color or DisplayID interface capabilities.",
                    tier="advisory",
                )
            elif new_bpc > (2 if old_bpc in (0, 7) else old_bpc):
                eff_old = 8 if old_bpc in (0, 7) else old_depth
                add(
                    "digital_color_depth_exceeded",
                    f"Digital color depth ({new_depth}-bit) exceeds the original display capability "
                    f"({eff_old}-bit; base byte 20 depth code {old_bpc} → {new_bpc}).",
                    remediation=f"Lower base color depth to {eff_old}-bit or less.",
                )

    if old_link is None or new_link is None:
        return issues

    listed = _advertised(before, old)
    old_full = _advertised(before, old, full_only=True)
    restricted = _restricted_clocks(old, old_full) if activation else {}
    signals: dict[tuple[Signal, bool], bool] = {}
    optional_420_signals: set[Signal] = set()
    added_aliases: list[Signal] = []
    prior: set[Signal] = set()
    inferred: set[Signal] = set()
    inferred_additions: set[Signal] = set()
    newly_visible: set[Signal] = set()
    prior_half = {m.code for m in old.supported() if m.source.endswith("4:2:0 only")}
    for mode in new.modes:
        half = mode.source.endswith("4:2:0 only")
        if mode.ycbcr420 and not half:
            optional_420_signals.update(mode.signals())
        if (
            half and new_link.hdmi and mode not in new.misplaced and mode.code not in prior_half
            and not _hdmi_420_timing(mode.signal)
        ):
            # D3.16: 4:2:0-only below 590 MHz is a spec_profile authoring warning (cable/AVR margin).
            reason = "interlaced" if mode.signal.interlaced else f"{float(mode.signal.pixel_clock_khz) / 1000:.3f} MHz"
            add(
                "hdmi_420_only_below_590mhz",
                f"HDMI 4:2:0-only {_vic_text(mode.code or 0)} uses a {reason} timing "
                "(editor profile normally requires progressive >= 590 MHz). "
                "Move to a regular Video Data Block if 4:2:0-only is unintended.",
                tier="spec_profile",
                remediation="Move this VIC to a regular Video Data Block or verify sink 4:2:0 support.",
            )
        rates = listed if half else old_full
        for claim in mode.signals():
            if mode in new.reserved_stereo or mode in new.misplaced:
                signals.setdefault((claim, half), True)
                continue
            if (
                activation and mode.requested_vblank_us is not None and mode.requested_vblank_us < 460
                and _wire_signal(claim) not in rates
            ):
                add(
                    "type_x_alternate_blanking_unverified",
                    f"Timing {claim.label} uses alternate Type X blanking "
                    f"({mode.requested_vblank_us} µs reduced blanking base instead of the standard 460 µs) "
                    "without a matching signal in the original display.",
                    remediation="Select the standard 460 µs Type X blanking base or lower refresh rate.",
                )
            signals[claim, half] = _listed(claim, rates) or (
                not half and mode.source == "DTD" and _listed_vic_dtd_partner(before, old, claim)
            )

    def check_extension_limits(signal: Signal) -> None:
        if original_info:
            check_displayinfo_timing(signal, before)
        if final_info and final_info != original_info:
            check_displayinfo_timing(signal, after)
        check_displayid_timing(signal, static_original_spans)
        if final_spans != original_spans:
            static_final = [r for r in final_spans if r.min_h_khz is not None]
            check_displayid_timing(signal, static_final)

    def outside_range(signal: Signal) -> bool:
        try:
            check_extension_limits(signal)
        except ValueError:
            return True
        return False

    scan_limits = new_range or old_range
    extra_limits = outside_range if activation and (original_info or static_original_spans or final_spans) else None
    try:
        old_visible = list(drm_mode_projections(before, old, scan_limits=scan_limits, outside_range=extra_limits))
        new_visible = list(drm_mode_projections(after, new, scan_limits=scan_limits, outside_range=extra_limits))
    except ValueError as exc:
        issues.append(ValidationIssue(
            code="drm_mode_projection_error",
            tier="structural_integrity",
            scope=scope,
            message=str(exc),
        ))
        return issues
    old_wires: set[Signal] = {_wire_signal(s) for _, s in old_visible} if activation else set()
    retained = {(s, m.source.endswith("4:2:0 only")) for m, s in old_visible if s != m.signal}
    for mode, alias in new_visible:
        if alias == mode.signal:
            continue
        half = mode.source.endswith("4:2:0 only")
        retained_alias = (alias, False) in retained or (alias, half) in retained
        if not retained_alias and mode.source == "DTD" and _retained_vic_partner(before, old, mode.signal, alias):
            old_wires.add(_wire_signal(alias))
            retained_alias = True
        existing = retained_alias or _listed(alias, listed if half else old_full)
        signals.setdefault((alias, half), existing)
        if not existing:
            added_aliases.append(alias)
    if activation:
        newly_visible = {s for _, s in new_visible if _wire_signal(s) not in old_wires}
        prior, inferred, inferred_additions, range_issues = _check_range_claims_issues(
            before, after, old, new, listed,
            added_aliases=added_aliases,
            new_projection=bool(newly_visible),
            recheck_inferred=old_link != new_link or original_spans != final_spans,
            scope=scope,
            export_only=False,
        )
        issues.extend(range_issues)
        if prior:
            old_wires.update(_wire_signal(s) for s in prior)
            newly_visible = {s for s in newly_visible if _wire_signal(s) not in old_wires}
        for signal in _ordered_inferred(inferred):
            if _wire_signal(signal) not in old_wires:
                newly_visible.add(signal)
            signals.setdefault((signal, False), signal in prior or _listed(signal, old_full))
    else:
        # D3.14: surface non-blocking export warnings for discrete EDID 1.4 / DisplayID 2.x-only additions.
        _, _, _, export_range_issues = _check_range_claims_issues(
            before, after, old, new, listed,
            added_aliases=added_aliases,
            new_projection=False,
            recheck_inferred=False,
            scope=scope,
            export_only=True,
        )
        for ri in export_range_issues:
            if ri.code in ("discrete_edid14_addition", "displayid_2x_only_range_addition"):
                issues.append(ri)

    old_routes = tuple(_hdmi_routes(before, old)) if old_link.hdmi or old_link.vrr_min else ()
    formats = _hdmi_formats(old_routes)
    old_paths = _hdmi_transport_signals(
        old_routes, old_link, formats, audio_hz=old_audio_hz, packets_per_sample=old_pps,
    )
    new_paths = _hdmi_transport_signals(
        _hdmi_routes(after, new), new_link, formats, audio_hz=new_audio_hz, packets_per_sample=new_pps,
    )
    old_extra, new_extra = prior, inferred
    if activation and new_link.vrr_min and not new_link.vrr_max:
        old_extra = prior | {s for s, _ in retained}
        new_extra = inferred | {s for m, s in new_visible if s != m.signal}
    if new_link.vrr_min and not new_link.vrr_max:
        old_extra = old_extra | hdmi_vrr_unmodeled(before, old, old_link)
        new_extra = new_extra | hdmi_vrr_unmodeled(after, new, new_link)
    issues.extend(_check_link_issues(
        old_link, new_link,
        old_paths if old_link.vrr_min else (),
        new_paths if new_link.vrr_min else (),
        old_extra, new_extra,
        scope=scope,
    ))
    if new_link.hdmi:
        mandatory, packed = _hdmi_stereo(after, new, new_visible)
        if mandatory or packed:
            earlier, previous_packed = _hdmi_stereo(before, old, old_visible)
            if activation and (added_3d := mandatory - earlier):
                for sig in sorted(added_3d, key=lambda x: x.label):
                    add(
                        "hdmi_mandatory_3d_unsupported",
                        f"Original display does not advertise mandatory HDMI 3D for {sig.label}.",
                        remediation="Remove the 3D Present flag or restore original timing set.",
                    )
            for signal in packed:
                doubled = replace(signal, pixel_clock_khz=signal.pixel_clock_khz * 2)
                if not _fits_link(
                    doubled, new_link, frozenset(), audio_hz=new_audio_hz, packets_per_sample=new_pps,
                ) and (
                    signal not in previous_packed
                    or _fits_link(doubled, old_link, frozenset(), audio_hz=old_audio_hz, packets_per_sample=old_pps)
                    or _clock_limits(doubled, new_link, False)[1] < _clock_limits(doubled, old_link, False)[1]
                ):
                    ceiling = _link_ceiling_summary(doubled, new_link, False)
                    add(
                        "hdmi_3d_frame_packing_budget",
                        f"HDMI 3D frame packing for {signal.label} (doubled clock "
                        f"{float(doubled.pixel_clock_khz) / 1000:.3f} MHz) exceeds the edited HDMI link budget "
                        f"({ceiling}).",
                        remediation="Raise the HDMI TMDS/FRL limit or disable 3D Present / frame packing.",
                    )

    old_usable = {_wire_signal(s) for s in old_paths}
    new_usable = {_wire_signal(s) for s in new_paths}

    def loses_transport(signal: Signal, half: bool) -> bool:
        reduced = _clock_limits(signal, new_link, half)[1] < _clock_limits(signal, old_link, half)[1]
        lost_422 = not half and old_link.dsc_ycbcr and not new_link.dsc_ycbcr
        if not (reduced or lost_422) or _can_retain_dsc(
            signal, new_link, only_420=half, audio_hz=new_audio_hz, packets_per_sample=new_pps,
        ):
            return False
        wire = _wire_signal(signal)
        if not half and wire in old_usable and wire in new_usable:
            return _can_retain_dsc(
                signal, old_link, only_420=False, audio_hz=old_audio_hz, packets_per_sample=old_pps,
            )
        return reduced

    for (signal, half), existing in signals.items():
        if not existing and not half and _only_420(signal, restricted):
            add(
                "original_420_only_promoted",
                f"Original display advertises {signal.label} only in 4:2:0, not full-rate RGB/4:4:4.",
                remediation="Keep this timing in the 4:2:0-only Video Data Block.",
            )
        if not existing or signal in newly_visible:
            try:
                check_extension_limits(signal)
            except ValueError as exc:
                add("extension_timing_limit", str(exc))
        elif final_spans != original_spans:
            try:
                static_final = [r for r in final_spans if r.min_h_khz is not None]
                check_displayid_timing(signal, static_final, previous=static_original_spans)
            except ValueError as exc:
                add("extension_timing_limit", str(exc))
        if not existing:
            is_inf = signal in inferred_additions
            issues.extend(_check_signal_issues(
                signal, old_range, old_link, known, formats,
                only_420=half, revision=before.base.edid_revision, static_range=bool(static_original_spans),
                audio_hz=old_audio_hz, packets_per_sample=old_pps, raw_range=old_raw_range,
                is_inferred=is_inf, optional_420=signal in optional_420_signals, scope=scope,
            ))
            if (
                old_link != new_link
                or old_range != new_range
                or (old_audio_hz, old_pps) != (new_audio_hz, new_pps)
            ):
                issues.extend(_check_signal_issues(
                    signal, new_range or old_range, new_link, known, formats,
                    only_420=half, revision=after.base.edid_revision, static_range=bool(static_original_spans),
                    audio_hz=new_audio_hz, packets_per_sample=new_pps, raw_range=new_raw_range or old_raw_range,
                    is_inferred=is_inf, optional_420=signal in optional_420_signals, scope=scope,
                ))
            continue
        if signal in newly_visible and old_range:
            try:
                _check_declared_range(signal, old_range, known, before.base.edid_revision, raw_range=old_raw_range)
            except ValueError as exc:
                add("newly_visible_outside_range", str(exc))
        if old_range and new_range and old_range != new_range:
            issues.extend(_check_edited_range_issues(signal, old_range, new_range, scope=scope))
        if not (old_link.hdmi or old_link.forum_present):
            continue
        if not new_link.hdmi and (old_link.hdmi or not new_link.forum_present):
            if signal.pixel_clock_khz > 165_000:
                add(
                    "missing_hdmi_vsdb_for_timing",
                    f"Existing timing {signal.label} ({float(signal.pixel_clock_khz) / 1000:.3f} MHz) "
                    "requires HDMI capability information (above 165 MHz single-link DVI limit).",
                    remediation="Restore the HDMI VSDB or remove timings above 165 MHz.",
                )
            continue
        if _fits_link(
            signal, new_link, formats, only_420=half, audio_hz=new_audio_hz, packets_per_sample=new_pps,
        ):
            continue
        # D3.11: evaluate DSC retention directly instead of strict equality checks.
        dsc_mask = 0xC8 if half else 0x88
        old_fits = _fits_link(
            signal, old_link, formats, only_420=half, audio_hz=old_audio_hz, packets_per_sample=old_pps,
        )
        old_dsc_ok, _ = _dsc_retention_check(
            signal, old_link, only_420=half, audio_hz=old_audio_hz, packets_per_sample=old_pps,
        )
        new_dsc_ok, new_dsc_reason = _dsc_retention_check(
            signal, new_link, only_420=half, audio_hz=new_audio_hz, packets_per_sample=new_pps,
        )
        if old_dsc_ok and new_dsc_ok:
            continue
        changed_fields = _changed_link_fields(old_link, new_link, dsc_mask)
        dsc_field_changed = any(
            getattr(old_link, attr) != getattr(new_link, attr)
            for attr in ("dsc_frl", "dsc_slices", "dsc_mhz", "dsc_kib")
        ) or (old_link.dsc_flags & dsc_mask != new_link.dsc_flags & dsc_mask)
        if (
            old_fits
            or (old_link.scdc and not new_link.scdc)
            or loses_transport(signal, half)
            or (old_dsc_ok and not new_dsc_ok)
            or (dsc_field_changed and not new_dsc_ok)
        ):
            ceiling = _link_ceiling_summary(signal, new_link, half)
            changes_text = f" Changed: {', '.join(changed_fields)}." if changed_fields else ""
            if _can_train_frl(new_link) and signal.h_total:
                frl_cause, frl_remedy = _format_frl_failure(
                    signal, new_link, half, audio_hz=new_audio_hz, packets_per_sample=new_pps,
                )
            else:
                frl_cause = f"limit {ceiling}"
                frl_remedy = "Restore the previous HDMI/DSC limit or remove the conflicting timing."
            add(
                "existing_timing_link_conflict",
                f"Existing timing {signal.label} ({float(signal.pixel_clock_khz) / 1000:.3f} MHz) conflicts with "
                f"the edited HDMI link budget (limit: {ceiling}; {frl_cause}; DSC check: {new_dsc_reason})."
                f"{changes_text}",
                remediation=frl_remedy,
            )

    if old_link.hdmi and new_link.hdmi:
        lost = old_usable - new_usable
        if lost:
            for mode in new.supported():
                for signal in mode.signals():
                    if _wire_signal(signal) in lost:
                        add(
                            "existing_timing_lost_transport",
                            f"Existing timing {signal.label} ({float(signal.pixel_clock_khz) / 1000:.3f} MHz) "
                            "loses its last usable HDMI transport (check 4:2:0 map, FRL, SCDC, and DSC settings).",
                            remediation="Restore 4:2:0 mapping, FRL/SCDC, or DSC support for this timing.",
                        )

    if activation and (new_link.hdmi or new_link.forum_present):
        exposed = _drm_link_excess(
            new_visible, new_link, inferred, formats, audio_hz=new_audio_hz, packets_per_sample=new_pps,
        )
        if exposed:
            previous = _drm_link_excess(
                old_visible, new_link, prior, formats, audio_hz=old_audio_hz, packets_per_sample=old_pps,
            )
            for signal, half in sorted(exposed - previous, key=lambda item: item[0].label):
                if half and (signal, False) in previous:
                    continue
                ceiling = _link_ceiling_summary(signal, new_link, half)
                cause, remedy = (
                    _format_frl_failure(signal, new_link, half, audio_hz=new_audio_hz, packets_per_sample=new_pps)
                    if _can_train_frl(new_link) and signal.h_total
                    else (f"limit {ceiling}", "Restore a hiding DTD/timing or raise the HDMI link limit.")
                )
                dsc_fits, dsc_detail = _dsc_retention_check(
                    signal, new_link, only_420=half, audio_hz=new_audio_hz, packets_per_sample=new_pps,
                )
                if dsc_fits:
                    if not any(i.code == "hdmi_requires_dsc_1p2" and signal.label in i.message for i in issues):
                        add(
                            "hdmi_requires_dsc_1p2",
                            f"New Linux timing {signal.label} ({float(signal.pixel_clock_khz) / 1000:.3f} MHz) "
                            f"exceeds the uncompressed HDMI link budget (tested as uncompressed 8-bit "
                            f"{'4:2:0' if half else 'RGB/4:4:4'}, no DSC assumed; {ceiling}; {cause}). "
                            f"Requires DSC 1.2 — {dsc_detail}. Supervised timed trial confirmation is required.",
                            tier="trial_confirmable",
                            confirmable=True,
                            remediation=f"Confirm supervised trial override to test with DSC 1.2, or: {remedy}",
                        )
                    continue
                add(
                    "new_linux_timing_link_exceeded",
                    f"New Linux timing {signal.label} ({float(signal.pixel_clock_khz) / 1000:.3f} MHz) exceeds the "
                    f"uncompressed HDMI link budget (tested as uncompressed 8-bit {'4:2:0' if half else 'RGB/4:4:4'}, "
                    f"no DSC assumed; {ceiling}; {cause}). {remedy}",
                    remediation=remedy,
                )
            if old_link.hdmi and new_link.hdmi:
                missing = _drm_unusable_vics(new_visible, new_link, _drm_420_routes(after, new), formats)
                if missing:
                    routes = _drm_420_routes(before, old)
                    if added_vics := missing - _drm_unusable_vics(old_visible, old_link, routes, formats):
                        for vic in sorted(added_vics):
                            reason = "loses the only" if vic in routes else "has no"
                            add(
                                "linux_vic_no_transport",
                                f"Linux {reason} usable HDMI transport for {_vic_text(vic)}. "
                                "Restore its 4:2:0 capability-map entry, raise FRL/TMDS limits, or remove the VIC.",
                                remediation="Restore the 4:2:0 map entry or raise HDMI link capacity.",
                            )
    return issues


def _check_modes(before: EdidData, after: EdidData, old: Inventory, new: Inventory, *, activation: bool) -> None:
    issues = _check_modes_issues(before, after, old, new, activation=activation)
    blocking = [i.message for i in issues if i.tier in ("structural_integrity", "hardware_safety", "trial_confirmable")]
    if blocking:
        raise ValueError("\n".join(blocking))


def _format_report(
    report: ValidationReport,
    *,
    allow_trial_overrides: bool = False,
    allow_experimental: bool = False,
) -> str:
    if allow_experimental:
        active = report.hard_blocking
    elif allow_trial_overrides:
        active = report.blocking
    else:
        active = (*report.blocking, *report.trial_confirmable)
    return "\n".join(dict.fromkeys(issue.message for issue in active))


def _drm_issue_key(message: str) -> str:
    """Strip physical block/byte prefix so harmless descriptor moves cancel out."""
    if message.startswith("Block ") and ": " in message:
        return message.split(": ", 1)[1]
    return message


def validate_draft_report(candidate: bytes, *, edited_from: bytes | None = None) -> ValidationReport:
    """Validate an offline draft and return all collected issues."""
    issues: list[ValidationIssue] = []
    if not candidate:
        return ValidationReport(
            scope="draft",
            issues=(ValidationIssue("empty_edid", "structural_integrity", "draft", "EDID payload is empty"),),
        )
    if len(candidate) % 128:
        return ValidationReport(
            scope="draft",
            issues=(ValidationIssue(
                "invalid_length",
                "structural_integrity",
                "draft",
                f"EDID length must be a multiple of 128 bytes, got {len(candidate)}",
            ),),
        )
    for err in framing_errors(candidate):
        issues.append(ValidationIssue("framing_error", "structural_integrity", "draft", err))
    if issues:
        return ValidationReport(scope="draft", issues=tuple(issues))
    doc = parse_edid(candidate)
    issues.extend(_record_issues(doc, draft=True, draft_origin=edited_from, scope="draft"))
    for offset in range(54, 126, 18):
        if candidate[offset:offset + 2] != bytes(2):
            try:
                detailed_signal(candidate[offset:offset + 18], base=doc.base.raw)
            except ValueError as exc:
                issues.append(ValidationIssue(
                    "invalid_detailed_timing", "structural_integrity", "draft",
                    f"Base block byte {offset}: {exc}", location=f"Base block byte {offset}",
                ))
    for ext in doc.extensions:
        if ext.tag in (2, 0x10):
            try:
                rows = cta_descriptors(ext.raw) if ext.tag == 2 else vtb_sections(ext.raw)[0]
            except ValueError as exc:
                issues.append(ValidationIssue(
                    "invalid_descriptor_section", "structural_integrity", "draft",
                    f"Extension {ext.index}: {exc}", location=f"Extension {ext.index}",
                ))
                continue
            for slot, row in enumerate(rows):
                if row[:2] != bytes(2):
                    try:
                        detailed_signal(row)
                    except ValueError as exc:
                        issues.append(ValidationIssue(
                            "invalid_detailed_timing", "structural_integrity", "draft",
                            f"Extension {ext.index}, DTD {slot}: {exc}", location=f"Extension {ext.index}",
                        ))
        elif isinstance(ext.decoded, DisplayIdBlock):
            for record in ext.decoded.data_blocks:
                if record.tag in (3, 4, 0x13, 0x22):
                    try:
                        tuple(displayid_signals(record.tag, record.revision, record.payload))
                    except ValueError as exc:
                        issues.append(ValidationIssue(
                            "invalid_displayid_timing", "structural_integrity", "draft",
                            f"Extension {ext.index} byte {record.offset}: {exc}",
                            location=f"Extension {ext.index}, byte {record.offset}",
                        ))
    return ValidationReport(scope="draft", issues=tuple(issues))


def validate_draft(candidate: bytes, *, edited_from: bytes | None = None) -> None:
    """Permit an explicitly offline design, checking wire integrity and references.

    A draft may target a different display or describe hypothetical capabilities.
    It does not prove the display has those capabilities. Activation always uses
    validate_candidate with an independently read original. Supply edited_from
    only for reviewed edits. Plain captures and repairs must reject duplicate tiles.
    """
    report = validate_draft_report(candidate, edited_from=edited_from)
    if not report.ok:
        raise ValidationError(_format_report(report, allow_trial_overrides=False), report=report)


def _check_draft_document(
    document: EdidData, *, edited_from: bytes | None = None, missing_sections: tuple[int, ...] = (),
) -> None:
    """Check a parsed draft after the caller has verified the supplied blocks' framing."""
    _check_records(document, draft=True, draft_origin=edited_from, missing_sections=missing_sections)
    candidate = document.raw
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


def _comparison_report(
    original: bytes,
    candidate: bytes,
    *,
    activation: bool = False,
) -> tuple[EdidData | None, EdidData | None, Inventory | None, Inventory | None, list[ValidationIssue]]:
    scope: ValidationScope = "activation" if activation else "export"
    issues: list[ValidationIssue] = []

    for role, data in (("original", original), ("candidate", candidate)):
        if not data:
            issues.append(ValidationIssue("empty_edid", "structural_integrity", scope, f"{role} EDID payload is empty"))
        elif len(data) % 128:
            issues.append(ValidationIssue(
                "invalid_length",
                "structural_integrity",
                scope,
                f"{role} EDID length must be a multiple of 128 bytes, got {len(data)}",
            ))
        else:
            for err in framing_errors(data):
                issues.append(ValidationIssue("framing_error", "structural_integrity", scope, err))
    if issues:
        return None, None, None, None, issues

    # D3.3: read `before` with repair_source=True even during activation (framing still enforced),
    # and diff record issues so untouched factory quirks never block unrelated edits.
    before = parse_edid(original)
    after = parse_edid(candidate)
    old_rec_issues = _record_issues(before, draft=False, repair_source=True, compare_quirks=True, scope=scope)
    new_rec_issues = _record_issues(after, draft=False, repair_source=False, scope=scope)
    old_rec_counts = Counter(
        _record_diff_key(i, before) for i in old_rec_issues if _is_diffable_record_issue(i)
    )
    emitted_rec: Counter[tuple[str, str, object]] = Counter()
    seen_non_diffable: set[tuple[str, str, object]] = set()
    for rec_issue in new_rec_issues:
        key = _record_diff_key(rec_issue, after)
        if _is_diffable_record_issue(rec_issue) and emitted_rec[key] < old_rec_counts.get(key, 0):
            emitted_rec[key] += 1
            if rec_issue.tier in ("structural_integrity", "hardware_safety"):
                issues.append(replace(rec_issue, tier="advisory"))
            else:
                issues.append(rec_issue)
        else:
            if not _is_diffable_record_issue(rec_issue):
                seen_non_diffable.add(key)
            issues.append(rec_issue)
    for old_issue in old_rec_issues:
        if not _is_diffable_record_issue(old_issue):
            key = _record_diff_key(old_issue, before)
            if key not in seen_non_diffable:
                seen_non_diffable.add(key)
                issues.append(old_issue)

    if (
        _tile_wires(before, revision_zero=False) - _tile_wires(after, revision_zero=False)
        and _tile_wires(after, revision_zero=True) - _tile_wires(before, revision_zero=True)
    ):
        issues.append(ValidationIssue(
            code="tile_header_rewrite",
            tier="structural_integrity",
            scope=scope,
            message="Rewriting a tile with an unknown header requires an offline draft.",
            remediation="Keep the original tile topology header bytes intact.",
        ))
    inherited, prior_tiles = _legacy_displayid_issues(before)
    legacy_after, tiles = _legacy_displayid_issues(after)
    added_legacy = legacy_after - inherited
    for identity, (count, faults) in tiles.items():
        if identity in prior_tiles:
            prior_count, previous = prior_tiles[identity]
            incoming = max(0, count - prior_count)
            for fault, delta in (faults - previous).items():
                if delta > incoming:
                    added_legacy[fault] += delta - incoming
    for issue_msg, _ in added_legacy:
        issues.append(ValidationIssue(
            code="legacy_displayid_issue",
            tier="structural_integrity",
            scope=scope,
            message=f"DisplayID 1.x: {issue_msg}",
        ))
    old, new = inventory(before), inventory(after)
    if new.unresolved:
        for err in new.unresolved:
            issues.append(ValidationIssue("unresolved_candidate_timing", "structural_integrity", scope, err))
        return before, after, old, new, issues
    issues.extend(_check_modes_issues(before, after, old, new, activation=activation))
    return before, after, old, new, issues


def _comparison(
    original: bytes, candidate: bytes, *, activation: bool = False,
) -> tuple[EdidData, EdidData, Inventory, Inventory]:
    before, after, old, new, issues = _comparison_report(original, candidate, activation=activation)
    scope: ValidationScope = "activation" if activation else "export"
    report = ValidationReport(scope=scope, issues=tuple(issues))
    if not report.ok:
        raise ValidationError(_format_report(report, allow_trial_overrides=False), report=report)
    assert before is not None and after is not None and old is not None and new is not None
    return before, after, old, new


def validate_export_report(
    original: bytes,
    candidate: bytes,
    *,
    allow_trial_overrides: bool = False,
    allow_experimental: bool = False,
) -> ValidationReport:
    """Validate the candidate as an exported file and return all collected issues."""
    del allow_trial_overrides, allow_experimental  # Export keeps all tiers separate on the report.
    _, _, _, _, issues = _comparison_report(original, candidate, activation=False)
    return ValidationReport(scope="export", issues=tuple(issues))


def validate_export(
    original: bytes,
    candidate: bytes,
    *,
    allow_trial_overrides: bool = False,
    allow_experimental: bool = False,
) -> None:
    """Validate the candidate as a file, allowing explicit offline identity edits."""
    report = validate_export_report(
        original,
        candidate,
        allow_trial_overrides=allow_trial_overrides,
        allow_experimental=allow_experimental,
    )
    if allow_experimental:
        active = report.hard_blocking
    elif allow_trial_overrides:
        active = report.blocking
    else:
        active = (*report.blocking, *report.trial_confirmable)
    if active:
        raise ValidationError(
            _format_report(
                report,
                allow_trial_overrides=allow_trial_overrides,
                allow_experimental=allow_experimental,
            ),
            report=report,
        )


def validate_candidate_report(
    original: bytes,
    candidate: bytes,
    *,
    allow_trial_overrides: bool = False,
    allow_experimental: bool = False,
) -> ValidationReport:
    """Validate a candidate for live activation/trial and return all collected issues."""
    del allow_trial_overrides, allow_experimental
    before, after, old, new, issues = _comparison_report(original, candidate, activation=True)
    if before is None or after is None or old is None or new is None:
        return ValidationReport(scope="activation", issues=tuple(issues))

    def add(
        code: str,
        message: str,
        *,
        tier: str = "hardware_safety",
        remediation: str = "",
        confirmable: bool = False,
    ) -> None:
        issues.append(ValidationIssue(
            code=code,
            tier=tier,  # type: ignore[arg-type]
            scope="activation",
            message=message,
            remediation=remediation,
            confirmable_for_trial=confirmable,
        ))

    if old.unresolved:
        for err in old.unresolved:
            add("unresolved_original_timing", f"Original EDID timing error: {err}", tier="structural_integrity")
        return ValidationReport(scope="activation", issues=tuple(issues))

    # D3.17 & D3.30: separate manufacturer/product (hard block) from serial (trial-confirmable opt-in).
    if original[8:12] != candidate[8:12]:
        old_mfg, old_prod = before.base.manufacturer_id, before.base.model_code
        new_mfg, new_prod = after.base.manufacturer_id, after.base.model_code
        add(
            "display_identity_mismatch",
            f"Display manufacturer, product or serial differs from the target "
            f"(manufacturer/product: requested {new_mfg} 0x{new_prod:04X}, original {old_mfg} 0x{old_prod:04X}).",
            remediation="Restore base block bytes 8–11 to match the target display.",
        )
    if original[12:16] != candidate[12:16]:
        old_sn = int.from_bytes(original[12:16], "little")
        new_sn = int.from_bytes(candidate[12:16], "little")
        add(
            "display_serial_changed",
            f"Display manufacturer, product or serial differs from the target "
            f"(numeric serial 0x{old_sn:08X} → 0x{new_sn:08X}; confirmable for supervised timed trials; "
            "swap-detection baselines remain anchored to the original display bytes).",
            tier="trial_confirmable",
            confirmable=True,
            remediation="Confirm explicitly for a supervised timed trial or restore base block bytes 12–15.",
        )
    # D3.17: allow EDID 1.3 -> 1.4 upgrade as trial-confirmable opt-in; block other version or interface flips.
    if original[18:20] != candidate[18:20]:
        if original[18:20] == b"\x01\x03" and candidate[18:20] == b"\x01\x04":
            add(
                "edid_revision_upgraded",
                "EDID revision upgraded from 1.3 to 1.4. Confirm explicitly for a supervised timed trial "
                "and verify monitor compatibility.",
                tier="trial_confirmable",
                confirmable=True,
                remediation="Confirm explicitly for a supervised timed trial or keep EDID revision 1.3.",
            )
            if (original[20] & 128) and (candidate[20] & 128):
                new_bpc = (candidate[20] >> 4) & 7
                new_iface = candidate[20] & 0x0F
                if new_bpc == 7:
                    add(
                        "edid_upgrade_reserved_depth",
                        "EDID 1.3 to 1.4 upgrade sets reserved color depth code 7 in base byte 20.",
                        remediation="Use undefined (0) or 8-bit (2) color depth when upgrading from EDID 1.3.",
                    )
                elif new_bpc > 2 and not _old_bpc_supports(before, new_bpc):
                    new_depth = _DIGITAL_BPC_MAP.get(new_bpc, 0)
                    add(
                        "edid_upgrade_depth_exceeded",
                        f"EDID 1.3 to 1.4 upgrade claims {new_depth}-bit digital color depth without "
                        "matching deep-color capability in the original EDID.",
                        remediation="Leave byte 20 color depth at undefined (0) or 8-bit (2).",
                    )
                if new_iface:
                    add(
                        "edid_upgrade_interface_claimed",
                        f"EDID 1.3 to 1.4 upgrade sets digital video interface code {new_iface} in base byte 20 "
                        "without proof from the original EDID.",
                        remediation="Keep base byte 20 interface bits cleared (0).",
                    )
        else:
            add(
                "edid_version_mismatch",
                f"EDID version differs from the target "
                f"(requested {candidate[18]}.{candidate[19]}, original {original[18]}.{original[19]}).",
                remediation=f"Restore EDID version to {original[18]}.{original[19]}.",
            )
    if (original[20] ^ candidate[20]) & 128:
        old_kind = "digital" if original[20] & 128 else "analog"
        new_kind = "digital" if candidate[20] & 128 else "analog"
        add(
            "edid_interface_type_mismatch",
            f"Display analog/digital interface type differs from the target "
            f"(requested {new_kind}, original {old_kind}).",
            remediation=f"Restore base block byte 20 bit 7 to {old_kind}.",
        )

    issues.extend(check_hardware_claims_report(before, after, scope="activation"))

    restricted = any(mode.dsc_passthrough for mode in old.supported())
    prior = _timing_support(before, old, paths=restricted)
    proposed = _timing_support(after, new, paths=restricted)
    if added_feats := proposed.features - prior.features:
        for feature, wire in sorted(added_feats, key=lambda item: (item[0], item[1].label)):
            add(
                "unsupported_timing_feature",
                f"Original display does not advertise {feature} for {wire.label}.",
                remediation=f"Remove {feature} from {wire.label} or save as an offline draft.",
            )
    if (prior.interface_present or proposed.interface_present) and (
        new_unmatched := proposed.unmatched_420 - prior.unmatched_420
    ):
        for wire in sorted(new_unmatched, key=lambda s: s.label):
            add(
                "displayid_420_interface_mismatch",
                f"DisplayID 4:2:0 timing {wire.label} ({float(wire.pixel_clock_khz) / 1000:.3f} MHz) "
                "lacks a compatible interface depth or meets a higher minimum pixel rate.",
                remediation="Update the DisplayID 0x26 interface 4:2:0 depth/minimum rate or remove the timing.",
            )
    if new_outside := proposed.outside_cta_420 - prior.outside_cta_420:
        for wire in sorted(new_outside, key=lambda s: s.label):
            add(
                "displayid_420_outside_cta",
                f"DisplayID 4:2:0 timing {wire.label} falls outside the restricted CTA 4:2:0 timing set.",
                remediation="Use a timing covered by the CTA 4:2:0 set or remove the 4:2:0 flag.",
            )
    passthrough = {wire for feature, wire in prior.features if feature == "DSC pass-through"}
    if passthrough:
        for wire, _, _ in sorted(
            proposed.without_passthrough - prior.without_passthrough,
            key=lambda item: item[0].label,
        ):
            if _matches_restriction(wire, passthrough):
                add(
                    "displayid_dsc_passthrough_removed",
                    f"The original display advertises {wire.label} only with DSC pass-through "
                    "for the requested stereo and color sampling options (DisplayID 2.1a Table 4-17).",
                    remediation="Re-enable DSC pass-through on the Type VII timing record.",
                )
    stereo_only = prior.stereo_only - prior.mono
    if stereo_only:
        for wire in sorted(proposed.mono - prior.mono, key=lambda s: s.label):
            if _matches_restriction(wire, stereo_only):
                add(
                    "displayid_stereo_only_removed",
                    f"The original display advertises {wire.label} only in stereo.",
                    remediation=f"Restore stereo mode on {wire.label}.",
                )
    if not any(new.supported()):
        add("no_usable_video_modes", "Display override contains no usable video modes.")

    # D3.10: diff drm_mode_issues(after, new) against drm_mode_issues(before, old) keyed by issue identity.
    after_drm_errors, _ = drm_mode_issues(after, new)
    before_drm_errors, _ = drm_mode_issues(before, old)
    before_drm_counts = Counter(_drm_issue_key(err) for err in before_drm_errors)
    emitted_drm: Counter[str] = Counter()
    for err in after_drm_errors:
        key = _drm_issue_key(err)
        if "No advertised video mode" not in err and emitted_drm[key] < before_drm_counts.get(key, 0):
            emitted_drm[key] += 1
            add("existing_drm_mode_issue", err, tier="advisory")
        else:
            add("drm_mode_issue", err, tier="structural_integrity")

    # Surface signal-stress errors as trial_confirmable while live activation
    # remains fail-closed until supervised-trial override confirmation is wired.
    from .diagnostics import assess_signal_stress

    for finding in assess_signal_stress(before, after):
        if finding.severity == "error":
            add(
                finding.code,
                finding.message,
                tier="trial_confirmable",
                confirmable=True,
                remediation="Use standard blanking (>=150 µs vertical blanking) or confirm for a timed trial.",
            )
        else:
            add(finding.code, finding.message, tier="advisory")

    return ValidationReport(scope="activation", issues=tuple(issues))


def validate_candidate(
    original: bytes,
    candidate: bytes,
    *,
    allow_trial_overrides: bool = False,
    allow_experimental: bool = False,
) -> None:
    """Require a compatible, known display and a complete timing inventory."""
    report = validate_candidate_report(
        original,
        candidate,
        allow_trial_overrides=allow_trial_overrides,
        allow_experimental=allow_experimental,
    )
    if allow_experimental:
        active = report.hard_blocking
    elif allow_trial_overrides:
        active = report.blocking
    else:
        active = (*report.blocking, *report.trial_confirmable)
    if active:
        raise ValidationError(
            _format_report(
                report,
                allow_trial_overrides=allow_trial_overrides,
                allow_experimental=allow_experimental,
            ),
            report=report,
        )
