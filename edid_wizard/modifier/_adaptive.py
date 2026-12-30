"""Narrow enabled adaptive refresh declarations while retaining fixed modes."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..layout import ExtensionSpaceError, Record, cta_collection, cta_records, displayid_records, encode_cta
from ..parser import DisplayIdBlock, EdidData
from ..parser.cta import AMD_DRM_MAX_LENGTH, HF_FLAGS, OUI_AMD, _parse_amd_vsdb, _parse_hf_vsdb
from ..parser.displayid import _timing_range, validate_displayid_record
from ..signals import Inventory, displayid_slots, inventory
from ..validation import checked_display_range, displayid_rb3_rates
from ._common import can_fit_in_cta, format_block_label, format_choices
from ._cta_records import rewrite_collections
from ._displayid_controls import _adaptive_descriptor
from ._refresh import rewrite_displayid
from .base import set_base_features, set_display_range_limits
from .hdmi import _bit, _freesync_payload, _is_forum, _vrr_payload, hdmi_or_dvi_input


def _range_error(name: str, minimum: int, maximum: int, low: int, high: float, *, location: str = "") -> str:
    where = f"{location}: " if location else ""
    if minimum < low and maximum > high:
        return (
            f"{where}Requested range ({minimum}–{maximum} Hz) is outside {name} limits of {low}–{high:g} Hz "
            f"(minimum {minimum} Hz is below {low} Hz and maximum {maximum} Hz exceeds {high:g} Hz). "
            f"Choose a range within {low}–{high:g} Hz."
        )
    if minimum < low:
        return (
            f"{where}Requested minimum ({minimum} Hz) is below {name} limits of {low}–{high:g} Hz. "
            f"Choose a minimum of at least {low} Hz."
        )
    return (
        f"{where}Requested maximum ({maximum} Hz) exceeds {name} limits of {low}–{high:g} Hz. "
        f"Choose a maximum of at most {math.floor(high)} Hz."
    )


def _block_can_grow_one(edid: EdidData, ext_index: int, *, parent_len: int | None = None) -> bool:
    ext = edid.extension(ext_index)
    if ext.tag == 2:
        return can_fit_in_cta(ext.raw, 1)
    if ext.tag == 0x70:
        if parent_len is not None and parent_len >= 255:
            return False
        return sum(len(r.wire) for r in displayid_records(ext.raw)) < 121
    return False


def _locate_cta_and_displayid(edid: EdidData) -> tuple[dict[bytes, str], dict[bytes, str]]:
    cta_locs: dict[bytes, str] = {}
    did_locs: dict[bytes, str] = {}
    for ext in edid.extensions:
        label = format_block_label(ext.index, ext.tag)
        if ext.tag == 2 and ext.raw[1] >= 3:
            for r in cta_records(ext.raw):
                cta_locs.setdefault(r.wire, f"{label} (byte {r.offset})")
        elif ext.tag == 0x70:
            for r in displayid_records(ext.raw):
                did_locs.setdefault(r.wire, f"{label} (byte {r.offset})")
                if r.tag == 0x81:
                    for child in cta_collection(r.payload, 0, len(r.payload)):
                        cta_locs.setdefault(child.wire, f"{label}, nested byte {r.offset + 3 + child.offset}")
    return cta_locs, did_locs


def _has_tight_short_forum(edid: EdidData, maximum: int, hdmi_base: float, hdmi_ceiling: float, prior: float) -> bool:
    if maximum < 100 or maximum != math.floor(hdmi_base + 0.5) or hdmi_ceiling < prior:
        return False
    for ext in edid.extensions:
        if ext.tag == 2 and ext.raw[1] >= 3:
            entries: list[tuple[Record, int | None]] = [(r, None) for r in cta_records(ext.raw)]
        elif ext.tag == 0x70:
            entries = [
                (child, len(r.payload))
                for r in displayid_records(ext.raw)
                if r.tag == 0x81
                for child in cta_collection(r.payload, 0, len(r.payload))
            ]
        else:
            continue
        for r, parent_len in entries:
            if _is_forum(r) and len(r.payload) == 9:
                hf = _parse_hf_vsdb(r.payload, require_v1=True)
                if hf.vrr_enabled and not hf.vrr_max_hz and not _block_can_grow_one(
                    edid, ext.index, parent_len=parent_len,
                ):
                    return True
    return False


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
    hdmi_rates: tuple[int, ...] = ()
    hdmi_listed_ceiling: float = 0.0
    preserve_vrr_max: int | None = None

    def range(
        self, name: str, low: int, high: float, *, zero_floor: bool = False, location: str = "",
    ) -> tuple[int, int] | None:
        where = f"{location}: " if location else ""
        if not self.maximum:
            return None
        floor_min = 0 if zero_floor else 1
        if not floor_min <= low <= high:
            raise ValueError(
                f"{where}Cannot verify the {name} range {low}–{high:g} Hz "
                f"(expected {floor_min} <= min <= max). Repair the {name} range first."
            )
        if self.minimum is None:
            return (low, min(self.maximum, math.floor(high))) if low <= self.maximum else None
        if self.minimum < low or self.maximum > high:
            raise ValueError(_range_error(name, self.minimum, self.maximum, low, high, location=location))
        return self.minimum, self.maximum

    def continuous(
        self, low: int, high: int, *, adaptive: bool = False, location: str = "Base EDID",
    ) -> tuple[int, int]:
        where = f"{location}: " if location else ""
        # Only an adaptive base range is narrowed by a VRR request. The
        # caller checks the resulting fixed and inferred timings together.
        if not self.maximum:
            return low, high
        if self.minimum is None:
            if self.maximum < low:
                raise ValueError(
                    f"{where}Refresh cap ({self.maximum} Hz) is below the display's minimum vertical rate "
                    f"({low} Hz). Choose a cap of at least {low} Hz or lower the range minimum first."
                )
            return low, min(self.maximum, high)
        if self.minimum < low or self.maximum > high:
            raise ValueError(
                _range_error("the display range", self.minimum, self.maximum, low, high, location=location)
            )
        return (self.minimum, self.maximum) if adaptive else (low, high)

    def forum(self, payload: bytes, *, keep_short: bool = False, location: str = "") -> bytes:
        where = f"{location}: " if location else ""
        hf = _parse_hf_vsdb(payload, require_v1=True)
        low, high = hf.vrr_min_hz, hf.vrr_max_hz
        if not hf.vrr_enabled and (low or high) and self.maximum:
            raise ValueError(
                f"{where}Resolve the invalid HDMI VRR range first (VRR disabled with min={low} Hz, max={high} Hz). "
                "Clear or repair the HDMI VRR range before narrowing it."
            )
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
                raise ValueError(
                    f"{where}HDMI VRR requires a listed progressive timing of at least 50 Hz that fits the link. "
                    "Add or restore a compatible progressive timing >=50 Hz, or disable HDMI VRR."
                )
            requested = None
        else:
            base_high = high or self.hdmi_base
            nominal_base = math.floor(self.hdmi_base + 0.5)
            # D1.6: allow floor or half-up nominal rate below 100 Hz for mode-relative VRRmax=0.
            # D1.14: allow half-up nominal match when preserving a tight 9-byte VRRmax=0 payload.
            if (
                self.minimum is not None
                and not high
                and (
                    (self.maximum < 100 and self.maximum in (math.floor(self.hdmi_base), nominal_base))
                    or (keep_short and len(payload) == 9 and self.maximum == nominal_base)
                )
            ):
                base_high = max(base_high, float(self.maximum))
            requested = self.range("HDMI VRR", low, base_high, location=location)
        if requested:
            minimum, maximum = requested
            # Allow keeping an unchanged nominal maximum (e.g. 144 for 143.988 Hz)
            # during both set_vrr_goal and cap_refresh when the ceiling has not dropped.
            nominal_ceiling = math.floor(self.hdmi_ceiling + 0.5)
            inherited = (
                (maximum == high or (keep_short and len(payload) == 9 and not high))
                and self.hdmi_ceiling >= self.prior_hdmi_ceiling
                and maximum == nominal_ceiling
            )
            sub_100_match = (
                maximum < 100
                and self.minimum is not None
                and not high
                and maximum in (math.floor(self.hdmi_base), math.floor(self.hdmi_base + 0.5))
            )
            if maximum > self.hdmi_ceiling and not inherited and not sub_100_match:
                if self.minimum is not None:
                    cause = (
                        "from the HDMI link bandwidth"
                        if self.hdmi_listed_ceiling > self.hdmi_ceiling
                        else "from the listed timings and link"
                    )
                    raise ValueError(
                        f"{where}Requested HDMI VRR maximum of {maximum} Hz exceeds the achievable "
                        f"{self.hdmi_ceiling:g} Hz {cause}. Choose at most {math.floor(self.hdmi_ceiling)} Hz "
                        "or add a compatible timing/link rate."
                    )
                if (
                    self.preserve_vrr_max is not None
                    and maximum == self.preserve_vrr_max
                    and maximum == nominal_ceiling
                ):
                    maximum = nominal_ceiling
                else:
                    maximum = math.floor(self.hdmi_ceiling)
            # A representable exact request needs a fixed field even if
            # the old zero followed a listed timing at the same rate.
            if maximum < 100:
                valid_bases = (self.hdmi_base, math.floor(self.hdmi_base), math.floor(self.hdmi_base + 0.5))
                if self.minimum is not None and maximum not in valid_bases:
                    rates_text = format_choices(f"{r} Hz" for r in self.hdmi_rates) if self.hdmi_rates else "none"
                    lower = [r for r in self.hdmi_rates if r < maximum]
                    drop_note = (
                        f"Cap the refresh rate first only if a matching {maximum} Hz progressive mode exists; "
                        f"otherwise capping to {maximum} Hz drops the VRR ceiling to {max(lower)} Hz."
                        if lower
                        else f"Cap the refresh rate first only if a matching {maximum} Hz progressive mode exists; "
                        f"capping to {maximum} Hz would remove all eligible progressive modes >=50 Hz."
                    )
                    raise ValueError(
                        f"{where}HDMI VRR below 100 Hz must follow the fastest eligible progressive mode "
                        f"(currently {self.hdmi_base:.3f} Hz; available progressive rates: {rates_text}). "
                        f"{drop_note} Choose one of those rates or a maximum of 100 Hz or higher."
                    )
                # Linux aliases can rule out a mode-relative fallback but
                # cannot supply the listed timing needed for an explicit limit.
                if (
                    minimum > max(self.hdmi_base, float(math.floor(self.hdmi_base + 0.5)))
                    or (high and max(self.hdmi_base, self.hdmi_alias_ceiling) > high)
                ):
                    requested = None
                maximum = 0
            elif keep_short and len(payload) == 9 and not high:
                # No room for byte 10. The caller has verified the listed
                # ceiling and checks Linux projections on the completed edit.
                maximum = 0
            if requested:
                return _vrr_payload(payload, minimum, maximum)

        return _vrr_payload(payload, 0, 0)

    def amd(self, payload: bytes, *, location: str = "") -> bytes:
        where = f"{location}: " if location else ""
        amd = _parse_amd_vsdb(payload)
        if not amd.freesync_supported:
            return payload
        if len(payload) > AMD_DRM_MAX_LENGTH:
            raise ValueError(
                f"{where}Cannot verify a FreeSync range in a {len(payload)}-byte AMD block "
                f"(AMD blocks longer than {AMD_DRM_MAX_LENGTH} bytes are ignored by Linux DRM). "
                "Trim or replace this AMD FreeSync block before adjusting VRR."
            )
        low, high = amd.min_refresh_rate_hz, amd.max_refresh_rate_hz
        requested = self.range("AMD FreeSync", low, high, location=location)
        return _freesync_payload(payload, *(requested or (low, high)), enabled=bool(requested), restrict=True)

    def displayid(
        self, r: Record, available: set[int], removed: set[int], *, location: str = "",
    ) -> bytes | None:
        if r.tag not in (9, 0x25, 0x2B):
            return r.payload
        where = f"{location}: " if location else ""
        validate_displayid_record(r, content=True)
        flags = r.revision or 0
        if r.tag == 0x2B:
            rows = []
            for x in displayid_slots(r.tag, flags, r.payload):
                high = 1 + x[3] + ((x[4] & 3) << 8)
                goal = self.range("DisplayID Adaptive-Sync", x[2], high, zero_floor=True, location=location)
                if not goal:
                    continue
                minimum, maximum = goal
                if minimum > 255:
                    raise ValueError(
                        f"{where}DisplayID Adaptive-Sync minimum ({minimum} Hz) cannot exceed 255 Hz. "
                        "Choose a minimum of 255 Hz or lower."
                    )
                if self.minimum is not None:
                    if maximum not in available:
                        avail_text = format_choices(f"{rate} Hz" for rate in sorted(available)) or "none"
                        raise ValueError(
                            f"{where}DisplayID Adaptive-Sync maximum ({maximum} Hz) needs a matching CVT-RB3 timing "
                            f"(available CVT-RB3 rates: {avail_text}). "
                            f"Add a {maximum} Hz CVT-RB3 Type X timing or choose an available rate."
                        )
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
            data[10], data[11] = self.continuous(t.min_hz, t.max_hz, location=location)
        else:
            goal = self.range("DisplayID dynamic video", t.min_hz, t.max_hz, zero_floor=True, location=location)
            if not goal:
                return None
            minimum, maximum = goal
            if minimum > 255:
                raise ValueError(
                    f"{where}DisplayID dynamic video minimum ({minimum} Hz) cannot exceed 255 Hz. "
                    "Choose a minimum of 255 Hz or lower."
                )
            data[6], data[7] = minimum, maximum & 255
            if flags & 7:
                data[8] = data[8] & ~3 | (maximum >> 8)
        return bytes(data)

    def apply(self, edid: EdidData, *, prior: Inventory | None = None) -> EdidData:
        adaptive = self.minimum is not None and drm_vrr_range(edid) is not None
        active = adaptive
        cta_locs, did_locs = _locate_cta_and_displayid(edid)
        keep_short = _has_tight_short_forum(
            edid, self.maximum, self.hdmi_base, self.hdmi_ceiling, self.prior_hdmi_ceiling,
        )

        def cta(r: Record) -> bytes:
            nonlocal active
            loc = cta_locs.get(r.wire, "CTA")
            if _is_forum(r):
                active |= _parse_hf_vsdb(r.payload).vrr_enabled
                return encode_cta(r.tag, self.forum(r.payload, keep_short=keep_short, location=loc))
            if r.tag == 3 and r.payload.startswith(OUI_AMD):
                active |= _parse_amd_vsdb(r.payload).freesync_supported
                return encode_cta(r.tag, self.amd(r.payload, location=loc))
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
            return self.displayid(r, available, removed, location=did_locs.get(r.wire, "DisplayID"))

        try:
            updated = rewrite_collections(edid, cta)
        except ExtensionSpaceError:
            # Retry from the original only if a mode-dependent maximum is exact or nominally equal.
            nominal_base = math.floor(self.hdmi_base + 0.5)
            if not self.minimum or self.maximum < 100 or self.maximum not in (self.hdmi_base, nominal_base):
                raise
            keep_short = True
            updated = rewrite_collections(edid, cta)
        result = rewrite_displayid(updated, displayid)
        if self.minimum and not active:
            raise ValueError(
                "No enabled HDMI, AMD, DisplayID or Linux adaptive refresh range was found. "
                "Enable variable refresh on a supported block first, or keep variable refresh disabled."
            )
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
