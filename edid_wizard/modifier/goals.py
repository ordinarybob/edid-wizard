"""Whole-document goals. Each returns a verified, immutable-by-convention edit."""

from __future__ import annotations

import math
from collections import Counter

from .._capabilities import _rows
from .._validation_contract import NOMINAL_RATE_TOLERANCE_HZ, nominal_hz_rounded, rate_within_integer_bounds
from ..diagnostics import drm_mode_aliases
from ..parser import CtaBlock, DisplayIdBlock, DisplayInfoBlock, EdidData
from ..parser.displayid import _RGB_DEPTHS
from ..parser.models import AmdVsdb, DolbyVisionVsdb, HdmiVsdb, HfVsdb
from ..signals import Inventory, Signal, inventory
from ..validation import (
    checked_display_range,
    drm_inferred_modes,
    hdmi_vrr_ceiling,
    hdmi_vrr_signals,
    hdmi_vrr_unmodeled,
    link_limits,
    validate_export_report,
    validated_document,
)
from ._adaptive import RefreshGoal, drm_vrr_range
from ._common import format_block_label, format_choices, rebind
from ._depth import restrict_depth
from ._refresh import _exceeds_cap, filter_timings
from .base import set_base_features, set_display_range_limits


def _document(edid: EdidData) -> tuple[EdidData, Inventory]:
    parsed = validated_document(edid.raw)
    modes = inventory(parsed)
    modes.require_complete()
    if not modes.modes:
        raise ValueError("At least one usable video mode is required. Restore a valid timing before continuing.")
    return rebind(edid, parsed), modes


def _verify(edid: EdidData, expected: list[Signal]) -> EdidData:
    checked, modes = _document(edid)
    actual_counts = Counter(m.signal for m in modes.modes)
    expected_counts = Counter(expected)
    if actual_counts != expected_counts:
        missing = [sig.label for sig in (expected_counts - actual_counts).elements()]
        extra = [sig.label for sig in (actual_counts - expected_counts).elements()]
        parts = []
        if missing:
            parts.append(f"missing: {format_choices(missing[:4])}")
        if extra:
            parts.append(f"unexpected: {format_choices(extra[:4])}")
        detail = f" ({'; '.join(parts)})" if parts else ""
        raise ValueError(f"Cannot preserve every remaining video timing in this layout{detail}.")
    return checked


def _limit_inference(edid: EdidData, maximum: int, *, nominal: bool = True) -> EdidData:
    """DRM rounds refresh to integer Hz and can otherwise recreate removed modes."""
    limits = checked_display_range(edid)
    if limits is None or limits.max_v_rate_hz < maximum or not edid.raw[24] & 1:
        return edid
    if not any(_exceeds_cap(s.ceiling_hz, maximum, nominal=nominal) for s in drm_inferred_modes(edid, inventory(edid))):
        return edid
    if edid.base.edid_revision < 4:
        if limits.timing_support == 2:
            edid = set_display_range_limits(edid, timing_support=0)
        return set_base_features(edid, default_gtf=False)
    if limits.timing_support != 1:
        # A 1.4 non-continuous display uses the range-only variant. Its
        # clock has 10 MHz resolution and must not overstate CVT precision.
        clock = limits.max_pixel_clock_mhz // 10 * 10
        too_fast = [m for m in inventory(edid).modes if m.signal.pixel_clock_khz > clock * 1000]
        if not clock or too_fast:
            if not clock:
                detail = (
                    f"range pixel clock {limits.max_pixel_clock_mhz:g} MHz floors to 0 MHz "
                    "on the 10 MHz non-continuous grid"
                )
                remedy = "Raise the Display Range Limits maximum pixel clock to at least 10 MHz or use nominal mode."
            else:
                listed = format_choices(
                    f"{m.signal.label} ({float(m.signal.pixel_clock_khz) / 1000:.3f} MHz)"
                    for m in too_fast[:4]
                )
                if len(too_fast) > 4:
                    listed += f", and {len(too_fast) - 4} more"
                needed = (max(math.ceil(float(m.signal.pixel_clock_khz) / 1000) for m in too_fast) + 9) // 10 * 10
                detail = (
                    f"range pixel clock {limits.max_pixel_clock_mhz:g} MHz floors to {clock} MHz, "
                    f"below retained timing(s): {listed}"
                )
                remedy = (
                    "Use nominal refresh-cap matching instead of strict mode, "
                    f"remove the timing(s) above {clock} MHz, or raise the range pixel clock to at least {needed} MHz."
                )
            raise ValueError(
                f"Cannot disable Linux timing inference without understating a retained timing's clock: "
                f"{detail}. {remedy}"
            )
        edid = set_display_range_limits(edid, timing_support=1, max_pixel_clock_mhz=clock)
    return set_base_features(edid, continuous_frequency=False)


