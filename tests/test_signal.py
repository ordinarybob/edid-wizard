"""Unit and CLI tests for live negotiated display signal inspection and diffing."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from edid_wizard import _cli_linux, _signal, cli
from edid_wizard._signal import (
    diff_signals,
    format_signal_summary,
    format_signal_table,
    merge_signal_readings,
    parse_amdgpu_debugfs,
    parse_drm_atomic_state,
    parse_gdctl_output,
    parse_hyprctl_monitors,
    parse_i915_display_info,
    parse_kscreen_output,
    parse_sway_outputs,
    parse_xrandr_output,
    read_all_live_signals,
    read_live_signal,
)
from edid_wizard._signal_contract import SignalChange, SignalDiff, SignalReading

# ---------------------------------------------------------------------------
# Realistic compositor and debugfs fixtures
# ---------------------------------------------------------------------------

GDCTL_FIXTURE = """\
Monitors:
├──Monitor DP-1 (Dell U2723QE)
│  ├──Current mode
│  │   └──3840x2160@120.000+vrr
│  ├──Color mode: bt2100
│  ├──Max bpc: 10
│  └──Preferences:
│      └──Scale: 1.5
└──Monitor HDMI-1 (LG OLED TV)
   ├──Current mode: 1920x1080@60.00
   ├──HDR: off
   └──Variable refresh rate: disabled

Logical monitors:
├──Logical monitor [2560x1440+0+0], scale = 1.5, transform = normal
│   └──DP-1
└──Logical monitor [1920x1080+2560+0], scale = 1.25, transform = normal
    └──HDMI-1
"""

GDCTL_IS_CURRENT_FIXTURE = """\
Monitors:
└──Monitor DP-2 (Studio Display)
   ├──2560x1440@144.000
   │  └──is-current => true
   └──Color mode: hlg
