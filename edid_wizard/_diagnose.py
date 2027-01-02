"""Read-only bottleneck and mode-pruning analyzer for display capability probing."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal

from ._capabilities import cta_420_vics
from ._frl import MAX_MODELED_RATE, audio_stream_for_edid, chunk_bytes, diagnose_dsc_fit, diagnose_uncompressed_fit
from ._signal_contract import SignalReading
from ._validation_contract import (
    NOMINAL_RATE_TOLERANCE_HZ,
    FrlFailureReason,
    FrlFitResult,
    h_rate_within_integer_bounds,
    rate_within_integer_bounds,
)
from .diagnostics import drm_mode_omission
from .parser import EdidData
from .parser.cta import FRL_GBPS
from .parser.displayid import displayid_version_issue
from .parser.models import (
    ColorimetryData,
    CtaBlock,
    DisplayDevice,
    DisplayIdBlock,
    DisplayIdRange,
    DisplayInfoBlock,
    DisplayRangeLimits,
    DolbyVisionVsdb,
    HdmiVsdb,
    HdrStaticMetadata,
    HfVsdb,
    ShortAudioDescriptor,
)
from .signals import Mode, Signal, inventory
from .timing import TimingParams, calculate_cvt_rb, calculate_cvt_rb2
from .validation import LinkLimits, link_limits

_KERNEL_MODE_RE = re.compile(
    r"^\s*(\d{1,5})\s*[x×]\s*(\d{1,5})\s*([ip])?(?:\s*[@\s]\s*(\d{1,4}(?:\.\d{1,6})?)\s*(?:hz)?([ip])?)?\s*$",
    re.IGNORECASE | re.ASCII,
)
_FRL_LABEL_RE = re.compile(
    r"\bfrl\s*([1-9])\b(?!\s*(?:g(?:bit/s|bps|t/s)|mhz|khz|[x×]\s*\d))",
    re.IGNORECASE | re.ASCII,
)
_FRL_RATE_LANES_RE = re.compile(
    r"\b(\d{1,3}(?:\.\d{1,4})?)\s*g\s*([1-8])\s*l\b",
    re.IGNORECASE | re.ASCII,
)
_FRL_RATE_LANES_MAP: dict[tuple[float, int], int] = {
    (3.0, 3): 1,
    (6.0, 3): 2,
    (6.0, 4): 3,
    (8.0, 4): 4,
    (10.0, 4): 5,
    (12.0, 4): 6,
    (16.0, 4): 7,
    (20.0, 4): 8,
    (24.0, 4): 9,
}
_FRL_AGGREGATE_LANES_MAP: dict[tuple[float, int], int] = {
    (9.0, 3): 1,
    (18.0, 3): 2,
    (24.0, 4): 3,
    (32.0, 4): 4,
    (40.0, 4): 5,
    (48.0, 4): 6,
    (64.0, 4): 7,
    (80.0, 4): 8,
    (96.0, 4): 9,
}
_GBPS_RE = re.compile(
    r"(?<![0-9.eE+-])\b(\d{1,4}(?:\.\d{1,6})?)\s*g(?:bit/s|bps|t/s)\b",
    re.IGNORECASE | re.ASCII,
)
_MHZ_RE = re.compile(
    r"(?<![0-9.eE+-])\b(\d{1,5}(?:\.\d{1,6})?)\s*mhz\b",
    re.IGNORECASE | re.ASCII,
)
_LANES_RE = re.compile(
    r"(?:\b([1-8])\s*lanes?\b|[x×]\s*([1-8])\b|\b([1-8])\s*[x×](?=\s*\d))",
    re.IGNORECASE | re.ASCII,
)
_PER_LANE_HINT_RE = re.compile(
    r"(?:[x×]\s*[1-8]\b|\b[1-8]\s*[x×]|/\s*lane\b|\bper\s*lane\b)",
    re.IGNORECASE | re.ASCII,
)
_DP_CONNECTOR_RE = re.compile(r"(?:^|[-_])(?:E?DP|DISPLAYPORT)(?:$|[-_\d])", re.ASCII)
_NON_DP_CONNECTOR_RE = re.compile(
    r"(?:^|[-_])(?:HDMI|DVI|VGA|LVDS|DSI|TV|SVIDEO|COMPOSITE|ANALOG|VIRTUAL|WRITEBACK)(?:$|[-_\d])",
    re.ASCII,
)
_DP_NAMED_RATES_GBPS: tuple[tuple[str, float], ...] = (
    ("uhbr20", 20.0),
    ("uhbr13.5", 13.5),
    ("uhbr10", 10.0),
    ("hbr3", 8.1),
    ("hbr2", 5.4),
    ("hbr", 2.7),
    ("rbr", 1.62),
)
_SEVERITY_ORDER: dict[str, int] = {"danger": 0, "warning": 1, "info": 2}
_VALID_FRL_BPCS = (8, 10, 12, 16)
_HDMI_DSC_SLICE_CANDIDATES = (1, 2, 4, 8, 12, 16)
_BASIC_AUDIO_HZ = 48_000
_BASIC_AUDIO_PACKETS = 1
_PRUNED_FORMAT_LIMIT = 12
_PRUNED_REASON_LABELS: dict[str, str] = {
    "driver_filtered": "filtered by Linux DRM",
    "interlaced_or_driver_filtered": "interlaced mode",
    "audio_blanking_shortfall": "HDMI audio blanking shortfall",
    "over_frl_budget": "over HDMI FRL budget",
    "over_tmds_budget": "over HDMI TMDS budget",
    "active_link_capped": "capped by active link",
    "over_range_clock": "over base EDID clock limit",
    "over_range_vrate": "over base EDID refresh limit",
    "over_range_hrate": "over base EDID horizontal rate limit",
    "unknown_kernel_filter": "filtered by driver or compositor",
}


@dataclass(frozen=True)
class PrunedMode:
    """An EDID mode missing from kernel /sys/class/drm/.../modes with probable reason."""

    width: int
    height: int
    refresh_hz: float
    label: str
    source: str
    pixel_clock_khz: int
    reason_code: str
    reason_text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "refresh_hz": self.refresh_hz,
            "label": self.label,
            "source": self.source,
            "pixel_clock_khz": self.pixel_clock_khz,
            "reason_code": self.reason_code,
            "reason_text": self.reason_text,
        }


@dataclass(frozen=True)
class Recommendation:
    """Actionable Quick Fix recommendation with prefill parameters."""

    id: str
    title: str
    summary: str
    wizard_id: str
    prefill: dict[str, Any]
    experimental: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "wizard_id": self.wizard_id,
            "prefill": dict(self.prefill),
            "experimental": self.experimental,
        }


@dataclass(frozen=True)
class DiagnosticFinding:
    """Plain-English diagnostic observation about EDID, kernel, or link limits."""

    severity: Literal["info", "warning", "danger"]
    code: str
    title: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "title": self.title,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class BottleneckReport:
    """Structured read-only analysis of why a display or mode is capped."""

    connector: str | None
    display_name: str
    edid_sha256: str
    target: dict[str, Any] | None
    edid_mode_count: int
    kernel_mode_count: int | None
    pruned_modes: tuple[PrunedMode, ...]
    active_signal: dict[str, Any] | None
    link_summary: dict[str, Any]
    audio_overhead: dict[str, Any]
    findings: tuple[DiagnosticFinding, ...]
    recommendations: tuple[Recommendation, ...]
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "connector": self.connector,
            "display_name": self.display_name,
            "edid_sha256": self.edid_sha256,
            "target": dict(self.target) if self.target is not None else None,
            "edid_mode_count": self.edid_mode_count,
            "kernel_mode_count": self.kernel_mode_count,
            "pruned_modes": [item.to_dict() for item in self.pruned_modes],
            "active_signal": dict(self.active_signal) if self.active_signal is not None else None,
            "link_summary": dict(self.link_summary),
            "audio_overhead": dict(self.audio_overhead),
            "findings": [item.to_dict() for item in self.findings],
            "recommendations": [item.to_dict() for item in self.recommendations],
            "summary": self.summary,
        }


@dataclass(frozen=True)
class _ParsedKernelModes:
    resolution_only: frozenset[tuple[int, int, bool]]
    explicit_rates: frozenset[tuple[int, int, int, bool]]
    resolution_only_count: int
    explicit_rate_count: int

    def matches(self, width: int, height: int, refresh_hz: float, interlaced: bool) -> bool:
        return (width, height, interlaced) in self.resolution_only or (
            width,
            height,
            round(refresh_hz),
            interlaced,
        ) in self.explicit_rates


@dataclass(frozen=True)
class _ModeGroup:
    key: tuple[int, int, int, bool]
    representative: Mode
    modes: tuple[Mode, ...]
    drm_omission: str
    is_420_only: bool
    has_420: bool


def _mode_key(signal: Signal) -> tuple[int, int, int, bool]:
    return (signal.width, signal.height, round(signal.rate), signal.interlaced)


def _clock_int_khz(value: int | Fraction) -> int:
    return int(round(value))


def _clock_mhz(value: int | Fraction) -> float:
    return float(value) / 1000.0


def _frl_gbps(code: int) -> int:
    return FRL_GBPS[code] if 0 <= code < len(FRL_GBPS) else 0


def _pruned_reason_label(code: str) -> str:
    return _PRUNED_REASON_LABELS.get(code, code.replace("_", " "))


def _hdmi_wire_bpc(bpc: int) -> int:
    """Normalize HDMI wire color depth (8 bpc floor; 14 bpc travels as 16 bpc Deep Color)."""
    if bpc <= 8:
        return 8
    if bpc in (10, 12, 16):
        return bpc
    if bpc < 10:
        return 10
    if bpc < 12:
        return 12
    return 16


def _can_train_frl(limits: LinkLimits) -> bool:
    """Mirror validation.py:_can_train_frl and legacy HDMI VSDB prerequisite."""
    return (
        limits.hdmi
        and limits.scdc
        and 340 < limits.forum_mhz <= 600
        and 0 < limits.frl < len(FRL_GBPS)
        and (limits.frl == 1 or limits.forum_mhz == 600)
    )


def _effective_frl_rate(limits: LinkLimits) -> int:
    return limits.frl if _can_train_frl(limits) else 0


def _effective_tmds_mhz(limits: LinkLimits) -> int:
    """Mirror validation.py:_clock_limits (165 MHz 5/6-byte VSDB default + SCDC gate)."""
    if not limits.hdmi:
        return 165 if limits.forum_present else 0
    legacy = min(limits.tmds_mhz or 165, 340)
    if limits.scdc and 340 < limits.forum_mhz <= 600:
        return limits.forum_mhz
    return legacy


def _base_raw_range_descriptor(edid: EdidData) -> bytes | None:
    base = edid.base.raw
    for offset in range(54, 126, 18):
        row = base[offset : offset + 18]
        if row[:2] == b"\0\0" and row[3] == 0xFD:
            return row
    return None


def _effective_base_range_bounds(
    edid: EdidData,
    known_signals: Sequence[Signal],
) -> tuple[float, float, float]:
    """Return effective (max_v_hz, max_h_khz, max_clock_mhz) honoring EDID 1.3 255-saturation."""
    range_limits = edid.base.display_range_limits
    if range_limits is None:
        return 0.0, 0.0, 0.0
    max_v = float(range_limits.max_v_rate_hz)
    max_h = float(range_limits.max_h_rate_khz)
    max_clk = float(range_limits.max_pixel_clock_mhz)
    if edid.base.edid_revision < 4:
        if max_h == 255.0:
            max_h = max([max_h, *(sig.h_rate_khz for sig in known_signals)])
        if max_v == 255.0:
            max_v = max([max_v, *(sig.ceiling_hz for sig in known_signals)])
    raw_range = _base_raw_range_descriptor(edid)
    if raw_range is not None and len(raw_range) >= 10 and raw_range[9] == 0xFF and max_clk >= 2550.0:
        max_clk = max([2550.0, *(float(sig.pixel_clock_khz) / 1000.0 for sig in known_signals)])
    return max_v, max_h, max_clk


def _with_min_hblank(signal: Signal, min_hblank: int) -> Signal:
    """Return a signal widened to at least min_hblank px (8 px quantum) for synthetic capacity checks."""
    needed = max(signal.h_blanking, ((min_hblank + 7) // 8) * 8)
    if needed <= signal.h_blanking or signal.h_total <= 0 or signal.v_total <= 0 or signal.hz <= 0:
        return signal
    new_h_total = signal.width + needed
    new_clock_khz = math.ceil(signal.hz * new_h_total * signal.v_total / 1000.0)
    return Signal(
        width=signal.width,
        height=signal.height,
        hz=signal.hz,
        interlaced=signal.interlaced,
        pixel_clock_khz=new_clock_khz,
        h_total=new_h_total,
        v_total=signal.v_total,
        nominal_hz=signal.nominal_hz,
    )


def _diagnose_frl_for_target(
    signal: Signal,
    frl: int,
    *,
    only_420: bool,
    bpc: int,
    audio_hz: int,
    packets: int | Fraction,
    is_synthetic: bool,
) -> FrlFitResult:
    """Evaluate FRL fit, probing wider blanking so audio shortfalls never mask real capacity limits."""
    fit = diagnose_uncompressed_fit(
        signal, frl, only_420=only_420, bpc=bpc, audio_hz=audio_hz, packets_per_sample=packets,
    )
    if fit.fits or fit.reason != "audio_blanking_shortfall":
        return fit
    factor = Fraction(bpc, 16 if only_420 else 8)
    probe_sig = signal
    probe = fit
    for _ in range(2):
        min_px = math.ceil(probe.required_blank_tribytes / factor)
        widened = _with_min_hblank(probe_sig, min_px)
        if widened == probe_sig:
            break
        probe_sig = widened
        probe = diagnose_uncompressed_fit(
            probe_sig, frl, only_420=only_420, bpc=bpc, audio_hz=audio_hz, packets_per_sample=packets,
        )
        if probe.fits or probe.reason != "audio_blanking_shortfall":
            break
    if is_synthetic:
        return probe
    if not probe.fits and probe.reason != "audio_blanking_shortfall":
        return probe
    return fit


def _min_frl_for_signal(
    signal: Signal,
    *,
    bpc: int,
    only_420: bool,
    audio_hz: int,
    packets_per_sample: int | Fraction,
    allow_widen: bool = True,
) -> int | None:
    hdmi_bpc = _hdmi_wire_bpc(bpc)
    if hdmi_bpc not in _VALID_FRL_BPCS or signal.pixel_clock_khz <= 0 or signal.h_total <= 0:
        return None
    for rate in range(1, MAX_MODELED_RATE + 1):
        if _diagnose_frl_for_target(
            signal,
            rate,
            only_420=only_420,
            bpc=hdmi_bpc,
            audio_hz=audio_hz,
            packets=packets_per_sample,
            is_synthetic=allow_widen,
        ).fits:
            return rate
    return None


def _parse_kernel_modes(entries: Sequence[str]) -> _ParsedKernelModes:
    resolution_only: set[tuple[int, int, bool]] = set()
    explicit_rates: set[tuple[int, int, int, bool]] = set()
    for raw in entries:
        match = _KERNEL_MODE_RE.match(raw)
        if not match:
            continue
        width = int(match.group(1))
        height = int(match.group(2))
        if not (1 <= width <= 65535 and 1 <= height <= 65535):
            continue
        scan = (match.group(3) or match.group(5) or "").lower()
        interlaced = scan == "i"
        hz_text = match.group(4)
        if hz_text is None:
            resolution_only.add((width, height, interlaced))
        else:
            try:
                hz_val = float(hz_text)
            except (ValueError, OverflowError):
                continue
            if not math.isfinite(hz_val) or hz_val <= 0 or hz_val > 10000:
                continue
            explicit_rates.add((width, height, round(hz_val), interlaced))
    return _ParsedKernelModes(
        resolution_only=frozenset(resolution_only),
        explicit_rates=frozenset(explicit_rates),
        resolution_only_count=len(resolution_only),
        explicit_rate_count=len(explicit_rates),
    )


def _safe_drm_omission(edid: EdidData, mode: Mode) -> str:
    try:
        return drm_mode_omission(edid, mode) or ""
    except (IndexError, KeyError, ValueError):
        return ""


def _group_edid_modes(edid: EdidData, modes: Sequence[Mode], y420_vics: set[int]) -> list[_ModeGroup]:
    buckets: dict[tuple[int, int, int, bool], list[Mode]] = {}
    for mode in modes:
        key = _mode_key(mode.signal)
        buckets.setdefault(key, []).append(mode)
    groups: list[_ModeGroup] = []
    for key, items in buckets.items():
        omissions = [_safe_drm_omission(edid, item) for item in items]
        visible = [item for item, reason in zip(items, omissions, strict=True) if not reason]
        pool = visible if visible else items
        rep = max(
            pool,
            key=lambda item: (not item.source.endswith("4:2:0 only"), float(item.signal.pixel_clock_khz)),
        )
        all_omitted = bool(omissions) and all(omissions)
        omission_text = omissions[0] if all_omitted else ""
        is_420_only = all(item.source.endswith("4:2:0 only") for item in items)
        has_420 = is_420_only or any(
            item.ycbcr420
            or (
                item.code is not None
                and item.source.endswith("VIC")
                and not item.source.endswith("HDMI VIC")
                and item.code in y420_vics
            )
            for item in items
        )
        groups.append(
            _ModeGroup(
                key=key,
                representative=rep,
                modes=tuple(items),
                drm_omission=omission_text,
                is_420_only=is_420_only,
                has_420=has_420,
            )
        )
    return groups


def _is_dp_connector(connector: str | None, signal: SignalReading | None, edid: EdidData) -> bool:
    if connector:
        upper = connector.upper()
        if _DP_CONNECTOR_RE.search(upper):
            return True
        if _NON_DP_CONNECTOR_RE.search(upper):
            return False
    features = edid.base.features
    if features is not None and features.video_input.interface in ("HDMI-a", "HDMI-b", "DVI"):
        return False
    if features is not None and features.video_input.interface == "DisplayPort":
        return True
    return signal is not None and any(
        value is not None
        for value in (signal.dp_lanes, signal.dp_rate, signal.dp_fec_capable, signal.dp_dsc_capable, signal.dp_mst)
    )


def _detect_link_interface(
    connector: str | None,
    edid: EdidData,
    limits: LinkLimits,
    is_dp: bool,
) -> str:
    if is_dp:
        return "DisplayPort"
    if connector:
        upper = connector.upper()
        for token, label in (
            ("HDMI", "HDMI"),
            ("DVI", "DVI"),
            ("VGA", "VGA"),
            ("LVDS", "LVDS"),
            ("DSI", "DSI"),
            ("SVIDEO", "S-Video"),
            ("COMPOSITE", "Composite"),
            ("TV", "TV"),
        ):
            if re.search(rf"(?:^|[-_]){token}(?:$|[-_\d])", upper, re.ASCII):
                return label
    features = edid.base.features
    if features is not None:
        if not features.video_input.is_digital:
            return "Analog"
        iface = features.video_input.interface
        if iface in ("HDMI-a", "HDMI-b"):
            return "HDMI"
        if iface == "DVI":
            return "DVI"
        if iface == "MDDI":
            return "MDDI"
    if limits.hdmi or limits.forum_present:
        return "HDMI"
    return "Digital"


def _parse_dp_lanes(text: str | None) -> int | None:
    if not text:
        return None
    match = _LANES_RE.search(text)
    if not match:
        return None
    raw = match.group(1) or match.group(2) or match.group(3)
    if not raw:
        return None
    lanes = int(raw)
    return lanes if 1 <= lanes <= 4 else None


def _parse_dp_lane_rate_gbps(text: str | None) -> float | None:
    if not text:
        return None
    lower = text.lower()
    for token, rate in _DP_NAMED_RATES_GBPS:
        if token in lower:
            return rate
    match = _GBPS_RE.search(text)
    if match:
        try:
            value = float(match.group(1))
        except (ValueError, OverflowError):
            return None
        if math.isfinite(value) and 1.0 <= value <= 25.0:
            return value
    return None


def _dp_dsc_capable(signal: SignalReading | None) -> bool | None:
    """Return True if DP DSC is supported or active, False if explicitly unsupported, None if unknown."""
    if signal is None:
        return None
    if signal.dp_dsc_capable is True or signal.dsc_active is True:
        return True
    if signal.dp_dsc_capable is False:
        return False
    return None


def _dp_effective_bandwidth_gbps(
    signal: SignalReading | None,
) -> tuple[float | None, float | None, float | None]:
    """Return (lane_rate_gbps, uncompressed_effective_gbps, dsc_effective_gbps) for active DP."""
    if signal is None:
        return None, None, None
    lane_rate = _parse_dp_lane_rate_gbps(signal.dp_rate) or _parse_dp_lane_rate_gbps(signal.link_rate)
    lanes = signal.dp_lanes
    if lanes is None:
        lanes = _parse_dp_lanes(signal.link_rate) or _parse_dp_lanes(signal.dp_rate)
    if lane_rate is None or lanes is None or lanes <= 0:
        return lane_rate, None, None
    raw_gbps = lane_rate * lanes
    if lane_rate >= 10.0:
        # 128b/132b coding for UHBR10/13.5/20 already incorporates FEC.
        effective = raw_gbps * (128.0 / 132.0)
        return lane_rate, effective, effective
    # 8b/10b coding for RBR/HBR/HBR2/HBR3; FEC adds ~2.4% overhead when enabled or when DSC runs.
    base_effective = raw_gbps * 0.8
    dsc_effective = base_effective * 0.976
    effective = dsc_effective if (signal.dp_fec_capable or signal.dsc_active is True) else base_effective
    return lane_rate, effective, dsc_effective


def _parse_hdmi_active_link(link_rate: str | None) -> tuple[int | None, float | None, bool]:
    """Return (frl_code_if_known, aggregate_or_tmds_gbps, is_tmds_mode)."""
    if not link_rate:
        return None, None, False
    lower = link_rate.lower()
    is_tmds = "tmds" in lower
    frl_match = _FRL_LABEL_RE.search(link_rate)
    if frl_match:
        code = int(frl_match.group(1))
        if 1 <= code < len(FRL_GBPS):
            return code, float(FRL_GBPS[code]), False
    rate_lanes_match = _FRL_RATE_LANES_RE.search(link_rate)
    if rate_lanes_match:
        try:
            per_lane = float(rate_lanes_match.group(1))
            lanes = int(rate_lanes_match.group(2))
        except (ValueError, OverflowError):
            return None, None, False
        if not (math.isfinite(per_lane) and per_lane > 0 and lanes > 0):
            return None, None, False
        mapped_code = _FRL_RATE_LANES_MAP.get((per_lane, lanes))
        if mapped_code is not None and 1 <= mapped_code < len(FRL_GBPS):
            return mapped_code, float(FRL_GBPS[mapped_code]), False
        total = per_lane * lanes
        if math.isfinite(total) and total > 0:
            return None, total, False
        return None, None, False
    gbps_match = _GBPS_RE.search(link_rate)
    if gbps_match:
        try:
            gbps = float(gbps_match.group(1))
        except (ValueError, OverflowError):
            return None, None, is_tmds
        if not (math.isfinite(gbps) and gbps > 0):
            return None, None, is_tmds
        lanes_match = _LANES_RE.search(link_rate)
        lanes = 0
        if lanes_match:
            lane_str = lanes_match.group(1) or lanes_match.group(2) or lanes_match.group(3)
            lanes = int(lane_str) if lane_str else 0
        if lanes > 0 and not is_tmds:
            per_lane_hint = bool(_PER_LANE_HINT_RE.search(link_rate))
            per_lane_code = _FRL_RATE_LANES_MAP.get((gbps, lanes))
            agg_code = _FRL_AGGREGATE_LANES_MAP.get((gbps, lanes))
            if per_lane_code is not None and agg_code is not None:
                # Only (24.0, 4) appears in both maps: "FRL 24 Gbps (4 lanes)" is aggregate FRL3
                # unless explicit multiplication ("x", "/lane", "per lane") indicates per-lane.
                if "frl" in lower and not per_lane_hint:
                    return agg_code, float(FRL_GBPS[agg_code]), False
                return per_lane_code, float(FRL_GBPS[per_lane_code]), False
            if per_lane_code is not None:
                return per_lane_code, float(FRL_GBPS[per_lane_code]), False
            if agg_code is not None and not per_lane_hint:
                return agg_code, float(FRL_GBPS[agg_code]), False
            if per_lane_hint or gbps <= 24.0:
                total = gbps * lanes
                if math.isfinite(total) and total > 0:
                    return None, total, False
                return None, None, False
        return None, gbps, is_tmds
    mhz_match = _MHZ_RE.search(link_rate)
    if mhz_match:
        try:
            mhz = float(mhz_match.group(1))
        except (ValueError, OverflowError):
            return None, None, is_tmds
        if not (math.isfinite(mhz) and mhz > 0):
            return None, None, is_tmds
        # TMDS carries 3 data channels at 10 bits per character (8-bit payload).
        tmds_gbps = mhz * 30.0 / 1000.0
        if math.isfinite(tmds_gbps) and tmds_gbps > 0:
            return None, tmds_gbps, True
        return None, None, True
    if is_tmds:
        return None, 18.0, True
    return None, None, False


def _collect_audio_overhead(edid: EdidData) -> dict[str, Any]:
    audio_hz, packets = audio_stream_for_edid(edid)
    sads: list[ShortAudioDescriptor] = []
    for ext in edid.extensions:
        block = ext.decoded
        if isinstance(block, CtaBlock):
            if block.audio_data_block:
                sads.extend(block.audio_data_block)
            else:
                for rec in block.records:
                    if rec.tag == 1 and isinstance(rec.decoded, list):
                        sads.extend(item for item in rec.decoded if isinstance(item, ShortAudioDescriptor))
        elif isinstance(block, DisplayIdBlock):
            for nested in block.nested_cta_records:
                if nested.tag == 1 and isinstance(nested.decoded, list):
                    sads.extend(item for item in nested.decoded if isinstance(item, ShortAudioDescriptor))
    has_audio = audio_hz > 0
    max_channels = max((sad.max_channels or 0 for sad in sads), default=0)
    if has_audio and max_channels == 0:
        max_channels = 2
    non_stereo_sads = sum(
        1
        for sad in sads
        if sad.format_code != 1
        or (sad.max_channels or 0) > 2
        or any(rate > 48.0 for rate in sad.sample_rates_khz)
    )
    can_reclaim = audio_hz > _BASIC_AUDIO_HZ or packets > _BASIC_AUDIO_PACKETS
    pkt_value: int | float
    if isinstance(packets, Fraction):
        pkt_value = packets.numerator if packets.denominator == 1 else round(float(packets), 3)
    else:
        pkt_value = int(packets)
    if not has_audio:
        note = "No CTA audio declared — zero audio blanking overhead."
    elif can_reclaim:
        note = (
            f"Up to {audio_hz / 1000:g} kHz audio ({pkt_value} packet/sample across {len(sads)} SAD(s)); "
            "trimming to basic 2-channel 48 kHz stereo can reclaim blanking budget."
        )
    else:
        note = f"Basic audio only ({audio_hz / 1000:g} kHz, {pkt_value} packet/sample across {len(sads)} SAD(s))."
    return {
        "has_audio": has_audio,
        "max_sample_rate_hz": int(audio_hz),
        "packets_per_sample": pkt_value,
        "max_channels": max_channels,
        "sad_count": len(sads),
        "non_stereo_sad_count": non_stereo_sads,
        "can_reclaim_blanking": can_reclaim,
        "summary": note,
    }


def _build_link_summary(
    edid: EdidData,
    limits: LinkLimits,
    signal: SignalReading | None,
    connector: str | None,
    y420_count: int,
) -> dict[str, Any]:
    range_limits: DisplayRangeLimits | None = edid.base.display_range_limits
    has_displayid = any(isinstance(ext.decoded, DisplayIdBlock) for ext in edid.extensions)
    is_dp = _is_dp_connector(connector, signal, edid)
    link_interface = _detect_link_interface(connector, edid, limits, is_dp)
    max_tmds_mhz = _effective_tmds_mhz(limits)
    effective_frl = _effective_frl_rate(limits)
    max_frl_gbps = _frl_gbps(limits.frl)
    dsc_frl_gbps = _frl_gbps(limits.dsc_frl)
    vrr_min = limits.vrr_min or None
    vrr_max = limits.vrr_max if (limits.vrr_min or limits.vrr_max) else None
    did_adaptive_min: int | None = None
    did_adaptive_max: int | None = None
    for ext in edid.extensions:
        if isinstance(ext.decoded, DisplayIdBlock):
            for entry in ext.decoded.adaptive_sync:
                if did_adaptive_min is None or entry.min_hz < did_adaptive_min:
                    did_adaptive_min = entry.min_hz
                if did_adaptive_max is None or entry.max_hz > did_adaptive_max:
                    did_adaptive_max = entry.max_hz
    summary: dict[str, Any] = {
        "max_frl_rate": limits.frl,
        "effective_frl_rate": effective_frl,
        "max_frl_gbps": max_frl_gbps,
        "max_tmds_mhz": max_tmds_mhz,
        "legacy_tmds_mhz": limits.tmds_mhz,
        "forum_tmds_mhz": limits.forum_mhz,
        "vrr_min_hz": vrr_min,
        "vrr_max_hz": vrr_max,
        "amd_vrr_min_hz": limits.amd_min or None,
        "amd_vrr_max_hz": limits.amd_max or None,
        "displayid_adaptive_sync_min_hz": did_adaptive_min,
        "displayid_adaptive_sync_max_hz": did_adaptive_max,
        "dsc_1p2": bool(limits.dsc_flags & 0x80),
        "dsc_frl_rate": limits.dsc_frl,
        "dsc_frl_gbps": dsc_frl_gbps,
        "dsc_max_slices": limits.dsc_slices,
        "dsc_slice_clock_mhz": limits.dsc_mhz,
        "scdc_present": limits.scdc,
        "has_hdmi_vsdb": limits.hdmi,
        "has_hf_vsdb": limits.forum_present,
        "has_displayid": has_displayid,
        "range_min_v_hz": range_limits.min_v_rate_hz if range_limits else None,
        "range_max_v_hz": range_limits.max_v_rate_hz if range_limits else None,
        "range_min_h_khz": range_limits.min_h_rate_khz if range_limits else None,
        "range_max_h_khz": range_limits.max_h_rate_khz if range_limits else None,
        "range_max_clock_mhz": range_limits.max_pixel_clock_mhz if range_limits else None,
        "ycbcr420_modes_count": y420_count,
        "active_link_rate": signal.link_rate if signal is not None else None,
        "active_bpc": signal.bpc if signal is not None else None,
        "active_pixel_format": signal.pixel_format if signal is not None else None,
        "active_dsc": signal.dsc_active if signal is not None else None,
        "debugfs_access_limited": bool(signal.debugfs_access_limited) if signal is not None else False,
        "is_dp_connector": is_dp,
        "link_interface": link_interface,
    }
    if is_dp:
        summary["dp_lanes"] = signal.dp_lanes if signal is not None else None
        summary["dp_rate"] = signal.dp_rate if signal is not None else None
        summary["dp_fec_capable"] = signal.dp_fec_capable if signal is not None else None
        summary["dp_dsc_capable"] = signal.dp_dsc_capable if signal is not None else None
        summary["dp_mst"] = signal.dp_mst if signal is not None else None
    return summary


def _compute_target_timing(
    width: int,
    height: int,
    refresh_hz: float,
    *,
    prefer_rb1: bool = False,
) -> tuple[TimingParams | None, str]:
    if width <= 0 or height <= 0 or not math.isfinite(refresh_hz) or refresh_hz <= 0:
        return None, "invalid"
    order = (
        (("cvt-rb", calculate_cvt_rb), ("cvt-rb2", calculate_cvt_rb2))
        if prefer_rb1
        else (("cvt-rb2", calculate_cvt_rb2), ("cvt-rb", calculate_cvt_rb))
    )
    for name, fn in order:
        try:
            return fn(width, height, refresh_hz), name
        except ValueError:
            continue
    return None, "unavailable"


def _timing_to_signal(timing: TimingParams, target_hz: float) -> Signal:
    return Signal(
        width=timing.h_active,
        height=timing.v_active,
        hz=timing.refresh_rate,
        interlaced=timing.interlaced,
        pixel_clock_khz=timing.pixel_clock_khz,
        h_total=timing.h_total,
        v_total=timing.v_total,
        nominal_hz=target_hz,
    )


def _best_dsc_fit(
    signal: Signal,
    limits: LinkLimits,
    audio_hz: int,
    packets: int | Fraction,
    *,
    bpc: int = 8,
    only_420: bool = False,
) -> FrlFitResult | None:
    """Check HDMI 2.1 DSC fit enforcing sink limits matching validation.py:_dsc_retention_check."""
    if not (limits.dsc_flags & 0x80):
        return None
    hdmi_bpc = _hdmi_wire_bpc(bpc)

    def fail(reason: FrlFailureReason, detail: str) -> FrlFitResult:
        return FrlFitResult(
            fits=False,
            reason=reason,
            frl=limits.dsc_frl,
            only_420=only_420,
            bpc=hdmi_bpc,
            audio_hz=audio_hz if audio_hz >= 0 else 0,
            detail=detail,
        )

    if signal.interlaced:
        return fail("invalid_geometry", "DSC is not supported for interlaced timings.")
    if not _can_train_frl(limits):
        return fail("unsupported_rate", "DSC requires HDMI FRL training with SCDC enabled.")
    if not (0 < limits.dsc_frl <= limits.frl):
        return fail("unsupported_rate", "DSC FRL rate is unavailable for the advertised FRL link.")
    if only_420 and not (limits.dsc_flags & 0x40):
        return fail("unsupported_rate", "HF-VSDB/SCDB does not advertise DSC Native 4:2:0.")
    required_bpc_bit = {10: 0x01, 12: 0x02, 16: 0x04}.get(hdmi_bpc, 0)
    if required_bpc_bit and not (limits.dsc_flags & required_bpc_bit):
        return fail("unsupported_rate", f"HF-VSDB/SCDB does not advertise DSC {hdmi_bpc} bpc support.")
    if signal.h_total <= 0 or signal.pixel_clock_khz <= 0:
        return fail("invalid_geometry", "Timing lacks blanking/clock geometry required to verify DSC.")
    if limits.dsc_kib is None or limits.dsc_kib <= 0:
        return fail(
            "invalid_geometry",
            "HF-VSDB/SCDB omits DSC max chunk bytes, so the DSC line-buffer ceiling cannot be verified.",
        )
    if limits.dsc_slices <= 0 or limits.dsc_mhz <= 0:
        return fail("slice_geometry_invalid", "HF-VSDB/SCDB lacks a valid DSC slice count and slice clock.")

    dsc_frl = min(limits.dsc_frl, MAX_MODELED_RATE)
    divisor = 2 if only_420 else 1
    bpp_x16 = (6 if only_420 else 8) * 16
    mhz = 340 if signal.pixel_clock_khz <= 2_720_000 * divisor else 400
    per_slice_khz = min(mhz, limits.dsc_mhz) * 1000 * divisor
    line_limit = limits.dsc_kib * 1024
    width = signal.transmitted_width
    last_result: FrlFitResult | None = None

    for slices in _HDMI_DSC_SLICE_CANDIDATES:
        if slices > limits.dsc_slices:
            break
        if limits.dsc_slices == 16:
            if slices > 12:
                break
            if signal.pixel_clock_khz > slices * 340_000 * divisor:
                continue
        if signal.pixel_clock_khz > slices * per_slice_khz:
            continue
        slice_width = (width + slices - 1) // slices
        if only_420:
            slice_width += slice_width % 2
        if slice_width <= 0 or slice_width > 2720:
            continue
        if not (slices - 1) * slice_width < width <= slices * slice_width:
            continue
        needed = chunk_bytes(slices, slice_width, bpp_x16)
        if needed > line_limit:
            last_result = fail(
                "line_capacity_exceeded",
                f"DSC chunk size {needed} B exceeds sink buffer {line_limit} B ({limits.dsc_kib} KiB).",
            )
            continue
        result = diagnose_dsc_fit(
            signal,
            dsc_frl,
            slices,
            slice_width,
            bpp_x16,
            audio_hz=audio_hz,
            packets_per_sample=packets,
        )
        last_result = result
        if result.fits:
            return result
    return last_result or fail(
        "slice_geometry_invalid",
        f"No supported DSC slice configuration (up to {limits.dsc_slices} slices at {limits.dsc_mhz} MHz/slice) "
        "fits this timing.",
    )


def _target_from_inputs(
    groups: Sequence[_ModeGroup],
    target_width: int | None,
    target_height: int | None,
    target_hz: float | None,
    target_bpc: int,
) -> tuple[int, int, float, int, bool, Signal | None] | None:
    if target_width is not None and target_height is not None and target_hz is not None:
        if target_width <= 0 or target_height <= 0 or not math.isfinite(target_hz) or target_hz <= 0:
            return None
        matches = [
            group
            for group in groups
            if not group.representative.signal.interlaced
            and group.representative.signal.width == target_width
            and group.representative.signal.height == target_height
            and abs(group.representative.signal.rate - target_hz) <= NOMINAL_RATE_TOLERANCE_HZ
            and group.representative.signal.pixel_clock_khz > 0
            and group.representative.signal.h_total > 0
        ]
        matched_sig: Signal | None = None
        if matches:
            best_match = min(
                matches,
                key=lambda grp: (abs(grp.representative.signal.rate - target_hz), grp.is_420_only),
            )
            matched_sig = best_match.representative.signal
        return (target_width, target_height, float(target_hz), target_bpc, True, matched_sig)
    if not groups:
        return None
    progressive = [group for group in groups if not group.representative.signal.interlaced]
    candidates = progressive if progressive else list(groups)
    best = max(
        candidates,
        key=lambda group: (
            group.representative.signal.width * group.representative.signal.height,
            group.representative.signal.rate,
            float(group.representative.signal.pixel_clock_khz),
        ),
    )
    sig = best.representative.signal
    return (sig.width, sig.height, round(sig.rate, 3), target_bpc, False, sig)


def _evaluate_target(
    edid: EdidData,
    limits: LinkLimits,
    signal: SignalReading | None,
    is_dp: bool,
    audio_hz: int,
    packets: int | Fraction,
    spec: tuple[int, int, float, int, bool, Signal | None],
    effective_range_bounds: tuple[float, float, float],
) -> tuple[dict[str, Any], Signal | None, FrlFitResult | None, FrlFitResult | None]:
    width, height, hz, bpc, explicit, fallback_sig = spec
    if fallback_sig is not None and fallback_sig.pixel_clock_khz > 0 and fallback_sig.h_total > 0:
        est_signal: Signal | None = fallback_sig
        method = "edid"
    else:
        prefer_rb1 = not is_dp and (limits.hdmi or limits.forum_present) and audio_hz > 0
        timing, method = _compute_target_timing(width, height, hz, prefer_rb1=prefer_rb1)
        est_signal = _timing_to_signal(timing, hz) if timing is not None else fallback_sig

    is_synthetic = method != "edid"
    clock_khz = _clock_int_khz(est_signal.pixel_clock_khz) if est_signal is not None else 0
    clock_mhz = clock_khz / 1000.0
    h_rate_khz = est_signal.h_rate_khz if est_signal is not None else 0.0
    range_limits = edid.base.display_range_limits
    eff_max_v, eff_max_h, eff_max_clk = effective_range_bounds
    range_issues: list[str] = []
    if range_limits is not None:
        if range_limits.max_v_rate_hz > 0 and not rate_within_integer_bounds(
            0.0, hz, 0.0, eff_max_v, tolerance_hz=NOMINAL_RATE_TOLERANCE_HZ,
        ):
            range_issues.append(f"refresh {hz:g} Hz exceeds base EDID max {range_limits.max_v_rate_hz} Hz")
        if range_limits.max_h_rate_khz > 0 and h_rate_khz > 0 and not h_rate_within_integer_bounds(
            h_rate_khz, 0.0, eff_max_h,
        ):
            range_issues.append(
                f"line rate {h_rate_khz:.1f} kHz exceeds base EDID max {range_limits.max_h_rate_khz} kHz"
            )
        if range_limits.max_pixel_clock_mhz > 0 and clock_khz > 0 and clock_mhz > eff_max_clk + 0.5:
            range_issues.append(
                f"pixel clock {clock_mhz:.1f} MHz exceeds base EDID max {range_limits.max_pixel_clock_mhz:g} MHz"
            )

    hdmi_bpc = _hdmi_wire_bpc(bpc)
    max_tmds_mhz = _effective_tmds_mhz(limits)
    req_tmds_8 = clock_mhz
    req_tmds_bpc = clock_mhz * (hdmi_bpc / 8.0)
    req_tmds_420_8 = clock_mhz * 0.5
    req_tmds_420_bpc = clock_mhz * (hdmi_bpc / 16.0)
    has_valid_tmds_eval = clock_khz > 0 and max_tmds_mhz > 0
    tmds_rgb_8_ok: bool | None = (req_tmds_8 <= max_tmds_mhz + 0.5) if has_valid_tmds_eval else None
    tmds_rgb_bpc_ok: bool | None = (req_tmds_bpc <= max_tmds_mhz + 0.5) if has_valid_tmds_eval else None
    tmds_420_8_ok: bool | None = (req_tmds_420_8 <= max_tmds_mhz + 0.5) if has_valid_tmds_eval else None
    tmds_420_bpc_ok: bool | None = (req_tmds_420_bpc <= max_tmds_mhz + 0.5) if has_valid_tmds_eval else None

    effective_frl = _effective_frl_rate(limits)
    frl_rgb_8: FrlFitResult | None = None
    frl_rgb_bpc: FrlFitResult | None = None
    frl_420_8: FrlFitResult | None = None
    frl_420_bpc: FrlFitResult | None = None
    dsc_fit: FrlFitResult | None = None
    audio_strip_fixes_frl = False
    if est_signal is not None and clock_khz > 0 and effective_frl > 0:
        modeled_frl = min(effective_frl, MAX_MODELED_RATE)
        frl_rgb_8 = _diagnose_frl_for_target(
            est_signal, modeled_frl, only_420=False, bpc=8,
            audio_hz=audio_hz, packets=packets, is_synthetic=is_synthetic,
        )
        frl_rgb_bpc = frl_rgb_8 if hdmi_bpc == 8 else _diagnose_frl_for_target(
            est_signal, modeled_frl, only_420=False, bpc=hdmi_bpc,
            audio_hz=audio_hz, packets=packets, is_synthetic=is_synthetic,
        )
        frl_420_8 = _diagnose_frl_for_target(
            est_signal, modeled_frl, only_420=True, bpc=8,
            audio_hz=audio_hz, packets=packets, is_synthetic=is_synthetic,
        )
        frl_420_bpc = frl_420_8 if hdmi_bpc == 8 else _diagnose_frl_for_target(
            est_signal, modeled_frl, only_420=True, bpc=hdmi_bpc,
            audio_hz=audio_hz, packets=packets, is_synthetic=is_synthetic,
        )
        failed_for_strip = (
            frl_rgb_8
            if not frl_rgb_8.fits
            else (frl_rgb_bpc if not frl_rgb_bpc.fits else None)
        )
        if (
            failed_for_strip is not None
            and failed_for_strip.reason == "audio_blanking_shortfall"
            and (audio_hz > _BASIC_AUDIO_HZ or packets > _BASIC_AUDIO_PACKETS)
        ):
            reduced = diagnose_uncompressed_fit(
                est_signal,
                modeled_frl,
                only_420=False,
                bpc=failed_for_strip.bpc,
                audio_hz=_BASIC_AUDIO_HZ,
                packets_per_sample=_BASIC_AUDIO_PACKETS,
            )
            audio_strip_fixes_frl = reduced.fits
        dsc_fit = _best_dsc_fit(est_signal, limits, audio_hz, packets, bpc=hdmi_bpc)

    failed_frl: FrlFitResult | None = None
    if frl_rgb_8 is not None and not frl_rgb_8.fits:
        failed_frl = frl_rgb_8
    elif frl_rgb_bpc is not None and not frl_rgb_bpc.fits:
        failed_frl = frl_rgb_bpc

    dp_lane_rate, dp_effective_gbps, dp_dsc_effective_gbps = (
        _dp_effective_bandwidth_gbps(signal) if is_dp else (None, None, None)
    )
    required_rgb_gbps = (clock_khz * 1000.0 * 3.0 * bpc) / 1e9 if clock_khz > 0 else 0.0
    required_rgb_8_gbps = (clock_khz * 1000.0 * 24.0) / 1e9 if clock_khz > 0 else 0.0
    min_dsc_rgb_gbps = (clock_khz * 8.0) / 1e6 if clock_khz > 0 else 0.0
    dp_fits_uncompressed = (
        required_rgb_gbps <= dp_effective_gbps
        if dp_effective_gbps is not None and clock_khz > 0
        else None
    )
    dp_dsc_would_fit = (
        min_dsc_rgb_gbps <= dp_dsc_effective_gbps
        if dp_dsc_effective_gbps is not None and clock_khz > 0
        else None
    )
    dp_dsc = _dp_dsc_capable(signal) if is_dp else None
    dp_fits_with_dsc: bool | None
    if dp_dsc_would_fit is None or dp_dsc is None:
        dp_fits_with_dsc = None
    elif dp_dsc:
        dp_fits_with_dsc = dp_dsc_would_fit
    else:
        dp_fits_with_dsc = False

    target_info: dict[str, Any] = {
        "width": width,
        "height": height,
        "refresh_hz": hz,
        "bpc": bpc,
        "explicit": explicit,
        "timing_method": method,
        "pixel_clock_khz": clock_khz,
        "pixel_clock_mhz": round(clock_mhz, 3),
        "h_rate_khz": round(h_rate_khz, 3),
        "h_total": est_signal.h_total if est_signal is not None else 0,
        "v_total": est_signal.v_total if est_signal is not None else 0,
        "h_blanking": est_signal.h_blanking if est_signal is not None else 0,
        "v_blanking": est_signal.v_blanking if est_signal is not None else 0,
        "range_ok": not range_issues,
        "range_issues": range_issues,
        "required_tmds_mhz_8bpc": round(req_tmds_8, 3),
        "required_tmds_mhz_bpc": round(req_tmds_bpc, 3),
        "required_tmds_mhz_420_8bpc": round(req_tmds_420_8, 3),
        "required_tmds_mhz_420_bpc": round(req_tmds_420_bpc, 3),
        "tmds_rgb_8bit_ok": tmds_rgb_8_ok,
        "tmds_rgb_bpc_ok": tmds_rgb_bpc_ok,
        "tmds_420_8bit_ok": tmds_420_8_ok,
        "tmds_420_bpc_ok": tmds_420_bpc_ok,
        "frl_rgb_8bit_ok": frl_rgb_8.fits if frl_rgb_8 is not None else None,
        "frl_rgb_bpc_ok": frl_rgb_bpc.fits if frl_rgb_bpc is not None else None,
        "frl_420_8bit_ok": frl_420_8.fits if frl_420_8 is not None else None,
        "frl_420_bpc_ok": frl_420_bpc.fits if frl_420_bpc is not None else None,
        "frl_failure_reason": failed_frl.reason if failed_frl is not None else None,
        "frl_remediation": failed_frl.remediation if failed_frl is not None else "",
        "audio_strip_fixes_frl": audio_strip_fixes_frl,
        "dsc_ok": dsc_fit.fits if dsc_fit is not None else None,
        "required_rgb_gbps": round(required_rgb_gbps, 2),
        "required_rgb_8bpc_gbps": round(required_rgb_8_gbps, 2),
        "dp_lane_rate_gbps": dp_lane_rate,
        "dp_effective_gbps": round(dp_effective_gbps, 2) if dp_effective_gbps is not None else None,
        "dp_dsc_effective_gbps": round(dp_dsc_effective_gbps, 2) if dp_dsc_effective_gbps is not None else None,
        "dp_fits_uncompressed": dp_fits_uncompressed,
        "dp_fits_with_dsc": dp_fits_with_dsc,
        "dp_dsc_would_fit": dp_dsc_would_fit,
    }
    return target_info, est_signal, frl_rgb_8, frl_rgb_bpc


def _classify_pruned_mode(
    group: _ModeGroup,
    edid: EdidData,
    limits: LinkLimits,
    signal: SignalReading | None,
    is_dp: bool,
    audio_hz: int,
    packets: int | Fraction,
    effective_range_bounds: tuple[float, float, float],
) -> PrunedMode:
    sig = group.representative.signal
    clock_khz = _clock_int_khz(sig.pixel_clock_khz)
    clock_mhz = _clock_mhz(sig.pixel_clock_khz)
    max_tmds_mhz = _effective_tmds_mhz(limits)
    effective_frl = _effective_frl_rate(limits)
    range_limits = edid.base.display_range_limits
    active_frl, active_hdmi_gbps, active_is_tmds = _parse_hdmi_active_link(signal.link_rate if signal else None)
    _, dp_effective_gbps, dp_dsc_effective_gbps = (
        _dp_effective_bandwidth_gbps(signal) if is_dp else (None, None, None)
    )

    reason_code = "unknown_kernel_filter"
    reason_text = (
        "Missing from kernel modes with no obvious EDID or link cap — "
        "a GPU driver quirk, connector filter, or compositor limit may be hiding it."
    )

    if group.drm_omission:
        reason_code = "interlaced_or_driver_filtered" if sig.interlaced else "driver_filtered"
        reason_text = f"Linux DRM skips {group.drm_omission}."
    elif sig.interlaced:
        reason_code = "interlaced_or_driver_filtered"
        reason_text = "Interlaced modes are commonly filtered out by modern GPU drivers and compositors."
    elif not is_dp and (limits.hdmi or limits.forum_present) and clock_khz > 0:
        sampling_options: tuple[bool, ...] = (
            (True,) if group.is_420_only else ((False, True) if group.has_420 else (False,))
        )

        def tmds_fits(half: bool, cap_mhz: float) -> bool:
            req = clock_mhz * 0.5 if half else clock_mhz
            return cap_mhz > 0 and req <= cap_mhz + 0.5

        fits_edid_tmds = any(tmds_fits(half, max_tmds_mhz) for half in sampling_options)

        if effective_frl > 0 and not fits_edid_tmds:
            modeled_frl = min(effective_frl, MAX_MODELED_RATE)
            fits_by_opt = [
                (
                    half,
                    _diagnose_frl_for_target(
                        sig, modeled_frl, only_420=half, bpc=8,
                        audio_hz=audio_hz, packets=packets, is_synthetic=False,
                    ),
                )
                for half in sampling_options
            ]
            if not any(fit.fits for _, fit in fits_by_opt):
                dsc_fits_any = any(
                    (dsc := _best_dsc_fit(sig, limits, audio_hz, packets, bpc=8, only_420=half)) is not None
                    and dsc.fits
                    for half in sampling_options
                )
                if not dsc_fits_any:
                    primary_fit = fits_by_opt[0][1]
                    if primary_fit.reason == "audio_blanking_shortfall":
                        reason_code = "audio_blanking_shortfall"
                        reason_text = primary_fit.detail.capitalize() + "."
                    else:
                        reason_code = "over_frl_budget"
                        reason_text = (
                            f"Needs more bandwidth than FRL{effective_frl} "
                            f"({_frl_gbps(effective_frl)} Gbit/s): {primary_fit.detail}."
                        )

        if reason_code == "unknown_kernel_filter" and active_frl is not None and effective_frl > active_frl:
            modeled_active = min(active_frl, MAX_MODELED_RATE)
            if not fits_edid_tmds and not any(
                _diagnose_frl_for_target(
                    sig, modeled_active, only_420=half, bpc=8,
                    audio_hz=audio_hz, packets=packets, is_synthetic=False,
                ).fits
                for half in sampling_options
            ):
                reason_code = "active_link_capped"
                reason_text = (
                    f"EDID allows FRL{effective_frl} ({_frl_gbps(effective_frl)} Gbit/s), but active link trained "
                    f"at FRL{active_frl} ({_frl_gbps(active_frl)} Gbit/s)."
                )
        elif reason_code == "unknown_kernel_filter" and active_is_tmds and effective_frl > 0:
            cap_mhz = max_tmds_mhz if max_tmds_mhz > 0 else 600.0
            active_tmds_fits = any(
                tmds_fits(half, cap_mhz)
                and (
                    active_hdmi_gbps is None
                    or (clock_mhz * (0.5 if half else 1.0)) * 0.03 <= active_hdmi_gbps + 0.05
                )
                for half in sampling_options
            )
            if not active_tmds_fits:
                req_tmds = clock_mhz * 0.5 if group.is_420_only else clock_mhz
                reason_code = "active_link_capped"
                reason_text = (
                    f"Active link fell back to TMDS instead of FRL{effective_frl} "
                    f"({_frl_gbps(effective_frl)} Gbit/s); needs ~{req_tmds:.1f} MHz TMDS."
                )
        elif (
            reason_code == "unknown_kernel_filter"
            and active_frl is None
            and active_hdmi_gbps is not None
            and effective_frl > 0
            and active_hdmi_gbps < _frl_gbps(effective_frl)
        ):
            max_payload_gbps = active_hdmi_gbps * (16.0 / 18.0) * 0.97
            if not any(clock_mhz * (0.012 if half else 0.024) <= max_payload_gbps for half in sampling_options):
                reason_code = "active_link_capped"
                reason_text = (
                    f"EDID allows FRL{effective_frl} ({_frl_gbps(effective_frl)} Gbit/s), but active link trained "
                    f"at ~{active_hdmi_gbps:g} Gbit/s."
                )
        if reason_code == "unknown_kernel_filter" and effective_frl == 0 and max_tmds_mhz > 0 and not fits_edid_tmds:
            req_tmds = clock_mhz * 0.5 if group.has_420 else clock_mhz
            reason_code = "over_tmds_budget"
            fmt_label = "4:2:0" if group.has_420 else "RGB"
            reason_text = (
                f"Requires {req_tmds:.1f} MHz ({fmt_label}), exceeding the EDID "
                f"{max_tmds_mhz} MHz TMDS cap with no FRL advertised."
            )
    elif is_dp and dp_effective_gbps is not None and clock_khz > 0:
        req_gbps = (clock_khz * 1000.0 * 24.0) / 1e9
        min_dsc_gbps = (clock_khz * 8.0) / 1e6
        dp_dsc = _dp_dsc_capable(signal)
        if req_gbps > dp_effective_gbps:
            if dp_dsc is True:
                if dp_dsc_effective_gbps is not None and min_dsc_gbps > dp_dsc_effective_gbps:
                    reason_code = "active_link_capped"
                    reason_text = (
                        f"Needs ~{min_dsc_gbps:.1f} Gbit/s even at the 8 bpp DSC floor, exceeding the "
                        f"active DP link (~{dp_dsc_effective_gbps:.1f} Gbit/s)."
                    )
            elif dp_dsc is False:
                reason_code = "active_link_capped"
                reason_text = (
                    f"Needs ~{req_gbps:.1f} Gbit/s uncompressed RGB, exceeding the active DP link "
                    f"(~{dp_effective_gbps:.1f} Gbit/s) without DSC."
                )
            elif dp_dsc_effective_gbps is not None and min_dsc_gbps > dp_dsc_effective_gbps:
                reason_code = "active_link_capped"
                reason_text = (
                    f"Needs ~{min_dsc_gbps:.1f} Gbit/s even with DSC, exceeding the active DP link "
                    f"(~{dp_dsc_effective_gbps:.1f} Gbit/s)."
                )

    if reason_code == "unknown_kernel_filter" and range_limits is not None:
        eff_max_v, eff_max_h, eff_max_clk = effective_range_bounds
        if range_limits.max_pixel_clock_mhz > 0 and clock_mhz > eff_max_clk + 0.5:
            reason_code = "over_range_clock"
            reason_text = (
                f"Pixel clock {clock_mhz:.1f} MHz exceeds base EDID range limit "
                f"({range_limits.max_pixel_clock_mhz:g} MHz)."
            )
        elif range_limits.max_v_rate_hz > 0 and not rate_within_integer_bounds(
            0.0, sig.ceiling_hz, 0.0, eff_max_v, tolerance_hz=NOMINAL_RATE_TOLERANCE_HZ,
        ):
            reason_code = "over_range_vrate"
            reason_text = (
                f"Refresh rate {sig.rate:g} Hz exceeds base EDID vertical limit "
                f"({range_limits.max_v_rate_hz} Hz)."
            )
        elif range_limits.max_h_rate_khz > 0 and sig.h_rate_khz > 0 and not h_rate_within_integer_bounds(
            sig.h_rate_khz, 0.0, eff_max_h,
        ):
            reason_code = "over_range_hrate"
            reason_text = (
                f"Horizontal scan rate {sig.h_rate_khz:.1f} kHz exceeds base EDID horizontal limit "
                f"({range_limits.max_h_rate_khz} kHz)."
            )

    return PrunedMode(
        width=sig.width,
        height=sig.height,
        refresh_hz=round(sig.rate, 3),
        label=sig.label,
        source=group.representative.source,
        pixel_clock_khz=clock_khz,
        reason_code=reason_code,
        reason_text=reason_text,
    )


def _edid_has_hdr_or_dv(edid: EdidData) -> tuple[bool, bool, bool, bool, bool]:
    """Return (has_hdr_static, has_bt2020_rgb, has_bt2020_ycc, has_dci_p3, has_dolby_vision)."""
    has_hdr = False
    bt2020_rgb = False
    bt2020_ycc = False
    dci_p3 = False
    has_dv = False
    for ext in edid.extensions:
        block = ext.decoded
        if isinstance(block, CtaBlock):
            has_hdr = has_hdr or block.hdr_static is not None
            has_dv = has_dv or block.dolby_vision_vsdb is not None
            if block.colorimetry is not None:
                bt2020_rgb = bt2020_rgb or block.colorimetry.bt2020_rgb
                bt2020_ycc = bt2020_ycc or block.colorimetry.bt2020_ycc
                dci_p3 = dci_p3 or block.colorimetry.dci_p3
        elif isinstance(block, DisplayIdBlock):
            for nested in block.nested_cta_records:
                dec = nested.decoded
                if isinstance(dec, HdrStaticMetadata):
                    has_hdr = True
                elif isinstance(dec, DolbyVisionVsdb):
                    has_dv = True
                elif isinstance(dec, ColorimetryData):
                    bt2020_rgb = bt2020_rgb or dec.bt2020_rgb
                    bt2020_ycc = bt2020_ycc or dec.bt2020_ycc
                    dci_p3 = dci_p3 or dec.dci_p3
    return has_hdr, bt2020_rgb, bt2020_ycc, dci_p3, has_dv


def _cta_record_above_8bpc(dec: object | None) -> bool:
    if isinstance(dec, DisplayDevice) and dec.interface_bit_depth > 8:
        return True
    if isinstance(dec, DolbyVisionVsdb):
        return True
    if isinstance(dec, HdmiVsdb) and (dec.dc_30bit or dec.dc_36bit or dec.dc_48bit):
        return True
    return isinstance(dec, HfVsdb) and (
        dec.dc_420_30bit
        or dec.dc_420_36bit
        or dec.dc_420_48bit
        or dec.dsc_10bpc
        or dec.dsc_12bpc
        or dec.dsc_16bpc
    )


def _edid_advertises_above_8bpc(edid: EdidData, limits: LinkLimits) -> bool:
    """Return True if the EDID declares any color depth above 8 bpc (or 4:2:2 / Dolby Vision)."""
    features = edid.base.features
    if features is not None:
        if (features.video_input.bit_depth or 0) > 8:
            return True
        if edid.base.edid_revision == 4 and "4:2:2" in features.color_type:
            return True
    if (limits.deep_color & 0x70) or (limits.deep_420 & 0x07) or (limits.dsc_flags & 0x07):
        return True
    for ext in edid.extensions:
        block = ext.decoded
        if isinstance(block, CtaBlock):
            if block.ycbcr422 or block.dolby_vision_vsdb is not None:
                return True
            if any(_cta_record_above_8bpc(rec.decoded) for rec in block.records):
                return True
        elif isinstance(block, DisplayInfoBlock):
            if any((d or 0) > 8 for d in (*block.bgr_depths, *block.component_depths)):
                return True
        elif isinstance(block, DisplayIdBlock):
            if block.display_params is not None and (block.display_params.color_depth or 0) > 8:
                return True
            iface_list = block.interfaces or ([block.interface_features] if block.interface_features else [])
            if any(
                d > 8
                for iface in iface_list
                for d in (*iface.rgb, *iface.ycbcr444, *iface.ycbcr422, *iface.ycbcr420)
            ):
                return True
            if any(_cta_record_above_8bpc(nested.decoded) for nested in block.nested_cta_records):
                return True
    return False


def _editable_displayid_info(
    edid: EdidData,
) -> tuple[bool, list[tuple[DisplayIdBlock, DisplayIdRange]], bool]:
    """Return (has_v2, active_version_ranges, has_v2_420)."""
    dids: list[DisplayIdBlock] = []
    for ext in edid.extensions:
        if ext.error or not isinstance(ext.decoded, DisplayIdBlock):
            continue
        if displayid_version_issue(ext.raw[1]) is not None:
            continue
        if ext.decoded.version_major in (1, 2):
            dids.append(ext.decoded)
    if not dids:
        return False, [], False
    v2_dids = [d for d in dids if d.version_major == 2]
    has_v2 = bool(v2_dids)
    active_dids = v2_dids if v2_dids else dids
    ranges: list[tuple[DisplayIdBlock, DisplayIdRange]] = [
        (did, rng) for did in active_dids for rng in did.timing_ranges
    ]
    has_v2_420 = any(
        bool(iface.ycbcr420)
        for did in v2_dids
        for iface in (did.interfaces or ([did.interface_features] if did.interface_features else []))
    )
    return has_v2, ranges, has_v2_420


def _cvt_rb2_improves_fit(
    target_signal: Signal | None,
    timing_method: str,
    width: int,
    height: int,
    refresh_hz: float,
    failed_fit: FrlFitResult,
    effective_frl: int,
    effective_tmds_mhz: int,
    audio_hz: int,
    packets: int | Fraction,
) -> bool:
    if (
        target_signal is None
        or timing_method == "cvt-rb2"
        or target_signal.h_blanking <= 80
        or effective_frl <= 0
    ):
        return False
    try:
        rb2_timing = calculate_cvt_rb2(width, height, refresh_hz)
    except ValueError:
        return False
    rb2_sig = _timing_to_signal(rb2_timing, refresh_hz)
    if rb2_sig.h_blanking >= target_signal.h_blanking or rb2_sig.pixel_clock_khz >= target_signal.pixel_clock_khz:
        return False
    bpc = failed_fit.bpc
    req_tmds = _clock_mhz(rb2_sig.pixel_clock_khz) * (bpc / 8.0)
    if effective_tmds_mhz > 0 and req_tmds <= effective_tmds_mhz + 0.5:
        return True
    rb2_fit = diagnose_uncompressed_fit(
        rb2_sig,
        min(effective_frl, MAX_MODELED_RATE),
        only_420=failed_fit.only_420,
        bpc=bpc,
        audio_hz=audio_hz,
        packets_per_sample=packets,
    )
    if rb2_fit.fits:
        return True
    if rb2_fit.reason == "audio_blanking_shortfall":
        return False
    return (
        failed_fit.used_tribytes > 0
        and rb2_fit.used_tribytes > 0
        and rb2_fit.used_tribytes < failed_fit.used_tribytes
    )


def _build_findings_and_recs(
    *,
    edid: EdidData,
    limits: LinkLimits,
    link_parse_error: str | None,
    signal: SignalReading | None,
    parsed_kernel: _ParsedKernelModes | None,
    is_dp: bool,
    edid_mode_count: int,
    peak_refresh_hz: float,
    pruned: Sequence[PrunedMode],
    audio_overhead: dict[str, Any],
    target_info: dict[str, Any] | None,
    target_signal: Signal | None,
    frl_rgb_8: FrlFitResult | None,
    frl_rgb_bpc: FrlFitResult | None,
    audio_hz: int,
    packets: int | Fraction,
) -> tuple[tuple[DiagnosticFinding, ...], tuple[Recommendation, ...]]:
    findings: list[DiagnosticFinding] = []
    finding_codes: set[str] = set()
    recs: list[Recommendation] = []
    rec_ids: set[str] = set()

    def add_finding(severity: Literal["info", "warning", "danger"], code: str, title: str, detail: str) -> None:
        if code not in finding_codes:
            finding_codes.add(code)
            findings.append(DiagnosticFinding(severity=severity, code=code, title=title, detail=detail))

    def add_rec(
        rec_id: str,
        title: str,
        summary: str,
        wizard_id: str,
        prefill: dict[str, Any],
        *,
        experimental: bool = False,
    ) -> None:
        if rec_id not in rec_ids:
            rec_ids.add(rec_id)
            recs.append(
                Recommendation(
                    id=rec_id,
                    title=title,
                    summary=summary,
                    wizard_id=wizard_id,
                    prefill=prefill,
                    experimental=experimental,
                )
            )

    if signal is not None and signal.link_status and signal.link_status.lower() == "bad":
        add_finding(
            "danger",
            "active_link_bad",
            "Display link reported an error",
            "The GPU driver reported link-status=Bad. Reseat or replace the cable, or lower mode bandwidth.",
        )

    if signal is not None and signal.debugfs_access_limited:
        add_finding(
            "info",
            "debugfs_access_limited",
            "Active hardware link telemetry requires elevated permissions",
            "Linux debugfs access was denied, so active hardware link rate, DP lanes/DSC, pixel format, "
            "and wire bit depth could not be verified. Use 'Read hardware link details' in the web UI "
            "or run 'sudo edid-wizard diagnose' on the CLI.",
        )

    conflict_parts = [*limits.conflicts, *limits.selector_issues]
    if link_parse_error:
        conflict_parts.append(link_parse_error)
    if conflict_parts:
        add_finding(
            "warning",
            "link_block_conflict",
            "Conflicting or unsupported HDMI link declarations",
            "; ".join(conflict_parts),
        )

    effective_frl = _effective_frl_rate(limits)
    max_tmds = _effective_tmds_mhz(limits)
    if not is_dp and not limits.scdc and (limits.forum_mhz > 340 or limits.frl > 0):
        add_finding(
            "warning",
            "hdmi_scdc_missing",
            "HDMI SCDC is missing for high-rate TMDS / FRL",
            "The HDMI Forum block declares >340 MHz TMDS or FRL without SCDC Present, so Linux DRM "
            "cannot enable high-rate TMDS scrambling or train FRL.",
        )
    elif not is_dp and limits.frl > 0 and effective_frl == 0:
        add_finding(
            "warning",
            "hdmi_frl_prerequisites_missing",
            "HDMI FRL prerequisites are incomplete",
            "HDMI FRL training requires a legacy HDMI VSDB, SCDC Present, and a valid Forum TMDS rate "
            "(600 MHz for FRL2+).",
        )

    if (
        parsed_kernel is not None
        and parsed_kernel.resolution_only_count > 0
        and parsed_kernel.explicit_rate_count == 0
    ):
        add_finding(
            "info",
            "kernel_modes_resolution_only",
            "Kernel mode list omits refresh rates",
            "Linux /sys/class/drm/.../modes only reports WxH, so modes that share a resolution "
            "with a lower refresh rate cannot be flagged as rate-pruned from that list alone.",
        )

    active_frl, active_hdmi_gbps, active_is_tmds = _parse_hdmi_active_link(signal.link_rate if signal else None)
    if signal is not None and not is_dp and effective_frl > 0:
        if active_is_tmds:
            tmds_note = f" (~{active_hdmi_gbps:.1f} Gbit/s)" if active_hdmi_gbps is not None else ""
            add_finding(
                "warning",
                "active_link_capped",
                "HDMI link fell back to TMDS",
                f"EDID advertises FRL{effective_frl} ({_frl_gbps(effective_frl)} Gbit/s), "
                f"but the active link trained as TMDS{tmds_note}. Check cable rating, GPU port, or AVR/switch.",
            )
        elif active_frl is not None and active_frl < effective_frl:
            add_finding(
                "warning",
                "active_link_capped",
                "HDMI FRL link trained below display maximum",
                f"EDID advertises FRL{effective_frl} ({_frl_gbps(effective_frl)} Gbit/s), "
                f"but the active link trained at FRL{active_frl} ({_frl_gbps(active_frl)} Gbit/s).",
            )
        elif active_hdmi_gbps is not None and active_hdmi_gbps < _frl_gbps(effective_frl):
            add_finding(
                "warning",
                "active_link_capped",
                "HDMI link trained below display maximum",
                f"EDID advertises FRL{effective_frl} ({_frl_gbps(effective_frl)} Gbit/s), "
                f"but the active link trained at ~{active_hdmi_gbps:g} Gbit/s.",
            )

    if is_dp and signal is not None:
        effective_dp_lanes = (
            signal.dp_lanes
            if signal.dp_lanes is not None
            else (_parse_dp_lanes(signal.link_rate) or _parse_dp_lanes(signal.dp_rate))
        )
        if effective_dp_lanes is not None and 0 < effective_dp_lanes < 4:
            add_finding(
                "warning",
                "active_link_capped",
                f"DisplayPort trained on only {effective_dp_lanes} lane(s)",
                "A full DisplayPort link uses 4 lanes; reduced lanes (common on USB-C docks) halve max bandwidth.",
            )
        if signal.dp_mst:
            add_finding(
                "info",
                "dp_mst_shared_bandwidth",
                "DisplayPort MST is active",
                "Multi-Stream Transport shares link bandwidth across daisy-chained or docked monitors.",
            )

    if pruned:
        counts = Counter(item.reason_code for item in pruned)
        top_reasons = ", ".join(
            f"{_pruned_reason_label(code)} ({cnt})" for code, cnt in counts.most_common(3)
        )
        sample = ", ".join(item.label for item in pruned[:4])
        add_finding(
            "warning",
            "pruned_modes_summary",
            f"{len(pruned)} of {edid_mode_count} EDID mode(s) missing from kernel",
            f"Examples: {sample}. Main reasons: {top_reasons}.",
        )

    pruned_audio = any(item.reason_code == "audio_blanking_shortfall" for item in pruned)
    if audio_overhead["can_reclaim_blanking"]:
        severity: Literal["info", "warning", "danger"] = "warning" if pruned_audio else "info"
        add_finding(
            severity,
            "audio_blanking_overhead",
            "High-rate or multi-channel audio uses extra blanking budget",
            str(audio_overhead["summary"]),
        )
        if pruned_audio:
            add_rec(
                "trim-audio",
                "Trim audio formats to reclaim blanking",
                "Keep basic 2-channel 48 kHz stereo so tight-blanking modes fit the HDMI line budget.",
                "audio-bandwidth",
                {"keep_basic_stereo": True},
            )

    can_limit_to_8 = _edid_advertises_above_8bpc(edid, limits)
    has_did_v2, editable_did_ranges, has_v2_420 = _editable_displayid_info(edid)

    if target_info is not None:
        t_w = int(target_info["width"])
        t_h = int(target_info["height"])
        t_hz = float(target_info["refresh_hz"])
        t_bpc = int(target_info["bpc"])
        hdmi_bpc = _hdmi_wire_bpc(t_bpc)
        t_clock_khz = int(target_info["pixel_clock_khz"])
        timing_method = str(target_info["timing_method"])
        timing_unavailable = timing_method in ("unavailable", "invalid") or t_clock_khz <= 0
        t_label = f"{t_w}x{t_h}@{t_hz:g} ({t_bpc} bpc)"
        target_needs_dsc = False
        bpc_over_budget = timing_unavailable
        rgb_fits_link = not timing_unavailable

        if timing_unavailable:
            add_finding(
                "warning",
                "target_timing_unavailable",
                f"Could not compute a valid timing for {t_label}",
                "The requested resolution and refresh rate exceed standard CVT timing formulas, "
                "so link and pixel-clock checks could not be evaluated.",
            )

        exceeded_did_range: tuple[DisplayIdBlock, DisplayIdRange] | None = None
        if is_dp and not timing_unavailable and editable_did_ranges:
            for did_block, did_rng in editable_did_ranges:
                clock_over = did_rng.max_clock_khz > 0 and t_clock_khz > did_rng.max_clock_khz
                hz_over = did_rng.max_hz > 0 and t_hz > did_rng.max_hz + NOMINAL_RATE_TOLERANCE_HZ
                if clock_over or hz_over:
                    exceeded_did_range = (did_block, did_rng)
                    break

        if not target_info["range_ok"]:
            detail = "; ".join(str(x) for x in target_info["range_issues"])
            method_desc = "EDID timing" if timing_method == "edid" else f"{timing_method.upper()} estimate"
            add_finding(
                "warning",
                "target_over_range_limits",
                f"{t_label} exceeds base EDID range limits",
                f"{method_desc} ({target_info['pixel_clock_mhz']} MHz): {detail}.",
            )
            add_rec(
                "push-refresh-range",
                f"Add {t_w}x{t_h}@{t_hz:g} with expanded range",
                "Create a reduced-blanking timing and widen base EDID range limits (experimental).",
                "push-refresh",
                {
                    "width": t_w,
                    "height": t_h,
                    "refresh_hz": t_hz,
                    "method": "cvt-rb2",
                    "ycbcr420": False,
                    "expand_range": True,
                    "expand_vrr": bool(
                        (limits.vrr_max and t_hz > limits.vrr_max)
                        or (limits.amd_max and t_hz > limits.amd_max)
                    ),
                },
                experimental=True,
            )

        if is_dp and exceeded_did_range is not None:
            did_block, did_rng = exceeded_did_range
            if target_info["range_ok"]:
                add_finding(
                    "warning",
                    "target_over_range_limits",
                    f"{t_label} exceeds DisplayID timing range limits",
                    f"Target ({target_info['pixel_clock_mhz']} MHz, {t_hz:g} Hz) exceeds DisplayID "
                    f"timing range ({did_rng.max_clock_khz / 1000:g} MHz, {did_rng.max_hz} Hz).",
                )
            is_v1 = did_block.version_major == 1
            desired_hz = max(did_rng.max_hz, math.ceil(t_hz))
            prefill_hz = min(255, desired_hz) if is_v1 else min(1023, desired_hz)
            dp_range_prefill: dict[str, Any] = {
                "max_hz": prefill_hz,
                "enable_adaptive_sync": False,
            }
            if t_clock_khz > 0:
                desired_clk = max(did_rng.max_clock_khz, t_clock_khz)
                dp_range_prefill["max_clock_khz"] = (
                    min(167_772_160, ((desired_clk + 9) // 10) * 10)
                    if is_v1
                    else min(16_777_216, desired_clk)
                )
            add_rec(
                "dp-range",
                "Expand DisplayPort timing range",
                f"Raise DisplayID timing range limits to cover {t_label}.",
                "displayport-link",
                dp_range_prefill,
                experimental=True,
            )

        if not is_dp and not timing_unavailable and (limits.hdmi or limits.forum_present):
            fits_tmds_at_target = (
                target_info["tmds_rgb_bpc_ok"] is True
                if hdmi_bpc > 8
                else target_info["tmds_rgb_8bit_ok"] is True
            )
            if effective_frl == 0 and max_tmds > 0 and target_info["tmds_rgb_8bit_ok"] is False:
                bpc_over_budget = True
                rgb_fits_link = False
                req = target_info["required_tmds_mhz_8bpc"]
                add_finding(
                    "danger",
                    "target_over_tmds_budget",
                    f"{t_label} exceeds HDMI TMDS clock",
                    f"Needs ~{req} MHz TMDS for RGB 8 bpc, but EDID caps at {max_tmds} MHz with no FRL.",
                )
                needed_frl = (
                    _min_frl_for_signal(
                        target_signal, bpc=hdmi_bpc, only_420=False, audio_hz=audio_hz, packets_per_sample=packets,
                    )
                    if target_signal is not None
                    else None
                )
                add_rec(
                    "hdmi-enable-frl",
                    "Raise HDMI link / enable FRL",
                    "Only safe if the display hardware supports HDMI 2.1 FRL beyond its EDID.",
                    "hdmi-link-dsc",
                    {
                        "max_frl_rate": needed_frl or 6,
                        "max_tmds_character_rate_mhz": 600,
                        "scdc_present": True,
                        "dsc_1p2": needed_frl is None,
                        "dsc_frl_rate": needed_frl or 6,
                        "preset": "frl48" if (needed_frl or 6) >= 6 else "frl40",
                    },
                    experimental=True,
                )
                tmds_420_covers_bpc = (
                    target_info["tmds_420_bpc_ok"] is True
                    if hdmi_bpc > 8
                    else target_info["tmds_420_8bit_ok"] is True
                )
                if tmds_420_covers_bpc:
                    add_rec(
                        "push-refresh-420",
                        f"Try {t_w}x{t_h}@{t_hz:g} using YCbCr 4:2:0",
                        "DisplayID 2.0 marks optional YCbCr 4:2:0 alongside RGB (requires experimental "
                        "confirmation when RGB exceeds TMDS limits, plus a DisplayID 2.x 4:2:0 interface).",
                        "push-refresh",
                        {
                            "width": t_w,
                            "height": t_h,
                            "refresh_hz": t_hz,
                            "method": "cvt-rb2",
                            "ycbcr420": True,
                            "expand_range": not target_info["range_ok"],
                            "expand_vrr": False,
                        },
                        experimental=True,
                    )
                elif hdmi_bpc > 8 and target_info["tmds_420_8bit_ok"] is True:
                    add_rec(
                        "push-refresh-420",
                        f"Try {t_w}x{t_h}@{t_hz:g} at 8 bpc YCbCr 4:2:0",
                        f"YCbCr 4:2:0 fits TMDS limits only at 8 bpc (not {t_bpc} bpc). DisplayID 2.0 marks "
                        "optional 4:2:0 alongside RGB and requires experimental confirmation on HDMI.",
                        "push-refresh",
                        {
                            "width": t_w,
                            "height": t_h,
                            "refresh_hz": t_hz,
                            "method": "cvt-rb2",
                            "ycbcr420": True,
                            "expand_range": not target_info["range_ok"],
                            "expand_vrr": False,
                        },
                        experimental=True,
                    )
            elif (
                effective_frl == 0
                and max_tmds > 0
                and hdmi_bpc > 8
                and target_info["tmds_rgb_8bit_ok"] is True
                and target_info["tmds_rgb_bpc_ok"] is False
            ):
                bpc_over_budget = True
                rgb_fits_link = False
                extra_420 = (
                    f" YCbCr 4:2:0 fits at {t_bpc} bpc (~{target_info['required_tmds_mhz_420_bpc']} MHz)."
                    if target_info["tmds_420_bpc_ok"] is True
                    else ""
                )
                add_finding(
                    "warning",
                    "target_bpc_exceeds_budget",
                    f"{t_label} exceeds HDMI TMDS clock at {t_bpc} bpc",
                    f"Fits at 8 bpc RGB, but requires ~{target_info['required_tmds_mhz_bpc']} MHz at {t_bpc} bpc "
                    f"(EDID cap {max_tmds} MHz).{extra_420}",
                )
                if can_limit_to_8:
                    add_rec(
                        "limit-bpc-8",
                        "Cap color depth to 8 bpc",
                        "Limit output depth to 8 bpc RGB so the target mode stays inside TMDS limits.",
                        "limit-color-depth",
                        {"mode": "limit", "target_bpc": 8},
                    )
            elif effective_frl > 0 and not fits_tmds_at_target:
                if frl_rgb_8 is not None and not frl_rgb_8.fits:
                    rgb_fits_link = False
                    if frl_rgb_8.reason == "audio_blanking_shortfall":
                        fix_note = (
                            " Trimming to basic 48 kHz stereo audio fixes this mode."
                            if target_info["audio_strip_fixes_frl"]
                            else ""
                        )
                        add_finding(
                            "warning",
                            "target_audio_blanking_shortfall",
                            f"{t_label} hits HDMI audio blanking shortfall",
                            f"{frl_rgb_8.detail.capitalize()}.{fix_note}",
                        )
                        if audio_overhead["can_reclaim_blanking"]:
                            add_rec(
                                "trim-audio",
                                "Trim audio formats to reclaim blanking",
                                "Keep basic 2-channel 48 kHz stereo to fit the mode inside HDMI blanking.",
                                "audio-bandwidth",
                                {"keep_basic_stereo": True},
                            )
                        add_rec(
                            "widen-blanking",
                            "Switch target timing to CVT-RB v1",
                            "Wider horizontal blanking (160 px vs 80 px) gives room for HDMI audio packets.",
                            "blanking-power",
                            {"width": t_w, "height": t_h, "refresh_hz": t_hz, "preset": "cvt-rb"},
                        )
                    elif target_info["dsc_ok"] is True:
                        target_needs_dsc = True
                        add_finding(
                            "warning",
                            "target_requires_420_or_dsc",
                            f"{t_label} requires DSC 1.2 or YCbCr 4:2:0",
                            f"Exceeds uncompressed FRL{effective_frl} ({_frl_gbps(effective_frl)} Gbit/s), "
                            "but fits when DSC 1.2 compression is active.",
                        )
                    elif (
                        target_info["frl_420_bpc_ok"] is True
                        if hdmi_bpc > 8
                        else target_info["frl_420_8bit_ok"] is True
                    ):
                        add_finding(
                            "warning",
                            "target_requires_420_or_dsc",
                            f"{t_label} requires YCbCr 4:2:0",
                            f"Exceeds uncompressed RGB on FRL{effective_frl} ({_frl_gbps(effective_frl)} Gbit/s), "
                            "but fits at 4:2:0 (reduced chroma sharpness for text).",
                        )
                        add_rec(
                            "push-refresh-420",
                            f"Try {t_w}x{t_h}@{t_hz:g} using YCbCr 4:2:0",
                            "DisplayID 2.0 marks optional YCbCr 4:2:0 alongside RGB (requires experimental "
                            "confirmation when RGB exceeds FRL limits, plus a DisplayID 2.x 4:2:0 interface).",
                            "push-refresh",
                            {
                                "width": t_w,
                                "height": t_h,
                                "refresh_hz": t_hz,
                                "method": "cvt-rb2",
                                "ycbcr420": True,
                                "expand_range": not target_info["range_ok"],
                                "expand_vrr": False,
                            },
                            experimental=True,
                        )
                    else:
                        bpc_over_budget = True
                        note_420_8 = (
                            f" YCbCr 4:2:0 fits only at 8 bpc (not {t_bpc} bpc)."
                            if hdmi_bpc > 8 and target_info["frl_420_8bit_ok"] is True
                            else ""
                        )
                        add_finding(
                            "danger",
                            "target_over_frl_budget",
                            f"{t_label} exceeds EDID FRL{effective_frl} link budget",
                            f"{frl_rgb_8.detail.capitalize()}. Neither uncompressed RGB, 4:2:0, nor advertised "
                            f"DSC fit at {t_bpc} bpc.{note_420_8}",
                        )
                        needed_frl = (
                            _min_frl_for_signal(
                                target_signal,
                                bpc=hdmi_bpc,
                                only_420=False,
                                audio_hz=audio_hz,
                                packets_per_sample=packets,
                            )
                            if target_signal is not None
                            else None
                        )
                        add_rec(
                            "hdmi-upgrade-frl-dsc",
                            "Raise FRL or enable DSC 1.2",
                            "Only use if panel hardware accepts higher FRL or DSC than its EDID declares.",
                            "hdmi-link-dsc",
                            {
                                "max_frl_rate": needed_frl or max(limits.frl, 6),
                                "max_tmds_character_rate_mhz": 600,
                                "scdc_present": True,
                                "dsc_1p2": needed_frl is None,
                                "dsc_frl_rate": needed_frl or max(limits.frl, 6),
                                "preset": "frl48-dsc" if needed_frl is None else "frl48",
                            },
                            experimental=True,
                        )
                    if (
                        frl_rgb_8.reason in ("line_capacity_exceeded", "metering_overflow")
                        and _cvt_rb2_improves_fit(
                            target_signal,
                            timing_method,
                            t_w,
                            t_h,
                            t_hz,
                            frl_rgb_8,
                            effective_frl,
                            max_tmds,
                            audio_hz,
                            packets,
                        )
                    ):
                        add_rec(
                            "tighten-blanking",
                            "Tighten timing blanking with CVT-RB2",
                            "Reduce blanking overhead to trim pixel clock and stay closer to link limits.",
                            "blanking-power",
                            {"width": t_w, "height": t_h, "refresh_hz": t_hz, "preset": "cvt-rb2"},
                        )
                elif (
                    hdmi_bpc > 8
                    and frl_rgb_8 is not None
                    and frl_rgb_8.fits
                    and frl_rgb_bpc is not None
                    and not frl_rgb_bpc.fits
                ):
                    if frl_rgb_bpc.reason == "audio_blanking_shortfall":
                        rgb_fits_link = False
                        fix_note = (
                            " Trimming to basic 48 kHz stereo audio fixes this mode."
                            if target_info["audio_strip_fixes_frl"]
                            else ""
                        )
                        add_finding(
                            "warning",
                            "target_audio_blanking_shortfall",
                            f"{t_label} hits HDMI audio blanking shortfall",
                            f"{frl_rgb_bpc.detail.capitalize()}.{fix_note}",
                        )
                        if audio_overhead["can_reclaim_blanking"]:
                            add_rec(
                                "trim-audio",
                                "Trim audio formats to reclaim blanking",
                                "Keep basic 2-channel 48 kHz stereo to fit the mode inside HDMI blanking.",
                                "audio-bandwidth",
                                {"keep_basic_stereo": True},
                            )
                        add_rec(
                            "widen-blanking",
                            "Switch target timing to CVT-RB v1",
                            "Wider horizontal blanking (160 px vs 80 px) gives room for HDMI audio packets.",
                            "blanking-power",
                            {"width": t_w, "height": t_h, "refresh_hz": t_hz, "preset": "cvt-rb"},
                        )
                    elif target_info["dsc_ok"] is True:
                        target_needs_dsc = True
                        add_finding(
                            "warning",
                            "target_requires_420_or_dsc",
                            f"{t_label} requires DSC 1.2 at {t_bpc} bpc",
                            f"Fits uncompressed FRL{effective_frl} at 8 bpc RGB, and fits at {t_bpc} bpc "
                            "when DSC 1.2 compression is active.",
                        )
                    elif target_info["frl_420_bpc_ok"] is True:
                        rgb_fits_link = False
                        add_finding(
                            "warning",
                            "target_requires_420_or_dsc",
                            f"{t_label} requires YCbCr 4:2:0 at {t_bpc} bpc",
                            f"Fits uncompressed FRL{effective_frl} at 8 bpc RGB, or at {t_bpc} bpc using "
                            "YCbCr 4:2:0.",
                        )
                        add_rec(
                            "push-refresh-420",
                            f"Try {t_w}x{t_h}@{t_hz:g} using YCbCr 4:2:0",
                            "DisplayID 2.0 marks optional YCbCr 4:2:0 alongside RGB (requires experimental "
                            "confirmation when RGB exceeds FRL limits, plus a DisplayID 2.x 4:2:0 interface).",
                            "push-refresh",
                            {
                                "width": t_w,
                                "height": t_h,
                                "refresh_hz": t_hz,
                                "method": "cvt-rb2",
                                "ycbcr420": True,
                                "expand_range": not target_info["range_ok"],
                                "expand_vrr": False,
                            },
                            experimental=True,
                        )
                    else:
                        bpc_over_budget = True
                        rgb_fits_link = False
                        add_finding(
                            "warning",
                            "target_bpc_exceeds_budget",
                            f"{t_label} exceeds FRL{effective_frl} at {t_bpc} bpc",
                            f"Fits at 8 bpc RGB, but fails at {t_bpc} bpc ({frl_rgb_bpc.detail}).",
                        )
                        if can_limit_to_8:
                            add_rec(
                                "limit-bpc-8",
                                "Cap color depth to 8 bpc",
                                "Limit output depth to 8 bpc RGB so the target mode stays inside FRL capacity.",
                                "limit-color-depth",
                                {"mode": "limit", "target_bpc": 8},
                            )
                        needed_frl = (
                            _min_frl_for_signal(
                                target_signal,
                                bpc=hdmi_bpc,
                                only_420=False,
                                audio_hz=audio_hz,
                                packets_per_sample=packets,
                            )
                            if target_signal is not None
                            else None
                        )
                        if (needed_frl is None or needed_frl > effective_frl) and (
                            limits.frl < 6 or not (limits.dsc_flags & 0x80)
                        ):
                            add_rec(
                                "hdmi-upgrade-frl-dsc",
                                "Raise FRL or enable DSC 1.2",
                                f"Only use if panel hardware accepts higher FRL or DSC to carry {t_bpc} bpc.",
                                "hdmi-link-dsc",
                                {
                                    "max_frl_rate": needed_frl or max(limits.frl, 6),
                                    "max_tmds_character_rate_mhz": 600,
                                    "scdc_present": True,
                                    "dsc_1p2": needed_frl is None,
                                    "dsc_frl_rate": needed_frl or max(limits.frl, 6),
                                    "preset": "frl48-dsc" if needed_frl is None else "frl48",
                                },
                                experimental=True,
                            )
                        if (
                            frl_rgb_bpc.reason in ("line_capacity_exceeded", "metering_overflow")
                            and _cvt_rb2_improves_fit(
                                target_signal,
                                timing_method,
                                t_w,
                                t_h,
                                t_hz,
                                frl_rgb_bpc,
                                effective_frl,
                                max_tmds,
                                audio_hz,
                                packets,
                            )
                        ):
                            add_rec(
                                "tighten-blanking",
                                "Tighten timing blanking with CVT-RB2",
                                "Reduce blanking overhead to trim pixel clock and stay closer to link limits.",
                                "blanking-power",
                                {"width": t_w, "height": t_h, "refresh_hz": t_hz, "preset": "cvt-rb2"},
                            )

        if is_dp and not timing_unavailable and target_info["dp_fits_uncompressed"] is False:
            req_gbps = target_info["required_rgb_gbps"]
            eff_gbps = target_info["dp_effective_gbps"]
            dp_dsc = _dp_dsc_capable(signal)
            dp_dsc_would_fit = target_info["dp_dsc_would_fit"] is True
            if target_info["dp_fits_with_dsc"] is True:
                target_needs_dsc = True
                add_finding(
                    "warning",
                    "target_requires_420_or_dsc",
                    f"{t_label} needs DSC over active DP link",
                    f"Uncompressed RGB needs ~{req_gbps} Gbit/s vs ~{eff_gbps} Gbit/s effective DP capacity; "
                    "DSC is capable and estimated to fit.",
                )
            elif dp_dsc is None and dp_dsc_would_fit:
                target_needs_dsc = True
                add_finding(
                    "warning",
                    "target_requires_420_or_dsc",
                    f"{t_label} needs DSC over active DP link",
                    f"Uncompressed RGB needs ~{req_gbps} Gbit/s vs ~{eff_gbps} Gbit/s effective DP capacity; "
                    "DSC capability was not reported, so this mode requires DSC (or 4:2:0) to fit.",
                )
            else:
                bpc_over_budget = True
                rgb_fits_link = False
                add_finding(
                    "danger",
                    "target_over_dp_bandwidth",
                    f"{t_label} exceeds active DisplayPort bandwidth",
                    f"Needs ~{req_gbps} Gbit/s uncompressed RGB, but active link carries ~{eff_gbps} Gbit/s.",
                )
                if dp_dsc is False and dp_dsc_would_fit:
                    add_finding(
                        "warning",
                        "dp_dsc_missing",
                        "DisplayPort DSC is unavailable",
                        "DSC could carry this mode on the current DP link, but the link does not report DSC support.",
                    )
                if t_bpc > 8 and can_limit_to_8:
                    add_rec(
                        "limit-bpc-8",
                        "Cap color depth to 8 bpc",
                        "Lowering from higher bit depth to 8 bpc reduces DisplayPort bandwidth demand.",
                        "limit-color-depth",
                        {"mode": "limit", "target_bpc": 8},
                    )
                if has_did_v2 and (not has_v2_420 or exceeded_did_range is not None):
                    dp_tune_prefill: dict[str, Any] = {
                        "ycbcr420": True,
                        "enable_adaptive_sync": False,
                    }
                    if exceeded_did_range is not None and exceeded_did_range[0].version_major == 2:
                        _, did_rng = exceeded_did_range
                        dp_tune_prefill["max_hz"] = min(1023, max(did_rng.max_hz, math.ceil(t_hz)))
                        if t_clock_khz > 0:
                            dp_tune_prefill["max_clock_khz"] = min(
                                16_777_216, max(did_rng.max_clock_khz, t_clock_khz)
                            )
                    add_rec(
                        "dp-link-tune",
                        "Enable YCbCr 4:2:0 or tune DP range",
                        "Try DisplayID 2.x YCbCr 4:2:0 or verify a 4-lane DisplayPort link and DSC cable path.",
                        "displayport-link",
                        dp_tune_prefill,
                        experimental=True,
                    )

        if target_needs_dsc and signal is not None and signal.dsc_active is False:
            add_finding(
                "warning",
                "target_dsc_inactive",
                "DSC is required for target but currently inactive",
                f"{t_label} needs compression on this link, yet active signal reports DSC off.",
            )

        vrr_inverted = bool(limits.vrr_min and limits.vrr_max and limits.vrr_min > limits.vrr_max)
        if not vrr_inverted and limits.vrr_max and t_hz > limits.vrr_max + NOMINAL_RATE_TOLERANCE_HZ:
            add_rec(
                "expand-vrr",
                f"Expand VRR ceiling to {math.ceil(t_hz)} Hz",
                f"Current HDMI VRR ceiling is {limits.vrr_max} Hz, below target {t_hz:g} Hz.",
                "fix-vrr-range",
                {
                    "action": "expand",
                    "min_hz": min(limits.vrr_min or 48, 48),
                    "max_hz": min(1023, max(100, math.ceil(t_hz))),
                },
                experimental=True,
            )

        if (
            signal is not None
            and signal.bpc is not None
            and signal.bpc < t_bpc
            and t_bpc in (8, 10, 12)
            and "limit-bpc-8" not in rec_ids
            and not bpc_over_budget
        ):
            add_rec(
                "unlock-bpc",
                f"Unlock {t_bpc} bpc output",
                f"Active link negotiated {signal.bpc} bpc instead of requested {t_bpc} bpc.",
                "limit-color-depth",
                {"mode": "unlock", "target_bpc": t_bpc},
            )

        if (
            signal is not None
            and signal.pixel_format
            and any(tok in signal.pixel_format.lower() for tok in ("4:2:0", "420"))
            and "push-refresh-420" not in rec_ids
            and rgb_fits_link
        ):
            add_rec(
                "force-rgb",
                "Prefer RGB pixel format",
                f"Active link is using {signal.pixel_format}; switch to RGB if bandwidth allows.",
                "limit-color-depth",
                {"mode": "force-rgb", "target_bpc": 8},
            )

        has_hdr, _, _, _, has_dv = _edid_has_hdr_or_dv(edid)
        if has_hdr and has_dv and signal is not None and signal.hdr_active is False and t_bpc >= 10:
            add_rec(
                "fix-hdr-dv",
                "Check HDR / Dolby Vision blocks",
                "HDR is inactive while both HDR Static Metadata and Dolby Vision VSDB are present; "
                "optionally remove Dolby Vision if it interferes with HDR10 negotiation.",
                "fix-hdr",
                {"remove_dolby_vision": True},
            )

    if limits.vrr_min and limits.vrr_max and limits.vrr_min > limits.vrr_max:
        add_finding(
            "warning",
            "inverted_vrr_range",
            "HDMI VRR range is inverted",
            f"HDMI Forum VRR minimum ({limits.vrr_min} Hz) exceeds maximum ({limits.vrr_max} Hz).",
        )
        repaired_min = max(1, min(limits.vrr_max, 48))
        repaired_max = min(1023, max(100, limits.vrr_min, math.ceil(peak_refresh_hz)))
        add_rec(
            "fix-vrr-order",
            "Repair inverted VRR range",
            f"HDMI VRR min ({limits.vrr_min} Hz) exceeds max ({limits.vrr_max} Hz).",
            "fix-vrr-range",
            {"action": "expand", "min_hz": repaired_min, "max_hz": repaired_max},
        )

    if not any(item.severity in ("warning", "danger") for item in findings):
        checked_parts: list[str] = ["EDID declarations"]
        if parsed_kernel is not None:
            checked_parts.append("kernel mode list")
        if signal is not None and not signal.debugfs_access_limited:
            checked_parts.append("active link parameters")
        if len(checked_parts) == 1:
            scope_text = checked_parts[0]
        elif len(checked_parts) == 2:
            scope_text = f"{checked_parts[0]} and {checked_parts[1]}"
        else:
            scope_text = f"{checked_parts[0]}, {checked_parts[1]}, and {checked_parts[2]}"
        skipped_note = ""
        if signal is not None and signal.debugfs_access_limited:
            skipped_note = " Hardware link telemetry was not checked because debugfs permissions were denied."
        elif signal is None:
            skipped_note = " Hardware link telemetry was not checked (offline EDID)."
        add_finding(
            "info",
            "no_bottlenecks_found",
            "No bottlenecks detected",
            f"{scope_text} show no obvious cap for the checked target.{skipped_note}",
        )

    findings.sort(key=lambda item: _SEVERITY_ORDER[item.severity])
    return tuple(findings), tuple(recs)


def _build_summary(
    display_name: str,
    connector: str | None,
    pruned: Sequence[PrunedMode],
    findings: Sequence[DiagnosticFinding],
) -> str:
    label = f"{display_name} ({connector})" if connector else display_name
    danger_count = sum(1 for item in findings if item.severity == "danger")
    warning_count = sum(1 for item in findings if item.severity == "warning")
    if danger_count or warning_count:
        parts: list[str] = []
        if danger_count:
            parts.append(f"{danger_count} critical issue(s)")
        if warning_count:
            parts.append(f"{warning_count} warning(s)")
        if pruned:
            parts.append(f"{len(pruned)} pruned mode(s)")
        return f"{label}: {', '.join(parts)} — {findings[0].title}."
    return f"{label}: no bottlenecks detected."


def analyze_connector_bottlenecks(
    edid: EdidData,
    *,
    connector: str | None = None,
    signal: SignalReading | None = None,
    kernel_modes: Sequence[str] | None = None,
    target_width: int | None = None,
    target_height: int | None = None,
    target_hz: float | None = None,
    target_bpc: int = 8,
) -> BottleneckReport:
    """Analyze EDID, kernel modes, and negotiated link limits without mutating state."""
    edid_sha256 = hashlib.sha256(edid.raw).hexdigest()
    display_name = edid.display_name or connector or "Unknown display"
    link_parse_error: str | None = None
    try:
        limits = link_limits(edid, tolerate_malformed=True)
    except ValueError as exc:
        limits = LinkLimits()
        link_parse_error = str(exc)

    inv = inventory(edid)
    y420_vics = cta_420_vics(edid)
    groups = _group_edid_modes(edid, inv.modes, y420_vics)
    y420_count = sum(1 for group in groups if group.has_420)
    is_dp = _is_dp_connector(connector, signal, edid)
    known_signals = tuple(sig for mode in inv.supported() for sig in mode.signals())
    effective_range_bounds = _effective_base_range_bounds(edid, known_signals)
    peak_refresh_hz = max(
        (group.representative.signal.ceiling_hz for group in groups if not group.representative.signal.interlaced),
        default=0.0,
    )

    effective_kernel_modes: Sequence[str] | None
    if kernel_modes is not None:
        effective_kernel_modes = kernel_modes
    elif signal is not None and (signal.kernel_modes or signal.kernel_modes_present):
        effective_kernel_modes = signal.kernel_modes
    else:
        effective_kernel_modes = None

    parsed_kernel: _ParsedKernelModes | None = None
    kernel_mode_count: int | None = None
    if effective_kernel_modes is not None:
        candidate_parsed = _parse_kernel_modes(effective_kernel_modes)
        valid_count = candidate_parsed.resolution_only_count + candidate_parsed.explicit_rate_count
        if len(effective_kernel_modes) == 0 or valid_count > 0:
            parsed_kernel = candidate_parsed
            kernel_mode_count = valid_count

    audio_overhead = _collect_audio_overhead(edid)
    audio_hz, packets = audio_stream_for_edid(edid)

    pruned_list: list[PrunedMode] = []
    if parsed_kernel is not None:
        for group in groups:
            sig = group.representative.signal
            if not parsed_kernel.matches(sig.width, sig.height, sig.rate, sig.interlaced):
                pruned_list.append(
                    _classify_pruned_mode(
                        group, edid, limits, signal, is_dp, audio_hz, packets, effective_range_bounds,
                    )
                )
    pruned_list.sort(key=lambda item: (item.width * item.height, item.refresh_hz), reverse=True)
    pruned = tuple(pruned_list)

    link_summary = _build_link_summary(edid, limits, signal, connector, y420_count)

    target_spec = _target_from_inputs(groups, target_width, target_height, target_hz, target_bpc)
    target_info: dict[str, Any] | None = None
    target_signal: Signal | None = None
    frl_rgb_8: FrlFitResult | None = None
    frl_rgb_bpc: FrlFitResult | None = None
    if target_spec is not None:
        target_info, target_signal, frl_rgb_8, frl_rgb_bpc = _evaluate_target(
            edid, limits, signal, is_dp, audio_hz, packets, target_spec, effective_range_bounds,
        )
        peak_refresh_hz = max(peak_refresh_hz, float(target_info["refresh_hz"]))

    findings, recs = _build_findings_and_recs(
        edid=edid,
        limits=limits,
        link_parse_error=link_parse_error,
        signal=signal,
        parsed_kernel=parsed_kernel,
        is_dp=is_dp,
        edid_mode_count=len(groups),
        peak_refresh_hz=peak_refresh_hz,
        pruned=pruned,
        audio_overhead=audio_overhead,
        target_info=target_info,
        target_signal=target_signal,
        frl_rgb_8=frl_rgb_8,
        frl_rgb_bpc=frl_rgb_bpc,
        audio_hz=audio_hz,
        packets=packets,
    )
    summary = _build_summary(display_name, connector, pruned, findings)

    return BottleneckReport(
        connector=connector,
        display_name=display_name,
        edid_sha256=edid_sha256,
        target=target_info,
        edid_mode_count=len(groups),
        kernel_mode_count=kernel_mode_count,
        pruned_modes=pruned,
        active_signal=signal.to_dict() if signal is not None else None,
        link_summary=link_summary,
        audio_overhead=audio_overhead,
        findings=findings,
        recommendations=recs,
        summary=summary,
    )


def format_bottleneck_report(report: BottleneckReport) -> str:
    """Format a BottleneckReport in concise plain English for terminal output."""
    lines: list[str] = []
    header = report.display_name
    if report.connector:
        header = f"{header} [{report.connector}]"
    lines.append(f"{header} (EDID {report.edid_sha256[:12]})")
    lines.append(report.summary)

    link = report.link_summary
    link_iface = str(link.get("link_interface") or ("DisplayPort" if link.get("is_dp_connector") else "HDMI"))
    if link.get("is_dp_connector"):
        dp_bits: list[str] = []
        if link.get("dp_lanes") is not None:
            dp_bits.append(f"{link['dp_lanes']} lanes")
        if link.get("dp_rate"):
            dp_bits.append(str(link["dp_rate"]))
        if link.get("dp_dsc_capable"):
            dp_bits.append("DSC capable")
        if link.get("dp_fec_capable"):
            dp_bits.append("FEC capable")
        if link.get("dp_mst"):
            dp_bits.append("MST")
        dp_text = ", ".join(dp_bits) if dp_bits else "active DP lane/rate unavailable"
        lines.append(f"Link: DisplayPort ({dp_text})")
    elif link_iface == "HDMI" or link.get("has_hdmi_vsdb") or link.get("has_hf_vsdb"):
        hdmi_bits: list[str] = []
        if link.get("max_frl_rate"):
            hdmi_bits.append(f"FRL{link['max_frl_rate']} ({link['max_frl_gbps']} Gbit/s)")
        if link.get("max_tmds_mhz"):
            hdmi_bits.append(f"TMDS {link['max_tmds_mhz']} MHz")
        if link.get("dsc_1p2"):
            hdmi_bits.append(f"DSC 1.2 (FRL{link.get('dsc_frl_rate', 0)})")
        if link.get("vrr_min_hz") is not None:
            vrr_max = link.get("vrr_max_hz")
            vrr_max_text = f"{vrr_max} Hz" if vrr_max else "mode rate"
            hdmi_bits.append(f"VRR {link['vrr_min_hz']}-{vrr_max_text}")
        if link.get("active_link_rate"):
            hdmi_bits.append(f"active {link['active_link_rate']}")
        lines.append(f"Link: HDMI ({', '.join(hdmi_bits) if hdmi_bits else 'no HDMI caps advertised'})")
    else:
        other_bits: list[str] = []
        if link.get("active_link_rate"):
            other_bits.append(f"active {link['active_link_rate']}")
        suffix = f" ({', '.join(other_bits)})" if other_bits else ""
        lines.append(f"Link: {link_iface}{suffix}")

    if link.get("range_max_v_hz") or link.get("range_max_clock_mhz"):
        range_bits: list[str] = []
        if link.get("range_max_v_hz"):
            range_bits.append(f"V max {link['range_max_v_hz']} Hz")
        if link.get("range_max_h_khz"):
            range_bits.append(f"H max {link['range_max_h_khz']} kHz")
        if link.get("range_max_clock_mhz"):
            range_bits.append(f"clock max {link['range_max_clock_mhz']:g} MHz")
        lines.append(f"Base range: {', '.join(range_bits)}")

    if report.active_signal is not None:
        sig = report.active_signal
        sig_parts: list[str] = []
        if sig.get("width") and sig.get("height"):
            hz_part = f"@{sig['refresh_hz']:g} Hz" if sig.get("refresh_hz") else ""
            sig_parts.append(f"{sig['width']}x{sig['height']}{hz_part}")
        if sig.get("bpc"):
            sig_parts.append(f"{sig['bpc']} bpc")
        if sig.get("pixel_format"):
            sig_parts.append(str(sig["pixel_format"]))
        if sig.get("dsc_active") is not None:
            sig_parts.append("DSC on" if sig["dsc_active"] else "DSC off")
        if sig_parts:
            lines.append(f"Active signal: {', '.join(sig_parts)}")

    if report.target is not None:
        tgt = report.target
        tag = "Target" if tgt.get("explicit") else "Highest EDID mode"
        if tgt.get("timing_method") in ("unavailable", "invalid") or not tgt.get("pixel_clock_khz"):
            lines.append(
                f"{tag}: {tgt['width']}x{tgt['height']}@{tgt['refresh_hz']:g} Hz ({tgt['bpc']} bpc), "
                f"timing {tgt.get('timing_method', 'unavailable')}"
            )
        else:
            lines.append(
                f"{tag}: {tgt['width']}x{tgt['height']}@{tgt['refresh_hz']:g} Hz ({tgt['bpc']} bpc), "
                f"{tgt['timing_method']} {tgt['pixel_clock_mhz']} MHz (~{tgt['required_rgb_gbps']} Gbit/s RGB)"
            )

    lines.append(f"Audio: {report.audio_overhead.get('summary', 'none')}")

    if report.findings:
        lines.append("Findings:")
        for finding in report.findings:
            lines.append(f"  [{finding.severity.upper()}] {finding.title}: {finding.detail}")

    if report.pruned_modes:
        lines.append(f"Pruned modes ({len(report.pruned_modes)}):")
        for mode in report.pruned_modes[:_PRUNED_FORMAT_LIMIT]:
            reason_label = _pruned_reason_label(mode.reason_code)
            lines.append(f"  - {mode.label} ({reason_label}): {mode.reason_text}")
        remaining = len(report.pruned_modes) - _PRUNED_FORMAT_LIMIT
        if remaining > 0:
            lines.append(f"  ... and {remaining} more pruned mode(s)")

    if report.recommendations:
        lines.append("Recommendations:")
        for rec in report.recommendations:
            exp = " [experimental]" if rec.experimental else ""
            lines.append(f"  - {rec.title}{exp} (Quick Fix: {rec.wizard_id}): {rec.summary}")

    return "\n".join(lines)