def _check_exact_timings(source: EdidData, result: EdidData, minimum: int, maximum: int) -> None:
    """Check the edited Linux mode set, since a narrower range changes which modes DRM infers."""
    span = drm_vrr_range(source)
    link = link_limits(result)
    by_mode = link.vrr_min and not link.vrr_max
    if not span and not by_mode:
        return
    modes = inventory(result)
    scan_limits = result.base.display_range_limits if span and minimum > span[0] else None
    aliases = list(drm_mode_aliases(result, modes, scan_limits=scan_limits))
    alias_signals = [s for _, s in aliases]
    inferred = drm_inferred_modes(result, modes)
    if span:
        # The DP scan limits also bind fixed timings, including both rates of
        # a DisplayID slot. Use the same lower and upper bounds as delivery.
        fixed_entries = [(mode, s) for mode in modes.modes for s in mode.signals()] + aliases
        fastest = max(s.ceiling_hz for _, s in fixed_entries)
        slowest = min(s.floor_hz for _, s in fixed_entries)
        if maximum < span[1] and maximum < fastest:
            top_mode, top_sig = max(fixed_entries, key=lambda item: item[1].ceiling_hz)
            raise ValueError(
                f"Linux uses this range for fixed timings up to {fastest:g} Hz "
                f"({top_sig.label} in {format_block_label(top_mode.block)}). "
                "Cap the refresh rate first or choose a higher maximum."
            )
        if minimum > span[0] and minimum > slowest:
            low_entries = sorted({
                (s.label, f"{format_block_label(m.block)} {m.source}")
                for m, s in fixed_entries
                if s.floor_hz < minimum
            })
            listed = format_choices(f"{label} ({where})" for label, where in low_entries[:4])
            if len(low_entries) > 4:
                listed += f", and {len(low_entries) - 4} more"
            raise ValueError(
                f"A fixed timing at {slowest:g} Hz falls below this {minimum} Hz minimum: {listed}. "
                f"Remove the lower fixed timing(s) or choose a lower minimum ({math.floor(slowest)} Hz or less)."
            )
        upper = max((s.ceiling_hz for s in inferred), default=maximum)
        if maximum < span[1] and maximum < upper:
            top_inf = max(inferred, key=lambda s: s.ceiling_hz)
            raise ValueError(
                f"Linux still infers {top_inf.label} ({upper:g} Hz) from Base EDID continuous frequency. "
                f"Choose a higher maximum (at least {math.ceil(upper)} Hz) or cap the refresh rate first."
            )
        # D1.13: align inferred lower-bound checks with DRM half-up integer rounding (59.88-59.95 Hz fits 60 Hz).
        below_inferred = [
            s for s in inferred
            if not rate_within_integer_bounds(
                s.floor_hz, s.floor_hz, minimum, float("inf"), tolerance_hz=NOMINAL_RATE_TOLERANCE_HZ,
            )
        ]
        if minimum > span[0] and below_inferred:
            low_inf = min(below_inferred, key=lambda s: s.floor_hz)
            raise ValueError(
                f"Linux still infers {low_inf.label} ({low_inf.floor_hz:g} Hz) from Base EDID continuous frequency, "
                f"below the requested {minimum} Hz minimum. "
                f"Choose a lower minimum ({math.floor(low_inf.floor_hz)} Hz or less)."
            )
    if by_mode:
        extra_sources = [*alias_signals, *inferred]
        extra = hdmi_vrr_ceiling(link, extra_sources, by_mode=True)
        if extra > maximum:
            offenders = sorted({
                s.label for s in extra_sources if not s.interlaced and s.hz >= 50 and s.hz > maximum
            })
            offender_text = f" (from {format_choices(offenders[:4])})" if offenders else ""
            raise ValueError(
                f"The mode-dependent HDMI VRR limit can reach {extra:g} Hz in Linux{offender_text}, "
                f"above the requested {maximum} Hz. Cap the refresh rate first or choose at least "
                f"{math.ceil(extra)} Hz."
            )


