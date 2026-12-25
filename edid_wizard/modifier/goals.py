"""Whole-document goals. Each returns a verified, immutable-by-convention edit."""

from __future__ import annotations

from collections import Counter

from .._capabilities import _rows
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
    validated_document,
)
from ._adaptive import RefreshGoal, drm_vrr_range
from ._common import rebind
from ._depth import restrict_depth
from ._refresh import filter_timings
from .base import set_base_features, set_display_range_limits


def _document(edid: EdidData) -> tuple[EdidData, Inventory]:
    parsed = validated_document(edid.raw)
    modes = inventory(parsed)
    modes.require_complete()
    if not modes.modes:
        raise ValueError("At least one usable video mode is required")
    return rebind(edid, parsed), modes


def _verify(edid: EdidData, expected: list[Signal]) -> EdidData:
    checked, modes = _document(edid)
    if Counter(m.signal for m in modes.modes) != Counter(expected):
        raise ValueError("Cannot preserve every remaining video timing in this layout")
    return checked


def _limit_inference(edid: EdidData, maximum: int) -> EdidData:
    """DRM rounds refresh to integer Hz and can otherwise recreate removed modes."""
    limits = checked_display_range(edid)
    if limits is None or limits.max_v_rate_hz < maximum or not edid.raw[24] & 1:
        return edid
    if not any(s.ceiling_hz > maximum for s in drm_inferred_modes(edid, inventory(edid))):
        return edid
    if edid.base.edid_revision < 4:
        if limits.timing_support == 2:
            edid = set_display_range_limits(edid, timing_support=0)
        return set_base_features(edid, default_gtf=False)
    if limits.timing_support != 1:
        # A 1.4 non-continuous display uses the range-only variant. Its
        # clock has 10 MHz resolution and must not overstate CVT precision.
        clock = limits.max_pixel_clock_mhz // 10 * 10
        if not clock or any(m.signal.pixel_clock_khz > clock * 1000 for m in inventory(edid).modes):
            raise ValueError("Cannot disable Linux timing inference without understating a retained timing's clock")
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
    aliases = [s for _, s in drm_mode_aliases(result, modes, scan_limits=scan_limits)]
    inferred = drm_inferred_modes(result, modes)
    if span:
        # The DP scan limits also bind fixed timings, including both rates of
        # a DisplayID slot. Use the same lower and upper bounds as delivery.
        fixed = [s for mode in modes.modes for s in mode.signals()] + aliases
        fastest = max(s.ceiling_hz for s in fixed)
        slowest = min(s.floor_hz for s in fixed)
        if maximum < span[1] and maximum < fastest:
            raise ValueError(
                f"Linux uses this range for fixed timings up to {fastest:g} Hz. "
                "Cap the refresh rate first or choose a higher maximum."
            )
        if minimum > span[0] and minimum > slowest:
            raise ValueError(f"A fixed timing at {slowest:g} Hz falls below this range. Choose a lower minimum.")
        upper = max((s.ceiling_hz for s in inferred), default=maximum)
        lower = min((s.floor_hz for s in inferred), default=minimum)
        if maximum < span[1] and maximum < upper:
            raise ValueError(f"Linux still infers a {upper:g} Hz timing. Choose a higher maximum.")
        if minimum > span[0] and minimum > lower:
            raise ValueError(f"Linux still infers a {lower:g} Hz timing. Choose a lower minimum.")
    if by_mode:
        extra = hdmi_vrr_ceiling(link, [*aliases, *inferred], by_mode=True)
        if extra > maximum:
            raise ValueError(
                f"The mode-dependent HDMI VRR limit can reach {extra:g} Hz in Linux, above the requested "
                f"{maximum} Hz. Cap the refresh rate first."
            )


def _refresh(
    edid: EdidData, signals: list[Signal], minimum: int | None, maximum: int,
    *, prior: tuple[EdidData, Inventory] | None = None,
) -> EdidData:
    link = link_limits(edid)
    by_mode = achievable = previous = alias_ceiling = 0.0
    if maximum and link.vrr_min:
        modes = inventory(edid)
        listed = hdmi_vrr_signals(edid, modes, link)
        possible = hdmi_vrr_unmodeled(edid, modes, link)
        by_mode = hdmi_vrr_ceiling(link, (*listed, *possible), by_mode=True)
        achievable = hdmi_vrr_ceiling(link, listed)
        previous = achievable if prior is None else hdmi_vrr_ceiling(link, hdmi_vrr_signals(*prior, link))
        if minimum is None and 0 < link.vrr_max < maximum:
            aliases = (s for _, s in drm_mode_aliases(edid, modes))
            alias_ceiling = hdmi_vrr_ceiling(link, aliases, by_mode=True)
    goal = RefreshGoal(minimum, maximum, by_mode, achievable, previous, hdmi_alias_ceiling=alias_ceiling)
    result = goal.apply(edid, prior=prior[1] if prior else None)
    if minimum is None:
        inference_limit = maximum
        if link.vrr_max and link.vrr_max < maximum:
            updated = link_limits(result)
            if updated.vrr_min and not updated.vrr_max:
                # A newly mode-relative range must still obey the old ceiling
                # on timings inferred by Linux, even under a higher user cap.
                inference_limit = link.vrr_max
        result = _limit_inference(result, inference_limit)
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
                raise ValueError("HDMI variable refresh for media remains enabled")
            if value.vrr_enabled:
                intervals.append((value.vrr_min_hz, value.vrr_max_hz or goal.hdmi_base))
        if isinstance(value, AmdVsdb) and value.freesync_supported:
            intervals.append((value.min_refresh_rate_hz, value.max_refresh_rate_hz))
    for ext in checked.extensions:
        if isinstance(ext.decoded, DisplayIdBlock):
            intervals.extend((item.min_hz, item.max_hz) for item in ext.decoded.adaptive_sync)
            for span in ext.decoded.timing_ranges:
                if span.min_h_khz is None:
                    intervals.append((span.min_hz, span.max_hz))
                elif minimum is None and span.max_hz > maximum:
                    raise ValueError("DisplayID timing range exceeds the refresh cap")
    if minimum is None:
        limits = checked.base.display_range_limits
        if limits and limits.max_v_rate_hz > maximum or any(hi > maximum for _, hi in intervals):
            raise ValueError("The refresh cap could not be verified")
    elif not minimum and intervals or minimum and (not intervals or set(intervals) != {(minimum, maximum)}):
        raise ValueError("The adaptive refresh declarations do not match the requested range")
    return checked


