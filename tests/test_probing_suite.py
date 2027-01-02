"""Unit, CLI, and Flask API tests for capability probing, modeset, and live signal refresh."""

from __future__ import annotations

import io
import json
import logging
import math
import os
import queue
import select
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import pytest

from edid_wizard import _diagnose, _modeset, _polkit, _polkit_helper, _signal, cli, persist, system
from edid_wizard._cli_common import EX_DATAERR, EX_IOERR, EX_OK, EX_USAGE
from edid_wizard._diagnose import analyze_connector_bottlenecks, format_bottleneck_report
from edid_wizard._errors import ValidationError
from edid_wizard._frl import audio_stream_for_edid
from edid_wizard._modeset import (
    ModeSwitchResult,
    ModeTarget,
    apply_compositor_mode,
    revert_compositor_mode,
    validate_mode_target,
)
from edid_wizard._polkit import PolkitHelperError, PolkitLiveTrialSession
from edid_wizard._polkit_contract import PolkitStatus
from edid_wizard._relight import SessionContext
from edid_wizard._signal import (
    merge_signal_readings,
    parse_amdgpu_debugfs,
    parse_i915_display_info,
    read_live_signal,
)
from edid_wizard._signal_contract import SignalReading
from edid_wizard.editor import edit_document, editor_catalog
from edid_wizard.layout import BLOCK_SIZE, checksum_block, encode_cta
from edid_wizard.modifier import __all__ as modifier_all
from edid_wizard.modifier import (
    force_rgb_444,
    limit_color_depth,
    remove_hdr_vendor_block,
    strip_audio_for_bandwidth,
    unlock_color_depth,
)
from edid_wizard.modifier.dispatch import MODIFIER_REGISTRY
from edid_wizard.parser import EdidData, parse_edid, validate_checksum
from edid_wizard.parser._cta_aux import DOLBY_AUDIO_PREFIX, HDR10_PREFIX
from edid_wizard.persist._state import digest
from edid_wizard.validation import validate_candidate, validate_candidate_report, validate_export
from edid_wizard.video_formats import decode_video_formats, encode_video_formats
from tests.persist_lab import DISPLAY, PORT, display_variant
from tests.web_helpers import CONNECTOR, authenticated_client, device_delivery, local_client

# Standard 1920x1080@60 progressive DTD (148.5 MHz, 2200x1125, +H/+V sync).
_DTD_1080P60 = bytes.fromhex("023a801871382d40582c450058542100001e")
# HDMI 1.4 VSDB: OUI 03-0C-00, PA 1.0.0.0, DC_Y444=True (0x08), max TMDS 340 MHz (68 * 5).
_HDMI_VSDB_Y444 = encode_cta(3, bytes([0x03, 0x0C, 0x00, 0x10, 0x00, 0x08, 68]))
# HF-VSDB v1: 600 MHz TMDS char rate, SCDC, FRL5, 4:2:0 30/36/48-bit, DSC 1.2 + native 4:2:0, DSC FRL5 / 2 slices.
_HF_VSDB_FULL = encode_cta(
    3,
    bytes([0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x57, 0x00, 0x00, 0x00, 0xC0, 0x52]),
)
_HDR_STATIC_REC = encode_cta(7, bytes([0x06, 0x0F, 0x01, 0x00, 0x00, 0x00]))
_HDR10_PLUS_REC = encode_cta(7, HDR10_PREFIX + b"\x01")
_DOLBY_AUDIO_REC = encode_cta(7, DOLBY_AUDIO_PREFIX + b"\x00\x00")
_HDMI_AUDIO_REC = encode_cta(7, bytes([0x12, 0x00, 0x00]))
_SPEAKER_REC = encode_cta(4, bytes([0x01, 0x00, 0x00]))
_LPCM_192K_8CH_REC = encode_cta(1, bytes([0x0F, 0x7F, 0x07]))
_Y420_VDB_REC = encode_cta(7, bytes([0x0E, 97]))
_Y420_MAP_REC = encode_cta(7, bytes([0x0F, 0x03]))
_VDB_1080P_4K60_REC = encode_cta(2, bytes([16, 97]))