def _refresh(
    edid: EdidData, signals: list[Signal], minimum: int | None, maximum: int,
    *, prior: tuple[EdidData, Inventory] | None = None, nominal: bool = True,
    preserve_vrr_max: int | None = None,
) -> EdidData:
    link = link_limits(edid)
    by_mode = achievable = previous = alias_ceiling = listed_ceiling = 0.0
    hdmi_rates: tuple[int, ...] = ()
    if maximum and link.vrr_min:
        modes = inventory(edid)
        listed = hdmi_vrr_signals(edid, modes, link)
        possible = hdmi_vrr_unmodeled(edid, modes, link)
        by_mode = hdmi_vrr_ceiling(link, (*listed, *possible), by_mode=True)
        achievable = hdmi_vrr_ceiling(link, listed)
        listed_ceiling = max((s.hz for s in listed if not s.interlaced and s.hz >= 50), default=0.0)
        hdmi_rates = tuple(sorted({nominal_hz_rounded(s.hz) for s in listed if not s.interlaced and s.hz >= 50}))
        previous = achievable if prior is None else hdmi_vrr_ceiling(link, hdmi_vrr_signals(*prior, link))
        if minimum is None and 0 < link.vrr_max < maximum:
            aliases = (s for _, s in drm_mode_aliases(edid, modes))
            alias_ceiling = hdmi_vrr_ceiling(link, aliases, by_mode=True)
    goal = RefreshGoal(
        minimum, maximum, by_mode, achievable, previous,
        hdmi_alias_ceiling=alias_ceiling, hdmi_rates=hdmi_rates,
        hdmi_listed_ceiling=listed_ceiling, preserve_vrr_max=preserve_vrr_max,
    )
    result = goal.apply(edid, prior=prior[1] if prior else None)
    if minimum is None:
        inference_limit = maximum
        if link.vrr_max and link.vrr_max < maximum:
            updated = link_limits(result)
            if updated.vrr_min and not updated.vrr_max:
                # A newly mode-relative range must still obey the old ceiling
                # on timings inferred by Linux, even under a higher user cap.
                inference_limit = link.vrr_max
        result = _limit_inference(result, inference_limit, nominal=nominal)
    checked = _verify(result, signals)
    if minimum:
        _check_exact_timings(edid, checked, minimum, maximum)
    intervals: list[tuple[int, float]] = []
    if minimum is not None and (drm_range := drm_vrr_range(checked)):
        intervals.append(drm_range)
    for row in _rows(checked):
        value = row.decoded
        if isinstance(value, HfVsdb):
            if minimum == 0 and (value.cinema_vrr or value.qms):
                raise ValueError(
                    "HDMI variable refresh for media (CinemaVRR or QMS) remains enabled in the HDMI Forum block. "
                    "Disable CinemaVRR and QMS before turning off VRR."
                )
            if value.vrr_enabled:
                vrr_hi: float = value.vrr_max_hz or goal.hdmi_base
                if minimum and not value.vrr_max_hz:
                    nom_base = math.floor(goal.hdmi_base + 0.5)
                    if (maximum < 100 and maximum in (math.floor(goal.hdmi_base), nom_base)) or (
                        maximum == nom_base and goal.hdmi_ceiling >= goal.prior_hdmi_ceiling
                    ):
                        vrr_hi = maximum
                intervals.append((value.vrr_min_hz, vrr_hi))
        if isinstance(value, AmdVsdb) and value.freesync_supported:
            intervals.append((value.min_refresh_rate_hz, value.max_refresh_rate_hz))
    for ext in checked.extensions:
        if isinstance(ext.decoded, DisplayIdBlock):
            intervals.extend((item.min_hz, item.max_hz) for item in ext.decoded.adaptive_sync)
            for span in ext.decoded.timing_ranges:
                if span.min_h_khz is None:
                    intervals.append((span.min_hz, span.max_hz))
                elif minimum is None and span.max_hz > maximum:
                    raise ValueError(
                        f"DisplayID timing range in {format_block_label(ext.index, ext.tag)} "
                        f"({span.min_hz}–{span.max_hz} Hz) exceeds the {maximum} Hz refresh cap. "
                        "Lower the DisplayID timing range maximum first."
                    )
    if minimum is None:
        limits = checked.base.display_range_limits
        bad: list[str] = []
        if limits and limits.max_v_rate_hz > maximum:
            bad.append(f"Base EDID range max {limits.max_v_rate_hz} Hz")
        bad.extend(
            f"adaptive range {lo}–{hi:g} Hz"
            for lo, hi in intervals
            if _exceeds_cap(hi, maximum, nominal=nominal)
        )
        if bad:
            raise ValueError(
                f"The {maximum} Hz refresh cap could not be verified: {format_choices(bad)} remains above limit."
            )
    elif not minimum and intervals or minimum and (not intervals or set(intervals) != {(minimum, maximum)}):
        found = format_choices(f"{lo}–{hi:g} Hz" for lo, hi in intervals) or "none"
        expected = "disabled" if not minimum else f"{minimum}–{maximum} Hz"
        raise ValueError(
            f"The adaptive refresh declarations ({found}) do not match the requested range ({expected})."
        )
    return checked