def cap_refresh(edid: EdidData, max_hz: int) -> EdidData:
    """Remove higher fixed modes and restrict applicable variable and continuous rates."""
    if type(max_hz) is not int or max_hz <= 0:
        raise ValueError("max_hz must be a positive integer")
    source, modes = _document(edid)
    removed = set(modes.above(max_hz))
    removed.update(m for m, projection in drm_mode_aliases(source, modes) if projection.ceiling_hz > max_hz)
    retained = [m.signal for m in modes.modes if m not in removed]
    if not retained:
        raise ValueError("Refresh cap would remove every video mode")
    filtered = filter_timings(source, modes, max_hz, removed)
    result = _refresh(filtered, retained, None, max_hz, prior=(source, modes))
    # Removing a higher DTD can expose a previously suppressed interpretation.
    if any(s.ceiling_hz > max_hz for _, s in drm_mode_aliases(result, inventory(result))):
        raise ValueError("A retained timing exceeds the requested refresh cap under Linux DRM")
    return result


def set_vrr_goal(edid: EdidData, min_hz: int, max_hz: int) -> EdidData:
    """Narrow each enabled adaptive range, or use (0, 0) to disable variable refresh."""
    if type(min_hz) is not int or type(max_hz) is not int or not (0 < min_hz < max_hz or min_hz == max_hz == 0):
        raise ValueError("Use a positive whole-Hz minimum below the maximum or (0, 0) to disable VRR")
    source, modes = _document(edid)
    return _refresh(source, [m.signal for m in modes.modes], min_hz, max_hz)


def limit_color_depth(edid: EdidData, max_bpc: int, *, remove_dolby_vision: bool = False) -> EdidData:
    """Restrict advertised digital input depth. GPU output and native panel depth are separate."""
    if type(max_bpc) is not int or max_bpc not in _RGB_DEPTHS:
        raise ValueError("max_bpc must be 6, 8, 10, 12, 14 or 16 bits per component")
    if type(remove_dolby_vision) is not bool:
        raise ValueError("remove_dolby_vision must be a boolean")
    source, modes = _document(edid)
    result = restrict_depth(source, max_bpc, remove_dolby_vision)
    checked = _verify(result, [m.signal for m in modes.modes])
    depths = []
    if checked.base.features:
        depths.append(checked.base.features.video_input.bit_depth or 0)
    for ext in checked.extensions:
        block = ext.decoded
        if isinstance(block, DisplayIdBlock):
            if block.display_params:
                depths.append(block.display_params.color_depth or 0)
            if block.interface_features:
                f = block.interface_features
                depths.extend((*f.rgb, *f.ycbcr444, *f.ycbcr422, *f.ycbcr420))
        elif isinstance(block, DisplayInfoBlock):
            # DI-EXT table 3-21 declares depths in BGR and Cb/Y/Cr order.
            # High-resolution dual link splits pixels, high-color splits bits.
            declared = max(d or 0 for d in (*block.bgr_depths, *block.component_depths))
            if declared > max_bpc:
                raise ValueError(
                    f"DI-EXT {ext.index} advertises {declared} bits per component. "
                    f"A {max_bpc}-bit cap would conflict with the display's preserved input depths."
                )
            mapping_limit = {0x24: 8, 0x48: 8, 0x49: 16}.get(block.data_format_code, 0)
            if (block.data_format_code == 0x49 and max_bpc <= 8
                    or None in block.bgr_depths and max_bpc < mapping_limit):
                raise ValueError(f"DI-EXT {ext.index} cannot confirm a {max_bpc}-bit cap for {block.data_format}")
        elif isinstance(block, CtaBlock) and block.ycbcr422:
            depths.append(12)
    for row in _rows(checked):
        value = row.decoded
        if isinstance(value, HdmiVsdb):
            depths.extend((10 * value.dc_30bit, 12 * value.dc_36bit, 16 * value.dc_48bit))
        elif isinstance(value, HfVsdb):
            depths.extend(
                (
                    10 * (value.dc_420_30bit or value.dsc_10bpc),
                    12 * (value.dc_420_36bit or value.dsc_12bpc),
                    16 * (value.dc_420_48bit or value.dsc_16bpc),
                )
            )
        elif isinstance(value, DolbyVisionVsdb):
            if remove_dolby_vision or not value.profile:
                raise ValueError("Dolby Vision removal could not be verified")
            depths.extend((12 * value.profile.supports_yuv422_12bit, value.profile.rgb_444_depth or 0))
    if any(depth > max_bpc for depth in depths):
        raise ValueError("An input depth above the requested maximum remains")
    return checked