def _assert_all_checksums_valid(edid: EdidData) -> None:
    assert len(edid.raw) % BLOCK_SIZE == 0
    for idx in range(len(edid.raw) // BLOCK_SIZE):
        block = edid.raw[idx * BLOCK_SIZE : (idx + 1) * BLOCK_SIZE]
        assert validate_checksum(block), f"Invalid checksum in block {idx}"


def _cta_ext(*records: bytes, flags: int = 0xF0) -> bytes:
    body = b"".join(records)
    return checksum_block((bytes([2, 3, 4 + len(body), flags]) + body).ljust(128, b"\x00"))


def _did_v1_ext(*records: bytes) -> bytes:
    body = b"".join(records)
    section = bytes([0x12, len(body), 2, 0]) + body
    inner = (b"\x70" + section + bytes([-sum(section) & 0xFF])).ljust(128, b"\x00")
    return checksum_block(inner)


def _did_v2_record(tag: int, payload: bytes, revision: int = 0) -> bytes:
    return bytes([tag, revision, len(payload)]) + payload


def _did_v2_ext(*records: bytes) -> bytes:
    body = b"".join(records)
    section = bytes([0x20, len(body), 2, 0]) + body
    inner = (b"\x70" + section + bytes([-sum(section) & 0xFF])).ljust(128, b"\x00")
    return checksum_block(inner)


def _did_v2_type7_420_record() -> bytes:
    """Build a valid DisplayID 2.x Type VII rev 2 1920x1080@60 timing with ycbcr420=True."""
    timing = (
        (148500 - 1).to_bytes(3, "little")
        + bytes([0x83])
        + (1920 - 1).to_bytes(2, "little")
        + (280 - 1).to_bytes(2, "little")
        + ((88 - 1) | 0x8000).to_bytes(2, "little")
        + (44 - 1).to_bytes(2, "little")
        + (1080 - 1).to_bytes(2, "little")
        + (45 - 1).to_bytes(2, "little")
        + ((4 - 1) | 0x8000).to_bytes(2, "little")
        + (5 - 1).to_bytes(2, "little")
    )
    return _did_v2_record(0x22, timing, revision=2)


def _build_edid_14(
    *extensions: bytes,
    digital_bit_depth_code: int = 2,
    color_type: int = 3,
    analog: bool = False,
    interface_code: int = 0x02,
    max_v: int = 144,
    max_h: int = 255,
    max_clock_mhz: int = 600,
) -> EdidData:
    base = bytearray(128)
    base[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    base[8:10] = b"\x22\x0d"
    base[10:12] = b"\x01\x00"
    base[18:20] = b"\x01\x04"
    base[20] = 0x00 if analog else (0x80 | (digital_bit_depth_code << 4) | interface_code)
    base[21:23] = bytes([60, 34])
    base[23] = 120
    base[24] = (color_type << 3) | 0x02
    base[54:72] = _DTD_1080P60
    range_desc = bytes([
        0x00, 0x00, 0x00, 0xFD, 0x00,
        24, max_v, 15, max_h, max_clock_mhz // 10,
        0x01, 0x0A, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20,
    ])
    base[72:90] = range_desc
    base[126] = len(extensions)
    return parse_edid(checksum_block(base) + b"".join(extensions))


def _poll_until(predicate: Callable[[], Any], *, timeout: float = 2.0, interval: float = 0.02) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            return value
        time.sleep(interval)


def _make_sysfs_connector(
    drm_base: Path,
    connector: str,
    *,
    status: str = "connected",
    enabled: str = "enabled",
    modes: str | None = None,
    driver: str | None = None,
) -> Path:
    conn_dir = drm_base / connector
    conn_dir.mkdir(parents=True, exist_ok=True)
    (conn_dir / "status").write_text(f"{status}\n", encoding="utf-8")
    (conn_dir / "enabled").write_text(f"{enabled}\n", encoding="utf-8")
    if modes is not None:
        (conn_dir / "modes").write_text(modes, encoding="utf-8")
    if driver is not None:
        drv_dir = conn_dir / "device"
        drv_dir.mkdir(parents=True, exist_ok=True)
        target = drm_base / f"_driver_{driver}"
        target.mkdir(parents=True, exist_ok=True)
        link = drv_dir / "driver"
        if not link.exists():
            link.symlink_to(target)
    return conn_dir


def _sample_reading(connector: str = CONNECTOR, **overrides: Any) -> SignalReading:
    fields: dict[str, Any] = {
        "connector": connector,
        "connected": True,
        "enabled": True,
        "dpms": "On",
        "driver": "amdgpu",
        "width": 3840,
        "height": 2160,
        "refresh_hz": 144.0,
        "bpc": 10,
        "pixel_format": "RGB",
        "hdr_active": True,
        "hdr_format": "HDR10",
        "vrr_capable": True,
        "vrr_active": True,
        "link_status": "Good",
        "link_rate": "FRL5",
        "dsc_active": False,
        "sources": ("sysfs", "compositor", "debugfs"),
        "debugfs_enriched": True,
        "summary": "3840x2160 @ 144.00 Hz",
    }
    fields.update(overrides)
    return SignalReading(**fields)


def _patch_signal_api(monkeypatch: pytest.MonkeyPatch, single_fn: Any) -> None:
    from edid_wizard.web import _trials
    from edid_wizard.web import app as web_app

    monkeypatch.setattr(_signal, "read_live_signal", single_fn)
    for module in (web_app, _trials):
        if hasattr(module, "read_live_signal"):
            monkeypatch.setattr(module, "read_live_signal", single_fn)


def _set_polkit(monkeypatch: pytest.MonkeyPatch, available: bool) -> None:
    from edid_wizard.web import _http, _persistence, _trials
    from edid_wizard.web import app as web_app

    status = PolkitStatus(available=available, reason="ready" if available else "policy_missing")
    monkeypatch.setattr(_polkit, "is_polkit_available", lambda **kw: available)
    monkeypatch.setattr(_polkit, "polkit_status", lambda **kw: status)
    for module in (web_app, _persistence, _trials, _http):
        if hasattr(module, "is_polkit_available"):
            monkeypatch.setattr(module, "is_polkit_available", lambda **kw: available)
        if hasattr(module, "polkit_status"):
            monkeypatch.setattr(module, "polkit_status", lambda **kw: status)


# ---------------------------------------------------------------------------
# 1. _signal.py: kernel_modes & DP link/DPCD fields
# ---------------------------------------------------------------------------


class TestSignalKernelModesAndDp:
    def test_kernel_modes_dedup_blank_invalid_and_cap_256(self, tmp_path: Path) -> None:
        raw_modes = (
            "\n"
            "  3840x2160  \n"
            "3840x2160\n"
            "   \n"
            "1920x1080\n"
            "not-a-mode\n"
            "1920x1080\n"
            "1280x720\n"
        )
        parsed = _signal._parse_sysfs_modes(raw_modes)
        # Deduplicates and skips blanks; preserves non-blank raw sysfs lines (_diagnose filters invalid tokens).
        assert parsed == ("3840x2160", "1920x1080", "not-a-mode", "1280x720")
        assert _signal._parse_sysfs_modes("") == ()
        assert _signal._parse_sysfs_modes(None) == ()

        # _parse_sysfs_first_mode rejects invalid first line.
        assert _signal._parse_sysfs_first_mode("not-a-mode\n1920x1080\n") is None

        # Cap at 256 unique entries.
        many = "\n".join(f"{1000 + i}x{600 + (i % 400)}" for i in range(300))
        capped = _signal._parse_sysfs_modes(many)
        assert len(capped) == 256
        assert capped[0] == "1000x600"
        assert capped[-1] == "1255x855"

        drm = tmp_path / "drm"
        _make_sysfs_connector(drm, "card1-DP-1", modes=raw_modes)
        reading = read_live_signal("card1-DP-1", drm_base=str(drm), allow_compositor=False, allow_debugfs=False)
        assert reading.kernel_modes == ("3840x2160", "1920x1080", "not-a-mode", "1280x720")
        assert reading.preferred_mode == "3840x2160"

    def test_amdgpu_debugfs_dp_fields_and_backward_compat(self, tmp_path: Path) -> None:
        output_bpc = "Current: 10\n"
        link_settings = "Current: 2 0x1e 0 Verified: 4 0x1e 0\nMST: enabled\n"
        dsc_text = "DSC_Sink_Support: yes\nFEC_Sink_Support: supported\nDSC_Enabled: no\n"

        # parse_amdgpu_debugfs stays backward compatible (no dp_* keys added).
        legacy = parse_amdgpu_debugfs(output_bpc, link_settings, dsc_text)
        assert legacy == {"bpc": 10, "link_rate": "HBR3 (2 lanes)", "dsc_active": False}
        assert not any(key.startswith("dp_") for key in legacy)

        drm = tmp_path / "drm"
        debug = tmp_path / "debug"
        _make_sysfs_connector(drm, "card1-DP-1", modes="2560x1440\n")
        conn_debug = debug / "1" / "DP-1"
        conn_debug.mkdir(parents=True)
        (conn_debug / "output_bpc").write_text(output_bpc, encoding="utf-8")
        (conn_debug / "dp_link_settings").write_text(link_settings, encoding="utf-8")
        (conn_debug / "dsc_fec_support").write_text(dsc_text, encoding="utf-8")

        reading = read_live_signal(
            "card1-DP-1",
            drm_base=str(drm),
            debug_base=str(debug),
            allow_compositor=False,
            allow_debugfs=True,
        )
        assert reading.dp_lanes == 2
        assert reading.dp_rate == "HBR3"
        assert reading.dp_fec_capable is True
        assert reading.dp_dsc_capable is True
        assert reading.dp_mst is True
        assert reading.dsc_active is False
        assert reading.bpc == 10
        assert reading.link_rate == "HBR3 (2 lanes)"

        roundtrip = SignalReading.from_dict(reading.to_dict())
        assert roundtrip.dp_lanes == 2
        assert roundtrip.dp_rate == "HBR3"
        assert roundtrip.dp_fec_capable is True
        assert roundtrip.dp_dsc_capable is True
        assert roundtrip.dp_mst is True
        assert roundtrip.kernel_modes == ("2560x1440",)

    def test_i915_dp_fields_and_frl_exclusion(self, tmp_path: Path) -> None:
        # MST capability alone and runtime-disabled FEC must not set dp_mst or dp_fec_capable=False.
        dp_info_cap_only = """\
[CONNECTOR:101:DP-1]: status: connected
    Link rate: 540000
    Lane count: 2
    FEC: disabled
    DSC sink support: not supported
    MST capable: true
[CRTC:51:pipe A]: uapi: enable=yes, active=yes
    connectors: [CONNECTOR:101:DP-1]
    pipe bpp=24, output_format=RGB
"""
        parsed_dp = parse_i915_display_info(dp_info_cap_only, "DP-1")
        assert parsed_dp["dp_lanes"] == 2
        assert parsed_dp["dp_rate"] == "HBR2"
        assert "dp_fec_capable" not in parsed_dp
        assert parsed_dp["dp_dsc_capable"] is False
        assert "dp_mst" not in parsed_dp
        assert parsed_dp["link_rate"] == "HBR2 (2 lanes)"
        assert parsed_dp["bpc"] == 8
        assert parsed_dp["pixel_format"] == "RGB"

        dp_info_active = """\
[CONNECTOR:101:DP-1]: status: connected
    Link rate: 540000
    Lane count: 2
    FEC support: yes
    DSC sink support: supported
    MST enabled: true
"""
        parsed_active = parse_i915_display_info(dp_info_active, "DP-1")
        assert parsed_active["dp_fec_capable"] is True
        assert parsed_active["dp_dsc_capable"] is True
        assert parsed_active["dp_mst"] is True

        dp_info_sst = """\
[CONNECTOR:101:DP-1]: status: connected
    MST capable: true
    MST enabled: false
    FEC: disabled
"""
        parsed_sst = parse_i915_display_info(dp_info_sst, "DP-1")
        assert parsed_sst["dp_mst"] is False
        assert "dp_fec_capable" not in parsed_sst

        # Intel per-connector i915_dsc_fec_support populates dp_dsc_capable/dp_fec_capable/dsc_active.
        drm = tmp_path / "drm"
        debug = tmp_path / "debug"
        _make_sysfs_connector(drm, "card0-DP-1", modes="3840x2160\n")
        conn_debug = debug / "0" / "DP-1"
        conn_debug.mkdir(parents=True)
        (conn_debug / "i915_dsc_fec_support").write_text(
            "DSC_Enabled: no\nDSC_Sink_Support: yes\nFEC_Sink_Support: yes\n",
            encoding="utf-8",
        )
        i915_reading = read_live_signal(
            "card0-DP-1",
            drm_base=str(drm),
            debug_base=str(debug),
            allow_compositor=False,
            allow_debugfs=True,
        )
        assert i915_reading.dp_dsc_capable is True
        assert i915_reading.dp_fec_capable is True
        assert i915_reading.dsc_active is False
        assert i915_reading.dp_mst is None

        hdmi_info = """\
[CONNECTOR:102:HDMI-A-1]: status: connected
    Link rate: 12G4L
    Lane count: 4
"""
        parsed_hdmi = parse_i915_display_info(hdmi_info, "HDMI-A-1")
        assert parsed_hdmi["link_rate"] == "12G4L"
        assert not any(key.startswith("dp_") for key in parsed_hdmi)

        hdmi_gbps_info = """\
[CONNECTOR:102:HDMI-A-1]: status: connected
    Link rate: 12 Gbps
    Lane count: 4
"""
        parsed_hdmi_gbps = parse_i915_display_info(hdmi_gbps_info, "HDMI-A-1")
        assert parsed_hdmi_gbps["link_rate"] == "FRL6 (48 Gbps)"
        assert not any(key.startswith("dp_") for key in parsed_hdmi_gbps)

    def test_merge_signal_readings_dp_and_kernel_modes(self) -> None:
        base = SignalReading(
            connector="card1-DP-1",
            connected=True,
            dp_lanes=4,
            dp_rate="HBR3",
            dp_fec_capable=False,
            dp_dsc_capable=None,
            dp_mst=True,
            kernel_modes=("3840x2160", "1920x1080"),
            sources=("sysfs", "compositor"),
        )
        overlay = SignalReading(
            connector="card1-DP-1",
            dp_lanes=2,
            dp_rate=None,
            dp_fec_capable=True,
            dp_dsc_capable=True,
            dp_mst=None,
            kernel_modes=(),
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        merged = merge_signal_readings(base, overlay)
        assert merged.dp_lanes == 2
        assert merged.dp_rate == "HBR3"
        assert merged.dp_fec_capable is True
        assert merged.dp_dsc_capable is True
        assert merged.dp_mst is True
        assert merged.kernel_modes == ("3840x2160", "1920x1080")
        assert merged.sources == ("sysfs", "compositor", "debugfs")
        assert merged.debugfs_enriched is True


# ---------------------------------------------------------------------------
# 2. _diagnose.py, POST /api/diagnose, and CLI diagnose
# ---------------------------------------------------------------------------


class TestDiagnoseAnalysisAndInterfaces:
    def test_hdmi_frl_fallback_and_tmds_cap_and_pruned_modes(self, lg_g4: EdidData) -> None:
        # LG G4 advertises FRL5; simulated FRL3 and TMDS active links must trigger active_link_capped.
        frl_cap_sig = _sample_reading(
            CONNECTOR,
            link_rate="FRL3",
            kernel_modes=("1920x1080", "1280x720", "not-a-mode"),
        )
        report = analyze_connector_bottlenecks(
            lg_g4,
            connector=CONNECTOR,
            signal=frl_cap_sig,
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=10,
        )
        codes = {item.code for item in report.findings}
        assert "active_link_capped" in codes
        assert "kernel_modes_resolution_only" in codes
        assert "pruned_modes_summary" in codes
        assert any(m.width == 3840 and m.height == 2160 for m in report.pruned_modes)
        assert json.loads(json.dumps(report.to_dict()))["edid_sha256"] == report.edid_sha256

        text = format_bottleneck_report(report)
        assert "Link: HDMI" in text
        assert "Findings:" in text
        assert "Pruned modes" in text

        tmds_fallback = analyze_connector_bottlenecks(
            lg_g4,
            connector=CONNECTOR,
            signal=_sample_reading(CONNECTOR, link_rate="TMDS 600 MHz"),
        )
        assert any(f.code == "active_link_capped" and "TMDS" in f.title for f in tmds_fallback.findings)

        signal_frl_fmt = analyze_connector_bottlenecks(
            lg_g4,
            connector=CONNECTOR,
            signal=_sample_reading(CONNECTOR, link_rate="6G4L"),
        )
        assert any(f.code == "active_link_capped" and "FRL3" in f.detail for f in signal_frl_fmt.findings)

        # TMDS-only synthetic EDID (no FRL): 4K120 exceeds 340 MHz TMDS cap; 4K60 10 bpc exceeds at 10 bpc.
        tmds_only = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, _LPCM_192K_8CH_REC))
        tmds_report = analyze_connector_bottlenecks(
            tmds_only,
            connector="card0-HDMI-A-1",
            kernel_modes=("1920x1080@60",),
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=8,
        )
        tmds_codes = {item.code for item in tmds_report.findings}
        assert "target_over_tmds_budget" in tmds_codes
        assert "audio_blanking_overhead" in tmds_codes
        assert tmds_report.audio_overhead["can_reclaim_blanking"] is True
        assert any(m.width == 3840 and m.height == 2160 and m.reason_code == "over_tmds_budget"
                   for m in tmds_report.pruned_modes)
        assert any(rec.id == "hdmi-enable-frl" for rec in tmds_report.recommendations)
        assert "Audio:" in format_bottleneck_report(tmds_report)

        # Stripping audio eliminates blanking overhead reclaimable flag.
        stripped = strip_audio_for_bandwidth(tmds_only, keep_basic_stereo=True)
        stripped_report = analyze_connector_bottlenecks(stripped, connector="card0-HDMI-A-1")
        assert stripped_report.audio_overhead["can_reclaim_blanking"] is False
        assert stripped_report.audio_overhead["has_audio"] is True

        no_audio = strip_audio_for_bandwidth(tmds_only, keep_basic_stereo=False)
        assert analyze_connector_bottlenecks(no_audio).audio_overhead["has_audio"] is False

    def test_dp_reduced_lanes_mst_and_dsc(self, lg_g4: EdidData) -> None:
        # 3840x2160@120 10 bpc does not fit 2-lane HBR2 even at the 8 bpp DSC floor (~8.43 Gbit/s),
        # so dp_dsc_missing must NOT be emitted on 2-lane HBR2.
        dp_hbr2_no_dsc = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            dp_lanes=2,
            dp_rate="HBR2",
            dp_fec_capable=True,
            dp_dsc_capable=False,
            dp_mst=True,
            dsc_active=False,
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        report_hbr2 = analyze_connector_bottlenecks(
            lg_g4,
            connector="card0-DP-1",
            signal=dp_hbr2_no_dsc,
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=10,
        )
        hbr2_codes = {item.code for item in report_hbr2.findings}
        assert "active_link_capped" in hbr2_codes
        assert "dp_mst_shared_bandwidth" in hbr2_codes
        assert "target_over_dp_bandwidth" in hbr2_codes
        assert "dp_dsc_missing" not in hbr2_codes
        assert report_hbr2.link_summary["is_dp_connector"] is True
        dp_text = format_bottleneck_report(report_hbr2)
        assert "Link: DisplayPort" in dp_text
        assert "2 lanes" in dp_text
        assert "MST" in dp_text

        # On 2-lane HBR3 (~12.65 Gbit/s with FEC), DSC would carry 3840x2160@120 10 bpc,
        # so dp_dsc_capable=False MUST emit dp_dsc_missing.
        dp_hbr3_no_dsc = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            dp_lanes=2,
            dp_rate="HBR3",
            dp_fec_capable=True,
            dp_dsc_capable=False,
            dp_mst=False,
            dsc_active=False,
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        report_hbr3_no_dsc = analyze_connector_bottlenecks(
            lg_g4,
            connector="card0-DP-1",
            signal=dp_hbr3_no_dsc,
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=10,
        )
        hbr3_no_dsc_codes = {item.code for item in report_hbr3_no_dsc.findings}
        assert "target_over_dp_bandwidth" in hbr3_no_dsc_codes
        assert "dp_dsc_missing" in hbr3_no_dsc_codes

        dp_with_dsc = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            dp_lanes=2,
            dp_rate="HBR3",
            dp_fec_capable=True,
            dp_dsc_capable=True,
            dp_mst=False,
            dsc_active=False,
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        report_dsc = analyze_connector_bottlenecks(
            lg_g4,
            connector="card0-DP-1",
            signal=dp_with_dsc,
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=10,
        )
        dsc_codes = {item.code for item in report_dsc.findings}
        assert "target_requires_420_or_dsc" in dsc_codes
        assert "target_dsc_inactive" in dsc_codes
        assert "DSC capable" in format_bottleneck_report(report_dsc)

        # Active DSC with unknown sink capability (dp_dsc_capable=None) fits without error.
        dp_active_dsc = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            dp_lanes=2,
            dp_rate="HBR3",
            dp_fec_capable=None,
            dp_dsc_capable=None,
            dsc_active=True,
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        report_active_dsc = analyze_connector_bottlenecks(
            lg_g4,
            connector="card0-DP-1",
            signal=dp_active_dsc,
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=10,
        )
        active_dsc_codes = {item.code for item in report_active_dsc.findings}
        assert "target_requires_420_or_dsc" in active_dsc_codes
        assert "target_over_dp_bandwidth" not in active_dsc_codes
        assert "target_dsc_inactive" not in active_dsc_codes
        assert report_active_dsc.target is not None
        assert report_active_dsc.target["dp_fits_with_dsc"] is True

        # 4K@240 12 bpc fits 4-lane HBR3 under real 8 bpp DSC floor (~18.3 <= ~25.3 Gbit/s).
        dp_4xhbr3 = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            dp_lanes=4,
            dp_rate="HBR3",
            dp_fec_capable=True,
            dp_dsc_capable=True,
            dsc_active=False,
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        report_4k240 = analyze_connector_bottlenecks(
            lg_g4,
            connector="card0-DP-1",
            signal=dp_4xhbr3,
            target_width=3840,
            target_height=2160,
            target_hz=240.0,
            target_bpc=12,
        )
        codes_4k240 = {item.code for item in report_4k240.findings}
        assert "target_requires_420_or_dsc" in codes_4k240
        assert "target_over_dp_bandwidth" not in codes_4k240
        assert report_4k240.target is not None
        assert report_4k240.target["dp_fits_with_dsc"] is True

        # Fallback lane count parsing from link_rate when dp_lanes is None.
        dp_fallback_lanes = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            dp_lanes=None,
            dp_rate=None,
            link_rate="HBR3 (4 lanes)",
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        report_fb = analyze_connector_bottlenecks(
            lg_g4,
            connector="card0-DP-1",
            signal=dp_fallback_lanes,
            target_width=3840,
            target_height=2160,
            target_hz=60.0,
            target_bpc=8,
        )
        assert report_fb.target is not None
        assert report_fb.target["dp_effective_gbps"] == 25.92
        assert report_fb.target["dp_fits_uncompressed"] is True

        dp_fallback_2l = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            dp_lanes=None,
            dp_rate=None,
            link_rate="HBR3 (2 lanes)",
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        report_fb_2l = analyze_connector_bottlenecks(lg_g4, connector="card0-DP-1", signal=dp_fallback_2l)
        assert "active_link_capped" in {item.code for item in report_fb_2l.findings}

        # Pruned mode exceeding 8 bpp DSC floor on 2-lane HBR2 still classifies as active_link_capped.
        dp_hbr2_dsc = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            dp_lanes=2,
            dp_rate="HBR2",
            dp_fec_capable=True,
            dp_dsc_capable=True,
            kernel_modes=("1920x1080",),
            kernel_modes_present=True,
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        report_pruned_dp = analyze_connector_bottlenecks(lg_g4, connector="card0-DP-1", signal=dp_hbr2_dsc)
        assert any(
            m.width == 3840 and m.height == 2160 and m.refresh_hz >= 119.0 and m.reason_code == "active_link_capped"
            for m in report_pruned_dp.pruned_modes
        )

    def test_hdmi_real_edid_timing_and_link_rate_parsing(self, lg_g4: EdidData) -> None:
        # Stock mode and explicit EDID modes use real EDID timings without false 80 px audio shortfall.
        stock_report = analyze_connector_bottlenecks(lg_g4, connector=CONNECTOR)
        assert stock_report.target is not None
        assert stock_report.target["timing_method"] == "edid"
        assert "target_audio_blanking_shortfall" not in {f.code for f in stock_report.findings}

        fhd_report = analyze_connector_bottlenecks(
            lg_g4,
            connector=CONNECTOR,
            target_width=1920,
            target_height=1080,
            target_hz=60.0,
            target_bpc=8,
        )
        assert fhd_report.target is not None
        assert fhd_report.target["timing_method"] == "edid"
        assert "target_audio_blanking_shortfall" not in {f.code for f in fhd_report.findings}

        uhd8k_report = analyze_connector_bottlenecks(
            lg_g4,
            connector=CONNECTOR,
            target_width=7680,
            target_height=4320,
            target_hz=120.0,
            target_bpc=10,
        )
        uhd8k_codes = {f.code: f.severity for f in uhd8k_report.findings}
        assert uhd8k_report.target is not None
        assert uhd8k_report.target["timing_method"] == "cvt-rb"
        assert "target_audio_blanking_shortfall" not in uhd8k_codes
        assert uhd8k_codes.get("target_over_frl_budget") == "danger"

        # HDMI active link-rate parsing handles aggregate, per-lane+lanes, and compact FRL tokens.
        assert _diagnose._parse_hdmi_active_link("FRL 48 Gbps (4 lanes)") == (6, 48.0, False)
        assert _diagnose._parse_hdmi_active_link("12 Gbps (4 lanes)") == (6, 48.0, False)
        assert _diagnose._parse_hdmi_active_link("12G4L") == (6, 48.0, False)
        assert _diagnose._parse_hdmi_active_link("FRL 24 Gbps (4 lanes)") == (3, 24.0, False)
        assert _diagnose._parse_hdmi_active_link("0 Gbps") == (None, None, False)

        for full_rate in ("FRL 48 Gbps (4 lanes)", "12 Gbps (4 lanes)", "12G4L"):
            rep = analyze_connector_bottlenecks(
                lg_g4,
                connector=CONNECTOR,
                signal=_sample_reading(CONNECTOR, link_rate=full_rate),
            )
            assert "active_link_capped" not in {f.code for f in rep.findings}
            assert rep.link_summary["is_dp_connector"] is False
            assert "dp_lanes" not in rep.link_summary

    def test_debugfs_access_limited_and_cached_hardware_signal_reuse(
        self,
        monkeypatch: pytest.MonkeyPatch,
        lg_g4: EdidData,
        lg_g4_raw: bytes,
    ) -> None:
        limited_sig = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            width=1920,
            height=1080,
            refresh_hz=60.0,
            debugfs_access_limited=True,
            sources=("sysfs", "compositor"),
        )
        direct_rep = analyze_connector_bottlenecks(
            lg_g4,
            connector="card0-DP-1",
            signal=limited_sig,
            target_width=1920,
            target_height=1080,
            target_hz=60.0,
            target_bpc=8,
        )
        by_code = {f.code: f for f in direct_rep.findings}
        assert "debugfs_access_limited" in by_code
        assert by_code["debugfs_access_limited"].severity == "info"
        assert "no_bottlenecks_found" in by_code
        assert "active link parameters" not in by_code["no_bottlenecks_found"].detail
        assert "debugfs" in by_code["no_bottlenecks_found"].detail.lower()

        pytest.importorskip("flask")
        from edid_wizard.web.app import create_app

        monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
        _set_polkit(monkeypatch, True)
        unpriv = SignalReading(
            connector=CONNECTOR,
            connected=True,
            enabled=True,
            width=3840,
            height=2160,
            refresh_hz=120.0,
            debugfs_access_limited=True,
            sources=("sysfs", "compositor"),
        )
        _patch_signal_api(monkeypatch, lambda conn, **kw: unpriv)
        root_hw = _sample_reading(
            CONNECTOR,
            link_rate="FRL3",
            bpc=8,
            pixel_format="RGB",
            debugfs_enriched=True,
            debugfs_access_limited=False,
        )
        monkeypatch.setattr(_polkit, "invoke_signal_helper", lambda conn, **kw: root_hw.to_dict())

        app = create_app()
        client = authenticated_client(app)

        # Before hardware read: diagnose reports debugfs_access_limited and cannot see FRL3 cap.
        r1 = client.post("/api/diagnose", json={"edid_hex": lg_g4_raw.hex(), "connector": CONNECTOR})
        assert r1.status_code == 200
        codes1 = {f["code"] for f in r1.get_json()["findings"]}
        assert "debugfs_access_limited" in codes1
        assert "active_link_capped" not in codes1

        # Polkit hardware read caches the privileged telemetry for this session + connector.
        hw_resp = client.post(f"/api/signal/{CONNECTOR}/hardware")
        assert hw_resp.status_code == 200
        assert hw_resp.get_json()["link_rate"] == "FRL3"

        # Subsequent /api/diagnose reuses cached hardware telemetry and detects active_link_capped.
        r2 = client.post("/api/diagnose", json={"edid_hex": lg_g4_raw.hex(), "connector": CONNECTOR})
        assert r2.status_code == 200
        codes2 = {f["code"] for f in r2.get_json()["findings"]}
        assert "active_link_capped" in codes2
        assert "debugfs_access_limited" not in codes2

        # refresh_signal=True invalidates the session cache and falls back to fresh unprivileged read.
        r3 = client.post(
            "/api/diagnose",
            json={"edid_hex": lg_g4_raw.hex(), "connector": CONNECTOR, "refresh_signal": True},
        )
        assert r3.status_code == 200
        codes3 = {f["code"] for f in r3.get_json()["findings"]}
        assert "debugfs_access_limited" in codes3
        assert "active_link_capped" not in codes3

    def test_best_dsc_fit_sink_limits(self) -> None:
        # (a) 2-slice 340 MHz sink (680 MHz max) on FRL3 (24 Gbit/s, where neither RGB nor 4:2:0 fits uncompressed)
        # cannot decode 4K@240 (~2285 MHz), whereas an 8-slice 340 MHz sink (2720 MHz max) fits via DSC.
        hf_2slice = encode_cta(
            3,
            bytes([0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x30, 0x00, 0x00, 0x00, 0x83, 0x32, 15]),
        )
        edid_2slice = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, hf_2slice))
        rep_2slice = analyze_connector_bottlenecks(
            edid_2slice,
            connector=CONNECTOR,
            target_width=3840,
            target_height=2160,
            target_hz=240.0,
            target_bpc=8,
        )
        assert rep_2slice.target is not None
        assert rep_2slice.target["dsc_ok"] is False
        assert "target_over_frl_budget" in {f.code for f in rep_2slice.findings}

        hf_8slice = encode_cta(
            3,
            bytes([0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x30, 0x00, 0x00, 0x00, 0x83, 0x35, 15]),
        )
        edid_8slice = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, hf_8slice))
        rep_8slice = analyze_connector_bottlenecks(
            edid_8slice,
            connector=CONNECTOR,
            target_width=3840,
            target_height=2160,
            target_hz=240.0,
            target_bpc=8,
        )
        assert rep_8slice.target is not None
        assert rep_8slice.target["dsc_ok"] is True

        # (b) 4 KiB chunk buffer (chunk_code=3 -> 4096 B) on FRL3 cannot carry 8K@60 (7680 B at 8 bpp),
        # whereas a 16 KiB chunk buffer (chunk_code=15) fits via DSC.
        hf_4kib = encode_cta(
            3,
            bytes([0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x30, 0x00, 0x00, 0x00, 0x83, 0x35, 3]),
        )
        edid_4kib = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, hf_4kib))
        rep_4kib = analyze_connector_bottlenecks(
            edid_4kib,
            connector=CONNECTOR,
            target_width=7680,
            target_height=4320,
            target_hz=60.0,
            target_bpc=8,
        )
        assert rep_4kib.target is not None
        assert rep_4kib.target["dsc_ok"] is False
        assert "target_over_frl_budget" in {f.code for f in rep_4kib.findings}

        rep_16kib = analyze_connector_bottlenecks(
            edid_8slice,
            connector=CONNECTOR,
            target_width=7680,
            target_height=4320,
            target_hz=60.0,
            target_bpc=8,
        )
        assert rep_16kib.target is not None
        assert rep_16kib.target["dsc_ok"] is True

        # (c) dsc_10bpc=False (byte 10 = 0x80) allows 8 bpc DSC but rejects 10 bpc DSC.
        hf_8bpc_only = encode_cta(
            3,
            bytes([0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x60, 0x00, 0x00, 0x00, 0x80, 0x65, 15]),
        )
        edid_8bpc_dsc = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, hf_8bpc_only))
        rep_8 = analyze_connector_bottlenecks(
            edid_8bpc_dsc,
            connector=CONNECTOR,
            target_width=3840,
            target_height=2160,
            target_hz=240.0,
            target_bpc=8,
        )
        rep_10 = analyze_connector_bottlenecks(
            edid_8bpc_dsc,
            connector=CONNECTOR,
            target_width=3840,
            target_height=2160,
            target_hz=240.0,
            target_bpc=10,
        )
        assert rep_8.target is not None and rep_8.target["dsc_ok"] is True
        assert rep_10.target is not None and rep_10.target["dsc_ok"] is False

    def test_malformed_edid_tolerance(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # (a) Bad DisplayID checksum, (b) truncated 4-byte HF-VSDB, (c) version-2 HF-VSDB.
        bad_did = bytearray(_did_v2_ext(_did_v2_record(0x26, bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0, 0, 0, 0]))))
        bad_did[-1] ^= 0x01
        edid_bad_did = _build_edid_14(bytes(bad_did))
        edid_trunc_hf = _build_edid_14(
            _cta_ext(_VDB_1080P_4K60_REC, encode_cta(3, bytes([0xD8, 0x5D, 0xC4, 1]))),
        )
        edid_v2_hf = _build_edid_14(
            _cta_ext(_VDB_1080P_4K60_REC, encode_cta(3, bytes([0xD8, 0x5D, 0xC4, 2, 120, 0x80, 0x50]))),
        )

        pytest.importorskip("flask")
        from edid_wizard.web.app import create_app

        app = create_app()
        client = authenticated_client(app)

        for idx, broken in enumerate((edid_bad_did, edid_trunc_hf, edid_v2_hf)):
            rep = analyze_connector_bottlenecks(broken)
            assert any(f.code == "link_block_conflict" and f.severity == "warning" for f in rep.findings)

            resp = client.post("/api/diagnose", json={"edid_hex": broken.raw.hex()})
            assert resp.status_code == 200
            assert any(f["code"] == "link_block_conflict" for f in resp.get_json()["findings"])

            path = tmp_path / f"malformed_{idx}.bin"
            path.write_bytes(broken.raw)
            assert cli.main(["diagnose", str(path), "--json"]) == EX_OK
            cli_out = json.loads(capsys.readouterr().out)
            assert any(f["code"] == "link_block_conflict" for f in cli_out["findings"])

    def test_target_bpc_frl_failure_reason_and_color_recommendations(self, lg_g4: EdidData) -> None:
        # 340 MHz TMDS checking 4K@60 12 bpc: 4:2:0 fits only at 8 bpc (297 MHz), not 12 bpc (445.5 MHz).
        tmds_only = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444))
        rep_tmds12 = analyze_connector_bottlenecks(
            tmds_only,
            connector=CONNECTOR,
            target_width=3840,
            target_height=2160,
            target_hz=60.0,
            target_bpc=12,
        )
        assert rep_tmds12.target is not None
        assert rep_tmds12.target["tmds_420_8bit_ok"] is True
        assert rep_tmds12.target["tmds_420_bpc_ok"] is False
        rec_420 = next(rec for rec in rep_tmds12.recommendations if rec.id == "push-refresh-420")
        assert "8 bpc" in rec_420.title

        # FRL5 (no DSC) with VIC 118 (4K@120): 8 bpc fits, 12 bpc fails -> frl_failure_reason populated.
        hf_frl5_nodsc = encode_cta(3, bytes([0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x50]))
        vdb_4k120 = encode_cta(2, bytes([16, 97, 118]))
        edid_frl5 = _build_edid_14(_cta_ext(vdb_4k120, _HDMI_VSDB_Y444, hf_frl5_nodsc))
        rep_frl12 = analyze_connector_bottlenecks(
            edid_frl5,
            connector=CONNECTOR,
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=12,
        )
        assert rep_frl12.target is not None
        assert rep_frl12.target["frl_rgb_8bit_ok"] is True
        assert rep_frl12.target["frl_rgb_bpc_ok"] is False
        assert rep_frl12.target["frl_failure_reason"] is not None
        assert rep_frl12.target["frl_remediation"]

        # "YCbCr 4:2:0" from parse_i915_display_info triggers force-rgb when RGB fits, suppressed when not.
        i915_420 = """\
[CONNECTOR:102:HDMI-A-1]: status: connected
[CRTC:51:pipe A]: uapi: enable=yes, active=yes
    connectors: [CONNECTOR:102:HDMI-A-1]
    pipe bpp=24, output_format=YCBCR420
"""
        parsed_420 = parse_i915_display_info(i915_420, "HDMI-A-1")
        assert parsed_420["pixel_format"] == "YCbCr 4:2:0"
        sig_420 = _sample_reading(CONNECTOR, pixel_format=parsed_420["pixel_format"], bpc=8, link_rate="FRL5")
        rep_rgb_fits = analyze_connector_bottlenecks(
            lg_g4,
            connector=CONNECTOR,
            signal=sig_420,
            target_width=3840,
            target_height=2160,
            target_hz=60.0,
            target_bpc=8,
        )
        assert "force-rgb" in {rec.id for rec in rep_rgb_fits.recommendations}

        rep_rgb_blocked = analyze_connector_bottlenecks(
            tmds_only,
            connector=CONNECTOR,
            signal=sig_420,
            target_width=3840,
            target_height=2160,
            target_hz=60.0,
            target_bpc=8,
        )
        assert "force-rgb" not in {rec.id for rec in rep_rgb_blocked.recommendations}

        # Deep-color 340 MHz TMDS checking 4K@30 (297 MHz) at 10 bpc with active 8 bpc:
        # limit-bpc-8 fires and contradictory unlock-bpc is suppressed.
        hdmi_30bit = encode_cta(3, bytes([0x03, 0x0C, 0x00, 0x10, 0x00, 0x18, 68]))
        vdb_4k30 = encode_cta(2, bytes([16, 95]))
        tmds_deep = _build_edid_14(_cta_ext(vdb_4k30, hdmi_30bit), digital_bit_depth_code=3)
        rep_no_contra = analyze_connector_bottlenecks(
            tmds_deep,
            connector=CONNECTOR,
            signal=_sample_reading(CONNECTOR, bpc=8, link_rate="TMDS 340 MHz"),
            target_width=3840,
            target_height=2160,
            target_hz=30.0,
            target_bpc=10,
        )
        rec_ids = {rec.id for rec in rep_no_contra.recommendations}
        assert "limit-bpc-8" in rec_ids
        assert "unlock-bpc" not in rec_ids

        # 8-bpc-only EDID must suppress no-op limit-bpc-8 as well as unlock-bpc.
        hdmi_8only = encode_cta(3, bytes([0x03, 0x0C, 0x00, 0x10, 0x00, 0x00, 68]))
        tmds_8only = _build_edid_14(
            _cta_ext(vdb_4k30, hdmi_8only, flags=0x00),
            digital_bit_depth_code=2,
            color_type=0,
        )
        rep_8only = analyze_connector_bottlenecks(
            tmds_8only,
            connector=CONNECTOR,
            signal=_sample_reading(CONNECTOR, bpc=8, link_rate="TMDS 340 MHz"),
            target_width=3840,
            target_height=2160,
            target_hz=30.0,
            target_bpc=10,
        )
        rec_ids_8only = {rec.id for rec in rep_8only.recommendations}
        assert "limit-bpc-8" not in rec_ids_8only
        assert "unlock-bpc" not in rec_ids_8only

    def test_empty_sysfs_modes_and_unparseable_kernel_modes(self, tmp_path: Path, lg_g4: EdidData) -> None:
        drm = tmp_path / "drm"
        _make_sysfs_connector(drm, "card1-DP-1", modes="")
        reading = read_live_signal("card1-DP-1", drm_base=str(drm), allow_compositor=False, allow_debugfs=False)
        assert reading.kernel_modes == ()
        assert reading.kernel_modes_present is True
        assert SignalReading.from_dict(reading.to_dict()).kernel_modes_present is True

        report_empty = analyze_connector_bottlenecks(lg_g4, connector="card1-DP-1", signal=reading)
        assert report_empty.kernel_mode_count == 0
        assert len(report_empty.pruned_modes) == report_empty.edid_mode_count
        assert "pruned_modes_summary" in {f.code for f in report_empty.findings}

        report_unparseable = analyze_connector_bottlenecks(
            lg_g4,
            connector="card1-DP-1",
            kernel_modes=("not-a-mode", "also-garbage"),
        )
        assert report_unparseable.kernel_mode_count is None
        assert report_unparseable.pruned_modes == ()

    def test_inverted_vrr_order_finding_and_expand_prefill(self) -> None:
        # Byte 8 = 60 (vrr_min=60), byte 9 = 48 (vrr_max=48) -> inverted HDMI VRR range.
        hf_inv_vrr = encode_cta(3, bytes([0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x50, 0x00, 60, 48]))
        edid_inv = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, hf_inv_vrr))
        report = analyze_connector_bottlenecks(edid_inv, connector=CONNECTOR)
        assert any(f.code == "inverted_vrr_range" and f.severity == "warning" for f in report.findings)
        rec = next(item for item in report.recommendations if item.id == "fix-vrr-order")
        assert rec.wizard_id == "fix-vrr-range"
        assert rec.prefill["action"] == "expand"
        assert 1 <= rec.prefill["min_hz"] <= 48
        assert rec.prefill["max_hz"] >= 100
        assert rec.prefill["min_hz"] < rec.prefill["max_hz"]

    def test_dp_range_routing_no_did_v1_and_v2(self) -> None:
        # (a) DP without DisplayID routes base-EDID range failure to push-refresh (expand_range=True).
        dp_no_did = _build_edid_14(interface_code=0x05, max_v=60, max_clock_mhz=300)
        rep_no_did = analyze_connector_bottlenecks(
            dp_no_did,
            connector="card0-DP-1",
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=8,
        )
        ids_no_did = {r.id for r in rep_no_did.recommendations}
        assert "push-refresh-range" in ids_no_did
        assert "dp-range" not in ids_no_did
        assert "dp-link-tune" not in ids_no_did

        # (b) DP with DisplayID 1.x timing range (0x09) emits 10 kHz-aligned dp-range without ycbcr420.
        did1_range = _did_v2_record(
            0x09,
            (2500 - 1).to_bytes(3, "little")
            + (30000 - 1).to_bytes(3, "little")
            + bytes([15, 135])
            + (80).to_bytes(2, "little")
            + bytes([24, 60])
            + (10).to_bytes(2, "little")
            + bytes([0x60]),
        )
        dp_did1 = _build_edid_14(_did_v1_ext(did1_range), interface_code=0x05, max_v=240, max_clock_mhz=1500)
        rep_did1 = analyze_connector_bottlenecks(
            dp_did1,
            connector="card0-DP-1",
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=8,
        )
        rec_v1 = next(r for r in rep_did1.recommendations if r.id == "dp-range")
        assert rec_v1.wizard_id == "displayport-link"
        assert "ycbcr420" not in rec_v1.prefill
        assert rec_v1.prefill["max_clock_khz"] % 10 == 0
        assert rec_v1.prefill["max_hz"] <= 255
        assert rec_v1.prefill["enable_adaptive_sync"] is False

        # (c) DP with DisplayID 2.x range (0x25) + 0x26 4:2:0 keeps 4:2:0 and does not force Adaptive-Sync.
        did2_range = _did_v2_record(
            0x25,
            (25000 - 1).to_bytes(3, "little")
            + (300000 - 1).to_bytes(3, "little")
            + bytes([24, 60, 0x00]),
        )
        did2_if = _did_v2_record(0x26, bytes([0x06, 0x06, 0x03, 0x03, 0x01, 0x00, 0x00, 0x00, 0x00]))
        dp_did2 = _build_edid_14(_did_v2_ext(did2_range, did2_if), interface_code=0x05, max_v=240, max_clock_mhz=1500)
        narrow_dp = SignalReading(
            connector="card0-DP-1",
            connected=True,
            enabled=True,
            dp_lanes=2,
            dp_rate="HBR2",
            dp_dsc_capable=False,
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        rep_did2 = analyze_connector_bottlenecks(
            dp_did2,
            connector="card0-DP-1",
            signal=narrow_dp,
            target_width=3840,
            target_height=2160,
            target_hz=120.0,
            target_bpc=10,
        )
        rec_v2_range = next(r for r in rep_did2.recommendations if r.id == "dp-range")
        assert "ycbcr420" not in rec_v2_range.prefill
        assert rec_v2_range.prefill["max_hz"] >= 120
        rec_v2_tune = next(r for r in rep_did2.recommendations if r.id == "dp-link-tune")
        assert rec_v2_tune.prefill["enable_adaptive_sync"] is False

    def test_api_diagnose_auth_csrf_origin_readonly_and_validation(
        self,
        monkeypatch: pytest.MonkeyPatch,
        lg_g4_raw: bytes,
    ) -> None:
        pytest.importorskip("flask")
        from edid_wizard.web.app import create_app

        app = create_app()
        client = authenticated_client(app)

        # Auth / CSRF / Origin enforcement.
        assert local_client(app).post("/api/diagnose", json={"edid_hex": lg_g4_raw.hex()}).status_code == 401
        no_csrf = authenticated_client(app, csrf=False)
        assert no_csrf.post("/api/diagnose", json={"edid_hex": lg_g4_raw.hex()}).status_code == 403
        bad_origin = client.post(
            "/api/diagnose",
            json={"edid_hex": lg_g4_raw.hex()},
            headers={"Origin": "http://evil.example"},
        )
        assert bad_origin.status_code == 403

        # Ensure read-only: any hardware mutation attempt fails loudly.
        monkeypatch.setattr(system, "write_edid_to_drm", lambda *a, **kw: pytest.fail("must not write"))
        monkeypatch.setattr(system, "write_trial", lambda *a, **kw: pytest.fail("must not start trial"))
        monkeypatch.setattr(system, "restore_override", lambda *a, **kw: pytest.fail("must not restore"))
        _patch_signal_api(
            monkeypatch,
            lambda conn, **kw: _sample_reading(conn, link_rate="FRL3", kernel_modes=("1920x1080",)),
        )

        resp = client.post(
            "/api/diagnose",
            json={
                "edid_hex": lg_g4_raw.hex(),
                "connector": CONNECTOR,
                "target_width": 3840,
                "target_height": 2160,
                "target_hz": 120.0,
                "target_bpc": 10,
            },
        )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["connector"] == CONNECTOR
        assert body["edid_sha256"] == digest(lg_g4_raw)
        assert body["target"]["width"] == 3840
        assert body["target"]["height"] == 2160
        assert body["target"]["refresh_hz"] == 120.0
        assert body["target"]["bpc"] == 10
        assert isinstance(body["findings"], list)
        assert isinstance(body["recommendations"], list)
        assert isinstance(body["pruned_modes"], list)
        assert "audio_overhead" in body and "link_summary" in body

        # Invalid or missing inputs return 400.
        bad_payloads: list[dict[str, Any]] = [
            {},
            {"edid_hex": "zz"},
            {"edid_hex": lg_g4_raw.hex(), "connector": "invalid_name"},
            {"edid_hex": lg_g4_raw.hex(), "connector": 123},
            {"edid_hex": lg_g4_raw.hex(), "target_width": 0},
            {"edid_hex": lg_g4_raw.hex(), "target_width": True},
            {"edid_hex": lg_g4_raw.hex(), "target_height": 20000},
            {"edid_hex": lg_g4_raw.hex(), "target_hz": 0},
            {"edid_hex": lg_g4_raw.hex(), "target_hz": 1001},
            {"edid_hex": lg_g4_raw.hex(), "target_hz": "120"},
            {"edid_hex": lg_g4_raw.hex(), "target_width": 3840},
            {"edid_hex": lg_g4_raw.hex(), "target_width": 3840, "target_height": 2160},
            {"edid_hex": lg_g4_raw.hex(), "target_hz": 120.0},
            {"edid_hex": lg_g4_raw.hex(), "target_bpc": 6},
            {"edid_hex": lg_g4_raw.hex(), "target_bpc": 7},
            {"edid_hex": lg_g4_raw.hex(), "target_bpc": 14},
            {"edid_hex": lg_g4_raw.hex(), "target_bpc": 16},
            {"edid_hex": lg_g4_raw.hex(), "target_bpc": True},
            {"edid_hex": lg_g4_raw.hex(), "extra": 1},
        ]
        for payload in bad_payloads:
            bad = client.post("/api/diagnose", json=payload)
            assert bad.status_code == 400, f"Expected 400 for {payload!r}, got {bad.status_code}"

    def test_cli_diagnose_file_connector_auto_and_errors(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        lg_g4_raw: bytes,
    ) -> None:
        edid_file = tmp_path / "display.bin"
        edid_file.write_bytes(lg_g4_raw)

        rc_json = cli.main(["diagnose", str(edid_file), "--mode", "3840x2160@120", "--bpc", "10", "--json"])
        assert rc_json == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["connector"] is None
        assert payload["target"]["width"] == 3840
        assert payload["target"]["height"] == 2160
        assert payload["target"]["refresh_hz"] == 120.0
        assert payload["target"]["bpc"] == 10

        rc_text = cli.main(["diagnose", str(edid_file), "--mode", "1920x1080@60", "--bpc", "8"])
        assert rc_text == 0
        text_out = capsys.readouterr().out
        assert "Link:" in text_out

        # Mocked DRM connector target.
        monkeypatch.setattr(system, "read_edid_from_drm", lambda conn, **kw: lg_g4_raw)
        monkeypatch.setattr(
            _signal,
            "read_live_signal",
            lambda conn, **kw: _sample_reading(conn, link_rate="FRL3", kernel_modes=("1920x1080",)),
        )
        rc_conn = cli.main(["diagnose", CONNECTOR, "--mode", "3840x2160@120", "--bpc", "12", "--json"])
        assert rc_conn == 0
        conn_payload = json.loads(capsys.readouterr().out)
        assert conn_payload["connector"] == CONNECTOR
        assert conn_payload["target"]["bpc"] == 12
        assert conn_payload["pruned_modes"]

        # Auto-select connector when target is omitted.
        monkeypatch.setattr(system, "list_drm_connectors", lambda **kw: ["card0-Writeback-1", CONNECTOR])
        monkeypatch.setattr(system, "connector_connected", lambda conn, **kw: conn == CONNECTOR)
        rc_auto = cli.main(["diagnose", "--json"])
        assert rc_auto == 0
        auto_payload = json.loads(capsys.readouterr().out)
        assert auto_payload["connector"] == CONNECTOR

        # Bad --mode returns non-zero.
        assert cli.main(["diagnose", str(edid_file), "--mode", "bad"]) != 0
        capsys.readouterr()
        assert cli.main(["diagnose", str(edid_file), "--mode", "3840x0@60"]) != 0
        capsys.readouterr()
        # Bad --bpc rejected by argparse choices.
        with pytest.raises(SystemExit) as exc_info:
            cli.main(["diagnose", str(edid_file), "--bpc", "16"])
        assert exc_info.value.code != 0

    def test_cli_diagnose_bounds_disambiguation_autoselect_and_empty_edid(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        lg_g4_raw: bytes,
    ) -> None:
        edid_file = tmp_path / "display.bin"
        edid_file.write_bytes(lg_g4_raw)

        # B2.9: Out-of-range --mode returns EX_USAGE (64); extreme in-bounds mode does not pass TMDS.
        for bad_mode in ("3840x2160@3000", "20000x10000@60", "3840x2160@0.5"):
            assert cli.main(["diagnose", str(edid_file), "--mode", bad_mode, "--json"]) == EX_USAGE
            capsys.readouterr()

        assert cli.main(["diagnose", str(edid_file), "--mode", "16384x16384@1000", "--json"]) == EX_OK
        extreme = json.loads(capsys.readouterr().out)
        assert extreme["target"]["tmds_rgb_8bit_ok"] is None
        extreme_codes = {f["code"] for f in extreme["findings"]}
        assert "target_timing_unavailable" in extreme_codes
        assert "no_bottlenecks_found" not in extreme_codes

        # B2.7: Missing file and directory map to EX_IOERR (74).
        assert cli.main(["diagnose", str(tmp_path / "missing.bin")]) == EX_IOERR
        capsys.readouterr()
        assert cli.main(["diagnose", str(tmp_path)]) == EX_IOERR
        capsys.readouterr()

        # B2.7: --input-format works offline and rejects live connector targets with EX_USAGE.
        hex_file = tmp_path / "display.hex"
        hex_file.write_text(lg_g4_raw.hex(), encoding="utf-8")
        assert cli.main(["diagnose", str(hex_file), "--input-format", "hex", "--json"]) == EX_OK
        assert json.loads(capsys.readouterr().out)["edid_sha256"] == digest(lg_g4_raw)
        assert cli.main(["diagnose", "card1-HDMI-A-1", "--input-format", "bin"]) == EX_USAGE
        capsys.readouterr()

        # B2.7: Bare DRM connector name is never hijacked by a CWD file; explicit ./ prefix reads file.
        orig_list = system.list_drm_connectors
        orig_conn = system.connector_connected
        orig_read = system.read_edid_from_drm
        orig_drv = system.inspect_connector_driver

        local_edid = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444))
        (tmp_path / "card1-HDMI-A-1").write_bytes(local_edid.raw)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(system, "read_edid_from_drm", lambda conn, **kw: lg_g4_raw)
        monkeypatch.setattr(_signal, "read_live_signal", lambda conn, **kw: _sample_reading(conn))

        assert cli.main(["diagnose", "card1-HDMI-A-1", "--json"]) == EX_OK
        live_out = json.loads(capsys.readouterr().out)
        assert live_out["connector"] == "card1-HDMI-A-1"
        assert live_out["edid_sha256"] == digest(lg_g4_raw)

        assert cli.main(["diagnose", "./card1-HDMI-A-1", "--json"]) == EX_OK
        file_out = json.loads(capsys.readouterr().out)
        assert file_out["connector"] is None
        assert file_out["edid_sha256"] == digest(local_edid.raw)

        # B2.8: Auto-select prefers enabled over disabled, sorts numerically, and notes skipped displays.

        def _bind_drm(root: Path) -> None:
            s = str(root)
            monkeypatch.setattr(system, "_DRM", s)
            monkeypatch.setattr(system, "list_drm_connectors", lambda drm_base=s: orig_list(drm_base=drm_base))
            monkeypatch.setattr(
                system, "connector_connected", lambda conn, drm_base=s: orig_conn(conn, drm_base=drm_base)
            )
            monkeypatch.setattr(
                system, "read_edid_from_drm", lambda conn, drm_base=s, **kw: orig_read(conn, drm_base=drm_base, **kw)
            )
            monkeypatch.setattr(
                system, "inspect_connector_driver", lambda conn, drm_base=s: orig_drv(conn, drm_base=drm_base)
            )

        drm_enabled = tmp_path / "drm_enabled"
        c_dis = _make_sysfs_connector(drm_enabled, "card0-DP-1", status="connected", enabled="disabled")
        (c_dis / "edid").write_bytes(lg_g4_raw)
        c_en = _make_sysfs_connector(drm_enabled, "card0-HDMI-A-1", status="connected", enabled="enabled")
        (c_en / "edid").write_bytes(lg_g4_raw)
        _bind_drm(drm_enabled)
        assert cli.main(["diagnose", "--json"]) == EX_OK
        assert json.loads(capsys.readouterr().out)["connector"] == "card0-HDMI-A-1"

        drm_numeric = tmp_path / "drm_numeric"
        c_dp10 = _make_sysfs_connector(drm_numeric, "card0-DP-10", status="connected", enabled="enabled")
        (c_dp10 / "edid").write_bytes(lg_g4_raw)
        c_dp2 = _make_sysfs_connector(drm_numeric, "card0-DP-2", status="connected", enabled="enabled")
        (c_dp2 / "edid").write_bytes(lg_g4_raw)
        _bind_drm(drm_numeric)
        assert cli.main(["diagnose"]) == EX_OK
        captured = capsys.readouterr()
        assert "card0-DP-2" in captured.out
        assert "card0-DP-10" in captured.err

        drm_none = tmp_path / "drm_none"
        _make_sysfs_connector(drm_none, "card0-DP-1", status="disconnected", enabled="disabled")
        _bind_drm(drm_none)
        rc_none = cli.main(["diagnose"])
        capsys.readouterr()
        assert rc_none == EX_IOERR

        # B2.15: Explicit connector with empty EDID reports plain-English connection/driver/recovery text.
        drm_empty = tmp_path / "drm_empty"
        c_empty = _make_sysfs_connector(drm_empty, "card1-HDMI-A-1", status="connected", enabled="enabled")
        (c_empty / "edid").write_bytes(b"")
        drv_target = drm_empty / "_drivers" / "amdgpu"
        drv_target.mkdir(parents=True)
        card1_dev = drm_empty / "card1" / "device"
        card1_dev.mkdir(parents=True)
        (card1_dev / "driver").symlink_to(drv_target)
        _bind_drm(drm_empty)
        rc_empty = cli.main(["diagnose", "card1-HDMI-A-1"])
        empty_err = capsys.readouterr().err
        assert rc_empty != EX_OK
        assert "connected" in empty_err
        assert "amdgpu" in empty_err
        assert "override-status" in empty_err
        assert "--raw" in empty_err