def cap_refresh(
    edid: EdidData, max_hz: int, *, strict: bool = False, _preserve_vrr_max: int | None = None,
) -> EdidData:
    """Remove higher fixed modes and restrict applicable variable and continuous rates."""
    if type(max_hz) is not int or max_hz <= 0:
        raise ValueError("Refresh rate cap must be a positive whole number of Hz.")
    if type(strict) is not bool:
        raise ValueError("The strict-matching option must be a boolean.")
    nominal = not strict
    source, modes = _document(edid)
    removed = set(modes.above(max_hz, nominal=nominal))
    removed.update(
        m for m, projection in drm_mode_aliases(source, modes)
        if _exceeds_cap(projection.ceiling_hz, max_hz, nominal=nominal)
    )
    retained = [m.signal for m in modes.modes if m not in removed]
    if not retained:
        lowest = min(m.signal.ceiling_hz for m in modes.modes)
        suggested = nominal_hz_rounded(lowest) if nominal else math.ceil(lowest)
        raise ValueError(
            f"A {max_hz} Hz refresh cap would remove every video mode "
            f"(lowest mode is {lowest:.3f} Hz). Choose a cap of at least {suggested} Hz."
        )
    synthesized: list[Signal] = []
    filtered = filter_timings(source, modes, max_hz, removed, nominal=nominal, synthesized=synthesized)
    result = _refresh(
        filtered, retained + synthesized, None, max_hz, prior=(source, modes), nominal=nominal,
        preserve_vrr_max=_preserve_vrr_max,
    )
    # Removing a higher DTD can expose a previously suppressed interpretation.
    alias_over = [
        (m, s) for m, s in drm_mode_aliases(result, inventory(result))
        if _exceeds_cap(s.ceiling_hz, max_hz, nominal=nominal)
    ]
    if alias_over:
        mode, sig = alias_over[0]
        raise ValueError(
            f"Retained timing {mode.signal.label} ({format_block_label(mode.block)}) "
            f"projects to {sig.label} ({sig.hz:.3f} Hz) under Linux DRM, above the {max_hz} Hz cap. "
            "Remove that timing or choose a higher refresh cap."
        )
    return result


def set_vrr_goal(
    edid: EdidData, min_hz: int, max_hz: int, *, cap_refresh_first: bool = False,
) -> EdidData:
    """Narrow each enabled adaptive range, or set both values to 0 to disable variable refresh."""
    if type(min_hz) is not int or type(max_hz) is not int or not (0 < min_hz < max_hz or min_hz == max_hz == 0):
        raise ValueError(
            "Choose a positive whole-Hz minimum below the maximum, "
            "or set both minimum and maximum to 0 to disable variable refresh."
        )
    if type(cap_refresh_first) is not bool:
        raise ValueError("The 'also remove higher fixed modes' option must be a boolean.")
    source, modes = _document(edid)
    if cap_refresh_first and max_hz > 0:
        source = cap_refresh(source, max_hz, _preserve_vrr_max=max_hz)
        source, modes = _document(source)
    return _refresh(source, [m.signal for m in modes.modes], min_hz, max_hz)


def _check_dsc_422_retention(source: EdidData, checked: EdidData, max_bpc: int) -> None:
    """Fail inside limit_color_depth if dropping CTA YCbCr 4:2:2 strands a DSC 4:2:2 mode."""
    if max_bpc >= 12:
        return
    old_link = link_limits(source)
    new_link = link_limits(checked)
    if not (old_link.hdmi and old_link.dsc_ycbcr and not new_link.dsc_ycbcr):
        return
    report = validate_export_report(source.raw, checked.raw)
    lost = [
        issue.message
        for issue in report.blocking
        if issue.code in ("existing_timing_lost_transport", "existing_timing_link_conflict")
    ]
    if lost:
        raise ValueError(
            f"Cannot limit input depth to {max_bpc} bpc because clearing CTA YCbCr 4:2:2 "
            f"breaks DSC 4:2:2 transport required by existing mode(s): {' | '.join(lost[:3])}. "
            "Keep 12 bpc or higher, or cap the refresh rate first to remove the affected mode(s)."
        )


