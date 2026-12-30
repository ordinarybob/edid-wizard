"""Backend contract tests for Stage 4B VRR bounds, capabilities preflight, HDR messages, and porches."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from edid_wizard import _extra_bootloaders, _immutable, _polkit, persist
from edid_wizard._platform_contract import HostEnvironment, HostKind, SecureBootState
from edid_wizard.editor import inspect_document
from edid_wizard.layout import encode_cta, encode_displayid
from edid_wizard.modifier import program_timing, set_hdmi_forum_features, set_hdr_static
from edid_wizard.parser import EdidData, parse_edid
from tests.test_goals import _cta, _did, _document
from tests.test_signal_limits_checks import FULL_HD, cta, displayid, edid, limits

_RAW_LUMINANCE_IDENTIFIERS = (
    "max_luminance_cd_m2",
    "max_frame_avg_luminance_cd_m2",
    "min_luminance_cd_m2",
)


def _standard_host_env(
    *,
    kind: HostKind = "standard",
    firmware_supported: bool = True,
    firmware_refusal_reason: str | None = None,
) -> HostEnvironment:
    return HostEnvironment(
        kind=kind,
        ostree_booted=False,
        steamos=kind == "steamos",
        usr_readonly=not firmware_supported,
        firmware_dir_readonly=not firmware_supported,
        recommended_install_prefix="/var/opt/edid-wizard" if kind == "steamos" else "/opt/edid-wizard",
        firmware_supported=firmware_supported,
        firmware_refusal_reason=firmware_refusal_reason,
    )


def _secure_boot_state(
    *,
    enabled: bool = False,
    can_rebuild_uki: bool = True,
    reason: str = "UEFI Secure Boot is disabled.",
) -> SecureBootState:
    return SecureBootState(
        enabled=enabled,
        uki_signer=None,
        can_rebuild_uki=can_rebuild_uki,
        reason=reason,
    )


def _configure_capabilities_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    systemd_active: bool = True,
    systemctl_ok: bool = True,
    udevadm_ok: bool = True,
    lockdown_mode: str | None = None,
    host_env: HostEnvironment | None = None,
    secure_boot: SecureBootState | None = None,
    has_bootloader: bool = True,
    has_initramfs: bool = True,
) -> None:
    resolved_host = _standard_host_env() if host_env is None else host_env
    resolved_sb = _secure_boot_state() if secure_boot is None else secure_boot

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if cmd[0] == "systemctl":
            if not systemctl_ok:
                raise FileNotFoundError("systemctl")
            return subprocess.CompletedProcess(cmd, 0, b"systemd 255", b"")
        if cmd[0] == "udevadm":
            if not udevadm_ok:
                raise FileNotFoundError("udevadm")
            return subprocess.CompletedProcess(cmd, 0, b"255", b"")
        raise AssertionError(f"Unexpected subprocess command in /api/capabilities: {cmd!r}")

    def forbid_polkit(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("GET /api/capabilities must never prompt Polkit")

    monkeypatch.setattr(persist._paths, "uses_systemd_udev", lambda: systemd_active)
    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: lockdown_mode)
    monkeypatch.setattr(persist, "_run", fake_run)
    monkeypatch.setattr(_immutable, "detect_host_environment", lambda: resolved_host)
    monkeypatch.setattr(_extra_bootloaders, "assess_uki_safety", lambda **kw: resolved_sb)
    monkeypatch.setattr(
        persist, "_resolve_status_bootloader_backend", lambda: object() if has_bootloader else None,
    )
    monkeypatch.setattr(
        persist, "_resolve_status_initramfs_backend", lambda: object() if has_initramfs else None,
    )
    monkeypatch.setattr(_polkit, "invoke_persist_helper", forbid_polkit)
    monkeypatch.setattr(_polkit, "invoke_signal_helper", forbid_polkit)


# ---------------------------------------------------------------------------
# inspect_document()["vrr_bounds"]
# ---------------------------------------------------------------------------


def test_vrr_bounds_hdmi21_oled_with_cinema_vrr_and_qms(lg_g4: EdidData) -> None:
    oled = set_hdmi_forum_features(lg_g4, cinema_vrr=True, qms=True)
    doc = json.loads(json.dumps(inspect_document(oled), allow_nan=False))
    vb = doc["vrr_bounds"]
    assert vb is not None
    assert 143.98 < vb["hdmi_base_hz"] < 144.0
    assert vb["hdmi_ceiling_hz"] == pytest.approx(vb["hdmi_base_hz"])
    assert vb["hdmi_listed_ceiling_hz"] == pytest.approx(vb["hdmi_base_hz"])
    assert {60, 100, 120, 144} <= set(vb["hdmi_rates"])
    assert vb["hdmi_rates"] == sorted(set(vb["hdmi_rates"]))
    assert all(isinstance(rate, int) and rate >= 50 for rate in vb["hdmi_rates"])
    assert vb["dp_fixed_min_hz"] is None
    assert vb["dp_fixed_max_hz"] is None
    assert vb["displayid_rb3_rates"] == []
    assert vb["has_cinema_vrr"] is True
    assert vb["has_qms"] is True

    cleared = set_hdmi_forum_features(oled, cinema_vrr=False, qms=False)
    cleared_vb = inspect_document(cleared)["vrr_bounds"]
    assert cleared_vb is not None
    assert cleared_vb["has_cinema_vrr"] is False
    assert cleared_vb["has_qms"] is False


def test_vrr_bounds_dp_drm_vrr_range_fixed_min_max() -> None:
    span = limits(low=48, high=144, h_low=15, h_high=240, mhz=650, support=1)
    dp_base = parse_edid(edid(timings=(FULL_HD,), span=span, revision=4, continuous=True, interface=0x85))
    dp_multi = program_timing(dp_base, 1920, 1080, 120, method="cvt-rb2", target="base")

    info = inspect_document(dp_multi)
    assert info["drm_vrr_range"] == {"min_hz": 48, "max_hz": 144}
    vb = info["vrr_bounds"]
    assert vb is not None
    assert vb["dp_fixed_min_hz"] == pytest.approx(60.0, abs=0.2)
    assert vb["dp_fixed_max_hz"] == pytest.approx(120.0, abs=0.5)
    assert vb["hdmi_base_hz"] is None
    assert vb["hdmi_ceiling_hz"] is None
    assert vb["hdmi_listed_ceiling_hz"] is None
    assert vb["hdmi_rates"] == []
    assert vb["displayid_rb3_rates"] == []
    assert vb["has_cinema_vrr"] is False
    assert vb["has_qms"] is False


def test_vrr_bounds_displayid_adaptive_sync_rb3_rates(lg_g4: EdidData) -> None:
    rb3 = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 8f 03 7f07 3704 a4"))
    adaptive = encode_displayid(0x2B, 0, bytes.fromhex("10 00 30 a4 00 00"))
    with_sync = _document(lg_g4, _did(rb3, adaptive), modern=True)
    vb = inspect_document(with_sync)["vrr_bounds"]
    assert vb is not None
    assert vb["displayid_rb3_rates"] == [144, 165]

    without_sync = _document(lg_g4, _did(rb3), modern=True)
    vb_no_sync = inspect_document(without_sync)["vrr_bounds"]
    assert vb_no_sync is not None
    assert vb_no_sync["displayid_rb3_rates"] == []


def test_vrr_bounds_non_vrr_edid_and_strict_link_failure() -> None:
    plain = parse_edid(edid())
    assert inspect_document(plain)["vrr_bounds"] == {
        "hdmi_base_hz": None,
        "hdmi_ceiling_hz": None,
        "hdmi_listed_ceiling_hz": None,
        "hdmi_rates": [],
        "dp_fixed_min_hz": None,
        "dp_fixed_max_hz": None,
        "displayid_rb3_rates": [],
        "has_cinema_vrr": False,
        "has_qms": False,
    }

    # Conflicting HF-VSDB payloads cause link_limits(strict=True) to raise -> vrr_bounds is None.
    hf_a = encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 50 00 28 90"))
    hf_b = encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 60 00 30 78"))
    conflicting = parse_edid(edid(_cta(hf_a, hf_b)))
    info = inspect_document(conflicting)
    assert info["limits"] is None
    assert info["vrr_bounds"] is None


# ---------------------------------------------------------------------------
# GET /api/capabilities persistence preflight
# ---------------------------------------------------------------------------


def _make_capabilities_client() -> Any:
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    return authenticated_client(create_app())


def test_capabilities_normal_systemd_host(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_capabilities_client()
    _configure_capabilities_env(monkeypatch, systemd_active=True, systemctl_ok=True, udevadm_ok=True)

    resp = client.get("/api/capabilities")
    assert resp.status_code == 200
    caps = resp.get_json()
    assert caps["uses_systemd_udev"] is True
    assert caps["lockdown_mode"] is None
    assert caps["default_method"] == "systemd"
    assert caps["persist_methods"] == {
        "firmware": {"available": True, "reason": ""},
        "systemd": {"available": True, "reason": ""},
        "udev": {"available": True, "reason": ""},
    }


def test_capabilities_non_systemd_host_prefers_udev(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_capabilities_client()
    _configure_capabilities_env(monkeypatch, systemd_active=False, systemctl_ok=False, udevadm_ok=True)

    resp = client.get("/api/capabilities")
    assert resp.status_code == 200
    caps = resp.get_json()
    assert caps["uses_systemd_udev"] is False
    assert caps["lockdown_mode"] is None
    assert caps["default_method"] == "udev"
    assert caps["persist_methods"]["systemd"]["available"] is False
    assert "systemd" in caps["persist_methods"]["systemd"]["reason"].lower()
    assert "udevadm" not in caps["persist_methods"]["systemd"]["reason"].lower()
    assert caps["persist_methods"]["udev"] == {"available": True, "reason": ""}
    assert caps["persist_methods"]["firmware"] == {"available": True, "reason": ""}


def test_capabilities_kernel_lockdown_falls_back_to_firmware(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_capabilities_client()
    _configure_capabilities_env(monkeypatch, lockdown_mode="integrity", has_bootloader=True, has_initramfs=True)

    resp = client.get("/api/capabilities")
    assert resp.status_code == 200
    caps = resp.get_json()
    assert caps["lockdown_mode"] == "integrity"
    assert caps["default_method"] == "firmware"
    assert caps["persist_methods"]["systemd"]["available"] is False
    assert "lockdown" in caps["persist_methods"]["systemd"]["reason"].lower()
    assert caps["persist_methods"]["udev"]["available"] is False
    assert "lockdown" in caps["persist_methods"]["udev"]["reason"].lower()
    assert caps["persist_methods"]["firmware"] == {"available": True, "reason": ""}


def test_capabilities_immutable_host_and_degraded_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_capabilities_client()
    steamos = _standard_host_env(
        kind="steamos",
        firmware_supported=False,
        firmware_refusal_reason="SteamOS uses an A/B read-only root filesystem.",
    )
    _configure_capabilities_env(monkeypatch, host_env=steamos, systemd_active=True)

    resp = client.get("/api/capabilities")
    assert resp.status_code == 200
    caps = resp.get_json()
    assert caps["persist_methods"]["firmware"]["available"] is False
    assert "SteamOS" in caps["persist_methods"]["firmware"]["reason"]
    assert caps["default_method"] == "systemd"

    # Immutable host + kernel lockdown -> no method available -> default_method == "auto".
    _configure_capabilities_env(monkeypatch, host_env=steamos, lockdown_mode="confidentiality")
    locked = client.get("/api/capabilities").get_json()
    assert locked["default_method"] == "auto"
    assert all(not entry["available"] for entry in locked["persist_methods"].values())

    # Secure Boot without verified UKI signer disables firmware with Secure Boot reason.
    _configure_capabilities_env(
        monkeypatch,
        secure_boot=_secure_boot_state(enabled=True, can_rebuild_uki=False, reason="No sbctl keys enrolled"),
    )
    sb_caps = client.get("/api/capabilities").get_json()
    assert sb_caps["persist_methods"]["firmware"] == {
        "available": False,
        "reason": "No sbctl keys enrolled",
    }

    # Missing bootloader / initramfs manager reports plain-English reason.
    _configure_capabilities_env(monkeypatch, has_bootloader=False, has_initramfs=True)
    no_bl = client.get("/api/capabilities").get_json()
    assert no_bl["persist_methods"]["firmware"]["available"] is False
    assert "bootloader" in no_bl["persist_methods"]["firmware"]["reason"].lower()

    _configure_capabilities_env(monkeypatch, has_bootloader=True, has_initramfs=False)
    no_init = client.get("/api/capabilities").get_json()
    assert no_init["persist_methods"]["firmware"]["available"] is False
    assert "initramfs" in no_init["persist_methods"]["firmware"]["reason"].lower()

    # Probe exceptions degrade cleanly and never cause 500.
    monkeypatch.setattr(
        persist._paths, "uses_systemd_udev", lambda: (_ for _ in ()).throw(OSError("stat failed")),
    )
    monkeypatch.setattr(
        persist, "detect_lockdown_mode", lambda: (_ for _ in ()).throw(OSError("lockdown read failed")),
    )
    monkeypatch.setattr(
        persist.cascade,
        "_probe_live_eligibility",
        lambda **kw: (_ for _ in ()).throw(OSError("probe failed")),
    )
    monkeypatch.setattr(
        persist, "_resolve_status_bootloader_backend", lambda: (_ for _ in ()).throw(ValueError("bad boot")),
    )
    degraded = client.get("/api/capabilities")
    assert degraded.status_code == 200
    degraded_json = degraded.get_json()
    assert degraded_json["uses_systemd_udev"] is False
    assert degraded_json["lockdown_mode"] is None
    assert degraded_json["default_method"] == "auto"
    assert degraded_json["persist_methods"]["systemd"]["available"] is False
    assert degraded_json["persist_methods"]["udev"]["available"] is False
    assert degraded_json["persist_methods"]["firmware"]["available"] is False


# ---------------------------------------------------------------------------
# B1.37: Plain-English set_hdr_static luminance errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "expected_phrase"),
    [
        ({"max_luminance_cd_m2": 10.0}, "Peak luminance must be 50"),
        ({"max_luminance_cd_m2": 20000.0}, "Peak luminance must be 50"),
        ({"max_frame_avg_luminance_cd_m2": 20.0}, "Frame-average peak luminance must be 50"),
        ({"min_luminance_cd_m2": 0.5}, "Minimum luminance requires Peak luminance"),
        ({"max_luminance_cd_m2": 1000.0, "min_luminance_cd_m2": 0.0}, "Minimum luminance must be positive"),
        ({"max_luminance_cd_m2": 1000.0, "min_luminance_cd_m2": 10.5}, "Minimum luminance must be positive"),
        ({"clear_max_luminance": True, "max_luminance_cd_m2": 800.0}, "Cannot set and clear Peak luminance"),
        (
            {"clear_max_frame_avg_luminance": True, "max_frame_avg_luminance_cd_m2": 400.0},
            "Cannot set and clear Frame-average peak luminance",
        ),
        (
            {"clear_min_luminance": True, "min_luminance_cd_m2": 0.5},
            "Cannot set and clear Minimum luminance",
        ),
    ],
)
def test_hdr_static_luminance_errors_use_plain_english(kwargs: dict[str, Any], expected_phrase: str) -> None:
    source = parse_edid(edid(cta("e3 06 04 01")))
    with pytest.raises(ValueError) as exc_info:
        set_hdr_static(source, **kwargs)
    message = str(exc_info.value)
    assert expected_phrase in message
    for raw_name in _RAW_LUMINANCE_IDENTIFIERS:
        assert raw_name not in message


# ---------------------------------------------------------------------------
# B1.30: Zero front porch allowed on DTD, rejected on DisplayID
# ---------------------------------------------------------------------------


def test_program_timing_zero_front_porch_allowed_on_dtd_and_rejected_on_displayid() -> None:
    source = parse_edid(edid(displayid()))
    base_manual: dict[str, Any] = {
        "h_front_porch": 0,
        "h_sync_width": 44,
        "h_blanking": 280,
        "h_sync_positive": True,
        "v_front_porch": 0,
        "v_sync_width": 5,
        "v_blanking": 45,
        "v_sync_positive": True,
        "pixel_clock_khz": 148500,
    }
    dtd_result = program_timing(source, 1920, 1080, method="manual", target="base", manual=base_manual)
    added = dtd_result.base.detailed_timings[-1]
    assert added.h_front_porch == 0
    assert added.v_front_porch == 0

    with pytest.raises(ValueError, match="h_front_porch"):
        program_timing(
            source,
            1920,
            1080,
            method="manual",
            target="displayid",
            manual={**base_manual, "v_front_porch": 4},
        )

    with pytest.raises(ValueError, match="v_front_porch"):
        program_timing(
            source,
            1920,
            1080,
            method="manual",
            target="displayid",
            manual={**base_manual, "h_front_porch": 88},
        )


def test_vrr_bounds_preserved_when_drm_vrr_range_raises(lg_g4: EdidData) -> None:
    """Duplicate 0xFD range descriptors make drm_vrr_range raise without dropping HDMI VRR bounds."""
    oled = set_hdmi_forum_features(lg_g4, cinema_vrr=True, qms=True)
    raw = bytearray(oled.raw)
    # Find the 0xFD range descriptor and duplicate it into another base descriptor slot.
    fd_slot = None
    target_slot = None
    for slot in range(4):
        offset = 54 + slot * 18
        if raw[offset : offset + 4] == b"\x00\x00\x00\xfd":
            fd_slot = offset
        elif target_slot is None and raw[offset : offset + 4] in (
            b"\x00\x00\x00\x10",
            b"\x00\x00\x00\xfe",
            b"\x00\x00\x00\xff",
        ):
            target_slot = offset
    if fd_slot is None or target_slot is None:
        raw[54 + 2 * 18 : 54 + 3 * 18] = b"\x00\x00\x00\xfd\x00\x30\x90\x1e\xf0\x41\x01\x0a\x20\x20\x20\x20\x20\x20"
        raw[54 + 3 * 18 : 54 + 4 * 18] = b"\x00\x00\x00\xfd\x00\x30\x90\x1e\xf0\x41\x01\x0a\x20\x20\x20\x20\x20\x20"
    else:
        raw[target_slot : target_slot + 18] = raw[fd_slot : fd_slot + 18]
    raw[127] = (-sum(raw[:127])) & 0xFF
    doc = inspect_document(parse_edid(bytes(raw)))
    assert doc["drm_vrr_range"] is None
    assert doc["vrr_bounds"] is not None
    assert doc["vrr_bounds"]["has_cinema_vrr"] is True
    assert doc["vrr_bounds"]["has_qms"] is True
    assert doc["warnings"]