"""

KSCREEN_FIXTURE = """\
\x1b[01;32mOutput: 1 DP-1\x1b[0;0m
    enabled
    connected
    priority 1
    DisplayPort
    Modes:  1:3840x2160@144*!  2:3840x2160@120  3:1920x1080@60
    Geometry: 0,0 2560x1440
    Scale: 1.5
    Rotation: 1
    Vrr: Automatic
    RgbRange: Full
    HDR: enabled
    Color resolution: automatic (10)
Output: 2 HDMI-A-1
    disabled
    disconnected
    Modes:  1:1920x1080@60!
    Scale: 1
    Vrr: Never
    HDR: disabled
    Color resolution: 8
Output: 3 DP-2
    enabled
    connected
    Modes:  1:2560x1440@120*!
    Vrr: incapable
    HDR: unsupported
"""

SWAY_FIXTURE = json.dumps([
    {
        "name": "DP-1",
        "active": True,
        "dpms": True,
        "scale": 1.25,
        "adaptive_sync_status": "enabled",
        "hdr": True,
        "current_mode": {"width": 2560, "height": 1440, "refresh": 165003},
    },
    {
        "name": "HDMI-A-1",
        "active": False,
        "power": False,
        "scale": 1.0,
        "adaptive_sync_status": "disabled",
        "current_mode": {"width": 1920, "height": 1080, "refresh": 59940},
    },
])

HYPRCTL_FIXTURE = json.dumps([
    {
        "name": "DP-1",
        "width": 3840,
        "height": 2160,
        "refreshRate": 143.998,
        "scale": 1.5,
        "disabled": False,
        "dpmsStatus": True,
        "vrr": True,
        "colorManagementPreset": "hdr",
        "currentFormat": "XRGB2101010",
    },
    {
        "name": "HDMI-A-1",
        "width": 1920,
        "height": 1080,
        "refreshRate": 60.0,
        "scale": 1.0,
        "disabled": True,
        "dpmsStatus": False,
        "vrr": False,
        "colorManagementPreset": "srgb",
        "currentFormat": "XRGB8888",
    },
    {
        "name": "DP-2",
        "width": 2560,
        "height": 1440,
        "refreshRate": 120.0,
        "scale": 1.0,
        "disabled": False,
        "dpmsStatus": True,
        "vrr": False,
        "currentFormat": "XBGR16161616F",
    },
])

XRANDR_VERBOSE_FIXTURE = """\
Screen 0: minimum 320 x 200, current 3840 x 2160, maximum 16384 x 16384
HDMI-1 connected primary 3840x2160+0+0 (0x45) normal (normal left inverted right x axis y axis)
\tIdentifier: 0x42
\tCRTC:       0
\tmax bpc: 10
\tColorspace: BT2020_RGB
\tvrr_capable: 1
\tlink-status: Good
\tHDR_OUTPUT_METADATA:
\t\t00000000 02000000 00000000 00000000
\t\t00000000 00000000
  3840x2160 (0x45) 594.000MHz +HSync +VSync *current +preferred
        h: width  3840 start 4016 end 4104 total 4400 skew    0 clock 135.00KHz
        v: height 2160 start 2168 end 2178 total 2250           clock  59.94Hz
  1920x1080 (0x46) 148.500MHz +HSync +VSync
        h: width  1920 start 2008 end 2052 total 2200 skew    0 clock  67.50KHz
        v: height 1080 start 1084 end 1089 total 1125           clock  60.00Hz
DP-1 disconnected (normal left inverted right x axis y axis)
"""

XRANDR_COMPACT_FIXTURE = """\
Screen 0: minimum 320 x 200, current 2560 x 1440, maximum 16384 x 16384
DP-1 connected primary 2560x1440+0+0
   2560x1440    144.00*+  120.00    60.00
   1920x1080     60.00
"""

DRM_ATOMIC_STATE_FIXTURE = """\
crtc[51]: pipe A
\tenable=1
\tactive=1
\tvrr_enabled=1
\tmode: "3840x2160": 120 1188000 3840 4016 4104 4400 2160 2168 2178 2250 0x48 0x5
crtc[72]: pipe B
\tenable=1
\tactive=1
\tvrr_enabled=0
\tmode: "1920x1080": 60 148500 1920 2008 2052 2200 1080 1084 1089 1125 0x48 0x5
connector[88]: HDMI-A-1
\tcrtc=pipe A
\tmax_requested_bpc=10
\tcolorspace=BT2020_RGB
\tvrr_capable=1
\thdr_output_metadata:
\t\tmetadata_type=0
\t\teotf=2 (SMPTE ST 2084)
connector[95]: DP-1
\tcrtc=(null)
connector[101]: DP-2
\tcrtc=pipe B
\tmax_requested_bpc=8
\thdr_output_metadata=(null)
"""

I915_DISPLAY_INFO_FIXTURE = """\
CRTC info
---------
[CRTC:51:pipe A]:
\tuapi: enable=yes, active=yes, mode="3840x2160": 120 1188000 3840 4016 4104 4400 2160 2168 2178 2250 0x48 0x5
\t[CONNECTOR:88:HDMI-A-1]
\tpipe bpp: 30, output format: YCBCR420
\tlink rate: 810000, lane count: 4
\tdsc: enabled=yes
\tvrr: capable: yes, enable: yes
[CRTC:72:pipe B]:
\tuapi: enable=yes, active=yes, mode="2560x1440": 60 241500 2560 2608 2640 2720 1440 1443 1448 1481 0x48 0x9
\t[CONNECTOR:95:DP-1]
\tpipe bpp: 24, output format: RGB
\tlink rate: 540000, lane count: 4
\tdsc: enabled=no
\tvrr: capable: no, enable: no

Connector info
--------------
connector 88: type HDMI-A-1, status: connected
connector 95: type DP-1, status: connected
"""


def _make_sysfs_connector(
    drm_root: Path,
    connector: str,
    *,
    status: str = "connected",
    enabled: str = "enabled",
    dpms: str = "On",
    link_status: str | None = "Good",
    modes: str | None = "3840x2160\n1920x1080\n",
    driver: str | None = None,
) -> Path:
    conn_dir = drm_root / connector
    conn_dir.mkdir(parents=True, exist_ok=True)
    (conn_dir / "status").write_text(status + "\n", encoding="utf-8")
    (conn_dir / "enabled").write_text(enabled + "\n", encoding="utf-8")
    (conn_dir / "dpms").write_text(dpms + "\n", encoding="utf-8")
    if link_status is not None:
        (conn_dir / "link_status").write_text(link_status + "\n", encoding="utf-8")
    if modes is not None:
        (conn_dir / "modes").write_text(modes, encoding="utf-8")
    if driver is not None:
        card = connector.split("-", 1)[0]
        dev_dir = drm_root / card / "device"
        dev_dir.mkdir(parents=True, exist_ok=True)
        driver_link = dev_dir / "driver"
        if driver_link.is_symlink() or driver_link.exists():
            driver_link.unlink()
        driver_link.symlink_to(Path("../../../bus/pci/drivers") / driver)
    return conn_dir


# ---------------------------------------------------------------------------
# Contract serialization round-trip tests
# ---------------------------------------------------------------------------


def test_signal_reading_round_trip_and_diff_serialization():
    full = SignalReading(
        connector="card1-HDMI-A-1",
        connected=True,
        enabled=True,
        dpms="On",
        driver="amdgpu",
        width=3840,
        height=2160,
        refresh_hz=120.0,
        bpc=10,
        pixel_format="RGB",
        hdr_active=True,
        hdr_format="HDR10",
        vrr_capable=True,
        vrr_active=True,
        link_status="Good",
        link_rate="12G4L",
        dsc_active=False,
        scale=1.5,
        compositor="gnome",
        sources=("sysfs", "compositor", "debugfs"),
        debugfs_enriched=True,
        summary="3840×2160 @ 120.00 Hz · 10-bit RGB · VRR on · HDR10 · 12G4L · Link Good",
    )
    payload = full.to_dict()
    assert payload["sources"] == ["sysfs", "compositor", "debugfs"]
    encoded = json.dumps(payload)
    rebuilt = SignalReading.from_dict(json.loads(encoded))
    assert rebuilt == full

    minimal = SignalReading(connector="card0-DP-1")
    assert SignalReading.from_dict(minimal.to_dict()) == minimal

    extended = SignalReading(
        connector="card1-DP-1",
        max_bpc=12,
        colorspace="BT2020_RGB",
        framebuffer_format="XBGR16161616F",
        vrr_mode="automatic",
        preferred_mode="3840x2160",
        debugfs_access_limited=True,
    )
    assert SignalReading.from_dict(json.loads(json.dumps(extended.to_dict()))) == extended

    change = SignalChange(
        field="bpc",
        label="Bit depth",
        before=10,
        after=8,
        severity="warning",
        message="Color depth dropped from 10-bit to 8-bit",
    )
    diff = SignalDiff(
        connector="card1-HDMI-A-1",
        changed=True,
        changes=(change,),
        downgrades=(change.message,),
    )
    diff_dict = diff.to_dict()
    assert diff_dict == {
        "connector": "card1-HDMI-A-1",
        "changed": True,
        "changes": [
            {
                "field": "bpc",
                "label": "Bit depth",
                "before": 10,
                "after": 8,
                "severity": "warning",
                "message": "Color depth dropped from 10-bit to 8-bit",
            }
        ],
        "downgrades": ["Color depth dropped from 10-bit to 8-bit"],
    }
    assert json.loads(json.dumps(diff_dict)) == diff_dict


# ---------------------------------------------------------------------------
# Sysfs layer tests
# ---------------------------------------------------------------------------


def test_sysfs_reading_connected_fallback_modes_and_driver(tmp_path):
    drm = tmp_path / "drm"
    _make_sysfs_connector(
        drm,
        "card1-HDMI-A-1",
        status="connected",
        enabled="enabled",
        dpms="On",
        link_status="Good",
        modes="3840x2160\n1920x1080\n",
        driver="amdgpu",
    )
    _make_sysfs_connector(
        drm,
        "card1-DP-1",
        status="disconnected",
        enabled="disabled",
        dpms="Off",
        link_status="Bad",
        modes="2560x1440\n",
        driver="amdgpu",
    )

    active = read_live_signal("card1-HDMI-A-1", drm_base=str(drm), allow_debugfs=False)
    assert active.connected is True
    assert active.enabled is True
    assert active.dpms == "On"
    assert active.link_status == "Good"
    assert active.driver == "amdgpu"
    assert active.width is None and active.height is None
    assert active.preferred_mode == "3840x2160"
    assert active.refresh_hz is None
    assert active.sources == ("sysfs",)
    assert active.debugfs_enriched is False
    assert "3840×2160" not in active.summary

    unplugged = read_live_signal("card1-DP-1", drm_base=str(drm), allow_debugfs=False)
    assert unplugged.connected is False
    assert unplugged.enabled is False
    assert unplugged.dpms == "Off"
    assert unplugged.link_status == "Bad"
    assert unplugged.driver == "amdgpu"
    assert unplugged.width is None and unplugged.height is None
    assert unplugged.summary == "Disconnected"

    all_readings = read_all_live_signals(drm_base=str(drm), allow_debugfs=False)
    assert {r.connector for r in all_readings} == {"card1-HDMI-A-1", "card1-DP-1"}
    connected_only = read_all_live_signals(drm_base=str(drm), allow_debugfs=False, connected_only=True)
    assert [r.connector for r in connected_only] == ["card1-HDMI-A-1"]


def test_sysfs_invalid_connector_rejected(tmp_path):
    with pytest.raises(ValueError):
        read_live_signal("../etc/passwd", drm_base=str(tmp_path), allow_debugfs=False)


# ---------------------------------------------------------------------------
# Compositor parser tests
# ---------------------------------------------------------------------------


def test_parse_gdctl_output():
    dp = parse_gdctl_output(GDCTL_FIXTURE, "DP-1")
    assert dp["width"] == 3840
    assert dp["height"] == 2160
    assert dp["refresh_hz"] == 120.0
    assert dp["vrr_active"] is True
    assert dp["vrr_capable"] is True
    assert dp["hdr_active"] is True
    assert dp["hdr_format"] == "HDR10"
    assert "bpc" not in dp
    assert dp["max_bpc"] == 10
    assert dp["scale"] == 1.5

    hdmi = parse_gdctl_output(GDCTL_FIXTURE, "HDMI-A-1")
    assert hdmi["width"] == 1920
    assert hdmi["height"] == 1080
    assert hdmi["refresh_hz"] == 60.0
    assert hdmi["hdr_active"] is False
    assert hdmi["vrr_active"] is False
    assert hdmi["scale"] == 1.25

    hlg = parse_gdctl_output(GDCTL_IS_CURRENT_FIXTURE, "DP-2")
    assert hlg["width"] == 2560
    assert hlg["height"] == 1440
    assert hlg["refresh_hz"] == 144.0
    assert hlg["hdr_active"] is True
    assert hlg["hdr_format"] == "HLG"
    assert parse_gdctl_output(GDCTL_FIXTURE, "DP-9") == {}


def test_parse_kscreen_output():
    dp = parse_kscreen_output(KSCREEN_FIXTURE, "DP-1")
    assert dp["connected"] is True
    assert dp["enabled"] is True
    assert dp["width"] == 3840
    assert dp["height"] == 2160
    assert dp["refresh_hz"] == 144.0
    assert dp["scale"] == 1.5
    assert dp["vrr_capable"] is True
    assert "vrr_active" not in dp
    assert dp["vrr_mode"] == "automatic"
    assert dp["hdr_active"] is True
    assert "bpc" not in dp
    assert dp["max_bpc"] == 10

    hdmi = parse_kscreen_output(KSCREEN_FIXTURE, "HDMI-A-1")
    assert hdmi["connected"] is False
    assert hdmi["enabled"] is False
    assert "width" not in hdmi
    assert hdmi["vrr_capable"] is True
    assert hdmi["vrr_active"] is False
    assert hdmi["vrr_mode"] == "never"
    assert hdmi["hdr_active"] is False
    assert "bpc" not in hdmi
    assert hdmi["max_bpc"] == 8

    dp2 = parse_kscreen_output(KSCREEN_FIXTURE, "DP-2")
    assert dp2["width"] == 2560
    assert dp2["height"] == 1440
    assert dp2["refresh_hz"] == 120.0
    assert dp2["vrr_capable"] is False
    assert dp2["vrr_active"] is False
    assert dp2["vrr_mode"] == "incapable"
    assert dp2["hdr_active"] is False


def test_parse_sway_outputs():
    dp = parse_sway_outputs(SWAY_FIXTURE, "DP-1")
    assert dp["enabled"] is True
    assert dp["dpms"] == "On"
    assert dp["width"] == 2560
    assert dp["height"] == 1440
    assert dp["refresh_hz"] == 165.003
    assert dp["scale"] == 1.25
    assert dp["vrr_active"] is True
    assert dp["vrr_capable"] is True
    assert dp["hdr_active"] is True

    hdmi = parse_sway_outputs(SWAY_FIXTURE, "HDMI-A-1")
    assert hdmi["enabled"] is False
    assert hdmi["dpms"] == "Off"
    assert hdmi["refresh_hz"] == 59.94
    assert hdmi["vrr_active"] is False

    assert parse_sway_outputs("{malformed", "DP-1") == {}
    assert parse_sway_outputs("{}", "DP-1") == {}


def test_parse_hyprctl_monitors():
    dp = parse_hyprctl_monitors(HYPRCTL_FIXTURE, "DP-1")
    assert dp["width"] == 3840
    assert dp["height"] == 2160
    assert dp["refresh_hz"] == 143.998
    assert dp["scale"] == 1.5
    assert dp["enabled"] is True
    assert dp["dpms"] == "On"
    assert dp["vrr_active"] is True
    assert dp["vrr_capable"] is True
    assert dp["hdr_active"] is True
    assert dp["hdr_format"] == "HDR10"
    assert "bpc" not in dp
    assert dp["framebuffer_format"] == "XRGB2101010"

    hdmi = parse_hyprctl_monitors(HYPRCTL_FIXTURE, "HDMI-A-1")
    assert hdmi["enabled"] is False
    assert hdmi["dpms"] == "Off"
    assert hdmi["vrr_active"] is False
    assert hdmi["hdr_active"] is False
    assert "bpc" not in hdmi
    assert hdmi["framebuffer_format"] == "XRGB8888"

    dp2 = parse_hyprctl_monitors(HYPRCTL_FIXTURE, "DP-2")
    assert "bpc" not in dp2
    assert "hdr_active" not in dp2
    assert dp2["framebuffer_format"] == "XBGR16161616F"
    assert parse_hyprctl_monitors("not-json", "DP-1") == {}


def test_parse_xrandr_output():
    hdmi = parse_xrandr_output(XRANDR_VERBOSE_FIXTURE, "HDMI-A-1")
    assert hdmi["connected"] is True
    assert hdmi["enabled"] is True
    assert hdmi["width"] == 3840
    assert hdmi["height"] == 2160
    assert hdmi["refresh_hz"] == 59.94
    assert "bpc" not in hdmi
    assert hdmi["max_bpc"] == 10
    assert "pixel_format" not in hdmi
    assert hdmi["colorspace"] == "BT2020_RGB"
    assert hdmi["vrr_capable"] is True
    assert hdmi["link_status"] == "Good"
    assert hdmi["hdr_active"] is True
    assert hdmi["hdr_format"] == "HDR10"

    dp_unplugged = parse_xrandr_output(XRANDR_VERBOSE_FIXTURE, "DP-1")
    assert dp_unplugged == {"connected": False}

    compact = parse_xrandr_output(XRANDR_COMPACT_FIXTURE, "DP-1")
    assert compact["width"] == 2560
    assert compact["height"] == 1440
    assert compact["refresh_hz"] == 144.0
    assert compact["enabled"] is True


# ---------------------------------------------------------------------------
# Debugfs parser tests
# ---------------------------------------------------------------------------


def test_parse_drm_atomic_state():
    hdmi = parse_drm_atomic_state(DRM_ATOMIC_STATE_FIXTURE, "HDMI-A-1")
    assert hdmi["enabled"] is True
    assert hdmi["width"] == 3840
    assert hdmi["height"] == 2160
    assert hdmi["refresh_hz"] == 120.0
    assert hdmi["vrr_active"] is True
    assert hdmi["vrr_capable"] is True
    assert "bpc" not in hdmi
    assert hdmi["max_bpc"] == 10
    assert "pixel_format" not in hdmi
    assert hdmi["colorspace"] == "BT2020_RGB"
    assert hdmi["hdr_active"] is True
    assert hdmi["hdr_format"] == "HDR10"

    dp_off = parse_drm_atomic_state(DRM_ATOMIC_STATE_FIXTURE, "DP-1")
    assert dp_off == {"enabled": False}

    dp_sdr = parse_drm_atomic_state(DRM_ATOMIC_STATE_FIXTURE, "DP-2")
    assert dp_sdr["width"] == 1920
    assert dp_sdr["height"] == 1080
    assert dp_sdr["refresh_hz"] == 60.0
    assert "bpc" not in dp_sdr
    assert dp_sdr["max_bpc"] == 8
    assert dp_sdr["hdr_active"] is False
    assert dp_sdr["vrr_active"] is False


def test_parse_amdgpu_debugfs():
    dp = parse_amdgpu_debugfs(
        output_bpc="Current: 10\nMaximum: 12\n",
        link_settings="Current: 4 0x1e 0  Verified: 4 0x1e 0  Reported: 4 0x1e 0  Preferred: 0 0x0 0\n",
        dsc_info="DSC_Support: yes\nDSC_Enabled: yes\nFEC_Support: yes\n",
    )
    assert dp == {"bpc": 10, "link_rate": "HBR3 (4 lanes)", "dsc_active": True}

    hdmi = parse_amdgpu_debugfs(
        output_bpc="Current: 12\nMaximum: 12\n",
        link_settings="Current: 12G4L\n",
        dsc_info="DSC_Enabled: no\n",
    )
    assert hdmi == {"bpc": 12, "link_rate": "12G4L", "dsc_active": False}

    assert parse_amdgpu_debugfs(None, None, None) == {}


def test_parse_i915_display_info():
    hdmi = parse_i915_display_info(I915_DISPLAY_INFO_FIXTURE, "HDMI-A-1")
    assert hdmi["connected"] is True
    assert hdmi["enabled"] is True
    assert hdmi["width"] == 3840
    assert hdmi["height"] == 2160
    assert hdmi["refresh_hz"] == 120.0
    assert hdmi["bpc"] == 10
    assert hdmi["pixel_format"] == "YCbCr 4:2:0"
    assert hdmi["link_rate"] == "HBR3 (4 lanes)"
    assert hdmi["dsc_active"] is True
    assert hdmi["vrr_capable"] is True
    assert hdmi["vrr_active"] is True

    dp = parse_i915_display_info(I915_DISPLAY_INFO_FIXTURE, "DP-1")
    assert dp["bpc"] == 8
    assert dp["pixel_format"] == "RGB"
    assert dp["link_rate"] == "HBR2 (4 lanes)"
    assert dp["dsc_active"] is False
    assert dp["vrr_capable"] is False
    assert dp["vrr_active"] is False


# ---------------------------------------------------------------------------
# Layering tests (unprivileged vs privileged vs NVIDIA / missing debugfs)
# ---------------------------------------------------------------------------


def test_read_live_signal_layering_and_privilege(tmp_path, monkeypatch):
    drm = tmp_path / "drm"
    debug = tmp_path / "debug"
    _make_sysfs_connector(
        drm,
        "card1-HDMI-A-1",
        status="connected",
        enabled="enabled",
        dpms="On",
        link_status="Good",
        modes="1920x1080\n",
        driver="amdgpu",
    )
    card_debug = debug / "1"
    conn_debug = card_debug / "HDMI-A-1"
    conn_debug.mkdir(parents=True)
    (card_debug / "state").write_text(DRM_ATOMIC_STATE_FIXTURE, encoding="utf-8")
    (conn_debug / "output_bpc").write_text("Current: 12\nMaximum: 12\n", encoding="utf-8")
    (conn_debug / "dp_link_settings").write_text("Current: 12G4L\n", encoding="utf-8")
    (conn_debug / "dsc_fec_support").write_text("DSC_Enabled: yes\n", encoding="utf-8")

    def fake_compositor(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "hyprctl":
            body = json.dumps([
                {
                    "name": "HDMI-A-1",
                    "width": 3840,
                    "height": 2160,
                    "refreshRate": 60.0,
                    "scale": 1.5,
                    "disabled": False,
                    "dpmsStatus": True,
                    "vrr": False,
                    "colorManagementPreset": "srgb",
                    "currentFormat": "XRGB8888",
                }
            ])
            return subprocess.CompletedProcess(cmd, 0, stdout=body, stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    # Unprivileged: skips debugfs, uses compositor values.
    unpriv = read_live_signal(
        "card1-HDMI-A-1",
        drm_base=str(drm),
        debug_base=str(debug),
        compositor_runner=fake_compositor,
        allow_debugfs=False,
    )
    assert unpriv.debugfs_enriched is False
    assert unpriv.sources == ("sysfs", "compositor")
    assert unpriv.compositor == "hyprland"
    assert unpriv.refresh_hz == 60.0
    assert unpriv.bpc is None
    assert unpriv.framebuffer_format == "XRGB8888"
    assert unpriv.hdr_active is False
    assert unpriv.vrr_active is False
    assert unpriv.link_rate is None
    assert unpriv.dsc_active is None

    # Root / privileged: enriches from debugfs and overrides compositor hints.
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    priv = read_live_signal(
        "card1-HDMI-A-1",
        drm_base=str(drm),
        debug_base=str(debug),
        compositor_runner=fake_compositor,
        allow_debugfs=None,
    )
    assert priv.debugfs_enriched is True
    assert priv.sources == ("sysfs", "compositor", "debugfs")
    assert priv.refresh_hz == 120.0
    assert priv.bpc == 12
    assert priv.max_bpc == 10
    assert priv.pixel_format is None
    assert priv.colorspace == "BT2020_RGB"
    assert priv.hdr_active is True
    assert priv.hdr_format == "HDR10"
    assert priv.vrr_active is True
    assert priv.link_rate == "12G4L"
    assert priv.dsc_active is True
    assert priv.scale == 1.5


def test_read_live_signal_nvidia_missing_debugfs_never_guesses(tmp_path):
    drm = tmp_path / "drm"
    debug = tmp_path / "empty_debug"
    debug.mkdir()
    _make_sysfs_connector(
        drm,
        "card0-DP-1",
        status="connected",
        enabled="enabled",
        dpms="On",
        link_status=None,
        modes="3840x2160\n",
        driver="nvidia-drm",
    )

    def minimal_compositor(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "swaymsg":
            body = json.dumps([
                {
                    "name": "DP-1",
                    "active": True,
                    "dpms": True,
                    "scale": 1.0,
                    "current_mode": {"width": 3840, "height": 2160, "refresh": 144000},
                }
            ])
            return subprocess.CompletedProcess(cmd, 0, stdout=body, stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    reading = read_live_signal(
        "card0-DP-1",
        drm_base=str(drm),
        debug_base=str(debug),
        compositor_runner=minimal_compositor,
        allow_debugfs=True,
    )
    assert reading.driver == "nvidia-drm"
    assert reading.width == 3840 and reading.height == 2160 and reading.refresh_hz == 144.0
    assert reading.debugfs_enriched is False
    assert reading.sources == ("sysfs", "compositor")
    # Unavailable fields must remain None rather than being guessed.
    assert reading.bpc is None
    assert reading.pixel_format is None
    assert reading.hdr_active is None
    assert reading.hdr_format is None
    assert reading.vrr_active is None
    assert reading.link_rate is None
    assert reading.dsc_active is None


def test_read_live_signal_allow_compositor_false_skips_compositor_probing(tmp_path, monkeypatch):
    drm = tmp_path / "drm"
    _make_sysfs_connector(
        drm,
        "card1-HDMI-A-1",
        status="connected",
        enabled="enabled",
        dpms="On",
        link_status="Good",
        modes="3840x2160\n",
        driver="amdgpu",
    )
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")

    runner_calls: list[list[str]] = []

    def tracking_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        runner_calls.append(list(cmd))
        if cmd[0] == "gdctl":
            return subprocess.CompletedProcess(cmd, 0, stdout=GDCTL_FIXTURE, stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    # allow_compositor=False skips probing even when compositor_runner and WAYLAND_DISPLAY are set.
    skipped = read_live_signal(
        "card1-HDMI-A-1",
        drm_base=str(drm),
        compositor_runner=tracking_runner,
        allow_debugfs=False,
        allow_compositor=False,
    )
    assert runner_calls == []
    assert skipped.compositor is None
    assert skipped.sources == ("sysfs",)
    assert skipped.width is None and skipped.height is None
    assert skipped.preferred_mode == "3840x2160"
    assert skipped.refresh_hz is None

    # Also verify allow_compositor=False prevents _probe_compositor on host drm_base without runner.
    probe_calls: list[str] = []
    monkeypatch.setattr(_signal, "_probe_compositor", lambda suffix, **kw: (probe_calls.append(suffix), {})[1])
    read_live_signal("card1-HDMI-A-1", drm_base="/sys/class/drm", allow_debugfs=False, allow_compositor=False)
    assert probe_calls == []

    # Default allow_compositor=True invokes the injected runner normally.
    monkeypatch.undo()
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    enabled = read_live_signal(
        "card1-HDMI-A-1",
        drm_base=str(drm),
        compositor_runner=tracking_runner,
        allow_debugfs=False,
        allow_compositor=True,
    )
    assert runner_calls
    assert enabled.compositor == "gnome"
    assert "compositor" in enabled.sources


# ---------------------------------------------------------------------------
# diff_signals tests
# ---------------------------------------------------------------------------


def _baseline_reading(**overrides: object) -> SignalReading:
    base = {
        "connector": "card1-HDMI-A-1",
        "connected": True,
        "enabled": True,
        "dpms": "On",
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
        "link_rate": "12G4L",
        "dsc_active": False,
    }
    base.update(overrides)
    return SignalReading(**base)  # type: ignore[arg-type]


def test_diff_signals_no_change_and_minor_refresh_jitter():
    before = _baseline_reading()
    same = _baseline_reading()
    assert diff_signals(before, same) == SignalDiff(
        connector="card1-HDMI-A-1", changed=False, changes=(), downgrades=(),
    )

    jitter = _baseline_reading(refresh_hz=144.08)
    jitter_diff = diff_signals(before, jitter)
    assert jitter_diff.changed is False
    assert jitter_diff.downgrades == ()


def test_diff_signals_warning_downgrades():
    before = _baseline_reading()
    degraded = _baseline_reading(
        refresh_hz=60.0,
        bpc=8,
        pixel_format="YCbCr 4:2:0",
        hdr_active=False,
        vrr_active=False,
    )
    diff = diff_signals(before, degraded)
    assert diff.changed is True
    by_field = {change.field: change for change in diff.changes}
    for field in ("refresh_hz", "bpc", "pixel_format", "hdr_active", "vrr_active"):
        assert field in by_field
        assert by_field[field].severity == "warning"
        assert by_field[field].message in diff.downgrades
    assert len(diff.downgrades) == 5


def test_diff_signals_danger_downgrades():
    before = _baseline_reading()

    bad_link = diff_signals(before, _baseline_reading(link_status="Bad"))
    assert bad_link.changed is True
    assert len(bad_link.changes) == 1
    assert bad_link.changes[0].field == "link_status"
    assert bad_link.changes[0].severity == "danger"
    assert bad_link.downgrades == (bad_link.changes[0].message,)

    dark = diff_signals(before, _baseline_reading(connected=False, enabled=False, dpms="Off"))
    assert dark.changed is True
    by_field = {change.field: change for change in dark.changes}
    for field in ("connected", "enabled", "dpms"):
        assert by_field[field].severity == "danger"
        assert by_field[field].message in dark.downgrades


def test_diff_signals_improvements_are_info_not_downgrades():
    before = _baseline_reading(
        refresh_hz=60.0,
        bpc=8,
        pixel_format="YCbCr 4:2:0",
        hdr_active=False,
        vrr_active=False,
    )
    after = _baseline_reading()
    diff = diff_signals(before, after)
    assert diff.changed is True
    assert diff.downgrades == ()
    assert all(change.severity == "info" for change in diff.changes)


# ---------------------------------------------------------------------------
# Formatting tests
# ---------------------------------------------------------------------------


def test_format_signal_summary_and_table():
    rich = _baseline_reading(
        driver="amdgpu",
        dsc_active=True,
        sources=("sysfs", "compositor", "debugfs"),
    )
    summary = format_signal_summary(rich)
    for token in ("3840×2160 @ 144.00 Hz", "10-bit RGB", "VRR on", "HDR10", "DSC", "12G4L", "Link Good"):
        assert token in summary

    disconnected = SignalReading(connector="card1-DP-1", connected=False, driver="amdgpu", sources=("sysfs",))
    assert format_signal_summary(disconnected) == "Disconnected"

    disabled = SignalReading(connector="card1-DP-2", connected=True, enabled=False)
    assert format_signal_summary(disabled) == "Disabled"

    assert format_signal_table([]) == "No DRM connectors found."
    table = format_signal_table([rich, disconnected])
    lines = table.splitlines()
    assert len(lines) == 4
    assert lines[0].startswith("CONNECTOR")
    for header in ("CONNECTOR", "STATUS", "DRIVER", "SIGNAL", "SOURCES"):
        assert header in lines[0]
    assert "card1-HDMI-A-1" in lines[2] and "connected" in lines[2] and "amdgpu" in lines[2]
    assert "card1-DP-1" in lines[3] and "disconnected" in lines[3] and "Disconnected" in lines[3]


# ---------------------------------------------------------------------------
# CLI `edid-wizard signal` tests
# ---------------------------------------------------------------------------


def _patch_signal_readers(monkeypatch, single_fn, all_fn) -> None:
    monkeypatch.setattr(_signal, "read_live_signal", single_fn)
    monkeypatch.setattr(_signal, "read_all_live_signals", all_fn)
    for mod in (cli, _cli_linux):
        if hasattr(mod, "read_live_signal"):
            monkeypatch.setattr(mod, "read_live_signal", single_fn)
        if hasattr(mod, "read_all_live_signals"):
            monkeypatch.setattr(mod, "read_all_live_signals", all_fn)


def test_cli_signal_all_and_single_text_and_json(monkeypatch, capsys):
    hdmi = SignalReading(
        connector="card1-HDMI-A-1",
        connected=True,
        enabled=True,
        dpms="On",
        driver="amdgpu",
        width=3840,
        height=2160,
        refresh_hz=120.0,
        bpc=10,
        pixel_format="RGB",
        hdr_active=True,
        hdr_format="HDR10",
        vrr_active=True,
        vrr_capable=True,
        link_status="Good",
        sources=("sysfs", "compositor"),
        summary="3840×2160 @ 120.00 Hz · 10-bit RGB · VRR on · HDR10 · Link Good",
    )
    dp = SignalReading(
        connector="card1-DP-1",
        connected=False,
        enabled=False,
        driver="amdgpu",
        sources=("sysfs",),
        summary="Disconnected",
    )
    by_name = {hdmi.connector: hdmi, dp.connector: dp}

    def fake_read_one(connector: str, **kwargs: object) -> SignalReading:
        return by_name[connector]

    def fake_read_all(**kwargs: object) -> list[SignalReading]:
        return [hdmi, dp]

    _patch_signal_readers(monkeypatch, fake_read_one, fake_read_all)

    # All connectors, text
    assert cli.main(["signal"]) == 0
    out_all = capsys.readouterr().out
    assert "card1-HDMI-A-1" in out_all and "card1-DP-1" in out_all
    assert "3840×2160 @ 120.00 Hz" in out_all

    # Single connector, text
    assert cli.main(["signal", "card1-HDMI-A-1"]) == 0
    out_one = capsys.readouterr().out
    assert "card1-HDMI-A-1" in out_one and "3840×2160 @ 120.00 Hz" in out_one
    assert "card1-DP-1" not in out_one

    # Single connector, JSON
    assert cli.main(["signal", "card1-HDMI-A-1", "--json"]) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["connector"] == "card1-HDMI-A-1"
    assert entry["width"] == 3840 and entry["height"] == 2160
    assert entry["refresh_hz"] == 120.0 and entry["bpc"] == 10
    assert entry["pixel_format"] == "RGB"

    # All connectors, JSON
    assert cli.main(["signal", "--json"]) == 0
    parsed_all = json.loads(capsys.readouterr().out)
    items = parsed_all["signals"]
    assert isinstance(items, list) and len(items) == 2
    assert {item["connector"] for item in items} == {"card1-HDMI-A-1", "card1-DP-1"}

    # Invalid connector rejected
    assert cli.main(["signal", "../invalid"]) != 0


def test_run_cmd_executes_and_propagates_errors(monkeypatch):
    completed = _signal._run_cmd([sys.executable, "-c", "print('ok')"], 5.0)
    assert completed.returncode == 0
    assert completed.stdout.strip() == "ok"

    def raise_timeout(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])  # type: ignore[arg-type]

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        _signal._run_cmd(["gdctl", "show"], 0.25)

    def raise_missing(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("no such binary")

    monkeypatch.setattr(subprocess, "run", raise_missing)
    with pytest.raises(FileNotFoundError):
        _signal._run_cmd(["nonexistent-compositor-bin"], 1.0)


# ---------------------------------------------------------------------------
# Stage 2 regression tests (E1.6, E1.9, E1.13, E1.14, E1.15, E1.18, E1.21, E1.22)
# ---------------------------------------------------------------------------


def test_sysfs_preferred_mode_reordering_produces_no_diff(tmp_path):
    drm_a = tmp_path / "drm_a"
    drm_b = tmp_path / "drm_b"
    _make_sysfs_connector(drm_a, "card1-HDMI-A-1", dpms="Off", modes="3840x2160\n1920x1080\n")
    _make_sysfs_connector(drm_b, "card1-HDMI-A-1", dpms="Off", modes="1920x1080\n3840x2160\n")

    first = read_live_signal("card1-HDMI-A-1", drm_base=str(drm_a), allow_compositor=False, allow_debugfs=False)
    second = read_live_signal("card1-HDMI-A-1", drm_base=str(drm_b), allow_compositor=False, allow_debugfs=False)

    assert first.width is None and first.height is None
    assert second.width is None and second.height is None
    assert first.preferred_mode == "3840x2160"
    assert second.preferred_mode == "1920x1080"
    assert "3840×2160" not in first.summary
    assert diff_signals(first, second).changed is False


def test_e1_9_summary_labels_cap_colorspace_and_fb_distinctly():
    cap_only = SignalReading(
        connector="card1-HDMI-A-1",
        connected=True,
        enabled=True,
        max_bpc=12,
        colorspace="BT2020_RGB",
    )
    cap_summary = format_signal_summary(cap_only)
    assert "max 12-bit" in cap_summary
    assert "colorspace BT2020_RGB" in cap_summary
    assert "12-bit RGB" not in cap_summary

    fb_only = SignalReading(
        connector="card1-DP-2",
        connected=True,
        enabled=True,
        framebuffer_format="XBGR16161616F",
    )
    fb_summary = format_signal_summary(fb_only)
    assert "fb XBGR16161616F" in fb_summary
    assert "10-bit" not in fb_summary
    assert "HDR" not in fb_summary

    cs_changed = diff_signals(
        cap_only,
        SignalReading(
            connector="card1-HDMI-A-1",
            connected=True,
            enabled=True,
            max_bpc=8,
            colorspace="BT2020_YCC",
        ),
    )
    assert cs_changed.changed is False
    assert cs_changed.downgrades == ()


def test_amdgpu_dsc_fec_support_does_not_short_circuit_dsc_clock_en(tmp_path):
    drm = tmp_path / "drm"
    debug = tmp_path / "debug"
    _make_sysfs_connector(drm, "card1-DP-1", driver="amdgpu")
    conn_debug = debug / "1" / "DP-1"
    conn_debug.mkdir(parents=True)
    (conn_debug / "dsc_fec_support").write_text(
        "FEC_Sink_Support: yes\nDSC_Sink_Support: yes\n",
        encoding="utf-8",
    )
    (conn_debug / "dsc_clock_en").write_text("1\n", encoding="utf-8")

    reading_on = read_live_signal(
        "card1-DP-1",
        drm_base=str(drm),
        debug_base=str(debug),
        allow_compositor=False,
        allow_debugfs=True,
    )
    assert reading_on.debugfs_enriched is True
    assert reading_on.dsc_active is True

    (conn_debug / "dsc_clock_en").write_text("0\n", encoding="utf-8")
    reading_off = read_live_signal(
        "card1-DP-1",
        drm_base=str(drm),
        debug_base=str(debug),
        allow_compositor=False,
        allow_debugfs=True,
    )
    assert reading_off.dsc_active is False


def test_parse_i915_display_info_modern_connector_header():
    modern_fixture = """\
CRTC info
---------
[CRTC:51:pipe A]:
\tuapi: enable=yes, active=yes, mode="3840x2160": 120 1188000 3840 4016 4104 4400 2160 2168 2178 2250 0x48 0x5
\t[CONNECTOR:236:DP-1]
\tpipe bpp: 30, output format: RGB
\tlink rate: 810000, lane count: 4

Connector info
--------------
[CONNECTOR:236:DP-1]: status: connected
\tmax bpc: 12
[CONNECTOR:240:HDMI-A-1]: status: disconnected
"""
    dp = parse_i915_display_info(modern_fixture, "DP-1")
    assert dp["connected"] is True
    assert dp["enabled"] is True
    assert dp["width"] == 3840
    assert dp["height"] == 2160
    assert dp["bpc"] == 10
    assert dp["pixel_format"] == "RGB"
    assert dp["link_rate"] == "HBR3 (4 lanes)"

    hdmi = parse_i915_display_info(modern_fixture, "HDMI-A-1")
    assert hdmi == {"connected": False}


def test_multi_gpu_compositor_card_matching_and_ambiguity(tmp_path):
    dup_gdctl = """\
Monitors:
├──Monitor HDMI-A-1 (GPU0 TV)
│  └──Current mode: 3840x2160@120.00
└──Monitor HDMI-A-1 (GPU1 TV)
   └──Current mode: 1920x1080@60.00
"""
    assert parse_gdctl_output(dup_gdctl, "card1-HDMI-A-1") == {}

    dup_kscreen = """\
Output: 1 HDMI-A-1
    connected
    enabled
    Modes:  1:3840x2160@120*!
Output: 2 HDMI-A-1
    connected
    enabled
    Modes:  1:1920x1080@60*!
"""
    assert parse_kscreen_output(dup_kscreen, "card1-HDMI-A-1") == {}

    dup_sway = json.dumps([
        {"name": "HDMI-A-1", "active": True, "current_mode": {"width": 3840, "height": 2160, "refresh": 120000}},
        {"name": "HDMI-A-1", "active": True, "current_mode": {"width": 1920, "height": 1080, "refresh": 60000}},
    ])
    assert parse_sway_outputs(dup_sway, "card1-HDMI-A-1") == {}

    dup_hypr = json.dumps([
        {"name": "HDMI-A-1", "width": 3840, "height": 2160, "refreshRate": 120.0, "disabled": False},
        {"name": "HDMI-A-1", "width": 1920, "height": 1080, "refreshRate": 60.0, "disabled": False},
    ])
    assert parse_hyprctl_monitors(dup_hypr, "card1-HDMI-A-1") == {}

    dup_xrandr = """\
Screen 0: minimum 320 x 200, current 3840 x 2160, maximum 16384 x 16384
HDMI-A-1 connected 3840x2160+0+0
   3840x2160    120.00*+
HDMI-A-1 connected 1920x1080+0+0
   1920x1080     60.00*+
"""
    assert parse_xrandr_output(dup_xrandr, "card1-HDMI-A-1") == {}

    explicit_sway = json.dumps([
        {"name": "card0-HDMI-A-1", "active": True, "current_mode": {"width": 1920, "height": 1080, "refresh": 60000}},
        {"name": "card1-HDMI-A-1", "active": True, "current_mode": {"width": 3840, "height": 2160, "refresh": 120000}},
    ])
    assert parse_sway_outputs(explicit_sway, "card1-HDMI-A-1")["width"] == 3840
    assert parse_sway_outputs(
        json.dumps([{"name": "card0-HDMI-A-1", "active": True}]),
        "card1-HDMI-A-1",
    ) == {}

    # Multi-GPU DRM sysfs: refuse bare suffix match across connected cards, accept explicit cardN-.
    drm = tmp_path / "drm"
    _make_sysfs_connector(drm, "card0-HDMI-A-1", status="connected", modes=None)
    _make_sysfs_connector(drm, "card1-HDMI-A-1", status="connected", modes=None)

    def bare_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "swaymsg":
            body = json.dumps([
                {
                    "name": "HDMI-A-1",
                    "active": True,
                    "current_mode": {"width": 3840, "height": 2160, "refresh": 120000},
                },
            ])
            return subprocess.CompletedProcess(cmd, 0, stdout=body, stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    ambiguous = read_live_signal(
        "card1-HDMI-A-1",
        drm_base=str(drm),
        compositor_runner=bare_runner,
        allow_debugfs=False,
    )
    assert ambiguous.compositor is None
    assert ambiguous.width is None

    def explicit_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "swaymsg":
            return subprocess.CompletedProcess(cmd, 0, stdout=explicit_sway, stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    matched = read_live_signal(
        "card1-HDMI-A-1",
        drm_base=str(drm),
        compositor_runner=explicit_runner,
        allow_debugfs=False,
    )
    assert matched.compositor == "sway"
    assert (matched.width, matched.height, matched.refresh_hz) == (3840, 2160, 120.0)


def test_diff_signals_resolution_and_link_rate_drops():
    before = _baseline_reading(width=3840, height=2160, link_rate="12G4L")
    res_drop = diff_signals(before, _baseline_reading(width=1920, height=1080, link_rate="12G4L"))
    assert res_drop.changed is True
    assert res_drop.changes[0].severity == "warning"
    assert res_drop.downgrades == (res_drop.changes[0].message,)

    res_up = diff_signals(_baseline_reading(width=1920, height=1080), before)
    assert res_up.changes[0].severity == "info"
    assert res_up.downgrades == ()

    rotated = diff_signals(before, _baseline_reading(width=2160, height=3840))
    assert rotated.changes[0].severity == "info"
    assert rotated.downgrades == ()

    frl_drop = diff_signals(before, _baseline_reading(link_rate="6G4L"))
    assert frl_drop.changes[0].field == "link_rate"
    assert frl_drop.changes[0].severity == "warning"
    assert frl_drop.downgrades == (frl_drop.changes[0].message,)

    dp_drop = diff_signals(
        _baseline_reading(link_rate="HBR3 (4 lanes)"),
        _baseline_reading(link_rate="HBR2 (4 lanes)"),
    )
    assert dp_drop.changes[0].severity == "warning"
    assert dp_drop.downgrades == (dp_drop.changes[0].message,)

    lane_drop = diff_signals(
        _baseline_reading(link_rate="HBR3 (4 lanes)"),
        _baseline_reading(link_rate="HBR3 (2 lanes)"),
    )
    assert lane_drop.changes[0].severity == "warning"
    assert lane_drop.downgrades == (lane_drop.changes[0].message,)

    unmatched_lanes = diff_signals(
        _baseline_reading(link_rate="HBR3 (4 lanes)"),
        _baseline_reading(link_rate="HBR2"),
    )
    assert unmatched_lanes.changes[0].severity == "info"
    assert unmatched_lanes.downgrades == ()


def test_kscreen_vrr_automatic_summary_and_kernel_override():
    auto_only = SignalReading(
        connector="card1-DP-1",
        connected=True,
        enabled=True,
        vrr_capable=True,
        vrr_active=None,
        vrr_mode="automatic",
    )
    summary = format_signal_summary(auto_only)
    assert "VRR auto (fullscreen)" in summary
    assert "VRR on" not in summary
    assert "Active" not in summary

    auto_inactive = SignalReading(
        connector="card1-DP-1",
        connected=True,
        enabled=True,
        vrr_capable=True,
        vrr_active=False,
        vrr_mode="automatic",
    )
    assert "VRR auto (fullscreen)" in format_signal_summary(auto_inactive)
    assert "VRR on" not in format_signal_summary(auto_inactive)

    auto_active = SignalReading(
        connector="card1-DP-1",
        connected=True,
        enabled=True,
        vrr_capable=True,
        vrr_active=True,
        vrr_mode="automatic",
    )
    assert "VRR on" in format_signal_summary(auto_active)

    gdctl_auto = parse_gdctl_output(
        "Monitors:\n└──Monitor DP-1\n   └──Variable refresh rate: automatic\n",
        "DP-1",
    )
    assert gdctl_auto == {"vrr_capable": True, "vrr_mode": "automatic"}


def test_format_signal_summary_disabled_dpms_link_and_no_mode():
    dark = SignalReading(
        connector="card1-HDMI-A-1",
        connected=True,
        enabled=False,
        dpms="Off",
        link_status="Bad",
    )
    summary = format_signal_summary(dark)
    assert "Disabled" in summary
    assert "DPMS Off" in summary
    assert "Link Bad" in summary

    no_mode = SignalReading(connector="card1-HDMI-A-1", connected=True, enabled=True)
    assert format_signal_summary(no_mode) == "No mode reported"


def test_merge_signal_readings_preserves_compositor_and_debugfs_flags():
    assert "merge_signal_readings" in _signal.__all__
    local = SignalReading(
        connector="card1-HDMI-A-1",
        connected=True,
        enabled=True,
        width=3840,
        height=2160,
        refresh_hz=120.0,
        hdr_active=True,
        hdr_format="HDR10",
        vrr_capable=True,
        vrr_mode="automatic",
        scale=1.5,
        framebuffer_format="XRGB2101010",
        compositor="kde",
        sources=("sysfs", "compositor"),
        debugfs_enriched=False,
        debugfs_access_limited=True,
    )
    root = SignalReading(
        connector="card1-HDMI-A-1",
        connected=True,
        enabled=True,
        bpc=10,
        pixel_format="RGB",
        link_rate="12G4L",
        dsc_active=False,
        sources=("sysfs", "debugfs"),
        debugfs_enriched=True,
        debugfs_access_limited=False,
    )
    merged = merge_signal_readings(local, root)
    assert merged.scale == 1.5
    assert merged.compositor == "kde"
    assert merged.hdr_active is True
    assert merged.hdr_format == "HDR10"
    assert merged.vrr_mode == "automatic"
    assert (merged.width, merged.height, merged.refresh_hz) == (3840, 2160, 120.0)
    assert merged.framebuffer_format == "XRGB2101010"
    assert merged.bpc == 10
    assert merged.pixel_format == "RGB"
    assert merged.link_rate == "12G4L"
    assert merged.dsc_active is False
    assert merged.sources == ("sysfs", "compositor", "debugfs")
    assert merged.debugfs_enriched is True
    assert merged.debugfs_access_limited is False
    assert "3840×2160 @ 120.00 Hz" in merged.summary
    assert "10-bit RGB" in merged.summary

    # Two non-enriched readings preserve debugfs_access_limited=True.
    partial = merge_signal_readings(
        local,
        SignalReading(connector="card1-HDMI-A-1", sources=("sysfs",), debugfs_access_limited=False),
    )
    assert partial.debugfs_enriched is False
    assert partial.debugfs_access_limited is True

    # Explicit hdr_active=False overlay clears stale hdr_format from base.
    sdr_override = merge_signal_readings(
        local,
        SignalReading(connector="card1-HDMI-A-1", hdr_active=False, sources=("debugfs",), debugfs_enriched=True),
    )
    assert sdr_override.hdr_active is False
    assert sdr_override.hdr_format is None
    assert "SDR" in sdr_override.summary


def test_read_live_signal_include_debugfs_and_permission_error(tmp_path, monkeypatch):
    drm = tmp_path / "drm"
    debug = tmp_path / "debug"
    _make_sysfs_connector(drm, "card1-DP-1", driver="amdgpu")
    conn_debug = debug / "1" / "DP-1"
    conn_debug.mkdir(parents=True)
    (conn_debug / "output_bpc").write_text("Current: 10\n", encoding="utf-8")

    # include_debugfs=False skips debugfs even when allow_debugfs=True.
    skipped = read_live_signal(
        "card1-DP-1",
        drm_base=str(drm),
        debug_base=str(debug),
        allow_compositor=False,
        allow_debugfs=True,
        include_debugfs=False,
    )
    assert skipped.debugfs_enriched is False
    assert skipped.debugfs_access_limited is False
    assert skipped.bpc is None

    # PermissionError from debugfs sets debugfs_access_limited=True without raising.
    def deny_debugfs(*args: object, **kwargs: object) -> tuple[dict[str, object], dict[str, object], bool]:
        raise PermissionError("debugfs denied")

    monkeypatch.setattr(_signal, "_read_debugfs_layers", deny_debugfs)
    denied = read_live_signal(
        "card1-DP-1",
        drm_base=str(drm),
        debug_base=str(debug),
        allow_compositor=False,
        include_debugfs=True,
    )
    assert denied.debugfs_enriched is False
    assert denied.debugfs_access_limited is True
    assert denied.sources == ("sysfs",)

    # Also test PermissionError caught inside _read_debugfs_text.
    monkeypatch.undo()
    real_open = Path.open

    def deny_open(self: Path, *args: object, **kwargs: object) -> object:
        if "debug" in self.parts:
            raise PermissionError("permission denied")
        return real_open(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "open", deny_open)
    denied_inner = read_live_signal(
        "card1-DP-1",
        drm_base=str(drm),
        debug_base=str(debug),
        allow_compositor=False,
        include_debugfs=True,
    )
    assert denied_inner.debugfs_enriched is False
    assert denied_inner.debugfs_access_limited is True