# ---------------------------------------------------------------------------
# 3. _modeset.py: validate_mode_target and all 5 compositors
# ---------------------------------------------------------------------------


class TestModesetValidationAndCompositors:
    def test_validate_mode_target_valid_and_invalid(self) -> None:
        valid = validate_mode_target({"width": 3840, "height": 2160, "refresh_hz": 120})
        assert valid == ModeTarget(width=3840, height=2160, refresh_hz=120.0, retrain_only=False)

        retrain = validate_mode_target({"width": 320, "height": 16384, "refresh_hz": 10.0, "retrain_only": True})
        assert retrain == ModeTarget(width=320, height=16384, refresh_hz=10.0, retrain_only=True)

        high = validate_mode_target({"width": 16384, "height": 320, "refresh_hz": 1000.0})
        assert high.refresh_hz == 1000.0

        bad_inputs: list[Any] = [
            "3840x2160@60",
            None,
            {"width": 3840, "height": 2160},
            {"width": 3840, "refresh_hz": 60},
            {"height": 2160, "refresh_hz": 60},
            {"width": 3840, "height": 2160, "refresh_hz": 60, "extra": 1},
            {"width": 3840, "height": 2160, "refresh_hz": 60, "retrain_only": "yes"},
            {"width": 3840.0, "height": 2160, "refresh_hz": 60},
            {"width": True, "height": 2160, "refresh_hz": 60},
            {"width": 319, "height": 2160, "refresh_hz": 60},
            {"width": 16385, "height": 2160, "refresh_hz": 60},
            {"width": 3840, "height": -1, "refresh_hz": 60},
            {"width": 3840, "height": 2160, "refresh_hz": 9.9},
            {"width": 3840, "height": 2160, "refresh_hz": 1000.1},
            {"width": 3840, "height": 2160, "refresh_hz": -60},
            {"width": 3840, "height": 2160, "refresh_hz": math.nan},
            {"width": 3840, "height": 2160, "refresh_hz": math.inf},
            {"width": 3840, "height": 2160, "refresh_hz": -math.inf},
            {"width": 3840, "height": 2160, "refresh_hz": False},
        ]
        for raw in bad_inputs:
            with pytest.raises(ValueError):
                validate_mode_target(raw)

    def _ctx(self, desktop: str, *, wayland: bool = True, display: str = "") -> SessionContext:
        env: dict[str, str] = {"XDG_CURRENT_DESKTOP": desktop}
        if wayland:
            env["WAYLAND_DISPLAY"] = "wayland-0"
        if display:
            env["DISPLAY"] = display
        return SessionContext(uid=1000, gid=1000, home=Path("/home/tester"), env=env)

    def _only_tool(self, expected: str) -> Callable[[str], str | None]:
        def _which(tool: str) -> str | None:
            return f"/usr/bin/{tool}" if tool == expected else None

        return _which

    def test_kde_apply_and_revert(self) -> None:
        kscreen_out = (
            "Output: 1 HDMI-A-1\n"
            "    enabled\n"
            "    connected\n"
            "    Modes:  1:3840x2160@60.00*!  2:3840x2160@119.88  3:1920x1080@60.00\n"
        )
        calls: list[list[str]] = []

        def runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd == ["kscreen-doctor", "-o"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=kscreen_out, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        ctx = self._ctx("KDE")
        which = self._only_tool("kscreen-doctor")
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)

        res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=ctx, runner=runner, which=which)
        assert res.applied is True
        assert res.compositor == "kde"
        assert res.method == "kscreen-doctor"
        assert res.previous_mode == {"width": 3840, "height": 2160, "refresh_hz": 60.0}
        assert ["kscreen-doctor", "output.HDMI-A-1.mode.2"] in calls

        assert revert_compositor_mode("card0-HDMI-A-1", res, session_context=ctx, runner=runner, which=which) is True
        assert calls[-1] == ["kscreen-doctor", "output.HDMI-A-1.mode.1"]

        # Retrain re-applies current mode ID 1.
        retrain = ModeTarget(width=3840, height=2160, refresh_hz=60.0, retrain_only=True)
        res_rt = apply_compositor_mode("card0-HDMI-A-1", retrain, session_context=ctx, runner=runner, which=which)
        assert res_rt.applied is True
        assert calls[-1] == ["kscreen-doctor", "output.HDMI-A-1.mode.1"]

    def test_sway_apply_and_revert(self) -> None:
        sway_out = json.dumps([
            {
                "name": "HDMI-A-1",
                "active": True,
                "current_mode": {"width": 3840, "height": 2160, "refresh": 60000},
            }
        ])
        calls: list[list[str]] = []

        def runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd == ["swaymsg", "-t", "get_outputs"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=sway_out, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        ctx = self._ctx("sway")
        which = self._only_tool("swaymsg")
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)

        res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=ctx, runner=runner, which=which)
        assert res.applied is True
        assert res.compositor == "sway"
        assert calls[-1] == ["swaymsg", "output", "HDMI-A-1", "mode", "3840x2160@120.000Hz"]
        assert revert_compositor_mode("card0-HDMI-A-1", res, session_context=ctx, runner=runner, which=which) is True
        assert calls[-1] == ["swaymsg", "output", "HDMI-A-1", "mode", "3840x2160@60.000Hz"]

    def test_hyprland_apply_and_revert(self) -> None:
        hypr_out = json.dumps([
            {
                "name": "HDMI-A-1",
                "width": 3840,
                "height": 2160,
                "refreshRate": 60.0,
                "x": 1920,
                "y": 0,
                "scale": 1.5,
                "disabled": False,
            }
        ])
        calls: list[list[str]] = []

        def runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd == ["hyprctl", "monitors", "all", "-j"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=hypr_out, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        ctx = self._ctx("Hyprland")
        which = self._only_tool("hyprctl")
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)

        res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=ctx, runner=runner, which=which)
        assert res.applied is True
        assert res.compositor == "hyprland"
        assert calls[-1] == ["hyprctl", "keyword", "monitor", "HDMI-A-1,3840x2160@120.00,1920x0,1.5"]
        assert revert_compositor_mode("card0-HDMI-A-1", res, session_context=ctx, runner=runner, which=which) is True
        assert calls[-1] == ["hyprctl", "keyword", "monitor", "HDMI-A-1,3840x2160@60.00,1920x0,1.5"]

    def test_x11_xrandr_apply_and_revert(self) -> None:
        xrandr_out = (
            "Screen 0: minimum 320 x 200, current 3840 x 2160, maximum 16384 x 16384\n"
            "HDMI-A-1 connected primary 3840x2160+0+0\n"
            "   3840x2160     60.00*+  120.00\n"
        )
        calls: list[list[str]] = []

        def runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd == ["xrandr", "--verbose"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=xrandr_out, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        ctx = self._ctx("", wayland=False, display=":0")
        which = self._only_tool("xrandr")
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)

        res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=ctx, runner=runner, which=which)
        assert res.applied is True
        assert res.compositor == "x11"
        assert calls[-1] == ["xrandr", "--output", "HDMI-A-1", "--mode", "3840x2160", "--rate", "120.00"]
        assert revert_compositor_mode("card0-HDMI-A-1", res, session_context=ctx, runner=runner, which=which) is True
        assert calls[-1] == ["xrandr", "--output", "HDMI-A-1", "--mode", "3840x2160", "--rate", "60.00"]

    def test_gnome_gdctl_single_exact_token_and_multi_monitor_noop(self) -> None:
        single_show = (
            "Monitors:\n"
            "└──Monitor HDMI-A-1 (LG OLED)\n"
            "   ├──3840x2160@60.000\n"
            "   │  └──is-current => true\n"
            "   ├──3840x2160@120.000+vrr\n"
            "   └──3840x2160@120.000\n"
            "Logical monitors:\n"
            "└──Logical monitor [3840x2160+0+0], scale = 1.0\n"
            "    └──HDMI-A-1\n"
        )
        post_switch_mutated_show = (
            "Monitors:\n"
            "└──Monitor HDMI-A-1 (LG OLED)\n"
            "   ├──3840x2160@60.000\n"
            "   ├──3840x2160@60.000+vrr\n"
            "   ├──3840x2160@120.000+vrr\n"
            "   │  └──is-current => true\n"
            "   └──3840x2160@120.000\n"
            "Logical monitors:\n"
            "└──Logical monitor [1920x1080+0+0], scale = 2.0\n"
            "    └──HDMI-A-1\n"
        )
        multi_show = (
            "Monitors:\n"
            "├──Monitor HDMI-A-1 (LG OLED)\n"
            "│  ├──3840x2160@60.000\n"
            "│  │  └──is-current => true\n"
            "│  └──3840x2160@120.000\n"
            "└──Monitor DP-1 (Dell)\n"
            "   └──2560x1440@60.000\n"
        )
        calls: list[list[str]] = []
        active_show = {"text": single_show}
        fail_dash_m = {"enabled": False}

        def runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd == ["gdctl", "show", "-m"]:
                if fail_dash_m["enabled"]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unknown option -m")
                return subprocess.CompletedProcess(cmd, 0, stdout=active_show["text"], stderr="")
            if cmd == ["gdctl", "show"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=active_show["text"], stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        ctx = self._ctx("GNOME")
        which = self._only_tool("gdctl")
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)

        # Single monitor with exact token (non-+vrr preferred over +vrr), storing explicit --scale 1.
        res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=ctx, runner=runner, which=which)
        assert res.applied is True
        assert res.compositor == "gnome"
        assert res.method == "gdctl"
        assert res.gdctl_scale == "1"
        assert res.gdctl_vrr is False
        assert calls[0] == ["gdctl", "show", "-m"]
        assert calls[-1] == [
            "gdctl", "set", "--logical-monitor", "--primary", "--monitor", "HDMI-A-1",
            "--mode", "3840x2160@120.000", "--scale", "1",
        ]

        # Revert preserves original scale=1 and non-VRR even if post-switch show reports scale=2.0 and +vrr.
        active_show["text"] = post_switch_mutated_show
        assert revert_compositor_mode("card0-HDMI-A-1", res, session_context=ctx, runner=runner, which=which) is True
        assert calls[-1] == [
            "gdctl", "set", "--logical-monitor", "--primary", "--monitor", "HDMI-A-1",
            "--mode", "3840x2160@60.000", "--scale", "1",
        ]

        # Fallback from `gdctl show -m` to `gdctl show` when -m is unsupported.
        calls.clear()
        active_show["text"] = single_show
        fail_dash_m["enabled"] = True
        res_fb = apply_compositor_mode("card0-HDMI-A-1", target, session_context=ctx, runner=runner, which=which)
        assert res_fb.applied is True
        assert calls[:2] == [["gdctl", "show", "-m"], ["gdctl", "show"]]
        fail_dash_m["enabled"] = False

        # Realistic GNOME inline scale=1.5 + multi-line +vrr / is-current => true preserves both on apply & revert.
        vrr_scaled_show = (
            "Monitors:\n"
            "└──Monitor DP-1 (Dell U2723QE)\n"
            "   ├──3840x2160@60.000+vrr\n"
            "   │  └──is-current => true\n"
            "   ├──3840x2160@120.000+vrr\n"
            "   └──3840x2160@120.000\n"
            "Logical monitors:\n"
            "└──Logical monitor [2560x1440+0+0], scale = 1.5, transform = normal\n"
            "    └──DP-1\n"
        )
        calls.clear()
        active_show["text"] = vrr_scaled_show
        res_vrr = apply_compositor_mode("card0-DP-1", target, session_context=ctx, runner=runner, which=which)
        assert res_vrr.applied is True
        assert res_vrr.gdctl_scale == "1.5"
        assert res_vrr.gdctl_vrr is True
        assert calls[-1] == [
            "gdctl", "set", "--logical-monitor", "--primary", "--monitor", "DP-1",
            "--mode", "3840x2160@120.000+vrr", "--scale", "1.5",
        ]
        assert revert_compositor_mode("card0-DP-1", res_vrr, session_context=ctx, runner=runner, which=which) is True
        assert calls[-1] == [
            "gdctl", "set", "--logical-monitor", "--primary", "--monitor", "DP-1",
            "--mode", "3840x2160@60.000+vrr", "--scale", "1.5",
        ]

        # Realistic GDCTL_FIXTURE-style rotated transform = 90 and Monitor Color mode: bt2100 / hlg are safe no-ops.
        rotated_show = (
            "Monitors:\n"
            "└──Monitor DP-1 (Dell U2723QE)\n"
            "   ├──Current mode\n"
            "   │   └──3840x2160@60.000+vrr\n"
            "   └──3840x2160@120.000+vrr\n"
            "Logical monitors:\n"
            "└──Logical monitor [2560x1440+0+0], scale = 1.5, transform = 90\n"
            "    └──DP-1\n"
        )
        hdr_bt2100_show = (
            "Monitors:\n"
            "└──Monitor DP-1 (Dell U2723QE)\n"
            "   ├──Current mode\n"
            "   │   └──3840x2160@60.000+vrr\n"
            "   ├──3840x2160@120.000+vrr\n"
            "   └──Color mode: bt2100\n"
            "Logical monitors:\n"
            "└──Logical monitor [2560x1440+0+0], scale = 1.5, transform = normal\n"
            "    └──DP-1\n"
        )
        hdr_hlg_show = (
            "Monitors:\n"
            "└──Monitor DP-2 (Studio Display)\n"
            "   ├──2560x1440@60.000\n"
            "   │  └──is-current => true\n"
            "   ├──2560x1440@144.000\n"
            "   └──Color mode: hlg\n"
        )
        for conn_name, fixture_text, tgt in (
            ("card0-DP-1", rotated_show, target),
            ("card0-DP-1", hdr_bt2100_show, target),
            ("card0-DP-2", hdr_hlg_show, ModeTarget(width=2560, height=1440, refresh_hz=144.0)),
        ):
            calls.clear()
            active_show["text"] = fixture_text
            guarded = apply_compositor_mode(conn_name, tgt, session_context=ctx, runner=runner, which=which)
            assert guarded.applied is False
            assert guarded.status == "skipped"
            assert calls == [["gdctl", "show", "-m"]]

        # Multi-monitor must be a safe no-op without calling `gdctl set`.
        calls.clear()
        active_show["text"] = multi_show
        noop = apply_compositor_mode("card0-HDMI-A-1", target, session_context=ctx, runner=runner, which=which)
        assert noop.applied is False
        assert noop.compositor == "gnome"
        assert noop.method == "gdctl"
        assert calls == [["gdctl", "show", "-m"]]

        # Missing exact token (beyond 0.005 Hz tolerance) also stays a safe no-op.
        calls.clear()
        active_show["text"] = single_show
        miss = apply_compositor_mode(
            "card0-HDMI-A-1",
            ModeTarget(width=3840, height=2160, refresh_hz=144.0),
            session_context=ctx,
            runner=runner,
            which=which,
        )
        assert miss.applied is False
        assert calls == [["gdctl", "show", "-m"]]

        # revert_compositor_mode refuses unapplied or invalid ModeSwitchResult.
        assert revert_compositor_mode("card0-HDMI-A-1", noop, session_context=ctx, runner=runner, which=which) is False
        bad_prev = ModeSwitchResult(applied=True, compositor="sway", previous_mode={"width": 10})
        assert revert_compositor_mode(
            "card0-HDMI-A-1",
            bad_prev,
            session_context=ctx,
            runner=runner,
            which=which,
        ) is False

    def test_x11_and_kde_connector_alias_and_xrandr_not_found_stderr(self) -> None:
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)

        # X11 xrandr alias: card0-HDMI-A-1 matches HDMI-1 and passes --output HDMI-1 on apply & revert.
        xrandr_alias = (
            "Screen 0: minimum 320 x 200, current 3840 x 2160, maximum 16384 x 16384\n"
            "HDMI-1 connected primary 3840x2160+0+0\n"
            "   3840x2160     60.00*+  120.00\n"
        )
        x_calls: list[list[str]] = []
        x_stderr = {"text": ""}

        def x_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            x_calls.append(cmd)
            if cmd == ["xrandr", "--verbose"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=xrandr_alias, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=x_stderr["text"])

        x_ctx = self._ctx("", wayland=False, display=":0")
        x_which = self._only_tool("xrandr")
        x_res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=x_ctx, runner=x_runner, which=x_which)
        assert x_res.applied is True
        assert x_res.status == "applied"
        assert x_res.compositor_output == "HDMI-1"
        assert x_calls[-1] == ["xrandr", "--output", "HDMI-1", "--mode", "3840x2160", "--rate", "120.00"]
        assert revert_compositor_mode(
            "card0-HDMI-A-1", x_res, session_context=x_ctx, runner=x_runner, which=x_which
        ) is True
        assert x_calls[-1] == ["xrandr", "--output", "HDMI-1", "--mode", "3840x2160", "--rate", "60.00"]

        # xrandr exit 0 with "not found" stderr warning must fail apply and revert.
        x_stderr["text"] = "warning: output HDMI-1 not found; ignoring\n"
        x_fail = apply_compositor_mode("card0-HDMI-A-1", target, session_context=x_ctx, runner=x_runner, which=x_which)
        assert x_fail.applied is False
        assert x_fail.status == "failed"
        assert revert_compositor_mode(
            "card0-HDMI-A-1", x_res, session_context=x_ctx, runner=x_runner, which=x_which
        ) is False

        # KDE kscreen-doctor alias: card0-HDMI-A-1 matches Output: 68 HDMI-1.
        kde_alias = (
            "Output: 68 HDMI-1\n"
            "    enabled\n"
            "    connected\n"
            "    Modes:  1:3840x2160@60.00*!  2:3840x2160@120.00\n"
        )
        k_calls: list[list[str]] = []

        def k_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            k_calls.append(cmd)
            if cmd == ["kscreen-doctor", "-o"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=kde_alias, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        k_ctx = self._ctx("KDE")
        k_which = self._only_tool("kscreen-doctor")
        k_res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=k_ctx, runner=k_runner, which=k_which)
        assert k_res.applied is True
        assert k_res.compositor_output == "HDMI-1"
        assert k_calls[-1] == ["kscreen-doctor", "output.HDMI-1.mode.2"]
        assert revert_compositor_mode(
            "card0-HDMI-A-1", k_res, session_context=k_ctx, runner=k_runner, which=k_which
        ) is True
        assert k_calls[-1] == ["kscreen-doctor", "output.HDMI-1.mode.1"]

    def test_refuse_missing_previous_mode_and_prefer_before_signal(self) -> None:
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)
        cases = (
            (
                "KDE", True, "", "kscreen-doctor",
                "Output: 1 HDMI-A-1\n    enabled\n    connected\n    Modes:  1:3840x2160@60.00  2:3840x2160@120.00\n",
            ),
            (
                "sway", True, "", "swaymsg",
                json.dumps([{"name": "HDMI-A-1", "active": False}]),
            ),
            (
                "Hyprland", True, "", "hyprctl",
                json.dumps([{"name": "HDMI-A-1", "width": 0, "height": 0, "refreshRate": 0.0, "disabled": True}]),
            ),
            (
                "", False, ":0", "xrandr",
                "Screen 0: minimum 320 x 200, current 3840 x 2160\nHDMI-A-1 connected\n   3840x2160     60.00\n",
            ),
            (
                "GNOME", True, "", "gdctl",
                "Monitors:\n└──Monitor HDMI-A-1 (LG)\n   └──3840x2160@120.000\n",
            ),
        )
        for desktop, wayland, display, tool, query_out in cases:
            calls: list[list[str]] = []

            def _make_runner(
                out_text: str,
                log: list[list[str]],
            ) -> Callable[[list[str], float], subprocess.CompletedProcess[str]]:
                def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
                    log.append(cmd)
                    return subprocess.CompletedProcess(cmd, 0, stdout=out_text, stderr="")

                return _run

            ctx = self._ctx(desktop, wayland=wayland, display=display)
            res = apply_compositor_mode(
                "card0-HDMI-A-1",
                target,
                session_context=ctx,
                before_signal=None,
                runner=_make_runner(query_out, calls),
                which=self._only_tool(tool),
            )
            assert res.applied is False, f"{tool} must refuse when previous_mode is None"
            assert res.previous_mode is None
            assert res.status == "skipped"
            assert len(calls) == 1, f"{tool} must not execute any mutating command"

        # Pre-trial before_signal wins over post-reprobe fallback mode on Sway.
        sway_fallback = json.dumps([
            {
                "name": "HDMI-A-1",
                "active": True,
                "current_mode": {"width": 1920, "height": 1080, "refresh": 60000},
            }
        ])
        sway_calls: list[list[str]] = []

        def sway_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            sway_calls.append(cmd)
            if cmd == ["swaymsg", "-t", "get_outputs"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=sway_fallback, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        before_sig = SignalReading(
            connector="card0-HDMI-A-1",
            width=3840,
            height=2160,
            refresh_hz=144.0,
            compositor="sway",
            sources=("sysfs", "compositor"),
        )
        res_prior = apply_compositor_mode(
            "card0-HDMI-A-1",
            target,
            session_context=self._ctx("sway"),
            before_signal=before_sig,
            runner=sway_runner,
            which=self._only_tool("swaymsg"),
        )
        assert res_prior.applied is True
        assert res_prior.previous_mode == {"width": 3840, "height": 2160, "refresh_hz": 144.0}
        assert revert_compositor_mode(
            "card0-HDMI-A-1",
            res_prior,
            session_context=self._ctx("sway"),
            runner=sway_runner,
            which=self._only_tool("swaymsg"),
        ) is True
        assert sway_calls[-1] == ["swaymsg", "output", "HDMI-A-1", "mode", "3840x2160@144.000Hz"]

    def test_multi_gpu_ambiguity_and_xwayland_no_xrandr_fallback(self, tmp_path: Path) -> None:
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)

        # Multi-GPU ambiguity: both card0-DP-1 and card1-DP-1 connected -> refuse apply & revert.
        drm = tmp_path / "drm"
        _make_sysfs_connector(drm, "card0-DP-1", status="connected")
        _make_sysfs_connector(drm, "card1-DP-1", status="connected")
        calls: list[list[str]] = []

        def runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        ctx = self._ctx("sway")
        res = apply_compositor_mode(
            "card1-DP-1",
            target,
            session_context=ctx,
            runner=runner,
            which=self._only_tool("swaymsg"),
            drm_base=str(drm),
        )
        assert res.applied is False
        assert res.status == "skipped"
        assert "multiple GPUs" in res.message
        assert calls == []

        prev = ModeSwitchResult(
            applied=True,
            compositor="sway",
            previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
        )
        assert revert_compositor_mode(
            "card1-DP-1",
            prev,
            session_context=ctx,
            runner=runner,
            which=self._only_tool("swaymsg"),
            drm_base=str(drm),
        ) is False
        assert calls == []

        # XWayland: WAYLAND_DISPLAY + DISPLAY set with only xrandr installed must NEVER invoke xrandr.
        xw_ctx = self._ctx("GNOME", wayland=True, display=":0")
        xw_res = apply_compositor_mode(
            "card0-HDMI-A-1",
            target,
            session_context=xw_ctx,
            runner=runner,
            which=self._only_tool("xrandr"),
        )
        assert xw_res.applied is False
        assert xw_res.status == "skipped"
        assert calls == []

        # Multi-DE running-compositor probe: failing kscreen-doctor falls through to running swaymsg.
        sway_out = json.dumps([
            {"name": "HDMI-A-1", "active": True, "current_mode": {"width": 3840, "height": 2160, "refresh": 60000}}
        ])
        multi_calls: list[list[str]] = []

        def multi_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            multi_calls.append(cmd)
            if cmd[0] == "kscreen-doctor":
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no kscreen")
            if cmd == ["swaymsg", "-t", "get_outputs"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=sway_out, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        def both_tools(tool: str) -> str | None:
            return f"/usr/bin/{tool}" if tool in ("kscreen-doctor", "swaymsg") else None

        res_multi = apply_compositor_mode(
            "card0-HDMI-A-1",
            target,
            session_context=self._ctx("", wayland=True),
            runner=multi_runner,
            which=both_tools,
        )
        assert res_multi.applied is True
        assert res_multi.compositor == "sway"
        assert multi_calls[0] == ["kscreen-doctor", "-o"]
        assert multi_calls[-1] == ["swaymsg", "output", "HDMI-A-1", "mode", "3840x2160@120.000Hz"]

    def test_hyprland_attribute_preservation_alias_and_mirror_refusal(self) -> None:
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)
        hypr_rich = json.dumps([
            {
                "name": "HDMI-1",
                "width": 3840,
                "height": 2160,
                "refreshRate": 60.0,
                "x": 2560,
                "y": 0,
                "scale": 1.5,
                "transform": 1,
                "vrr": True,
                "currentFormat": "XRGB2101010",
                "colorManagementPreset": "hdr",
                "mirrorOf": "none",
                "disabled": False,
            }
        ])
        calls: list[list[str]] = []

        def runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd == ["hyprctl", "monitors", "all", "-j"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=hypr_rich, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        ctx = self._ctx("Hyprland")
        which = self._only_tool("hyprctl")
        res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=ctx, runner=runner, which=which)
        assert res.applied is True
        assert res.compositor_output == "HDMI-1"
        assert calls[-1] == [
            "hyprctl", "keyword", "monitor",
            "HDMI-1,3840x2160@120.00,2560x0,1.5,transform,1,bitdepth,10,cm,hdr,vrr,1",
        ]

        # Revert uses stored layout & attributes directly without relying on post-failure hyprctl output.
        calls.clear()
        assert revert_compositor_mode("card0-HDMI-A-1", res, session_context=ctx, runner=runner, which=which) is True
        assert calls == [
            [
                "hyprctl", "keyword", "monitor",
                "HDMI-1,3840x2160@60.00,2560x0,1.5,transform,1,bitdepth,10,cm,hdr,vrr,1",
            ]
        ]

        # Mirrored output must be refused safely with zero mutating commands.
        hypr_mirrored = json.dumps([
            {
                "name": "HDMI-A-1",
                "width": 3840,
                "height": 2160,
                "refreshRate": 60.0,
                "x": 0,
                "y": 0,
                "scale": 1.0,
                "mirrorOf": "DP-1",
                "disabled": False,
            }
        ])
        mirror_calls: list[list[str]] = []

        def mirror_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            mirror_calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=hypr_mirrored, stderr="")

        m_res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=ctx, runner=mirror_runner, which=which)
        assert m_res.applied is False
        assert m_res.status == "skipped"
        assert "mirrored" in m_res.message.lower()
        assert mirror_calls == [["hyprctl", "monitors", "all", "-j"]]

    def test_runner_none_privilege_guards_and_timeout_uncertain_status(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        target = ModeTarget(width=3840, height=2160, refresh_hz=120.0)
        sub_calls: list[tuple[list[str], SessionContext | None]] = []

        def fake_run_sub(
            cmd: list[str],
            timeout: float,
            *,
            drop_to: SessionContext | None = None,
        ) -> subprocess.CompletedProcess[str]:
            sub_calls.append((cmd, drop_to))
            if cmd == ["swaymsg", "-t", "get_outputs"]:
                out = json.dumps([
                    {
                        "name": "HDMI-A-1",
                        "active": True,
                        "current_mode": {"width": 3840, "height": 2160, "refresh": 60000},
                    }
                ])
                return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        monkeypatch.setattr(_modeset, "_run_subprocess", fake_run_sub)
        monkeypatch.setattr(_modeset, "_suffix_ambiguous_across_cards", lambda *a, **kw: False)

        # Root with no session context refuses apply and revert.
        monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
        monkeypatch.setattr(_modeset, "capture_session_context", lambda: None)
        no_ctx = apply_compositor_mode("card0-HDMI-A-1", target, session_context=None, runner=None)
        assert no_ctx.applied is False
        assert no_ctx.status == "skipped"
        assert "root" in no_ctx.message.lower()
        assert sub_calls == []

        prev = ModeSwitchResult(
            applied=True,
            compositor="sway",
            previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
        )
        assert revert_compositor_mode("card0-HDMI-A-1", prev, session_context=None, runner=None) is False
        assert sub_calls == []

        # Root with gid <= 0 or uid <= 0 refuses apply and revert.
        for bad_ctx in (
            SessionContext(uid=1000, gid=0, home=Path("/home/t"), env={"WAYLAND_DISPLAY": "wayland-0"}),
            SessionContext(uid=0, gid=1000, home=Path("/root"), env={"WAYLAND_DISPLAY": "wayland-0"}),
        ):
            bad_res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=bad_ctx, runner=None)
            assert bad_res.applied is False
            assert revert_compositor_mode("card0-HDMI-A-1", prev, session_context=bad_ctx, runner=None) is False
        assert sub_calls == []

        # Non-root headless session (empty env) refuses apply and revert.
        monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
        headless = SessionContext(uid=1000, gid=1000, home=Path("/home/t"), env={})
        hl_res = apply_compositor_mode("card0-HDMI-A-1", target, session_context=headless, runner=None)
        assert hl_res.applied is False
        assert "graphical session" in hl_res.message.lower()
        assert revert_compositor_mode("card0-HDMI-A-1", prev, session_context=headless, runner=None) is False
        assert sub_calls == []

        # Root with valid non-root SessionContext drops privileges via _run_subprocess(..., drop_to=ctx).
        monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
        good_ctx = self._ctx("sway")
        ok_res = apply_compositor_mode(
            "card0-HDMI-A-1",
            target,
            session_context=good_ctx,
            runner=None,
            which=self._only_tool("swaymsg"),
        )
        assert ok_res.applied is True
        assert sub_calls and all(drop is good_ctx for _, drop in sub_calls)

        # TimeoutExpired produces uncertain=True, status="uncertain" in to_dict(), and still permits revert.
        sway_out = json.dumps([
            {"name": "HDMI-A-1", "active": True, "current_mode": {"width": 3840, "height": 2160, "refresh": 60000}}
        ])
        timeout_calls: list[list[str]] = []

        def timeout_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            timeout_calls.append(cmd)
            if cmd == ["swaymsg", "-t", "get_outputs"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=sway_out, stderr="")
            if "120.000Hz" in cmd[-1]:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        unc = apply_compositor_mode(
            "card0-HDMI-A-1",
            target,
            session_context=good_ctx,
            runner=timeout_runner,
            which=self._only_tool("swaymsg"),
        )
        assert unc.applied is False
        assert unc.uncertain is True
        assert unc.status == "uncertain"
        unc_dict = unc.to_dict()
        assert unc_dict["uncertain"] is True
        assert unc_dict["status"] == "uncertain"
        assert unc_dict["applied"] is False
        assert revert_compositor_mode(
            "card0-HDMI-A-1",
            unc,
            session_context=good_ctx,
            runner=timeout_runner,
            which=self._only_tool("swaymsg"),
        ) is True
        assert timeout_calls[-1] == ["swaymsg", "output", "HDMI-A-1", "mode", "3840x2160@60.000Hz"]

        # Failed revert (nonzero exit and OSError) returns False.
        def failing_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="failed")

        assert revert_compositor_mode(
            "card0-HDMI-A-1", ok_res, session_context=good_ctx, runner=failing_runner, which=self._only_tool("swaymsg")
        ) is False

        def oserror_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
            raise OSError("exec failed")

        assert revert_compositor_mode(
            "card0-HDMI-A-1", ok_res, session_context=good_ctx, runner=oserror_runner, which=self._only_tool("swaymsg")
        ) is False


