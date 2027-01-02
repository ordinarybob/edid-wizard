"""Frozen data contracts for live negotiated display signal inspection and diffing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

SignalSeverity = Literal["info", "warning", "danger"]


@dataclass(frozen=True)
class SignalReading:
    """Best-effort snapshot of what Linux and the desktop actually negotiated on a connector."""

    connector: str
    connected: bool | None = None
    enabled: bool | None = None
    dpms: str | None = None
    driver: str | None = None
    width: int | None = None
    height: int | None = None
    refresh_hz: float | None = None
    bpc: int | None = None
    max_bpc: int | None = None
    pixel_format: str | None = None
    colorspace: str | None = None
    framebuffer_format: str | None = None
    hdr_active: bool | None = None
    hdr_format: str | None = None
    vrr_capable: bool | None = None
    vrr_active: bool | None = None
    vrr_mode: str | None = None
    link_status: str | None = None
    link_rate: str | None = None
    dsc_active: bool | None = None
    scale: float | None = None
    preferred_mode: str | None = None
    compositor: str | None = None
    dp_lanes: int | None = None
    dp_rate: str | None = None
    dp_fec_capable: bool | None = None
    dp_dsc_capable: bool | None = None
    dp_mst: bool | None = None
    kernel_modes: tuple[str, ...] = ()
    kernel_modes_present: bool = False
    sources: tuple[str, ...] = ()
    debugfs_enriched: bool = False
    debugfs_access_limited: bool = False
    summary: str = ""

    def to_dict(self, *, include_kernel_modes: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "connector": self.connector,
            "connected": self.connected,
            "enabled": self.enabled,
            "dpms": self.dpms,
            "driver": self.driver,
            "width": self.width,
            "height": self.height,
            "refresh_hz": self.refresh_hz,
            "bpc": self.bpc,
            "max_bpc": self.max_bpc,
            "pixel_format": self.pixel_format,
            "colorspace": self.colorspace,
            "framebuffer_format": self.framebuffer_format,
            "hdr_active": self.hdr_active,
            "hdr_format": self.hdr_format,
            "vrr_capable": self.vrr_capable,
            "vrr_active": self.vrr_active,
            "vrr_mode": self.vrr_mode,
            "link_status": self.link_status,
            "link_rate": self.link_rate,
            "dsc_active": self.dsc_active,
            "scale": self.scale,
            "preferred_mode": self.preferred_mode,
            "compositor": self.compositor,
            "dp_lanes": self.dp_lanes,
            "dp_rate": self.dp_rate,
            "dp_fec_capable": self.dp_fec_capable,
            "dp_dsc_capable": self.dp_dsc_capable,
            "dp_mst": self.dp_mst,
        }
        if include_kernel_modes:
            payload["kernel_modes"] = list(self.kernel_modes)
        payload["kernel_modes_present"] = bool(self.kernel_modes_present)
        payload["sources"] = list(self.sources)
        payload["debugfs_enriched"] = self.debugfs_enriched
        payload["debugfs_access_limited"] = self.debugfs_access_limited
        payload["summary"] = self.summary
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SignalReading:
        raw_sources = data.get("sources") or ()
        sources = tuple(str(item) for item in raw_sources)
        raw_modes = data.get("kernel_modes") or ()
        kernel_modes = tuple(str(item) for item in raw_modes)
        raw_modes_present = data.get("kernel_modes_present")
        kernel_modes_present = bool(kernel_modes) if raw_modes_present is None else bool(raw_modes_present)
        return cls(
            connector=str(data["connector"]),
            connected=data.get("connected"),
            enabled=data.get("enabled"),
            dpms=data.get("dpms"),
            driver=data.get("driver"),
            width=data.get("width"),
            height=data.get("height"),
            refresh_hz=data.get("refresh_hz"),
            bpc=data.get("bpc"),
            max_bpc=data.get("max_bpc"),
            pixel_format=data.get("pixel_format"),
            colorspace=data.get("colorspace"),
            framebuffer_format=data.get("framebuffer_format"),
            hdr_active=data.get("hdr_active"),
            hdr_format=data.get("hdr_format"),
            vrr_capable=data.get("vrr_capable"),
            vrr_active=data.get("vrr_active"),
            vrr_mode=data.get("vrr_mode"),
            link_status=data.get("link_status"),
            link_rate=data.get("link_rate"),
            dsc_active=data.get("dsc_active"),
            scale=data.get("scale"),
            preferred_mode=data.get("preferred_mode"),
            compositor=data.get("compositor"),
            dp_lanes=data.get("dp_lanes"),
            dp_rate=data.get("dp_rate"),
            dp_fec_capable=data.get("dp_fec_capable"),
            dp_dsc_capable=data.get("dp_dsc_capable"),
            dp_mst=data.get("dp_mst"),
            kernel_modes=kernel_modes,
            kernel_modes_present=kernel_modes_present,
            sources=sources,
            debugfs_enriched=bool(data.get("debugfs_enriched", False)),
            debugfs_access_limited=bool(data.get("debugfs_access_limited", False)),
            summary=str(data.get("summary", "")),
        )


@dataclass(frozen=True)
class SignalChange:
    """One field-level delta between pre-trial and active negotiated signals."""

    field: str
    label: str
    before: Any
    after: Any
    severity: SignalSeverity
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "label": self.label,
            "before": self.before,
            "after": self.after,
            "severity": self.severity,
            "message": self.message,
        }


@dataclass(frozen=True)
class SignalDiff:
    """Comparison of negotiated display signals before and after a live change."""

    connector: str
    changed: bool
    changes: tuple[SignalChange, ...] = ()
    downgrades: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "connector": self.connector,
            "changed": self.changed,
            "changes": [item.to_dict() for item in self.changes],
            "downgrades": list(self.downgrades),
        }