def limit_color_depth(edid: EdidData, max_bpc: int, *, remove_dolby_vision: bool = False) -> EdidData:
    """Restrict advertised digital input depth. GPU output and native panel depth are separate."""
    if type(max_bpc) is not int or max_bpc not in _RGB_DEPTHS:
        raise ValueError("Color depth limit must be 6, 8, 10, 12, 14, or 16 bits per component.")
    if type(remove_dolby_vision) is not bool:
        raise ValueError("The 'Remove Dolby Vision from this EDID' option must be a boolean.")
    source, modes = _document(edid)
    result = restrict_depth(source, max_bpc, remove_dolby_vision)
    checked = _verify(result, [m.signal for m in modes.modes])
    _check_dsc_422_retention(source, checked, max_bpc)
    remaining: list[str] = []
    if checked.base.features and (checked.base.features.video_input.bit_depth or 0) > max_bpc:
        remaining.append(f"Base EDID input depth {checked.base.features.video_input.bit_depth} bpc")
    for ext in checked.extensions:
        block = ext.decoded
        label = format_block_label(ext.index, ext.tag)
        if isinstance(block, DisplayIdBlock):
            if block.display_params and (block.display_params.color_depth or 0) > max_bpc:
                remaining.append(f"{label} color depth {block.display_params.color_depth} bpc")
            if block.interface_features:
                f = block.interface_features
                for fmt_name, values in (
                    ("RGB", f.rgb), ("YCbCr 4:4:4", f.ycbcr444),
                    ("YCbCr 4:2:2", f.ycbcr422), ("YCbCr 4:2:0", f.ycbcr420),
                ):
                    for d in values:
                        if d > max_bpc:
                            remaining.append(f"{label} {fmt_name} {d} bpc")
        elif isinstance(block, DisplayInfoBlock):
            # DI-EXT table 3-21 declares depths in BGR and Cb/Y/Cr order.
            # High-resolution dual link splits pixels, high-color splits bits.
            declared = max(d or 0 for d in (*block.bgr_depths, *block.component_depths))
            if declared > max_bpc:
                raise ValueError(
                    f"DI-EXT {ext.index} ({label}) advertises {declared} bits per component. "
                    f"A {max_bpc}-bit cap conflicts with its preserved input depths. "
                    f"Choose at least {declared} bpc or edit/remove {label}."
                )
            mapping_limit = {0x24: 8, 0x48: 8, 0x49: 16}.get(block.data_format_code, 0)
            if (block.data_format_code == 0x49 and max_bpc <= 8
                    or None in block.bgr_depths and max_bpc < mapping_limit):
                raise ValueError(
                    f"{label} cannot confirm a {max_bpc}-bit cap for {block.data_format}. "
                    f"Choose at least {mapping_limit} bpc (or above 8 bpc for 48-bit high-color mapping) "
                    f"or inspect {label}."
                )
        elif isinstance(block, CtaBlock) and block.ycbcr422 and max_bpc < 12:
            remaining.append(f"{label} YCbCr 4:2:2 (12 bpc)")
    for row in _rows(checked):
        value = row.decoded
        if isinstance(value, HdmiVsdb):
            for name, flag, bpc in (
                ("Deep Color 30-bit", value.dc_30bit, 10),
                ("Deep Color 36-bit", value.dc_36bit, 12),
                ("Deep Color 48-bit", value.dc_48bit, 16),
            ):
                if flag and bpc > max_bpc:
                    remaining.append(f"HDMI VSDB {name} ({bpc} bpc)")
        elif isinstance(value, HfVsdb):
            for name, flag, bpc in (
                ("4:2:0 30-bit / DSC 10 bpc", value.dc_420_30bit or value.dsc_10bpc, 10),
                ("4:2:0 36-bit / DSC 12 bpc", value.dc_420_36bit or value.dsc_12bpc, 12),
                ("4:2:0 48-bit / DSC 16 bpc", value.dc_420_48bit or value.dsc_16bpc, 16),
            ):
                if flag and bpc > max_bpc:
                    remaining.append(f"HDMI Forum {name} ({bpc} bpc)")
        elif isinstance(value, DolbyVisionVsdb):
            if remove_dolby_vision or not value.profile:
                raise ValueError(
                    "Dolby Vision removal could not be verified. "
                    "Ensure the Dolby Vision block is removed or choose 12 bpc or higher."
                )
            if value.profile.supports_yuv422_12bit and max_bpc < 12:
                remaining.append("Dolby Vision YCbCr 4:2:2 12 bpc")
            if (value.profile.rgb_444_depth or 0) > max_bpc:
                remaining.append(f"Dolby Vision RGB 4:4:4 {value.profile.rgb_444_depth} bpc")
    if remaining:
        raise ValueError(
            f"Input depth above {max_bpc} bpc remains: {format_choices(remaining[:5])}."
        )
    return checked