# ---------------------------------------------------------------------------
# 4. modifier/probe.py & MODIFIER_REGISTRY
# ---------------------------------------------------------------------------


class TestProbeModifiers:
    def test_registry_and_exports(self) -> None:
        names = (
            "force_rgb_444",
            "unlock_color_depth",
            "remove_hdr_vendor_block",
            "strip_audio_for_bandwidth",
        )
        for name in names:
            assert name in MODIFIER_REGISTRY
            assert name in modifier_all

    def test_force_rgb_444_direct_registry_and_validation(self, lg_g4: EdidData) -> None:
        edited = force_rgb_444(lg_g4)
        _assert_all_checksums_valid(edited)
        parse_edid(edited.raw)
        validate_export(lg_g4.raw, edited.raw, allow_experimental=False)
        validate_candidate(lg_g4.raw, edited.raw, allow_experimental=False)
        assert edited.cta is not None
        assert edited.cta.ycbcr422 is False
        assert edited.cta.ycbcr444 is True
        assert edited.cta.y420_video_data_block == []
        assert edited.cta.y420_capability_map is None
        assert edited.cta.hf_vsdb is not None
        assert edited.cta.hf_vsdb.dc_420_30bit is False
        assert edited.cta.hf_vsdb.dc_420_36bit is False
        assert edited.cta.hf_vsdb.dc_420_48bit is False
        assert edited.cta.hf_vsdb.dsc_native_420 is False

        # Synthetic EDID 1.4 with CTA + DisplayID v2 tag 0x26 verifies full strip including YCbCr 4:4:4.
        did_if = _did_v2_record(0x26, bytes([0x02, 0x06, 0x06, 0x06, 0x02, 0x00, 0x00, 0x00, 0x00]))
        synthetic = _build_edid_14(
            _cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, _HF_VSDB_FULL, _Y420_VDB_REC, _Y420_MAP_REC),
            _did_v2_ext(did_if),
            color_type=3,
        )
        via_reg = edit_document(
            synthetic.raw,
            [{"type": "force_rgb_444", "params": {"strip_y422": True, "strip_y420": True, "strip_y444": True}}],
        )
        _assert_all_checksums_valid(via_reg)
        validate_export(synthetic.raw, via_reg.raw, allow_experimental=False)
        validate_candidate(synthetic.raw, via_reg.raw, allow_experimental=False)
        assert (via_reg.base.raw[24] >> 3) & 3 == 0
        assert via_reg.cta is not None
        assert via_reg.cta.ycbcr422 is False and via_reg.cta.ycbcr444 is False
        assert via_reg.cta.hdmi_vsdb is not None and via_reg.cta.hdmi_vsdb.dc_y444 is False
        assert via_reg.cta.y420_video_data_block == [] and via_reg.cta.y420_capability_map is None
        assert via_reg.displayid is not None and via_reg.displayid.interface_features is not None
        assert via_reg.displayid.interface_features.rgb == (8,)
        assert via_reg.displayid.interface_features.ycbcr444 == ()
        assert via_reg.displayid.interface_features.ycbcr422 == ()
        assert via_reg.displayid.interface_features.ycbcr420 == ()
        assert via_reg.displayid.interface_features.minimum_420_khz is None

        for bad in (1, "yes", None):
            with pytest.raises(ValueError):
                force_rgb_444(lg_g4, strip_y422=bad)  # type: ignore[arg-type]

    def test_force_rgb_444_did2_timings_cta_vfdb_and_did1_interface(self) -> None:
        # B2.5: Clear DisplayID 2.x 0x22 rev 2 4:2:0 timing flag and CTA tag 6 VFDB bit 7 without
        # triggering displayid_420_interface_mismatch under validate_candidate(..., allow_experimental=False).
        vfdb_payload = encode_video_formats(None, [{"rid": 8, "rates": [60]}], ycbcr420=True)
        assert vfdb_payload is not None
        vfdb_rec = encode_cta(6, vfdb_payload)
        did2_if = _did_v2_record(0x26, bytes([0x02, 0x06, 0x03, 0x03, 0x01, 0x00, 0x00, 0x00, 0x00]))
        did2_edid = _build_edid_14(
            _cta_ext(_VDB_1080P_4K60_REC, vfdb_rec),
            _did_v2_ext(did2_if, _did_v2_type7_420_record()),
            interface_code=0x05,
            color_type=3,
        )
        out2 = force_rgb_444(did2_edid, strip_y422=True, strip_y420=True, strip_y444=True)
        _assert_all_checksums_valid(out2)
        validate_export(did2_edid.raw, out2.raw, allow_experimental=False)
        validate_candidate(did2_edid.raw, out2.raw, allow_experimental=False)
        assert out2.displayid is not None
        assert out2.displayid.interface_features is not None
        assert out2.displayid.interface_features.ycbcr420 == ()
        assert out2.displayid.timings and out2.displayid.timings[0].ycbcr420 is False
        assert out2.cta is not None
        vfdb_after = next(rec for rec in out2.cta.records if rec.tag == 6)
        assert decode_video_formats(vfdb_after.payload).ycbcr420 is False

        # B2.5: DisplayID 1.x 0x0F YCbCr 4:4:4 and 4:2:2 bitmaps are cleared and pass allow_experimental=False.
        did1_if = _did_v2_record(0x0F, bytes([0xA1, 0x12, 0x02, 0x06, 0x03, 0x00, 0x00, 0x00, 0x00, 0x00]))
        did1_edid = _build_edid_14(_did_v1_ext(did1_if), interface_code=0x05, color_type=3)
        out1 = force_rgb_444(did1_edid, strip_y422=True, strip_y420=True, strip_y444=True)
        _assert_all_checksums_valid(out1)
        validate_export(did1_edid.raw, out1.raw, allow_experimental=False)
        validate_candidate(did1_edid.raw, out1.raw, allow_experimental=False)
        assert out1.displayid is not None and out1.displayid.interface_features is not None
        assert out1.displayid.interface_features.rgb == (8,)
        assert out1.displayid.interface_features.ycbcr444 == ()
        assert out1.displayid.interface_features.ycbcr422 == ()

    def test_unlock_color_depth_edid13_edid14_registry_and_validation(self, lg_g4: EdidData) -> None:
        # EDID 1.3 leaves base byte 20 untouched while raising HDMI/HF deep-color flags.
        limited = limit_color_depth(lg_g4, 8, remove_dolby_vision=True)
        unlocked13 = unlock_color_depth(limited, 12)
        _assert_all_checksums_valid(unlocked13)
        assert unlocked13.base.raw[20] == limited.base.raw[20]
        assert unlocked13.cta is not None and unlocked13.cta.hdmi_vsdb is not None
        assert unlocked13.cta.hdmi_vsdb.dc_30bit is True
        assert unlocked13.cta.hdmi_vsdb.dc_36bit is True
        assert unlocked13.cta.hdmi_vsdb.dc_y444 is True
        assert unlocked13.cta.hf_vsdb is not None
        assert unlocked13.cta.hf_vsdb.dsc_10bpc is True
        assert unlocked13.cta.hf_vsdb.dsc_12bpc is True
        with pytest.raises(ValidationError):
            validate_candidate(limited.raw, unlocked13.raw, allow_experimental=False)
        validate_export(limited.raw, unlocked13.raw, allow_experimental=True)
        validate_candidate(limited.raw, unlocked13.raw, allow_experimental=True)

        # EDID 1.4 with DisplayID v2 tag 0x26 raises base depth and DisplayID RGB/Y444 depths.
        did_if = _did_v2_record(0x26, bytes([0x02, 0x06, 0x06, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]))
        synthetic = _build_edid_14(
            _cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, _HF_VSDB_FULL),
            _did_v2_ext(did_if),
            digital_bit_depth_code=2,
        )
        via_reg = edit_document(
            synthetic.raw,
            [{"type": "unlock_color_depth", "params": {"target_bpc": 12}}],
        )
        _assert_all_checksums_valid(via_reg)
        assert via_reg.base.features is not None and via_reg.base.features.video_input.bit_depth == 12
        assert via_reg.displayid is not None and via_reg.displayid.interface_features is not None
        assert set(via_reg.displayid.interface_features.rgb) >= {8, 10, 12}
        assert set(via_reg.displayid.interface_features.ycbcr444) >= {8, 10, 12}
        cand_report = validate_candidate_report(synthetic.raw, via_reg.raw)
        assert "digital_color_depth_exceeded" in {issue.code for issue in cand_report.issues}
        with pytest.raises(ValidationError):
            validate_export(synthetic.raw, via_reg.raw, allow_experimental=False)
        with pytest.raises(ValidationError):
            validate_candidate(synthetic.raw, via_reg.raw, allow_experimental=False)
        validate_export(synthetic.raw, via_reg.raw, allow_experimental=True)
        validate_candidate(synthetic.raw, via_reg.raw, allow_experimental=True)

        no_did = unlock_color_depth(synthetic, 12, include_y444=False, include_displayid=False)
        assert no_did.displayid is not None and no_did.displayid.interface_features is not None
        assert no_did.displayid.interface_features.rgb == (8,)

        for bad_bpc in (6, 14, 16, True, 10.0, "10"):
            with pytest.raises(ValueError):
                unlock_color_depth(synthetic, bad_bpc)  # type: ignore[arg-type]

        analog = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC), analog=True)
        with pytest.raises(ValueError, match="digital"):
            unlock_color_depth(analog, 10)

    def test_unlock_color_depth_tmds_guard_dc_y444_guard_and_catalog(self) -> None:
        # B2.4: Reject 5-byte HDMI VSDB (including in a full 123-byte CTA block) and zero-TMDS HDMI VSDB.
        hdmi_5b = encode_cta(3, bytes([0x03, 0x0C, 0x00, 0x10, 0x00]))
        hdmi_zero_tmds = encode_cta(3, bytes([0x03, 0x0C, 0x00, 0x10, 0x00, 0x00, 0x00]))
        edid_5b = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, hdmi_5b))
        pad_5b_a = encode_cta(3, b"\x6e\x0c\x00" + b"\x00" * 28)
        pad_5b_b = encode_cta(3, b"\xfa\x10\x00" + b"\x00" * 28)
        pad_5b_c = encode_cta(3, b"\xb9\x14\x00" + b"\x00" * 28)
        pad_5b_d = encode_cta(3, b"\x47\xe0\x00" + b"\x00" * 14)
        full_5b_records = (_VDB_1080P_4K60_REC, hdmi_5b, pad_5b_a, pad_5b_b, pad_5b_c, pad_5b_d)
        assert sum(len(rec) for rec in full_5b_records) == 123
        edid_5b_full = _build_edid_14(_cta_ext(*full_5b_records))
        edid_zero = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, hdmi_zero_tmds))
        for invalid_tmds_edid in (edid_5b, edid_5b_full, edid_zero):
            with pytest.raises(ValueError, match="TMDS"):
                unlock_color_depth(invalid_tmds_edid, 10)

        # B2.12: Guard DC_Y444 on RGB-only HDMI (CTA ycbcr444=False) and after force_rgb_444(strip_y444=True).
        hdmi_no_y444 = encode_cta(3, bytes([0x03, 0x0C, 0x00, 0x10, 0x00, 0x00, 68]))
        rgb_only_hdmi = _build_edid_14(
            _cta_ext(_VDB_1080P_4K60_REC, hdmi_no_y444, flags=0xC0),
            color_type=0,
        )
        unlocked_rgb = unlock_color_depth(rgb_only_hdmi, 10, include_y444=True)
        assert unlocked_rgb.cta is not None and unlocked_rgb.cta.hdmi_vsdb is not None
        assert unlocked_rgb.cta.hdmi_vsdb.dc_30bit is True
        assert unlocked_rgb.cta.hdmi_vsdb.dc_y444 is False
        validate_export(rgb_only_hdmi.raw, unlocked_rgb.raw, allow_experimental=True)
        validate_candidate(rgb_only_hdmi.raw, unlocked_rgb.raw, allow_experimental=True)

        ycc_hdmi = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444), color_type=3)
        forced_rgb = force_rgb_444(ycc_hdmi, strip_y444=True)
        unlocked_after_rgb = unlock_color_depth(forced_rgb, 10, include_y444=True)
        assert unlocked_after_rgb.cta is not None and unlocked_after_rgb.cta.hdmi_vsdb is not None
        assert unlocked_after_rgb.cta.hdmi_vsdb.dc_30bit is True
        assert unlocked_after_rgb.cta.hdmi_vsdb.dc_y444 is False

        # B2.17: Literal choices exposed in editor_catalog() and proper human error labels.
        catalog = editor_catalog()
        bpc_schema = catalog["operations"]["unlock_color_depth"]["params"]["target_bpc"]
        assert bpc_schema["type"] == "enum"
        assert bpc_schema["choices"] == [8, 10, 12]
        kind_schema = catalog["operations"]["remove_hdr_vendor_block"]["params"]["kind"]
        assert kind_schema["type"] == "enum"
        assert kind_schema["choices"] == ["dolby_vision", "hdr10_plus"]
        assert MODIFIER_REGISTRY["force_rgb_444"].error_label == "Force RGB 4:4:4"

    def test_remove_hdr_vendor_block_direct_registry_and_validation(self, lg_g4: EdidData) -> None:
        assert lg_g4.cta is not None and lg_g4.cta.dolby_vision_vsdb is not None
        assert lg_g4.cta.hdr_static is not None

        no_dv = remove_hdr_vendor_block(lg_g4, "dolby_vision")
        _assert_all_checksums_valid(no_dv)
        validate_export(lg_g4.raw, no_dv.raw, allow_experimental=False)
        validate_candidate(lg_g4.raw, no_dv.raw, allow_experimental=False)
        assert no_dv.cta is not None
        assert no_dv.cta.dolby_vision_vsdb is None
        assert no_dv.cta.hdr_static is not None
        with pytest.raises(ValueError, match="Dolby Vision"):
            remove_hdr_vendor_block(no_dv, "dolby_vision")

        synthetic = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDR_STATIC_REC, _HDR10_PLUS_REC))
        via_reg = edit_document(
            synthetic.raw,
            [{"type": "remove_hdr_vendor_block", "params": {"kind": "hdr10_plus"}}],
        )
        _assert_all_checksums_valid(via_reg)
        validate_export(synthetic.raw, via_reg.raw, allow_experimental=False)
        validate_candidate(synthetic.raw, via_reg.raw, allow_experimental=False)
        assert via_reg.cta is not None
        assert via_reg.cta.hdr_static is not None
        assert not any(rec.tag == 7 and rec.payload.startswith(HDR10_PREFIX) for rec in via_reg.cta.records)

        for bad_kind in ("hdr10", "", 123):
            with pytest.raises(ValueError):
                remove_hdr_vendor_block(synthetic, bad_kind)  # type: ignore[arg-type]

    def test_strip_audio_for_bandwidth_direct_registry_and_validation(self, lg_g4: EdidData) -> None:
        stereo = strip_audio_for_bandwidth(lg_g4, keep_basic_stereo=True)
        _assert_all_checksums_valid(stereo)
        validate_export(lg_g4.raw, stereo.raw, allow_experimental=False)
        validate_candidate(lg_g4.raw, stereo.raw, allow_experimental=False)
        assert stereo.cta is not None
        assert len(stereo.cta.audio_data_block) == 1
        sad = stereo.cta.audio_data_block[0]
        assert sad.format_code == 1
        assert sad.max_channels == 2
        assert sad.sample_rates_khz == [48.0]
        assert sad.bit_depths == [16]
        assert stereo.cta.basic_audio is True
        assert stereo.cta.speaker_allocation is None

        silent = edit_document(
            lg_g4.raw,
            [{"type": "strip_audio_for_bandwidth", "params": {"keep_basic_stereo": False}}],
        )
        _assert_all_checksums_valid(silent)
        validate_export(lg_g4.raw, silent.raw, allow_experimental=False)
        validate_candidate(lg_g4.raw, silent.raw, allow_experimental=False)
        assert audio_stream_for_edid(silent) == (0, 0)
        assert silent.cta is not None
        assert silent.cta.audio_data_block == []
        assert silent.cta.basic_audio is False
        assert silent.cta.speaker_allocation is None

        synthetic = _build_edid_14(
            _cta_ext(_VDB_1080P_4K60_REC, _LPCM_192K_8CH_REC, _SPEAKER_REC, _HDMI_AUDIO_REC, _DOLBY_AUDIO_REC),
        )
        cleaned = strip_audio_for_bandwidth(synthetic, keep_basic_stereo=True)
        _assert_all_checksums_valid(cleaned)
        validate_export(synthetic.raw, cleaned.raw, allow_experimental=False)
        validate_candidate(synthetic.raw, cleaned.raw, allow_experimental=False)
        assert cleaned.cta is not None
        assert len(cleaned.cta.audio_data_block) == 1
        assert not any(
            rec.tag == 4
            or (rec.tag == 7 and (rec.payload[:1] == b"\x12" or rec.payload.startswith(DOLBY_AUDIO_PREFIX)))
            for rec in cleaned.cta.records
        )

        with pytest.raises(ValueError):
            strip_audio_for_bandwidth(synthetic, keep_basic_stereo="yes")  # type: ignore[arg-type]

    def test_strip_audio_non_dolby_vsadb_dual_cta_and_full_cta_3byte_hdmi_audio(self) -> None:
        # B2.6 / D1.7: Non-Dolby 0x11 VSADB is stripped cleanly and passes validate_export/validate_candidate.
        non_dolby_vsadb = encode_cta(7, b"\x11\x01\x02\x03\x00")
        vsadb_edid = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, non_dolby_vsadb))
        vsadb_silent = strip_audio_for_bandwidth(vsadb_edid, keep_basic_stereo=False)
        _assert_all_checksums_valid(vsadb_silent)
        validate_export(vsadb_edid.raw, vsadb_silent.raw, allow_experimental=False)
        validate_candidate(vsadb_edid.raw, vsadb_silent.raw, allow_experimental=False)
        assert audio_stream_for_edid(vsadb_silent) == (0, 0)
        assert vsadb_silent.cta is not None and vsadb_silent.cta.basic_audio is False
        assert not any(rec.tag == 7 and rec.payload[:1] == b"\x11" for rec in vsadb_silent.cta.records)

        vsadb_stereo = strip_audio_for_bandwidth(vsadb_edid, keep_basic_stereo=True)
        validate_export(vsadb_edid.raw, vsadb_stereo.raw, allow_experimental=False)
        validate_candidate(vsadb_edid.raw, vsadb_stereo.raw, allow_experimental=False)
        assert vsadb_stereo.cta is not None and len(vsadb_stereo.cta.audio_data_block) == 1
        assert not any(rec.tag == 7 and rec.payload[:1] == b"\x11" for rec in vsadb_stereo.cta.records)

        # D1.7: Dual-CTA extensions both clear basic_audio=False so audio_stream_for_edid == (0, 0).
        dual_cta = _build_edid_14(
            _cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, _LPCM_192K_8CH_REC, _SPEAKER_REC, flags=0xF0),
            _cta_ext(encode_cta(2, bytes([4])), flags=0xF0),
        )
        dual_silent = strip_audio_for_bandwidth(dual_cta, keep_basic_stereo=False)
        _assert_all_checksums_valid(dual_silent)
        validate_export(dual_cta.raw, dual_silent.raw, allow_experimental=False)
        validate_candidate(dual_cta.raw, dual_silent.raw, allow_experimental=False)
        assert audio_stream_for_edid(dual_silent) == (0, 0)
        for ext in dual_silent.extensions:
            assert ext.decoded is not None and getattr(ext.decoded, "basic_audio", None) is False

        # B2.10: Full 123-byte CTA with a 3-byte 0x12 HDMI Audio block does not overflow on keep_basic_stereo=True.
        hdmi_audio_3b = encode_cta(7, b"\x12\x00")
        assert len(hdmi_audio_3b) == 3
        pad_a = encode_cta(3, b"\x6e\x0c\x00" + b"\x00" * 28)
        pad_b = encode_cta(3, b"\xfa\x10\x00" + b"\x00" * 28)
        pad_c = encode_cta(3, b"\xb9\x14\x00" + b"\x00" * 28)
        pad_d = encode_cta(3, b"\x47\xe0\x00" + b"\x00" * 9)
        full_cta_records = (_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, pad_a, pad_b, pad_c, pad_d, hdmi_audio_3b)
        assert sum(len(rec) for rec in full_cta_records) == 123
        full_cta_edid = _build_edid_14(_cta_ext(*full_cta_records, flags=0xF0))
        stripped_full = strip_audio_for_bandwidth(full_cta_edid, keep_basic_stereo=True)
        _assert_all_checksums_valid(stripped_full)
        validate_export(full_cta_edid.raw, stripped_full.raw, allow_experimental=False)
        validate_candidate(full_cta_edid.raw, stripped_full.raw, allow_experimental=False)
        assert stripped_full.cta is not None and stripped_full.cta.basic_audio is True
        assert not any(rec.tag == 7 and rec.payload[:1] == b"\x12" for rec in stripped_full.cta.records)

        # B2.10: DisplayID 0x81-only EDID with AC-3 only refuses keep_basic_stereo=True
        # instead of synthesizing LPCM.
        ac3_sad = encode_cta(1, bytes([0x15, 0x07, 0x50]))
        did_ac3_only = _build_edid_14(
            _did_v2_ext(_did_v2_record(0x81, ac3_sad)),
            interface_code=0x05,
        )
        with pytest.raises(ValueError, match="keep_basic_stereo=False"):
            strip_audio_for_bandwidth(did_ac3_only, keep_basic_stereo=True)
        did_ac3_silent = strip_audio_for_bandwidth(did_ac3_only, keep_basic_stereo=False)
        validate_export(did_ac3_only.raw, did_ac3_silent.raw, allow_experimental=False)
        validate_candidate(did_ac3_only.raw, did_ac3_silent.raw, allow_experimental=False)
        assert audio_stream_for_edid(did_ac3_silent) == (0, 0)

    def test_cli_modify_plan_allow_experimental(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # B2.3: modify --plan ... --allow-experimental --confirm succeeds while non-experimental fails export.
        synthetic = _build_edid_14(
            _cta_ext(_VDB_1080P_4K60_REC, _HDMI_VSDB_Y444, _HF_VSDB_FULL),
            digital_bit_depth_code=2,
        )
        orig_path = tmp_path / "orig.bin"
        out_path = tmp_path / "out.bin"
        plan_path = tmp_path / "unlock12.json"
        orig_path.write_bytes(synthetic.raw)
        plan_path.write_text(
            json.dumps([{"type": "unlock_color_depth", "params": {"target_bpc": 12}}]),
            encoding="utf-8",
        )

        rc_blocked = cli.main(["modify", str(orig_path), "-o", str(out_path), "--plan", str(plan_path), "--confirm"])
        capsys.readouterr()
        assert rc_blocked == EX_DATAERR
        assert not out_path.exists()

        rc_ok = cli.main([
            "modify", str(orig_path), "-o", str(out_path),
            "--plan", str(plan_path), "--allow-experimental", "--confirm",
        ])
        capsys.readouterr()
        assert rc_ok == EX_OK
        written = parse_edid(out_path.read_bytes())
        assert written.base.features is not None and written.base.features.video_input.bit_depth == 12


# ---------------------------------------------------------------------------
# 5. _polkit_helper.py, _polkit.py, and web/_trials.py refresh & target_mode
# ---------------------------------------------------------------------------


class _QueuedStream:
    """Thread-safe queue-backed binary stream returning UnsupportedOperation from fileno()."""

    def __init__(self) -> None:
        self._queue: queue.Queue[bytes] = queue.Queue()
        self.closed = False
        self.written: list[bytes] = []
        self._active = 0
        self.max_concurrent = 0
        self._counter_lock = threading.Lock()
        self.on_write: Any = None

    def fileno(self) -> int:
        raise io.UnsupportedOperation("in-memory stream")

    def _enter(self) -> None:
        with self._counter_lock:
            self._active += 1
            self.max_concurrent = max(self.max_concurrent, self._active)

    def _exit(self) -> None:
        with self._counter_lock:
            self._active -= 1

    def write(self, data: bytes | bytearray | memoryview) -> int:
        self._enter()
        try:
            chunk = bytes(data)
            self.written.append(chunk)
            if self.on_write is not None:
                self.on_write(chunk)
            return len(chunk)
        finally:
            self._exit()

    def flush(self) -> None:
        pass

    def push(self, line: bytes) -> None:
        self._queue.put(line)

    def readline(self, size: int = -1) -> bytes:
        self._enter()
        try:
            return self._queue.get(timeout=2.0)
        except queue.Empty:
            return b""
        finally:
            self._exit()

    def close(self) -> None:
        self.closed = True


class _ConcurrentFakePopen:
    def __init__(self, stdin_stream: _QueuedStream, stdout_stream: _QueuedStream, returncode: int = 0) -> None:
        self.stdin = stdin_stream
        self.stdout = stdout_stream
        self.stderr = io.BytesIO(b"")
        self._returncode = returncode

    def poll(self) -> int | None:
        return self._returncode if self.stdin.closed else None

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode

    def terminate(self) -> None:
        pass

    def kill(self) -> None:
        pass


class TestPolkitRefreshAndTrialModeset:
    def test_wait_for_trial_decision_serves_multiple_refreshes_with_fixed_deadline(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # 1. Multiple refresh_signal lines followed by keep while before original deadline.
        now = {"t": 100.0}
        monkeypatch.setattr(_polkit_helper.time, "monotonic", lambda: now["t"])
        out = io.StringIO()
        refresh_calls = {"n": 0}

        def on_refresh() -> dict[str, Any]:
            refresh_calls["n"] += 1
            now["t"] += 4.0
            return {PORT: {"after": {"bpc": 8 + refresh_calls["n"]}}}

        inp = io.StringIO(
            '{"command":"refresh_signal"}\n'
            '{"command":"refresh_signal"}\n'
            '{"command":"keep"}\n'
        )
        decision = _polkit_helper._wait_for_trial_decision(
            inp,
            timeout_seconds=10,
            on_refresh_signal=on_refresh,
            stdout_stream=out,
        )
        assert decision == "keep"
        assert refresh_calls["n"] == 2
        events = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        assert len(events) == 2
        assert all(ev["ok"] is True and ev["event"] == "signal" for ev in events)
        assert events[0]["data"]["signals"][PORT]["after"]["bpc"] == 9
        assert events[1]["data"]["signals"][PORT]["after"]["bpc"] == 10

        # 2. Deadline MUST NOT reset or extend across refresh_signal requests.
        # Original deadline = 200.0 + 10.0 = 210.0; two refreshes advance clock to 206.0 then 212.0 -> "undo".
        now["t"] = 200.0
        out_exp = io.StringIO()
        exp_calls = {"n": 0}

        def on_refresh_advancing() -> dict[str, Any]:
            exp_calls["n"] += 1
            now["t"] += 6.0
            return {PORT: {"after": {"bpc": 8 + exp_calls["n"]}}}

        inp_exp = io.StringIO(
            '{"command":"refresh_signal"}\n'
            '{"command":"refresh_signal"}\n'
            '{"command":"keep"}\n'
        )
        expired_decision = _polkit_helper._wait_for_trial_decision(
            inp_exp,
            timeout_seconds=10,
            on_refresh_signal=on_refresh_advancing,
            stdout_stream=out_exp,
        )
        assert expired_decision == "undo"
        assert exp_calls["n"] == 2
        assert len([line for line in out_exp.getvalue().splitlines() if line.strip()]) == 2

        # 3. Legacy single-line keep/undo without refresh callback still works.
        now["t"] = 300.0
        assert _polkit_helper._wait_for_trial_decision(io.StringIO('{"command":"keep"}\n'), 10) == "keep"
        assert _polkit_helper._wait_for_trial_decision(io.StringIO('{"command":"undo"}\n'), 10) == "undo"

        # 4. refresh_signal when on_refresh_signal is absent returns "undo".
        now["t"] = 400.0
        assert _polkit_helper._wait_for_trial_decision(io.StringIO('{"command":"refresh_signal"}\n'), 10) == "undo"

    def test_polkit_session_refresh_signals_thread_safe_and_decide(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stdin_stream = _QueuedStream()
        stdout_stream = _QueuedStream()
        seq = {"n": 0}

        def respond(chunk: bytes) -> None:
            cmd = json.loads(chunk.decode("utf-8"))
            if cmd.get("command") == "refresh_signal":
                seq["n"] += 1
                stdout_stream.push(
                    (
                        json.dumps({
                            "ok": True,
                            "event": "signal",
                            "data": {"signals": {PORT: {"after": {"bpc": 8 + seq["n"]}}}},
                        })
                        + "\n"
                    ).encode("utf-8")
                )
            elif cmd.get("command") == "keep":
                stdout_stream.push(
                    (json.dumps({"ok": True, "event": "finished", "data": {"state": "kept"}}) + "\n").encode("utf-8")
                )
            elif cmd.get("command") == "undo":
                stdout_stream.push(
                    (json.dumps({"ok": True, "event": "finished", "data": {"state": "reverted"}}) + "\n").encode(
                        "utf-8"
                    )
                )

        stdin_stream.on_write = respond
        stdout_stream.push(
            (json.dumps({"ok": True, "event": "pending", "data": {"snapshots": [], "signals": {}}}) + "\n").encode(
                "utf-8"
            )
        )
        proc = _ConcurrentFakePopen(stdin_stream, stdout_stream)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc)

        edit = {"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": display_variant(2).hex()}
        with PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess:
            sess.start([edit], 20)

            seq_results = [sess.refresh_signals(timeout=2.0) for _ in range(3)]
            assert [r[PORT]["after"]["bpc"] for r in seq_results] == [9, 10, 11]

            results: list[dict[str, Any]] = []
            errors: list[BaseException] = []

            def worker() -> None:
                try:
                    results.append(sess.refresh_signals(timeout=2.0))
                except BaseException as exc:  # pragma: no cover - surfaced by assertion
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

            assert not errors
            assert len(results) == 3
            assert all(r == {} or PORT in r for r in results)
            assert stdin_stream.max_concurrent == 1
            assert stdout_stream.max_concurrent == 1
            assert sess.decide("keep") == {"state": "kept"}

        # Buffered finished line received during refresh_signals is preserved for decide().
        stdin2 = _QueuedStream()
        stdout2 = _QueuedStream()
        stdout2.push(
            (json.dumps({"ok": True, "event": "pending", "data": {"snapshots": [], "signals": {}}}) + "\n").encode(
                "utf-8"
            )
        )
        stdout2.push(
            (json.dumps({"ok": True, "event": "finished", "data": {"state": "reverted"}}) + "\n").encode("utf-8")
        )
        proc2 = _ConcurrentFakePopen(stdin2, stdout2)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc2)
        with PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess2:
            sess2.start([edit], 20)
            assert sess2.refresh_signals(timeout=2.0) == {}
            assert sess2.decide("undo") == {"state": "reverted"}

    def test_api_trial_refresh_signal_non_mutating_and_preserves_deadline(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        lg_g4_raw: bytes,
    ) -> None:
        pytest.importorskip("flask")
        from edid_wizard.web.app import create_app

        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(system, "require_root", lambda action: None)
        monkeypatch.setattr(
            system,
            "override_status",
            lambda conn, **kw: system.OverrideStatus(True, lg_g4_raw, None),
        )
        monkeypatch.setattr(persist, "record_live_trial_witness", lambda *a, **kw: None)
        _set_polkit(monkeypatch, False)

        r_before = _sample_reading(CONNECTOR, refresh_hz=144.0, bpc=10)
        r_after1 = _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=8)
        r_after2 = _sample_reading(CONNECTOR, refresh_hz=120.0, bpc=10)
        readings = iter([r_before, r_after1, r_after2])
        _patch_signal_api(monkeypatch, lambda conn, **kw: next(readings))

        kept_flag = {"called": False}
        snapshot = system.OverrideSnapshot(
            connector=CONNECTOR,
            original=lg_g4_raw,
            previous=None,
            backup_path=tmp_path / "refresh.bin",
            applied=lg_g4_raw,
            activate=True,
        )

        @contextmanager
        def fake_write_trial(*args: Any, **kwargs: Any):
            yield snapshot, lambda: kept_flag.__setitem__("called", True)

        monkeypatch.setattr(system, "write_trial", fake_write_trial)
        monkeypatch.setattr(_modeset, "apply_compositor_mode", lambda *a, **kw: pytest.fail("must not apply mode"))
        monkeypatch.setattr(_modeset, "revert_compositor_mode", lambda *a, **kw: pytest.fail("must not revert mode"))
        app = create_app()
        client = authenticated_client(app)
        proposed = device_delivery(client, monkeypatch, lg_g4_raw)

        started = client.post("/api/write", json={**proposed, "timeout_seconds": 30})
        assert started.status_code == 200
        start_body = started.get_json()
        trial_id = start_body["trial_id"]
        assert "mode_switch" not in start_body
        assert start_body["signal_after"]["refresh_hz"] == 60.0

        trial = app.extensions["edid_wizard_trials"].lookup(
            app.extensions["edid_wizard_trials"]._trials[trial_id].session_id,
            trial_id,
        )
        original_deadline = trial._deadline

        try:
            refreshed = client.post("/api/trial", json={"trial_id": trial_id, "decision": "refresh_signal"})
            assert refreshed.status_code == 200
            r_body = refreshed.get_json()
            assert r_body["state"] == "pending"
            assert r_body["pending_confirmation"] is True
            assert r_body["signal_before"]["refresh_hz"] == 144.0
            assert r_body["signal_after"]["refresh_hz"] == 120.0
            assert r_body["signal_after"]["bpc"] == 10
            assert kept_flag["called"] is False
            assert trial._deadline == original_deadline
        finally:
            done = client.post("/api/trial", json={"trial_id": trial_id, "decision": "keep"})
            assert done.status_code == 200
            assert done.get_json()["state"] == "kept"
            assert kept_flag["called"] is True

        # Calling refresh_live_signal after completion is a safe no-op.
        trial.refresh_live_signal()
        assert trial.finished is True

    def test_api_write_optional_target_mode_apply_settle_and_revert(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        lg_g4_raw: bytes,
    ) -> None:
        pytest.importorskip("flask")
        from edid_wizard.web import _trials
        from edid_wizard.web.app import create_app

        monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
        monkeypatch.setattr(system, "require_root", lambda action: None)
        monkeypatch.setattr(
            system,
            "override_status",
            lambda conn, **kw: system.OverrideStatus(True, lg_g4_raw, None),
        )
        monkeypatch.setattr(persist, "record_live_trial_witness", lambda *a, **kw: None)
        monkeypatch.setattr(_trials, "capture_session_context", lambda *a, **kw: None)
        _set_polkit(monkeypatch, False)

        apply_calls: list[tuple[str, ModeTarget]] = []
        revert_calls: list[tuple[str, ModeSwitchResult]] = []
        apply_entered = threading.Event()
        release_apply = threading.Event()

        def fake_apply(conn: str, target: ModeTarget, **kw: Any) -> ModeSwitchResult:
            apply_calls.append((conn, target))
            apply_entered.set()
            release_apply.wait(timeout=3.0)
            return ModeSwitchResult(
                applied=True,
                compositor="kde",
                previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
                applied_mode={"width": target.width, "height": target.height, "refresh_hz": target.refresh_hz},
                method="kscreen-doctor",
                message="Switched mode.",
            )

        def fake_revert(conn: str, result: ModeSwitchResult, **kw: Any) -> bool:
            revert_calls.append((conn, result))
            return True

        monkeypatch.setattr(_modeset, "apply_compositor_mode", fake_apply)
        monkeypatch.setattr(_modeset, "revert_compositor_mode", fake_revert)

        r_before = _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=8)
        r_post_write = _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=8)
        r_post_switch = _sample_reading(CONNECTOR, refresh_hz=120.0, bpc=10)
        readings = iter([r_before, r_post_write, r_post_switch, r_before, r_post_write, r_post_switch])
        _patch_signal_api(monkeypatch, lambda conn, **kw: next(readings))

        snapshot = system.OverrideSnapshot(
            connector=CONNECTOR,
            original=lg_g4_raw,
            previous=None,
            backup_path=tmp_path / "modeset.bin",
            applied=lg_g4_raw,
            activate=True,
        )

        @contextmanager
        def fake_write_trial(*args: Any, **kwargs: Any):
            yield snapshot, lambda: None

        monkeypatch.setattr(system, "write_trial", fake_write_trial)
        app = create_app()
        client = authenticated_client(app)

        # Invalid target_mode is rejected with 400.
        bad_proposed = device_delivery(client, monkeypatch, lg_g4_raw)
        bad_resp = client.post(
            "/api/write",
            json={**bad_proposed, "target_mode": {"width": 10, "height": 2160, "refresh_hz": 60}},
        )
        assert bad_resp.status_code == 400
        assert not apply_calls

        # X1.5 / A2.14: Valid target_mode returns immediately with mode_switch_pending=True;
        # Keep is blocked with 409 while pending, then mode_switch settles asynchronously.
        started = client.post(
            "/api/write",
            json={
                **bad_proposed,
                "timeout_seconds": 30,
                "target_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            },
        )
        assert started.status_code == 200
        body = started.get_json()
        trial_id = body["trial_id"]
        assert body["state"] == "pending"
        assert body["mode_switch_pending"] is True
        assert body["apply_verified"] is False
        assert apply_entered.wait(timeout=2.0)

        premature_keep = client.post("/api/trial", json={"trial_id": trial_id, "decision": "keep"})
        assert premature_keep.status_code == 409

        release_apply.set()

        def _settled_row() -> dict[str, Any] | None:
            listing = client.get("/api/trials").get_json()["trials"]
            row = next((item for item in listing if item["trial_id"] == trial_id), None)
            if row is not None and row["mode_switch_pending"] is False:
                return row
            return None

        settled = _poll_until(_settled_row, timeout=2.0)
        assert settled is not None
        assert settled["mode_switch_pending"] is False
        assert settled["apply_verified"] is True
        assert settled["mode_switch"]["applied"] is True
        assert settled["mode_switch"]["compositor"] == "kde"
        assert settled["signal_after"]["refresh_hz"] == 120.0
        assert settled["signal_after"]["bpc"] == 10
        assert len(apply_calls) == 1
        assert apply_calls[0][1] == ModeTarget(width=3840, height=2160, refresh_hz=120.0, retrain_only=False)

        undone = client.post("/api/trial", json={"trial_id": trial_id, "decision": "undo"})
        assert undone.status_code == 200
        assert undone.get_json()["state"] == "reverted"
        assert len(revert_calls) == 1
        assert revert_calls[0][0] == CONNECTOR
        assert revert_calls[0][1].previous_mode == {"width": 3840, "height": 2160, "refresh_hz": 60.0}

        # Undo via POST /api/trial succeeds immediately while mode_switch_pending is still True.
        apply_entered.clear()
        release_apply.clear()
        proposed2 = device_delivery(client, monkeypatch, lg_g4_raw)
        started2 = client.post(
            "/api/write",
            json={
                **proposed2,
                "timeout_seconds": 30,
                "target_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            },
        )
        assert started2.status_code == 200
        tid2 = started2.get_json()["trial_id"]
        assert apply_entered.wait(timeout=2.0)
        trial2 = app.extensions["edid_wizard_trials"]._trials[tid2]
        assert trial2._mode_switch_pending is True
        undo_resp_box: list[tuple[int, dict[str, Any]]] = []

        def _http_undo() -> None:
            resp = client.post("/api/trial", json={"trial_id": tid2, "decision": "undo"})
            undo_resp_box.append((resp.status_code, resp.get_json()))

        t_undo = threading.Thread(target=_http_undo)
        t_undo.start()
        assert _poll_until(lambda: trial2._state == "reverting", timeout=2.0)
        release_apply.set()
        t_undo.join(timeout=3.0)
        assert len(undo_resp_box) == 1
        assert undo_resp_box[0][0] == 200
        assert undo_resp_box[0][1]["state"] == "reverted"
        assert len(revert_calls) == 2

    def test_trial_mode_switch_rollback_ordering_retry_failure_and_keep_exit_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        lg_g4_raw: bytes,
    ) -> None:
        pytest.importorskip("flask")
        from edid_wizard.web import _trials
        from edid_wizard.web.app import create_app

        monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
        monkeypatch.setattr(system, "require_root", lambda action: None)
        monkeypatch.setattr(
            system,
            "override_status",
            lambda conn, **kw: system.OverrideStatus(True, lg_g4_raw, None),
        )
        monkeypatch.setattr(persist, "record_live_trial_witness", lambda *a, **kw: None)
        monkeypatch.setattr(_trials, "capture_session_context", lambda *a, **kw: None)
        monkeypatch.setattr(_trials, "_MODE_REVERT_RETRY_SLEEP_SECONDS", 0.01)
        monkeypatch.setattr(_trials, "_MODE_REVERT_BUDGET_SECONDS", 1.0)
        _set_polkit(monkeypatch, False)
        _patch_signal_api(monkeypatch, lambda conn, **kw: _sample_reading(conn, refresh_hz=60.0))

        events: list[str] = []
        mode_plan: dict[str, Any] = {
            "uncertain": False,
            "revert_outcomes": [False, True],
            "exit_error": None,
        }

        def fake_apply(conn: str, target: ModeTarget, **kw: Any) -> ModeSwitchResult:
            if mode_plan["uncertain"]:
                return ModeSwitchResult(
                    applied=False,
                    uncertain=True,
                    status="uncertain",
                    compositor="sway",
                    previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
                    method="swaymsg",
                    message="Timed out running swaymsg",
                )
            return ModeSwitchResult(
                applied=True,
                compositor="kde",
                previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
                applied_mode={"width": target.width, "height": target.height, "refresh_hz": target.refresh_hz},
                method="kscreen-doctor",
                message="Switched mode.",
            )

        def fake_revert(conn: str, result: ModeSwitchResult, **kw: Any) -> bool:
            outcomes = mode_plan["revert_outcomes"]
            ok = outcomes.pop(0) if outcomes else False
            events.append(f"mode_revert:{ok}")
            return ok

        monkeypatch.setattr(_modeset, "apply_compositor_mode", fake_apply)
        monkeypatch.setattr(_modeset, "revert_compositor_mode", fake_revert)

        snapshot = system.OverrideSnapshot(
            connector=CONNECTOR,
            original=lg_g4_raw,
            previous=None,
            backup_path=tmp_path / "ordering.bin",
            applied=lg_g4_raw,
            activate=True,
        )

        @contextmanager
        def fake_write_trial(*args: Any, **kwargs: Any):
            kept = {"v": False}
            try:
                yield snapshot, lambda: kept.__setitem__("v", True)
                if kept["v"] and mode_plan["exit_error"] is not None:
                    events.append("edid_exit_error_rollback")
                    raise mode_plan["exit_error"]
            finally:
                if not kept["v"]:
                    events.append("edid_rollback")

        monkeypatch.setattr(system, "write_trial", fake_write_trial)
        app = create_app()
        client = authenticated_client(app)

        def _start_and_wait_modeset() -> str:
            proposed = device_delivery(client, monkeypatch, lg_g4_raw)
            resp = client.post(
                "/api/write",
                json={
                    **proposed,
                    "timeout_seconds": 30,
                    "target_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
                },
            )
            assert resp.status_code == 200
            tid = resp.get_json()["trial_id"]
            done = _poll_until(
                lambda: next(
                    (
                        row for row in client.get("/api/trials").get_json()["trials"]
                        if row["trial_id"] == tid and row["mode_switch_pending"] is False
                    ),
                    None,
                ),
                timeout=2.0,
            )
            assert done is not None
            return str(tid)

        # (a) Post-EDID rollback ordering + two-pass revert retry (False then True).
        tid_a = _start_and_wait_modeset()
        undo_a = client.post("/api/trial", json={"trial_id": tid_a, "decision": "undo"})
        assert undo_a.status_code == 200
        body_a = undo_a.get_json()
        assert body_a["state"] == "reverted"
        assert events == ["edid_rollback", "mode_revert:False", "mode_revert:True"]
        assert body_a["mode_switch"]["revert_attempted"] is True
        assert body_a["mode_switch"]["revert_ok"] is True

        # (b) Permanently failing revert records revert_attempted=True, revert_ok=False and logs warning.
        events.clear()
        mode_plan["revert_outcomes"] = [False, False, False]
        tid_b = _start_and_wait_modeset()
        with caplog.at_level(logging.WARNING):
            undo_b = client.post("/api/trial", json={"trial_id": tid_b, "decision": "undo"})
        assert undo_b.status_code == 200
        body_b = undo_b.get_json()
        assert body_b["mode_switch"]["revert_attempted"] is True
        assert body_b["mode_switch"]["revert_ok"] is False
        assert "Display Settings" in body_b["mode_switch"]["revert_message"]
        assert any("Failed to revert compositor mode" in rec.message for rec in caplog.records)

        # (c) Uncertain timeout still reverts mode switch on undo.
        events.clear()
        mode_plan["uncertain"] = True
        mode_plan["revert_outcomes"] = [True]
        tid_c = _start_and_wait_modeset()
        undo_c = client.post("/api/trial", json={"trial_id": tid_c, "decision": "undo"})
        assert undo_c.status_code == 200
        body_c = undo_c.get_json()
        assert body_c["mode_switch"]["uncertain"] is True
        assert body_c["mode_switch"]["status"] == "uncertain"
        assert body_c["mode_switch"]["revert_attempted"] is True
        assert body_c["mode_switch"]["revert_ok"] is True
        assert events == ["edid_rollback", "mode_revert:True"]

        # (d) A2.6: Direct-mode Keep failing _write.__exit__ still reverts mode and reports failed.
        events.clear()
        mode_plan["uncertain"] = False
        mode_plan["revert_outcomes"] = [True]
        mode_plan["exit_error"] = OSError("link_status=Bad")
        tid_d = _start_and_wait_modeset()
        keep_d = client.post("/api/trial", json={"trial_id": tid_d, "decision": "keep"})
        assert keep_d.status_code >= 400
        assert keep_d.get_json()["state"] == "failed"
        assert events == ["edid_exit_error_rollback", "mode_revert:True"]

        # (e) D1.5: Direct-mode timeout auto-reverts EDID first and then reverts compositor mode.
        events.clear()
        mode_plan["exit_error"] = None
        mode_plan["revert_outcomes"] = [True]
        monkeypatch.setattr(_trials, "_MODE_SWITCH_MIN_REMAINING_SECONDS", 0.2)
        proposed_e = device_delivery(client, monkeypatch, lg_g4_raw)
        started_e = client.post(
            "/api/write",
            json={
                **proposed_e,
                "timeout_seconds": 1,
                "target_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            },
        )
        assert started_e.status_code == 200
        tid_e = started_e.get_json()["trial_id"]
        trial_e = app.extensions["edid_wizard_trials"]._trials[tid_e]
        assert trial_e.wait_finished() is None
        assert trial_e._state == "reverted"
        assert events == ["edid_rollback", "mode_revert:True"]

    def test_trials_recover_restore_and_bypass_revert_mode_switches(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        lg_g4_raw: bytes,
    ) -> None:
        pytest.importorskip("flask")
        from edid_wizard.web import _trials
        from edid_wizard.web.app import create_app

        monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
        monkeypatch.setattr(system, "require_root", lambda action: None)
        monkeypatch.setattr(
            system,
            "override_status",
            lambda conn, **kw: system.OverrideStatus(True, lg_g4_raw, None),
        )
        monkeypatch.setattr(persist, "record_live_trial_witness", lambda *a, **kw: None)
        monkeypatch.setattr(_trials, "capture_session_context", lambda *a, **kw: None)
        monkeypatch.setattr(_trials, "_MODE_REVERT_RETRY_SLEEP_SECONDS", 0.01)
        _set_polkit(monkeypatch, False)
        _patch_signal_api(monkeypatch, lambda conn, **kw: _sample_reading(conn, refresh_hz=60.0))

        order: list[str] = []
        monkeypatch.setattr(
            _modeset,
            "apply_compositor_mode",
            lambda conn, target, **kw: ModeSwitchResult(
                applied=True,
                compositor="kde",
                previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
                applied_mode={"width": target.width, "height": target.height, "refresh_hz": target.refresh_hz},
                method="kscreen-doctor",
                message="Switched mode.",
            ),
        )
        def _record_revert(conn: str, result: ModeSwitchResult, **kw: Any) -> bool:
            order.append("mode_revert")
            return True

        monkeypatch.setattr(_modeset, "revert_compositor_mode", _record_revert)

        snapshot = system.OverrideSnapshot(
            connector=CONNECTOR,
            original=lg_g4_raw,
            previous=None,
            backup_path=tmp_path / "recover_modeset.bin",
            applied=lg_g4_raw,
            activate=True,
        )

        @contextmanager
        def fake_write_trial(*args: Any, **kwargs: Any):
            yield snapshot, lambda: None

        monkeypatch.setattr(system, "write_trial", fake_write_trial)
        monkeypatch.setattr(system, "load_override_snapshot", lambda path: snapshot)
        monkeypatch.setattr(
            system,
            "review_restore_override",
            lambda saved: system.OverrideStatus(True, lg_g4_raw, lg_g4_raw),
        )
        monkeypatch.setattr(
            system,
            "restore_override",
            lambda saved, **kw: order.append("edid_restore"),
        )
        monkeypatch.setattr(
            system,
            "review_bypass",
            lambda conn: system.BypassReview(
                connector=conn,
                endpoint=snapshot.endpoint,
                current=system.OverrideStatus(True, lg_g4_raw, lg_g4_raw),
                snapshot_ready=True,
                display_id=None,
                status_endpoint=(0, 0),
            ),
        )

        def _fake_bypass(bypass: Any, **kw: Any) -> tuple[system.OverrideStatus, Path]:
            order.append("edid_bypass")
            return system.OverrideStatus(True, lg_g4_raw, None), snapshot.backup_path

        monkeypatch.setattr(system, "bypass_override", _fake_bypass)

        app = create_app()
        client = authenticated_client(app)

        def _wait_settled(trial_id: str) -> dict[str, Any] | None:
            return _poll_until(
                lambda: next(
                    (
                        row for row in client.get("/api/trials").get_json()["trials"]
                        if row["trial_id"] == trial_id and row["mode_switch_pending"] is False
                    ),
                    None,
                ),
                timeout=2.0,
            )

        for action in ("restore", "bypass"):
            order.clear()
            proposed = device_delivery(client, monkeypatch, lg_g4_raw)
            started = client.post(
                "/api/write",
                json={
                    **proposed,
                    "timeout_seconds": 30,
                    "target_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
                },
            )
            assert started.status_code == 200
            tid = str(started.get_json()["trial_id"])
            assert _wait_settled(tid) is not None
            kept = client.post("/api/trial", json={"trial_id": tid, "decision": "keep"})
            assert kept.status_code == 200
            assert kept.get_json()["state"] == "kept"
            assert order == []

            preview = client.post(
                "/api/trial/recovery",
                json={"trial_id": tid, "connector": CONNECTOR, "action": action, "dry_run": True},
            )
            assert preview.status_code == 200
            review_sha = preview.get_json()["review_sha256"]

            done = client.post(
                "/api/trial/recovery",
                json={
                    "trial_id": tid,
                    "connector": CONNECTOR,
                    "action": action,
                    "confirm": True,
                    "review_sha256": review_sha,
                },
            )
            assert done.status_code == 200
            assert done.get_json()["recovery_verified"] is True
            assert order == [f"edid_{action}", "mode_revert"]

    def test_via_polkit_target_mode_lifecycle_shutdown_and_record_mode_switch(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        lg_g4_raw: bytes,
    ) -> None:
        pytest.importorskip("flask")
        from edid_wizard.web import _trials
        from edid_wizard.web.app import create_app

        def _deny_root(action: str) -> None:
            raise PermissionError("root required")

        monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
        monkeypatch.setattr(system, "require_root", _deny_root)
        monkeypatch.setattr(_trials, "capture_session_context", lambda *a, **kw: None)
        monkeypatch.setattr(_trials, "_MODE_REVERT_RETRY_SLEEP_SECONDS", 0.01)
        _set_polkit(monkeypatch, True)
        _patch_signal_api(
            monkeypatch,
            lambda conn, **kw: _sample_reading(conn, refresh_hz=120.0, bpc=None, debugfs_enriched=False),
        )

        order: list[str] = []
        recorded_switches: list[tuple[str, dict[str, Any]]] = []
        sessions_created: list[Any] = []
        session_cfg: dict[str, Any] = {
            "decide_state": "kept",
            "decide_error": None,
            "start_block": None,
            "start_entered": None,
        }

        class _FakePolkitSession:
            def __init__(self, **kw: Any) -> None:
                self.helper_exited = False
                self.refresh_supported = True
                self._refresh_disabled = False
                self._exit_cb: Callable[[], None] | None = None
                sessions_created.append(self)

            def set_exit_callback(self, cb: Callable[[], None] | None) -> None:
                self._exit_cb = cb

            def begin_decide(self) -> None:
                self._refresh_disabled = True
                self.refresh_supported = False

            def start(self, edits: list[dict[str, Any]], timeout_seconds: int, **kw: Any) -> dict[str, Any]:
                if session_cfg["start_entered"] is not None:
                    session_cfg["start_entered"].set()
                if session_cfg["start_block"] is not None:
                    session_cfg["start_block"].wait(timeout=3.0)
                return {
                    "snapshots": [{
                        "connector": CONNECTOR,
                        "original_sha256": digest(lg_g4_raw),
                        "applied_sha256": digest(lg_g4_raw),
                        "backup_path": str(tmp_path / "polkit.bin"),
                        "metadata_sha256": "a" * 64,
                    }],
                    "signals": {
                        CONNECTOR: {
                            "before": _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=8).to_dict(
                                include_kernel_modes=False
                            ),
                            "after": _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=8).to_dict(
                                include_kernel_modes=False
                            ),
                        }
                    },
                    "deadline_monotonic": time.monotonic() + float(timeout_seconds),
                }

            def record_mode_switch(self, conn: str, entry: dict[str, Any], *, timeout: float = 1.5) -> bool:
                order.append("record_mode_switch")
                recorded_switches.append((conn, dict(entry)))
                return True

            def refresh_signals(self, *, timeout: float = 5.0) -> dict[str, Any]:
                return {
                    CONNECTOR: {
                        "after": _sample_reading(CONNECTOR, refresh_hz=120.0, bpc=10).to_dict(
                            include_kernel_modes=False
                        ),
                    }
                }

            def decide(self, decision: str) -> dict[str, Any]:
                order.append(f"polkit_decide:{decision}")
                if session_cfg["decide_error"] is not None:
                    raise session_cfg["decide_error"]
                return {"state": "reverted" if decision == "undo" else session_cfg["decide_state"]}

            def close(self) -> None:
                order.append("polkit_close")

        monkeypatch.setattr(_polkit, "PolkitLiveTrialSession", _FakePolkitSession)

        apply_entered = threading.Event()
        release_apply = threading.Event()
        apply_count = {"n": 0}

        def fake_apply(conn: str, target: ModeTarget, **kw: Any) -> ModeSwitchResult:
            apply_count["n"] += 1
            res = ModeSwitchResult(
                applied=True,
                compositor="sway",
                previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
                applied_mode={"width": target.width, "height": target.height, "refresh_hz": target.refresh_hz},
                method="swaymsg",
                compositor_output="HDMI-A-1",
                message="Switched mode.",
            )
            hook = kw.get("pre_record_hook")
            if callable(hook):
                hook(res.to_watchdog_dict(conn))
            apply_entered.set()
            release_apply.wait(timeout=3.0)
            return res

        def _record_revert(conn: str, result: ModeSwitchResult, **kw: Any) -> bool:
            order.append("mode_revert")
            return True

        monkeypatch.setattr(_modeset, "apply_compositor_mode", fake_apply)
        monkeypatch.setattr(_modeset, "revert_compositor_mode", _record_revert)

        app = create_app()
        client = authenticated_client(app)

        # (1) Async Polkit target_mode records pre-switch state, blocks premature Keep, retains on Keep.
        proposed1 = device_delivery(client, monkeypatch, lg_g4_raw)
        started1 = client.post(
            "/api/write",
            json={
                **proposed1,
                "timeout_seconds": 30,
                "target_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            },
        )
        assert started1.status_code == 200
        body1 = started1.get_json()
        tid1 = body1["trial_id"]
        assert body1["mode_switch_pending"] is True
        assert body1["apply_verified"] is False
        assert apply_entered.wait(timeout=2.0)
        assert client.post("/api/trial", json={"trial_id": tid1, "decision": "keep"}).status_code == 409
        release_apply.set()

        settled1 = _poll_until(
            lambda: next(
                (
                    row for row in client.get("/api/trials").get_json()["trials"]
                    if row["trial_id"] == tid1 and row["mode_switch_pending"] is False
                ),
                None,
            ),
            timeout=2.0,
        )
        assert settled1 is not None
        assert settled1["mode_switch"]["applied"] is True
        assert settled1["signal_after"]["refresh_hz"] == 120.0
        assert settled1["signal_after"]["bpc"] == 10
        assert len(recorded_switches) == 1 and recorded_switches[0][0] == CONNECTOR

        kept1 = client.post("/api/trial", json={"trial_id": tid1, "decision": "keep"})
        assert kept1.status_code == 200
        assert kept1.get_json()["state"] == "kept"
        assert "mode_revert" not in order

        # (2) Late-Keep where helper already reverted returns reverted and reverts mode AFTER close.
        order.clear()
        apply_entered.clear()
        release_apply.set()
        session_cfg["decide_state"] = "reverted"
        proposed2 = device_delivery(client, monkeypatch, lg_g4_raw)
        started2 = client.post(
            "/api/write",
            json={
                **proposed2,
                "timeout_seconds": 30,
                "target_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            },
        )
        assert started2.status_code == 200
        tid2 = started2.get_json()["trial_id"]
        assert _poll_until(
            lambda: next(
                (
                    row for row in client.get("/api/trials").get_json()["trials"]
                    if row["trial_id"] == tid2 and row["mode_switch_pending"] is False
                ),
                None,
            ),
            timeout=2.0,
        ) is not None
        late_keep = client.post("/api/trial", json={"trial_id": tid2, "decision": "keep"})
        assert late_keep.status_code == 200
        assert late_keep.get_json()["state"] == "reverted"
        assert order.index("polkit_decide:keep") < order.index("polkit_close") < order.index("mode_revert")

        # (3) Trials.shutdown() while pending cancels, undoes Polkit session, and reverts mode switch.
        order.clear()
        session_cfg["decide_state"] = "kept"
        proposed3 = device_delivery(client, monkeypatch, lg_g4_raw)
        started3 = client.post(
            "/api/write",
            json={
                **proposed3,
                "timeout_seconds": 30,
                "target_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            },
        )
        assert started3.status_code == 200
        tid3 = started3.get_json()["trial_id"]
        assert _poll_until(
            lambda: next(
                (
                    row for row in client.get("/api/trials").get_json()["trials"]
                    if row["trial_id"] == tid3 and row["mode_switch_pending"] is False
                ),
                None,
            ),
            timeout=2.0,
        ) is not None
        app.extensions["edid_wizard_trials"].shutdown()
        assert order.index("polkit_decide:undo") < order.index("polkit_close") < order.index("mode_revert")
        assert app.extensions["edid_wizard_trials"]._trials[tid3]._state == "reverted"

        # (4) A2.10: Trials.shutdown() arriving during session.start() skips modeset & propagates rollback error.
        trials_mgr = _trials.Trials()
        start_entered = threading.Event()
        release_start = threading.Event()
        session_cfg["start_entered"] = start_entered
        session_cfg["start_block"] = release_start
        session_cfg["decide_error"] = PolkitHelperError(
            "Helper rollback failed",
            status_code=500,
            code="rollback_failed",
            payload={"rollback_failed": True},
        )
        before_apply_count = apply_count["n"]
        start_errors: list[BaseException] = []

        def _start_worker() -> None:
            try:
                trials_mgr.start(
                    "user-1",
                    [system.DisplayEdit(CONNECTOR, lg_g4_raw, lg_g4_raw)],
                    30,
                    authorize=lambda: None,
                    via_polkit=True,
                    target_mode=ModeTarget(width=3840, height=2160, refresh_hz=120.0),
                )
            except BaseException as exc:
                start_errors.append(exc)

        t_start = threading.Thread(target=_start_worker)
        t_start.start()
        assert start_entered.wait(timeout=2.0)

        shutdown_errors: list[BaseException] = []

        def _shutdown_worker() -> None:
            try:
                trials_mgr.shutdown()
            except BaseException as exc:
                shutdown_errors.append(exc)

        t_shutdown = threading.Thread(target=_shutdown_worker)
        t_shutdown.start()
        assert _poll_until(lambda: trials_mgr._closing, timeout=2.0)
        release_start.set()
        t_start.join(timeout=3.0)
        t_shutdown.join(timeout=3.0)

        assert apply_count["n"] == before_apply_count
        assert len(sessions_created) == 4
        assert len(start_errors) == 1
        assert isinstance(start_errors[0], PolkitHelperError)
        assert len(shutdown_errors) == 1
        assert isinstance(shutdown_errors[0], system.OverrideRollbackError)

    def test_merge_signal_readings_safe_and_apply_polkit_preserve_existing(
        self,
        monkeypatch: pytest.MonkeyPatch,
        lg_g4_raw: bytes,
    ) -> None:
        from edid_wizard.web import _trials

        # B1.2: merge_signal_readings_safe(root, local) keeps authoritative root fields over local guesses.
        root = SignalReading(
            connector=CONNECTOR,
            connected=True,
            enabled=True,
            width=3840,
            height=2160,
            refresh_hz=119.88,
            bpc=10,
            hdr_active=True,
            hdr_format="HDR10",
            link_rate="FRL5",
            dsc_active=False,
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
        )
        local = SignalReading(
            connector=CONNECTOR,
            connected=True,
            enabled=True,
            width=3840,
            height=2160,
            refresh_hz=120.0,
            bpc=8,
            hdr_active=False,
            hdr_format=None,
            scale=1.5,
            compositor="kde",
            sources=("sysfs", "compositor"),
        )
        merged = _trials.merge_signal_readings_safe(root, local)
        assert merged.refresh_hz == 119.88
        assert merged.bpc == 10
        assert merged.hdr_active is True
        assert merged.hdr_format == "HDR10"
        assert merged.scale == 1.5
        assert merged.compositor == "kde"
        assert merged.debugfs_enriched is True

        # Fallback path when _signal.merge_signal_readings is unavailable uses the same precedence.
        with monkeypatch.context() as mp:
            mp.setattr(_signal, "merge_signal_readings", None)
            merged_fb = _trials.merge_signal_readings_safe(root, local)
        assert merged_fb.refresh_hz == 119.88
        assert merged_fb.bpc == 10
        assert merged_fb.hdr_active is True
        assert merged_fb.hdr_format == "HDR10"
        assert merged_fb.scale == 1.5
        assert merged_fb.compositor == "kde"

        # A2.12: preserve_existing=True must NOT merge stale debugfs onto a changed mode.
        trial = _trials.Trial(
            "sess-1",
            [system.DisplayEdit(CONNECTOR, lg_g4_raw, lg_g4_raw)],
            30,
            via_polkit=True,
        )
        initial_after = _sample_reading(
            CONNECTOR,
            width=3840,
            height=2160,
            refresh_hz=60.0,
            bpc=10,
            dsc_active=False,
            debugfs_enriched=True,
        )
        trial._apply_polkit_signals(
            {
                CONNECTOR: {
                    "before": initial_after.to_dict(include_kernel_modes=False),
                    "after": initial_after.to_dict(include_kernel_modes=False),
                }
            },
        )
        assert trial._targets[0]["signal_after"] is not None
        assert trial._targets[0]["signal_after"]["bpc"] == 10

        # Mode unchanged + empty raw_signals: preserves root debugfs while updating local scale.
        local_same_mode = SignalReading(
            connector=CONNECTOR,
            connected=True,
            enabled=True,
            width=3840,
            height=2160,
            refresh_hz=60.0,
            scale=1.5,
            compositor="kde",
            sources=("sysfs", "compositor"),
        )
        trial._apply_polkit_signals({}, {CONNECTOR: local_same_mode}, preserve_existing=True)
        after_same = trial._targets[0]["signal_after"]
        assert after_same is not None
        assert after_same["bpc"] == 10
        assert after_same["debugfs_enriched"] is True
        assert after_same["scale"] == 1.5

        # Mode changed (60 Hz -> 120 Hz) + empty raw_signals: drops stale debugfs telemetry.
        local_changed_mode = SignalReading(
            connector=CONNECTOR,
            connected=True,
            enabled=True,
            width=3840,
            height=2160,
            refresh_hz=120.0,
            bpc=None,
            dsc_active=None,
            scale=1.5,
            compositor="kde",
            sources=("sysfs", "compositor"),
        )
        trial._apply_polkit_signals({}, {CONNECTOR: local_changed_mode}, preserve_existing=True)
        after_changed = trial._targets[0]["signal_after"]
        assert after_changed is not None
        assert after_changed["refresh_hz"] == 120.0
        assert after_changed["bpc"] is None
        assert after_changed["dsc_active"] is None
        assert after_changed["debugfs_enriched"] is False
        assert after_changed["debugfs_access_limited"] is True

    def test_via_polkit_api_trial_refresh_signal_lifecycle(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        lg_g4_raw: bytes,
    ) -> None:
        pytest.importorskip("flask")
        from edid_wizard.web.app import create_app

        def _deny_root(action: str) -> None:
            raise PermissionError("root required")

        monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
        monkeypatch.setattr(system, "require_root", _deny_root)
        _set_polkit(monkeypatch, True)

        local_state = {
            "reading": SignalReading(
                connector=CONNECTOR,
                connected=True,
                enabled=True,
                width=3840,
                height=2160,
                refresh_hz=60.0,
                bpc=8,
                scale=1.25,
                compositor="kde",
                sources=("sysfs", "compositor"),
            )
        }
        _patch_signal_api(monkeypatch, lambda conn, **kw: local_state["reading"])

        refresh_calls: list[float] = []
        refresh_responses: list[Any] = [
            {
                CONNECTOR: {
                    "after": _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=12).to_dict(include_kernel_modes=False),
                }
            },
            {},
            RuntimeError("transient refresh failure"),
        ]

        class _RefreshFakeSession:
            def __init__(self, **kw: Any) -> None:
                self.helper_exited = False
                self.refresh_supported = True
                self._refresh_disabled = False

            def set_exit_callback(self, cb: Callable[[], None] | None) -> None:
                pass

            def begin_decide(self) -> None:
                self._refresh_disabled = True
                self.refresh_supported = False

            def start(self, edits: list[dict[str, Any]], timeout_seconds: int, **kw: Any) -> dict[str, Any]:
                return {
                    "snapshots": [{
                        "connector": CONNECTOR,
                        "original_sha256": digest(lg_g4_raw),
                        "applied_sha256": digest(lg_g4_raw),
                        "backup_path": str(tmp_path / "pk_refresh.bin"),
                        "metadata_sha256": "b" * 64,
                    }],
                    "signals": {
                        CONNECTOR: {
                            "before": _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=10).to_dict(
                                include_kernel_modes=False
                            ),
                            "after": _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=10).to_dict(
                                include_kernel_modes=False
                            ),
                        }
                    },
                    "deadline_monotonic": time.monotonic() + float(timeout_seconds),
                }

            def refresh_signals(self, *, timeout: float = 5.0) -> dict[str, Any]:
                refresh_calls.append(timeout)
                item = refresh_responses.pop(0) if refresh_responses else {}
                if isinstance(item, BaseException):
                    raise item
                return item

            def decide(self, decision: str) -> dict[str, Any]:
                return {"state": "kept" if decision == "keep" else "reverted"}

            def close(self) -> None:
                pass

        monkeypatch.setattr(_polkit, "PolkitLiveTrialSession", _RefreshFakeSession)
        app = create_app()
        client = authenticated_client(app)
        proposed = device_delivery(client, monkeypatch, lg_g4_raw)

        started = client.post("/api/write", json={**proposed, "timeout_seconds": 30})
        assert started.status_code == 200
        start_body = started.get_json()
        tid = start_body["trial_id"]
        # Root bpc=10 beats local bpc=8 while local scale=1.25 is preserved.
        assert start_body["signal_after"]["bpc"] == 10
        assert start_body["signal_after"]["scale"] == 1.25

        trial = app.extensions["edid_wizard_trials"]._trials[tid]
        original_deadline = trial._deadline

        try:
            # 1. Successful root refresh updates bpc to 12 and keeps original deadline.
            r1 = client.post("/api/trial", json={"trial_id": tid, "decision": "refresh_signal"})
            assert r1.status_code == 200
            assert r1.get_json()["signal_after"]["bpc"] == 12
            assert trial._deadline == original_deadline
            assert len(refresh_calls) == 1

            # 2. Empty {} reply with unchanged local mode preserves existing bpc=12.
            r2 = client.post("/api/trial", json={"trial_id": tid, "decision": "refresh_signal"})
            assert r2.status_code == 200
            assert r2.get_json()["signal_after"]["bpc"] == 12
            assert len(refresh_calls) == 2

            # 3. Exception from refresh_signals is tolerated cleanly and preserves existing bpc=12.
            r3 = client.post("/api/trial", json={"trial_id": tid, "decision": "refresh_signal"})
            assert r3.status_code == 200
            assert r3.get_json()["signal_after"]["bpc"] == 12
            assert len(refresh_calls) == 3

            # 4. Remaining < 2.5s skips helper refresh; changed local mode must not keep stale bpc=12.
            trial._deadline = time.monotonic() + 1.0
            local_state["reading"] = SignalReading(
                connector=CONNECTOR,
                connected=True,
                enabled=True,
                width=3840,
                height=2160,
                refresh_hz=120.0,
                bpc=None,
                scale=1.25,
                compositor="kde",
                sources=("sysfs", "compositor"),
            )
            r4 = client.post("/api/trial", json={"trial_id": tid, "decision": "refresh_signal"})
            assert r4.status_code == 200
            assert len(refresh_calls) == 3
            assert r4.get_json()["signal_after"]["refresh_hz"] == 120.0
            assert r4.get_json()["signal_after"]["bpc"] is None
            assert r4.get_json()["signal_after"]["debugfs_enriched"] is False
            trial._deadline = original_deadline
        finally:
            done = client.post("/api/trial", json={"trial_id": tid, "decision": "keep"})
            assert done.status_code == 200
            assert done.get_json()["state"] == "kept"

        # 5. Post-completion HTTP refresh_signal is a safe no-op.
        after_done = client.post("/api/trial", json={"trial_id": tid, "decision": "refresh_signal"})
        assert after_done.status_code == 200
        assert after_done.get_json()["state"] == "kept"
        assert len(refresh_calls) == 3

    @pytest.mark.skipif(os.name != "posix", reason="Requires POSIX pipes and select")
    def test_posix_polkit_session_pipes_record_refresh_timeout_and_errors(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        edit = {"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": display_variant(2).hex()}

        def _read_fd_line(fd: int, timeout: float = 3.0) -> bytes | None:
            buf = bytearray()
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                ready, _, _ = select.select([fd], [], [], max(0.01, end - time.monotonic()))
                if not ready:
                    return None
                chunk = os.read(fd, 1)
                if not chunk:
                    return bytes(buf) if buf else None
                if chunk == b"\n":
                    return bytes(buf)
                buf.extend(chunk)
            return None

        def _make_pipe_proc() -> tuple[Any, int, int]:
            in_r, in_w = os.pipe()
            out_r, out_w = os.pipe()
            stdin_f = os.fdopen(in_w, "wb", buffering=0)
            stdout_f = os.fdopen(out_r, "rb", buffering=0)

            class _PipeProc:
                def __init__(self) -> None:
                    self.stdin = stdin_f
                    self.stdout = stdout_f
                    self.stderr = io.BytesIO(b"")
                    self._rc = 0

                def poll(self) -> int | None:
                    return self._rc if self.stdin.closed else None

                def wait(self, timeout: float | None = None) -> int:
                    return self._rc

                def terminate(self) -> None:
                    pass

                def kill(self) -> None:
                    pass

            return _PipeProc(), in_r, out_w

        # (1) Real POSIX pipes: chunked pending read, record_mode_switch, refresh_signals, timeout -> decide.
        proc1, in_r1, out_w1 = _make_pipe_proc()
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc1)

        def _responder1() -> None:
            try:
                assert _read_fd_line(in_r1) is not None
                pending_bytes = (
                    json.dumps({"ok": True, "event": "pending", "data": {"snapshots": [], "signals": {}}}) + "\n"
                ).encode("utf-8")
                os.write(out_w1, pending_bytes[:17])
                time.sleep(0.01)
                os.write(out_w1, pending_bytes[17:])

                refresh_idx = 0
                while True:
                    raw = _read_fd_line(in_r1, timeout=4.0)
                    if not raw:
                        break
                    msg = json.loads(raw.decode("utf-8"))
                    cmd = msg.get("command")
                    if cmd == "record_mode_switch":
                        os.write(out_w1, b'{"ok":true,"event":"mode_switch_recorded"}\n')
                    elif cmd == "refresh_signal":
                        refresh_idx += 1
                        if refresh_idx == 1:
                            reply = {
                                "ok": True,
                                "event": "signal",
                                "data": {"req_id": msg.get("req_id"), "signals": {PORT: {"after": {"bpc": 10}}}},
                            }
                            os.write(out_w1, (json.dumps(reply) + "\n").encode("utf-8"))
                        # 2nd refresh intentionally withholds reply to trigger refresh timeout.
                    elif cmd == "undo":
                        os.write(out_w1, b'{"ok":true,"event":"finished","data":{"state":"reverted"}}\n')
                        break
            finally:
                for fd in (in_r1, out_w1):
                    with suppress(OSError):
                        os.close(fd)

        t1 = threading.Thread(target=_responder1)
        t1.start()
        try:
            with PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess:
                sess.start([edit], 20)
                rec = ModeSwitchResult(
                    applied=True,
                    compositor="sway",
                    previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
                    compositor_output="HDMI-A-1",
                ).to_watchdog_dict(PORT)
                assert sess.record_mode_switch(PORT, rec, timeout=2.0) is True
                refreshed = sess.refresh_signals(timeout=2.0)
                assert refreshed[PORT]["after"]["bpc"] == 10
                # Timeout returns {} without permanently disabling refresh or breaking decide().
                assert sess.refresh_signals(timeout=0.15) == {}
                assert sess.refresh_supported is True
                assert sess.decide("undo") == {"state": "reverted"}
        finally:
            t1.join(timeout=3.0)

        def _make_popen(proc: Any) -> Callable[..., Any]:
            def _popen(*args: Any, **kwargs: Any) -> Any:
                return proc

            return _popen

        # (2) ok: False, malformed JSON, and early EOF during refresh_signals all fire exit callback & hand off.
        for reply_bytes, expect_code in (
            (b'{"ok":false,"event":"error","status_code":500,"code":"helper_err","error":"boom"}\n', "helper_err"),
            (b"not-valid-json\n", "polkit_protocol_error"),
            (b"", "polkit_helper_failed"),
        ):
            proc_e, in_re, out_we = _make_pipe_proc()
            monkeypatch.setattr(subprocess, "Popen", _make_popen(proc_e))
            exited_cb = threading.Event()

            def _responder_err(r_fd: int = in_re, w_fd: int = out_we, payload: bytes = reply_bytes) -> None:
                try:
                    assert _read_fd_line(r_fd) is not None
                    os.write(w_fd, b'{"ok":true,"event":"pending","data":{"snapshots":[],"signals":{}}}\n')
                    assert _read_fd_line(r_fd) is not None
                    if payload:
                        os.write(w_fd, payload)
                finally:
                    for fd in (r_fd, w_fd):
                        with suppress(OSError):
                            os.close(fd)

            te = threading.Thread(target=_responder_err)
            te.start()
            try:
                with PolkitLiveTrialSession(
                    helper_path="/h",
                    pkexec_path="/p",
                    on_helper_exit=exited_cb.set,
                ) as sess_e:
                    sess_e.start([edit], 20)
                    assert sess_e.refresh_signals(timeout=2.0) == {}
                    assert sess_e.helper_exited is True
                    assert exited_cb.is_set()
                    with pytest.raises(PolkitHelperError) as exc_info:
                        sess_e.decide("undo")
                    assert exc_info.value.code == expect_code
            finally:
                te.join(timeout=3.0)

    @pytest.mark.skipif(os.name != "posix", reason="Requires POSIX pipes and select")
    def test_posix_polkit_session_concurrent_refresh_close_and_undo_preemption(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        edit = {"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": display_variant(2).hex()}

        def _read_fd_line(fd: int, timeout: float = 3.0) -> bytes | None:
            buf = bytearray()
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                ready, _, _ = select.select([fd], [], [], max(0.01, end - time.monotonic()))
                if not ready:
                    return None
                chunk = os.read(fd, 1)
                if not chunk:
                    return bytes(buf) if buf else None
                if chunk == b"\n":
                    return bytes(buf)
                buf.extend(chunk)
            return None

        def _make_pipe_proc() -> tuple[Any, int, int]:
            in_r, in_w = os.pipe()
            out_r, out_w = os.pipe()
            stdin_f = os.fdopen(in_w, "wb", buffering=0)
            stdout_f = os.fdopen(out_r, "rb", buffering=0)

            class _PipeProc:
                def __init__(self) -> None:
                    self.stdin = stdin_f
                    self.stdout = stdout_f
                    self.stderr = io.BytesIO(b"")

                def poll(self) -> int | None:
                    return 0 if self.stdin.closed else None

                def wait(self, timeout: float | None = None) -> int:
                    return 0

                def terminate(self) -> None:
                    pass

                def kill(self) -> None:
                    pass

            return _PipeProc(), in_r, out_w

        # (1) Barrier-synchronized concurrent refresh_signals() + close() while refresh is blocked in select().
        proc_c, in_rc, out_wc = _make_pipe_proc()
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc_c)
        refresh_seen = threading.Event()
        stop_resp = threading.Event()

        def _resp_close() -> None:
            try:
                assert _read_fd_line(in_rc) is not None
                os.write(out_wc, b'{"ok":true,"event":"pending","data":{"snapshots":[],"signals":{}}}\n')
                raw = _read_fd_line(in_rc, timeout=3.0)
                if raw:
                    refresh_seen.set()
                stop_resp.wait(timeout=3.0)
            finally:
                for fd in (in_rc, out_wc):
                    with suppress(OSError):
                        os.close(fd)

        tc = threading.Thread(target=_resp_close)
        tc.start()
        try:
            sess_c = PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p")
            sess_c.start([edit], 20)
            barrier = threading.Barrier(2)
            refresh_out: list[dict[str, Any]] = []
            refresh_errs: list[BaseException] = []

            def _blocked_refresh() -> None:
                try:
                    barrier.wait(timeout=2.0)
                    refresh_out.append(sess_c.refresh_signals(timeout=10.0))
                except BaseException as exc:
                    refresh_errs.append(exc)

            t_ref = threading.Thread(target=_blocked_refresh)
            t_ref.start()
            barrier.wait(timeout=2.0)
            assert refresh_seen.wait(timeout=2.0)
            t0 = time.monotonic()
            sess_c.close()
            t_ref.join(timeout=2.0)
            assert time.monotonic() - t0 < 1.0
            assert not refresh_errs
            assert refresh_out == [{}]
        finally:
            stop_resp.set()
            tc.join(timeout=3.0)

        # (2) decide("undo") preempts a blocked 10s refresh_signals() in < 0.5 s via the wakeup pipe.
        proc_u, in_ru, out_wu = _make_pipe_proc()
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc_u)
        refresh_arrived = threading.Event()

        def _resp_undo() -> None:
            try:
                assert _read_fd_line(in_ru) is not None
                os.write(out_wu, b'{"ok":true,"event":"pending","data":{"snapshots":[],"signals":{}}}\n')
                while True:
                    raw = _read_fd_line(in_ru, timeout=3.0)
                    if not raw:
                        break
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("command") == "refresh_signal":
                        # Deliberately withhold signal reply so refresh_signals stays blocked in select().
                        refresh_arrived.set()
                    elif msg.get("command") == "undo":
                        os.write(out_wu, b'{"ok":true,"event":"finished","data":{"state":"reverted"}}\n')
                        break
            finally:
                for fd in (in_ru, out_wu):
                    with suppress(OSError):
                        os.close(fd)

        tu = threading.Thread(target=_resp_undo)
        tu.start()
        try:
            with PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess_u:
                sess_u.start([edit], 20)
                ref_results: list[dict[str, Any]] = []
                ref_errors: list[BaseException] = []

                def _slow_refresh() -> None:
                    try:
                        ref_results.append(sess_u.refresh_signals(timeout=10.0))
                    except BaseException as exc:
                        ref_errors.append(exc)

                t_slow = threading.Thread(target=_slow_refresh)
                t_slow.start()
                assert refresh_arrived.wait(timeout=2.0)

                t0 = time.monotonic()
                outcome = sess_u.decide("undo")
                elapsed = time.monotonic() - t0
                t_slow.join(timeout=2.0)
                assert outcome == {"state": "reverted"}
                assert elapsed < 0.5
                assert not ref_errors
                assert ref_results == [{}]
        finally:
            tu.join(timeout=3.0)

        # (3) Barrier-synchronized 3-thread refresh_signals(): exactly 1 runs I/O, 2 return {} without error.
        proc_m, in_rm, out_wm = _make_pipe_proc()
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc_m)

        def _resp_multi() -> None:
            try:
                assert _read_fd_line(in_rm) is not None
                os.write(out_wm, b'{"ok":true,"event":"pending","data":{"snapshots":[],"signals":{}}}\n')
                while True:
                    raw = _read_fd_line(in_rm, timeout=3.0)
                    if not raw:
                        break
                    msg = json.loads(raw.decode("utf-8"))
                    if msg.get("command") == "refresh_signal":
                        time.sleep(0.08)
                        reply = {
                            "ok": True,
                            "event": "signal",
                            "data": {"req_id": msg.get("req_id"), "signals": {PORT: {"after": {"bpc": 12}}}},
                        }
                        os.write(out_wm, (json.dumps(reply) + "\n").encode("utf-8"))
                    elif msg.get("command") == "keep":
                        os.write(out_wm, b'{"ok":true,"event":"finished","data":{"state":"kept"}}\n')
                        break
            finally:
                for fd in (in_rm, out_wm):
                    with suppress(OSError):
                        os.close(fd)

        tm = threading.Thread(target=_resp_multi)
        tm.start()
        try:
            with PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess_m:
                sess_m.start([edit], 20)
                bar = threading.Barrier(3)
                out_list: list[dict[str, Any]] = []
                err_list: list[BaseException] = []

                def _contend() -> None:
                    try:
                        bar.wait(timeout=2.0)
                        out_list.append(sess_m.refresh_signals(timeout=2.0))
                    except BaseException as exc:
                        err_list.append(exc)

                workers = [threading.Thread(target=_contend) for _ in range(3)]
                for w in workers:
                    w.start()
                for w in workers:
                    w.join(timeout=3.0)
                assert not err_list
                assert len(out_list) == 3
                assert sum(1 for item in out_list if PORT in item) == 1
                assert sum(1 for item in out_list if item == {}) == 2
                assert sess_m.decide("keep") == {"state": "kept"}
        finally:
            tm.join(timeout=3.0)

    @pytest.mark.skipif(os.name != "posix", reason="Requires POSIX pipes and select")
    def test_posix_polkit_helper_wait_and_handle_live_session(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(_polkit_helper, "_REFRESH_COOLDOWN_SECONDS", 0.0)

        # (1) Slow on_refresh_signal does NOT block undo in POSIX _wait_for_trial_decision.
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        started_cb = threading.Event()
        release_cb = threading.Event()
        decision_box: list[str] = []

        def _slow_cb(stop_at: float, should_stop: Callable[[], bool]) -> dict[str, Any]:
            started_cb.set()
            release_cb.wait(timeout=3.0)
            return {PORT: {"after": {"bpc": 10}}}

        def _run_wait() -> None:
            with (
                os.fdopen(in_r, "r", encoding="utf-8") as sin,
                os.fdopen(out_w, "w", encoding="utf-8", buffering=1) as sout,
            ):
                decision_box.append(
                    _polkit_helper._wait_for_trial_decision(
                        sin,
                        timeout_seconds=10,
                        on_refresh_signal=_slow_cb,
                        stdout_stream=sout,
                    )
                )

        tw = threading.Thread(target=_run_wait)
        tw.start()
        try:
            os.write(in_w, b'{"command":"refresh_signal","req_id":1}\n')
            assert started_cb.wait(timeout=2.0)
            t0 = time.monotonic()
            os.write(in_w, b'{"command":"undo"}\n')
            tw.join(timeout=2.0)
            assert time.monotonic() - t0 < 0.5
            assert decision_box == ["undo"]
        finally:
            release_cb.set()
            for fd in (in_w, out_r):
                with suppress(OSError):
                    os.close(fd)
            tw.join(timeout=2.0)

        # (2) min_rem cutoff skips callback and returns {}; callback exception returns {} & keeps session alive.
        in_r2, in_w2 = os.pipe()
        out_r2, out_w2 = os.pipe()
        cb_calls = {"n": 0}

        def _failing_cb(stop_at: float, should_stop: Callable[[], bool]) -> dict[str, Any]:
            cb_calls["n"] += 1
            raise RuntimeError("debugfs read error")

        dec2: list[str] = []

        def _run_wait2() -> None:
            with (
                os.fdopen(in_r2, "r", encoding="utf-8") as sin,
                os.fdopen(out_w2, "w", encoding="utf-8", buffering=1) as sout,
            ):
                dec2.append(
                    _polkit_helper._wait_for_trial_decision(
                        sin,
                        timeout_seconds=10,
                        on_refresh_signal=_failing_cb,
                        stdout_stream=sout,
                    )
                )

        tw2 = threading.Thread(target=_run_wait2)
        tw2.start()
        try:
            os.write(in_w2, b'{"command":"refresh_signal","req_id":2}\n')
            with os.fdopen(out_r2, "r", encoding="utf-8") as out_reader:
                line = out_reader.readline()
                ev = json.loads(line)
                assert ev["ok"] is True and ev["event"] == "signal"
                assert ev["data"]["req_id"] == 2
                assert ev["data"]["signals"] == {}
                assert cb_calls["n"] == 1
                os.write(in_w2, b'{"command":"keep"}\n')
            tw2.join(timeout=2.0)
            assert dec2 == ["keep"]
        finally:
            with suppress(OSError):
                os.close(in_w2)
            tw2.join(timeout=2.0)

        # min_rem cutoff (remaining <= 1.0s for timeout_seconds=10) refuses callback without error.
        in_r3, in_w3 = os.pipe()
        out_r3, out_w3 = os.pipe()
        min_rem_calls = {"n": 0}
        dec3: list[str] = []

        def _never_called(stop_at: float, should_stop: Callable[[], bool]) -> dict[str, Any]:
            min_rem_calls["n"] += 1
            return {PORT: {"after": {"bpc": 10}}}

        def _run_wait3() -> None:
            with (
                os.fdopen(in_r3, "r", encoding="utf-8") as sin,
                os.fdopen(out_w3, "w", encoding="utf-8", buffering=1) as sout,
            ):
                dec3.append(
                    _polkit_helper._wait_for_trial_decision(
                        sin,
                        timeout_seconds=10,
                        emitted_monotonic=time.monotonic() - 9.15,
                        on_refresh_signal=_never_called,
                        stdout_stream=sout,
                    )
                )

        tw3 = threading.Thread(target=_run_wait3)
        tw3.start()
        try:
            os.write(in_w3, b'{"command":"refresh_signal","req_id":3}\n')
            with os.fdopen(out_r3, "r", encoding="utf-8") as out_reader3:
                ev3 = json.loads(out_reader3.readline())
                assert ev3["event"] == "signal" and ev3["data"]["signals"] == {}
                os.write(in_w3, b'{"command":"keep"}\n')
            tw3.join(timeout=2.0)
            assert min_rem_calls["n"] == 0
            assert dec3 == ["keep"]
        finally:
            with suppress(OSError):
                os.close(in_w3)
            tw3.join(timeout=2.0)

        # Broken stdout during refresh_signal reply causes _wait_for_trial_decision to revert ("undo").
        in_r_b, in_w_b = os.pipe()
        out_r_b, out_w_b = os.pipe()
        os.close(out_r_b)
        dec_broken: list[str] = []

        def _run_wait_broken() -> None:
            with (
                os.fdopen(in_r_b, "r", encoding="utf-8") as sin,
                os.fdopen(out_w_b, "w", encoding="utf-8", buffering=1) as sout,
            ):
                dec_broken.append(
                    _polkit_helper._wait_for_trial_decision(
                        sin,
                        timeout_seconds=10,
                        on_refresh_signal=lambda stop_at, should_stop: {PORT: {"after": {"bpc": 10}}},
                        stdout_stream=sout,
                    )
                )

        tb = threading.Thread(target=_run_wait_broken)
        tb.start()
        try:
            os.write(in_w_b, b'{"command":"refresh_signal","req_id":4}\n')
            tb.join(timeout=2.0)
            assert dec_broken == ["undo"]
        finally:
            with suppress(OSError):
                os.close(in_w_b)
            tb.join(timeout=2.0)

        # (3) handle_live_session over POSIX pipes omits "before" and "kernel_modes" from refresh_signal replies.
        snapshot = system.OverrideSnapshot(
            connector=PORT,
            original=DISPLAY,
            previous=None,
            backup_path=tmp_path / "helper_live.bin",
            applied=DISPLAY,
            activate=True,
        )

        @contextmanager
        def _fake_enter(*args: Any, **kwargs: Any):
            yield [snapshot], lambda: None

        monkeypatch.setattr(_polkit_helper, "_enter_live_trial", _fake_enter)
        monkeypatch.setattr(system, "validate_connector_candidate", lambda *a, **kw: None)
        monkeypatch.setattr(persist, "record_live_trial_witness", lambda *a, **kw: None)
        monkeypatch.setattr(
            _polkit_helper,
            "_safe_read_live_signal",
            lambda conn: _sample_reading(conn, bpc=10, kernel_modes=("3840x2160", "1920x1080")),
        )

        in_r4, in_w4 = os.pipe()
        out_r4, out_w4 = os.pipe()
        rc_box: list[int] = []
        payload = {
            "edits": [{"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": DISPLAY.hex()}],
            "timeout_seconds": 10,
        }

        def _run_session() -> None:
            with (
                os.fdopen(in_r4, "r", encoding="utf-8") as sin,
                os.fdopen(out_w4, "w", encoding="utf-8", buffering=1) as sout,
            ):
                rc_box.append(
                    _polkit_helper.handle_live_session(
                        "write_trial",
                        payload,
                        stdin_stream=sin,
                        stdout_stream=sout,
                    )
                )

        ts = threading.Thread(target=_run_session)
        ts.start()
        try:
            with os.fdopen(out_r4, "r", encoding="utf-8") as out_reader4:
                pending_ev = json.loads(out_reader4.readline())
                assert pending_ev["ok"] is True and pending_ev["event"] == "pending"
                p_sig = pending_ev["data"]["signals"][PORT]
                assert "before" in p_sig and "after" in p_sig
                assert "kernel_modes" not in p_sig["before"]
                assert "kernel_modes" not in p_sig["after"]

                os.write(in_w4, b'{"command":"refresh_signal","req_id":7}\n')
                sig_ev = json.loads(out_reader4.readline())
                assert sig_ev["ok"] is True and sig_ev["event"] == "signal"
                assert sig_ev["data"]["req_id"] == 7
                ref_sig = sig_ev["data"]["signals"][PORT]
                assert "before" not in ref_sig
                assert "after" in ref_sig
                assert "kernel_modes" not in ref_sig["after"]

                os.write(in_w4, b'{"command":"keep"}\n')
                fin_ev = json.loads(out_reader4.readline())
                assert fin_ev["ok"] is True and fin_ev["event"] == "finished"
                assert fin_ev["data"]["state"] == "kept"
            ts.join(timeout=3.0)
            assert rc_box == [0]
        finally:
            with suppress(OSError):
                os.close(in_w4)
            ts.join(timeout=2.0)

    def test_modeset_x11_alias_revert_and_post_clear_hook_on_clean_failure(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Finding 2: X11 revert_compositor_mode resolves alias via xrandr --query when compositor_output is omitted.
        calls: list[list[str]] = []
        xrandr_query = "Screen 0:\nHDMI-1 connected primary 3840x2160+0+0\n   3840x2160 60.00*+\n"

        def fake_runner(cmd: list[str], _t: float) -> subprocess.CompletedProcess[str]:
            calls.append(list(cmd))
            if cmd == ["xrandr", "--query"]:
                return subprocess.CompletedProcess(cmd, 0, xrandr_query, "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        ok = _modeset.revert_compositor_mode(
            CONNECTOR,
            ModeSwitchResult(
                applied=True,
                compositor="x11",
                previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
            ),
            runner=fake_runner,
            which=lambda n: f"/usr/bin/{n}" if n == "xrandr" else None,
        )
        assert ok is True
        assert ["xrandr", "--output", "HDMI-1", "--mode", "3840x2160", "--rate", "60.00"] in calls

        # Finding 3 Half B: post_clear_hook runs on non-timeout failure, NOT on timeout.
        recorded: list[dict[str, Any]] = []
        cleared: list[str] = []

        def failing_runner(cmd: list[str], _t: float) -> subprocess.CompletedProcess[str]:
            if cmd == ["xrandr", "--query"]:
                return subprocess.CompletedProcess(cmd, 0, xrandr_query, "")
            return subprocess.CompletedProcess(cmd, 1, "", "xrandr: cannot find mode")

        monkeypatch.setattr(_modeset, "_suffix_ambiguous_across_cards", lambda _c, _d: False)
        failed = _modeset.apply_compositor_mode(
            CONNECTOR,
            ModeTarget(width=3840, height=2160, refresh_hz=120.0),
            runner=failing_runner,
            which=lambda n: f"/usr/bin/{n}" if n == "xrandr" else None,
            pre_record_hook=lambda entry: recorded.append(entry),
            post_clear_hook=lambda: cleared.append(CONNECTOR),
        )
        assert failed.applied is False and failed.uncertain is False
        assert len(recorded) == 1 and cleared == [CONNECTOR]

        recorded.clear()
        cleared.clear()

        def timeout_runner(cmd: list[str], _t: float) -> subprocess.CompletedProcess[str]:
            if cmd == ["xrandr", "--query"]:
                return subprocess.CompletedProcess(cmd, 0, xrandr_query, "")
            raise subprocess.TimeoutExpired(cmd, 1.0)

        timed_out = _modeset.apply_compositor_mode(
            CONNECTOR,
            ModeTarget(width=3840, height=2160, refresh_hz=120.0),
            runner=timeout_runner,
            which=lambda n: f"/usr/bin/{n}" if n == "xrandr" else None,
            pre_record_hook=lambda entry: recorded.append(entry),
            post_clear_hook=lambda: cleared.append(CONNECTOR),
        )
        assert timed_out.applied is False and timed_out.uncertain is True
        assert len(recorded) == 1 and cleared == []

    def test_force_rgb_444_validates_cta_displayid_flags_and_enable_basic_audio_multi_cta(self) -> None:
        # Finding 4: CTA-embedded DisplayID Type X (0x2A) with CTA-reserved flag 0x20 (8-byte slot) fails closed.
        bad_cta_type10 = encode_cta(7, bytes([0x2A, 0x20, 0x82, 0xFF, 0x0E, 0x6F, 0x08, 0x3B, 0x00, 0x00]))
        edid_bad_cta = _build_edid_14(_cta_ext(_VDB_1080P_4K60_REC, bad_cta_type10))
        with pytest.raises(ValueError, match="Unsupported DisplayID Type X timing"):
            force_rgb_444(edid_bad_cta, strip_y420=True)

        # Bonus: enable_basic_audio mirrors Basic Audio across all physical CTA rev >= 2 blocks.
        from edid_wizard.modifier._cta_records import enable_basic_audio

        cta1 = _cta_ext(_VDB_1080P_4K60_REC, flags=0x00)
        cta2 = _cta_ext(_HDMI_VSDB_Y444, flags=0x00)
        two_cta = _build_edid_14(cta1, cta2)
        updated = enable_basic_audio(two_cta)
        assert all(ext.raw[3] & 0x40 for ext in updated.extensions if ext.tag == 2)
