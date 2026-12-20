"""Narrow enabled adaptive refresh declarations while retaining fixed modes."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..layout import ExtensionSpaceError, Record, encode_cta
from ..parser import DisplayIdBlock, EdidData
from ..parser.cta import AMD_DRM_MAX_LENGTH, HF_FLAGS, OUI_AMD, _parse_amd_vsdb, _parse_hf_vsdb
from ..parser.displayid import _timing_range, validate_displayid_record
from ..signals import Inventory, displayid_slots, inventory
from ..validation import checked_display_range, displayid_rb3_rates
from ._cta_records import rewrite_collections
from ._displayid_controls import _adaptive_descriptor
from ._refresh import rewrite_displayid
from .base import set_base_features, set_display_range_limits
from .hdmi import _bit, _freesync_payload, _is_forum, _vrr_payload, hdmi_or_dvi_input


def drm_vrr_range(edid: EdidData) -> tuple[int, int] | None:
    """Range Linux can use for DP/eDP VRR. Sink and driver support is separate.

    drm_get_monitor_range requires both EDID 1.4 continuous frequency and
    the range-only descriptor. A digital interface code of zero is unspecified.
    Avoid treating an HDMI sink's ordinary scan limits as adaptive refresh.
    """
    interface = edid.raw[20]
    if edid.base.edid_revision != 4 or not edid.raw[24] & 1 or interface & 0x8F not in (0x80, 0x85):
        return None
    if not interface & 15 and hdmi_or_dvi_input(edid):
        return None
    limits = checked_display_range(edid)
    if limits is None or limits.timing_support != 1 or limits.min_v_rate_hz == limits.max_v_rate_hz:
        return None
    return limits.min_v_rate_hz, limits.max_v_rate_hz


@dataclass(frozen=True)
class RefreshGoal:
    """A zero pair removes VRR. A missing minimum applies only a rate cap."""

    minimum: int | None
    maximum: int
    hdmi_base: float
    hdmi_ceiling: float
    prior_hdmi_ceiling: float
    hdmi_alias_ceiling: float = 0.0

    def range(self, name: str, low: int, high: float, *, zero_floor: bool = False) -> tuple[int, int] | None:
        if not self.maximum:
            return None
        if not (0 if zero_floor else 1) <= low <= high:
            raise ValueError(f"Cannot verify the {name} range {low}–{high:g} Hz")
        if self.minimum is None:
            return (low, min(self.maximum, math.floor(high))) if low <= self.maximum else None
        if self.minimum < low or self.maximum > high:
            raise ValueError(f"Requested range exceeds {name} limits of {low}–{high:g} Hz")
        return self.minimum, self.maximum

    def continuous(self, low: int, high: int, *, adaptive: bool = False) -> tuple[int, int]:
        # Only an adaptive base range is narrowed by a VRR request. The
        # caller checks the resulting fixed and inferred timings together.
        if not self.maximum:
            return low, high
        if self.minimum is None:
            if self.maximum < low:
                raise ValueError("Refresh cap is below the display's minimum vertical rate")
            return low, min(self.maximum, high)
        if self.minimum < low or self.maximum > high:
            raise ValueError(f"Requested range exceeds the display range of {low}–{high} Hz")
        return (self.minimum, self.maximum) if adaptive else (low, high)

    def forum(self, payload: bytes, *, keep_short: bool = False) -> bytes:
        hf = _parse_hf_vsdb(payload, require_v1=True)
        low, high = hf.vrr_min_hz, hf.vrr_max_hz
        if not hf.vrr_enabled and (low or high) and self.maximum:
            raise ValueError("Resolve the invalid HDMI VRR range first")
        if self.minimum == 0:
            return _vrr_payload(payload, 0, 0)
        if self.minimum is not None and self.minimum > 24 and hf.cinema_vrr:
            # §7.6.3 allows M_CONST down to 24/1.001, regardless of VRRmin.
            # A strict higher minimum cannot leave that exception enabled.
            data = bytearray(payload)
            _bit(data, *HF_FLAGS["cinema_vrr"], False)
            payload = bytes(data)
        if not low and not high:
            return payload
        # VRRmax=0 tracks each mode's native rate. Retaining it on a
        # refresh cap automatically lowers the applicable ceiling.
        if self.minimum is None and not high and self.hdmi_base:
            return payload
        if not self.hdmi_ceiling:
            if self.minimum:
                raise ValueError("HDMI VRR requires a listed progressive timing of at least 50 Hz that fits the link")
            requested = None
        else:
            requested = self.range("HDMI VRR", low, high or self.hdmi_base)
        if requested:
            minimum, maximum = requested
            # Only a cap may retain a nominal maximum (e.g. 144 for 143.988 Hz).
            # An exact range request must be achievable, even on a reopened file.
            inherited = (
                self.minimum is None and maximum == high
                and self.hdmi_ceiling >= self.prior_hdmi_ceiling
                and maximum == math.floor(self.hdmi_ceiling + 0.5)
            )
            if maximum > self.hdmi_ceiling and not inherited:
                if self.minimum is not None:
                    raise ValueError(
                        f"Requested HDMI VRR maximum of {maximum} Hz exceeds the achievable "
                        f"{self.hdmi_ceiling:g} Hz from the listed timings and link"
                    )
                maximum = math.floor(self.hdmi_ceiling)
            # A representable exact request needs a fixed field even if
            # the old zero followed a listed timing at the same rate.
            if maximum < 100:
                if self.minimum is not None and maximum != self.hdmi_base:
                    raise ValueError(
                        "HDMI VRR below 100 Hz must follow the fastest eligible progressive mode. "
                        "Cap the refresh rate first or choose a higher maximum."
                    )
                # Linux aliases can rule out a mode-relative fallback but
                # cannot supply the listed timing needed for an explicit limit.
                if minimum > self.hdmi_base or (high and max(self.hdmi_base, self.hdmi_alias_ceiling) > high):
                    requested = None
                maximum = 0
            elif keep_short and len(payload) == 9 and not high:
                # No room for byte 10. The caller has verified the listed
                # ceiling and checks Linux projections on the completed edit.
                maximum = 0
            if requested:
                return _vrr_payload(payload, minimum, maximum)

        return _vrr_payload(payload, 0, 0)

    def amd(self, payload: bytes) -> bytes:
        amd = _parse_amd_vsdb(payload)
        if not amd.freesync_supported:
            return payload
        if len(payload) > AMD_DRM_MAX_LENGTH:
            raise ValueError("Cannot verify a FreeSync range in an AMD block ignored by Linux DRM")
        low, high = amd.min_refresh_rate_hz, amd.max_refresh_rate_hz
        requested = self.range("AMD FreeSync", low, high)
        return _freesync_payload(payload, *(requested or (low, high)), enabled=bool(requested), restrict=True)

    def displayid(self, r: Record, available: set[int], removed: set[int]) -> bytes | None:
        if r.tag not in (9, 0x25, 0x2B):
            return r.payload
        validate_displayid_record(r, content=True)
        flags = r.revision or 0
        if r.tag == 0x2B:
            rows = []
            for x in displayid_slots(r.tag, flags, r.payload):
                high = 1 + x[3] + ((x[4] & 3) << 8)
                goal = self.range("DisplayID Adaptive-Sync", x[2], high, zero_floor=True)
                if not goal:
                    continue
                minimum, maximum = goal
                if minimum > 255:
                    raise ValueError("DisplayID Adaptive-Sync minimum cannot exceed 255 Hz")
                if self.minimum is not None:
                    if maximum not in available:
                        raise ValueError("DisplayID Adaptive-Sync maximum needs a matching CVT-RB3 timing")
                elif maximum != high or high in removed:
                    # A strict cap may remove even its namesake RB3 timing (+350 ppm).
                    maximum = max((rate for rate in available if minimum <= rate <= maximum), default=0)
                    if not maximum:
                        continue
                rows.append(_adaptive_descriptor(x, bytearray(x), minimum, maximum))
            return b"".join(rows) or None

        t = _timing_range(r.payload, r.tag == 0x25, flags)
        data = bytearray(r.payload)
        if r.tag == 9:
            data[10], data[11] = self.continuous(t.min_hz, t.max_hz)
        else:
            goal = self.range("DisplayID dynamic video", t.min_hz, t.max_hz, zero_floor=True)
            if not goal:
                return None
            minimum, maximum = goal
            if minimum > 255:
                raise ValueError("DisplayID dynamic video minimum cannot exceed 255 Hz")
            data[6], data[7] = minimum, maximum & 255
            if flags & 7:
                data[8] = data[8] & ~3 | (maximum >> 8)
        return bytes(data)

    def apply(self, edid: EdidData, *, prior: Inventory | None = None) -> EdidData:
        adaptive = self.minimum is not None and drm_vrr_range(edid) is not None
        active = adaptive
        keep_short = False

        def cta(r: Record) -> bytes:
            nonlocal active
            if _is_forum(r):
                active |= _parse_hf_vsdb(r.payload).vrr_enabled
                return encode_cta(r.tag, self.forum(r.payload, keep_short=keep_short))
            if r.tag == 3 and r.payload.startswith(OUI_AMD):
                active |= _parse_amd_vsdb(r.payload).freesync_supported
                return encode_cta(r.tag, self.amd(r.payload))
            return r.wire

        available: set[int] = set()
        removed: set[int] = set()
        if self.maximum and any(
            isinstance(ext.decoded, DisplayIdBlock) and ext.decoded.adaptive_sync for ext in edid.extensions
        ):
            available = displayid_rb3_rates(inventory(edid))
            if prior is not None:
                removed = displayid_rb3_rates(prior) - available

        def displayid(r: Record) -> bytes | None:
            nonlocal active
            active |= r.tag in (0x25, 0x2B)
            return self.displayid(r, available, removed)

        try:
            updated = rewrite_collections(edid, cta)
        except ExtensionSpaceError:
            # Retry from the original only if a mode-dependent maximum is exact.
            if not self.minimum or self.maximum < 100 or self.maximum != self.hdmi_base:
                raise
            keep_short = True
            updated = rewrite_collections(edid, cta)
        result = rewrite_displayid(updated, displayid)
        if self.minimum and not active:
            raise ValueError("No enabled HDMI, AMD, DisplayID or Linux adaptive refresh range")
        if adaptive and not self.minimum:
            # The flag controls DRM's range discovery. Preserve all scan,
            # clock and pixel limits, including the original fixed modes.
            return set_base_features(result, continuous_frequency=False)
        limits = result.base.display_range_limits
        if limits:
            low, high = self.continuous(limits.min_v_rate_hz, limits.max_v_rate_hz, adaptive=adaptive)
            if (low, high) != (limits.min_v_rate_hz, limits.max_v_rate_hz):
                result = set_display_range_limits(result, min_v_rate_hz=low, max_v_rate_hz=high)
        return result
