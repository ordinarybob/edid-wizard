"""Tests for EDID persistence with simulated services, disk images, boots and connector reads."""

import errno
import hashlib
import io
import json
import os
import subprocess
from functools import partial
from pathlib import Path
from subprocess import run as check_syntax
from unittest.mock import MagicMock

import pytest

from edid_wizard import persist as _persist
from edid_wizard._errors import ConfirmGateError, PersistError
from edid_wizard._naming import (
    extract_card_number as _extract_card_number,
)
from edid_wizard._naming import (
    extract_connector_suffix as _extract_connector_suffix,
)
from edid_wizard._naming import (
    validate_connector as _validate_connector,
)
from edid_wizard.persist import (
    InstallResult,
    _atomic_write_bytes,
    _compute_state_label,
    _guarded_join,
    _install_transaction,
    _validate_edid_data,
    auto_select_method,
    detect_desktop_environment,
    get_firmware_kernel_param,
    get_persistence_status,
    install_firmware_edid,
    install_systemd_override,
    install_udev_override,
    list_firmware_edids,
    remove_firmware_edid,
    remove_systemd_override,
    remove_udev_override,
)
from edid_wizard.persist.apply import apply_installed
from tests.persist_lab import DISPLAY, PORT, Lab, Services, display_variant


@pytest.fixture(autouse=True)
def lab(tmp_path, tmp_path_factory, monkeypatch):
    """Bind old call sites to test-controlled roots, including their new state and helper files."""
    device = Lab(tmp_path, monkeypatch, kernel_root=tmp_path_factory.mktemp("kernel"))
    for method in ("systemd", "udev", "firmware"):
        suffix = "firmware_edid" if method == "firmware" else f"{method}_override"
        for action in ("install", "remove"):
            name = f"{action}_{suffix}"
            options = device.options(method)
            if method == "firmware" and action == "install":
                options["grace_service_dir"] = device.roots.services
            monkeypatch.setitem(globals(), name, partial(getattr(_persist, name), **options))
    monkeypatch.setitem(globals(), "get_persistence_status", partial(
        _persist.get_persistence_status, state_dir=device.roots.state,
        rules_dir=device.roots.rules, edid_dir=device.roots.overrides,
        firmware_dir=device.roots.firmware, service_dir=device.roots.services,
    ))
    return device


def _make_valid_edid(n_blocks: int = 1) -> bytes:
    """Build a structurally valid EDID payload of n_blocks * 128 bytes.

    Satisfies validate_complete_edid: correct header magic, correct
    extension count at byte 126, and per-block checksums summing to 0.
    """
    assert n_blocks >= 1
    base = bytearray(128)
    base[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    base[126] = n_blocks - 1
    base[127] = (-sum(base[:127])) & 0xFF
    payload = bytes(base)
    for _ in range(n_blocks - 1):
        ext = bytearray(128)
        ext[:4] = b"\x02\x03\x04\x00"
        ext[127] = (-sum(ext[:127])) & 0xFF
        payload += bytes(ext)
    return payload


VALID_EDID = DISPLAY
VALID_EDID_256 = _make_valid_edid(2)


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


class TestExtractCardNumber:
    def test_card0(self):
        assert _extract_card_number("card0-HDMI-A-1") == "0"

    def test_card1(self):
        assert _extract_card_number("card1-DP-2") == "1"

    def test_card12(self):
        assert _extract_card_number("card12-eDP-1") == "12"

    def test_invalid_no_card_prefix(self):
        with pytest.raises(ValueError, match="Invalid connector name"):
            _extract_card_number("HDMI-A-1")

    def test_invalid_empty(self):
        with pytest.raises(ValueError, match="Invalid connector name"):
            _extract_card_number("")


class TestExtractConnectorSuffix:
    def test_hdmi(self):
        assert _extract_connector_suffix("card0-HDMI-A-1") == "HDMI-A-1"

    def test_dp(self):
        assert _extract_connector_suffix("card1-DP-2") == "DP-2"

    def test_dvi(self):
        assert _extract_connector_suffix("card0-DVI-D-1") == "DVI-D-1"

    def test_edp(self):
        assert _extract_connector_suffix("card0-eDP-1") == "eDP-1"

    def test_invalid_no_card_prefix(self):
        with pytest.raises(ValueError, match="Invalid connector name"):
            _extract_connector_suffix("HDMI-A-1")

    def test_invalid_empty(self):
        with pytest.raises(ValueError, match="Invalid connector name"):
            _extract_connector_suffix("")


class TestValidateConnector:
    @pytest.mark.parametrize(
        "name",
        [
            "card0-HDMI-A-1",
            "card1-DP-2",
            "card0-DVI-D-1",
            "card0-eDP-1",
            "card2-VGA-1",
        ],
    )
    def test_valid(self, name):
        _validate_connector(name)  # should not raise

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "HDMI-A-1",
            "card0",
            "card0-",
            "../etc/passwd",
            "card0-HDMI-A-1; rm -rf /",
            "card-HDMI-A-1",  # no card number
        ],
    )
    def test_invalid(self, name):
        with pytest.raises(ValueError, match="Invalid connector name"):
            _validate_connector(name)


class TestValidateEdidData:
    def test_valid_128(self):
        _validate_edid_data(_make_valid_edid(1))

    def test_valid_256(self):
        _validate_edid_data(VALID_EDID_256)

    def test_incomplete_extension_is_not_a_complete_display(self):
        with pytest.raises(ValueError, match="Unresolved default extension"):
            _validate_edid_data(VALID_EDID_256[:128] + bytes(128))

    def test_empty(self):
        with pytest.raises(ValueError, match="empty"):
            _validate_edid_data(b"")

    def test_not_multiple_of_128(self):
        with pytest.raises(ValueError, match="multiple of 128"):
            _validate_edid_data(b"\x00" * 100)

    def test_one_byte(self):
        with pytest.raises(ValueError, match="multiple of 128"):
            _validate_edid_data(b"\x00")

    def test_rejects_bad_header_magic(self):
        """Regression (P1.5c): canonical validate_complete_edid rejects
        a 128-byte payload that lacks the EDID header magic, even though
        the legacy length-only check would have accepted it."""
        bad = bytearray(128)
        bad[127] = (-sum(bad[:127])) & 0xFF  # valid checksum
        with pytest.raises(ValueError, match="header magic invalid"):
            _validate_edid_data(bytes(bad))

    def test_rejects_bad_checksum(self):
        """Regression (P1.5c): payload with valid header but wrong
        checksum is rejected by the canonical validator."""
        bad = bytearray(VALID_EDID)
        bad[127] = (bad[127] + 1) & 0xFF  # corrupt checksum
        with pytest.raises(ValueError, match="checksum invalid"):
            _validate_edid_data(bytes(bad))

    def test_rejects_extension_count_mismatch(self):
        """Regression (P1.5c): 256-byte payload that claims 0 extensions
        in byte 126 must be rejected — caught only by canonical validator."""
        base = bytearray(128)
        base[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
        base[126] = 0  # lies: says no extensions, but we append one
        base[127] = (-sum(base[:127])) & 0xFF
        ext = bytearray(128)
        ext[127] = (-sum(ext[:127])) & 0xFF
        with pytest.raises(ValueError, match="extension count mismatch"):
            _validate_edid_data(bytes(base) + bytes(ext))


class TestPersistWritePathRejectsInvalidEdid:
    """Regression (P1.5c): every write entry-point must reject EDID
    payloads that fail validate_complete_edid before touching disk."""

    def test_install_firmware_edid_rejects_bad_header(self, tmp_path):
        bad = bytearray(128)
        bad[127] = (-sum(bad[:127])) & 0xFF
        with pytest.raises(ValueError, match="header magic invalid"):
            install_firmware_edid(
                "card0-HDMI-A-1", bytes(bad), confirm=True,
                firmware_dir=str(tmp_path / "fw"),
            )
        # Disk must remain untouched.
        assert not (tmp_path / "fw" / "card0-HDMI-A-1.bin").exists()

    def test_install_systemd_override_rejects_bad_checksum(
        self, tmp_path, monkeypatch,
    ):
        _mock_subprocess_run(monkeypatch)
        bad = bytearray(VALID_EDID)
        bad[127] = (bad[127] + 1) & 0xFF
        with pytest.raises(ValueError, match="checksum invalid"):
            install_systemd_override(
                "card0-HDMI-A-1", bytes(bad), confirm=True,
                edid_dir=str(tmp_path / "edid"),
                service_dir=str(tmp_path / "svc"),
            )
        assert not (tmp_path / "edid" / "card0-HDMI-A-1.bin").exists()

    def test_install_udev_override_rejects_bad_header(
        self, tmp_path, monkeypatch,
    ):
        _mock_subprocess_run(monkeypatch)
        bad = bytearray(128)
        bad[127] = (-sum(bad[:127])) & 0xFF
        with pytest.raises(ValueError, match="header magic invalid"):
            install_udev_override(
                "card0-HDMI-A-1", bytes(bad), confirm=True,
                edid_dir=str(tmp_path / "edid"),
                rules_dir=str(tmp_path / "rules"),
            )
        assert not (tmp_path / "edid" / "card0-HDMI-A-1.bin").exists()


# ---------------------------------------------------------------------------
# Firmware EDID backend
# ---------------------------------------------------------------------------


class TestInstallFirmwareEdid:
    def test_writes_file(self, tmp_path):
        fw_dir = tmp_path / "firmware"
        result = install_firmware_edid(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            firmware_dir=str(fw_dir),
        )
        # InstallResult supports == against Path (primary path)
        assert result == fw_dir / "card0-HDMI-A-1.bin"
        # Access primary path via .path
        assert result.path.read_bytes() == VALID_EDID

    def test_creates_dir(self, tmp_path):
        fw_dir = tmp_path / "nested" / "firmware"
        install_firmware_edid(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            firmware_dir=str(fw_dir),
        )
        assert fw_dir.is_dir()

    def test_requires_confirm(self):
        with pytest.raises(ValueError, match="confirm=True"):
            install_firmware_edid("card0-HDMI-A-1", VALID_EDID)

    def test_validates_connector(self, tmp_path):
        with pytest.raises(ValueError, match="Invalid connector name"):
            install_firmware_edid(
                "../bad", VALID_EDID, confirm=True,
                firmware_dir=str(tmp_path),
            )

    def test_validates_edid_data(self, tmp_path):
        with pytest.raises(ValueError, match="empty"):
            install_firmware_edid(
                "card0-HDMI-A-1", b"", confirm=True,
                firmware_dir=str(tmp_path),
            )

    def test_validates_edid_data_length(self, tmp_path):
        with pytest.raises(ValueError, match="multiple of 128"):
            install_firmware_edid(
                "card0-HDMI-A-1", b"\x00" * 100, confirm=True,
                firmware_dir=str(tmp_path),
            )

    def test_overwrites_existing(self, tmp_path):
        fw_dir = tmp_path / "firmware"
        install_firmware_edid(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            firmware_dir=str(fw_dir),
        )
        install_firmware_edid(
            "card0-HDMI-A-1", display_variant(), confirm=True,
            firmware_dir=str(fw_dir),
        )
        assert (fw_dir / "card0-HDMI-A-1.bin").read_bytes() == display_variant()


class TestRemoveFirmwareEdid:
    def test_removes_existing(self, tmp_path):
        fw_dir = tmp_path / "firmware"
        fw_dir.mkdir()
        install_firmware_edid(PORT, VALID_EDID, confirm=True, firmware_dir=str(fw_dir))

        result = remove_firmware_edid(
            "card0-HDMI-A-1", confirm=True, firmware_dir=str(fw_dir),
        )
        assert result is True
        assert not (fw_dir / "card0-HDMI-A-1.bin").exists()

    def test_returns_false_nonexistent(self, tmp_path):
        fw_dir = tmp_path / "firmware"
        fw_dir.mkdir()

        result = remove_firmware_edid(
            "card0-HDMI-A-1", confirm=True, firmware_dir=str(fw_dir),
        )
        assert result is False

    def test_requires_confirm(self):
        with pytest.raises(ValueError, match="confirm=True"):
            remove_firmware_edid("card0-HDMI-A-1")

    def test_validates_connector(self, tmp_path):
        with pytest.raises(ValueError, match="Invalid connector name"):
            remove_firmware_edid(
                "../bad", confirm=True, firmware_dir=str(tmp_path),
            )


class TestListFirmwareEdids:
    def test_empty_nonexistent_dir(self, tmp_path):
        result = list_firmware_edids(firmware_dir=str(tmp_path / "nonexistent"))
        assert result == []

    def test_empty_dir(self, tmp_path):
        result = list_firmware_edids(firmware_dir=str(tmp_path))
        assert result == []

    def test_returns_entries(self, tmp_path):
        (tmp_path / "card0-HDMI-A-1.bin").write_bytes(VALID_EDID)
        (tmp_path / "card1-DP-2.bin").write_bytes(VALID_EDID_256)

        result = list_firmware_edids(firmware_dir=str(tmp_path))
        assert len(result) == 2
        assert result[0]["connector"] == "card0-HDMI-A-1"
        assert result[0]["size"] == len(VALID_EDID)
        assert result[1]["connector"] == "card1-DP-2"
        assert result[1]["size"] == 256

    def test_ignores_non_bin_files(self, tmp_path):
        (tmp_path / "card0-HDMI-A-1.bin").write_bytes(VALID_EDID)
        (tmp_path / "readme.txt").write_text("not an edid")

        result = list_firmware_edids(firmware_dir=str(tmp_path))
        assert len(result) == 1

    def test_sorted_output(self, tmp_path):
        (tmp_path / "card1-DP-2.bin").write_bytes(VALID_EDID)
        (tmp_path / "card0-HDMI-A-1.bin").write_bytes(VALID_EDID)

        result = list_firmware_edids(firmware_dir=str(tmp_path))
        connectors = [e["connector"] for e in result]
        assert connectors == ["card0-HDMI-A-1", "card1-DP-2"]


class TestGetFirmwareKernelParam:
    def test_hdmi(self):
        result = get_firmware_kernel_param("card0-HDMI-A-1")
        assert result == "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"

    def test_dp(self):
        result = get_firmware_kernel_param("card1-DP-2")
        assert result == "drm.edid_firmware=DP-2:edid/card1-DP-2.bin"

    def test_invalid_connector(self):
        with pytest.raises(ValueError, match="Invalid connector name"):
            get_firmware_kernel_param("bad-name")


# ---------------------------------------------------------------------------
# Systemd service backend
# ---------------------------------------------------------------------------


def _mock_subprocess_run(monkeypatch):
    mock = Services().run
    monkeypatch.setattr(subprocess, "run", mock)
    return mock


class TestInstallSystemdOverride:
    def test_creates_files(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        svc_dir = tmp_path / "systemd"

        edid_path, service_path = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), service_dir=str(svc_dir),
        )

        assert edid_path.read_bytes() == VALID_EDID
        assert service_path.exists()

    def test_service_content(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        svc_dir = tmp_path / "systemd"

        edid_path, service_path = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), service_dir=str(svc_dir),
        )

        content = service_path.read_text()
        assert "card0-HDMI-A-1" in content
        assert str(edid_path) in content
        assert "/dri/0/HDMI-A-1/edid_override" in content
        assert "Type=oneshot" in content

    def test_service_filename(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        svc_dir = tmp_path / "systemd"

        _, service_path = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), service_dir=str(svc_dir),
        )

        assert service_path.name == "edid-wizard-card0-HDMI-A-1.service"

    def test_requires_confirm(self):
        with pytest.raises(ValueError, match="confirm=True"):
            install_systemd_override("card0-HDMI-A-1", VALID_EDID)

    def test_validates_connector(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        with pytest.raises(ValueError, match="Invalid connector name"):
            install_systemd_override(
                "../bad", VALID_EDID, confirm=True,
                edid_dir=str(tmp_path / "edid"),
                service_dir=str(tmp_path / "svc"),
            )

    def test_validates_edid_data(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        with pytest.raises(ValueError, match="empty"):
            install_systemd_override(
                "card0-HDMI-A-1", b"", confirm=True,
                edid_dir=str(tmp_path / "edid"),
                service_dir=str(tmp_path / "svc"),
            )

    def test_calls_systemctl(self, tmp_path, monkeypatch):
        mock = _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        svc_dir = tmp_path / "systemd"

        install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), service_dir=str(svc_dir),
        )

        name = "edid-wizard-card0-HDMI-A-1.service"
        assert [call.args[0] for call in mock.call_args_list] == [
            ["systemctl", "daemon-reload"],
            ["systemctl", "is-enabled", name],
            ["systemctl", "enable", name],
            ["systemctl", "is-enabled", name],
            ["systemctl", "is-enabled", name],  # Before the final display read.
            ["systemctl", "is-enabled", name],  # After the read, before checking writer ownership.
        ]

    def test_card1_connector(self, tmp_path, monkeypatch):
        """Verify card number extraction works for card1."""
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        svc_dir = tmp_path / "systemd"

        _, service_path = install_systemd_override(
            "card1-DP-2", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), service_dir=str(svc_dir),
        )

        content = service_path.read_text()
        assert "/dri/1/DP-2/edid_override" in content



class TestRemoveSystemdOverride:
    def test_removes_both_files(self, lab):
        result = lab.install("systemd")
        assert lab.remove("systemd")
        assert not any(p.exists() for p in result.paths)

    @pytest.mark.parametrize("already_missing", [False, True])
    def test_debian_missing_unit_after_reload(self, lab, already_missing):
        unit = lab.install("systemd").paths[1]
        if already_missing:
            unit.unlink()
        queries = []

        def manager(cmd, **kwargs):
            if cmd == ["systemctl", "is-enabled", unit.name] and not unit.exists():
                return subprocess.CompletedProcess(cmd, 1, "", "missing unit")
            if cmd[:2] == ["systemctl", "show"]:
                queries.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "not-found\n", "")
            return lab.services.dispatch(cmd, **kwargs)

        lab.services.run.side_effect = manager
        assert lab.remove("systemd")
        query = ["systemctl", "show", "--property=LoadState", "--value", unit.name]
        assert queries == [query] * (2 if already_missing else 1)
        assert not lab.roots.journal(PORT).exists() and not lab.services.enabled

    def test_calls_systemctl_disable(self, lab):
        result = lab.install("systemd")
        lab.services.run.reset_mock()
        assert lab.remove("systemd")
        name = result.paths[1].name
        assert [c.args[0] for c in lab.services.run.call_args_list] == [
            ["systemctl", "is-enabled", name],
            ["systemctl", "disable", name],
            ["systemctl", "is-enabled", name],
            ["systemctl", "daemon-reload"],
            ["systemctl", "is-enabled", name],  # Verify after reload.
        ]

    def test_returns_false_nothing_exists(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        result = remove_systemd_override(
            "card0-HDMI-A-1", confirm=True,
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(tmp_path / "svc"),
        )
        assert result is False

    def test_requires_confirm(self):
        with pytest.raises(ValueError, match="confirm=True"):
            remove_systemd_override("card0-HDMI-A-1")

    def test_validates_connector(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        with pytest.raises(ValueError, match="Invalid connector name"):
            remove_systemd_override(
                "../bad", confirm=True,
                edid_dir=str(tmp_path / "edid"),
                service_dir=str(tmp_path / "svc"),
            )

    def test_refuses_to_remove_unowned_edid_file(self, lab):
        payload = lab.roots.primary(PORT, "systemd")[0]
        payload.parent.mkdir()
        payload.write_bytes(VALID_EDID)
        assert not lab.remove("systemd")
        assert payload.read_bytes() == VALID_EDID


class TestDetectDesktopEnvironment:
    def test_kde_via_xdg(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
        monkeypatch.delenv("DESKTOP_SESSION", raising=False)
        assert detect_desktop_environment() == "KDE"

    def test_gnome_via_xdg(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
        monkeypatch.delenv("DESKTOP_SESSION", raising=False)
        assert detect_desktop_environment() == "GNOME"

    def test_sway_via_xdg(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "sway")
        monkeypatch.delenv("DESKTOP_SESSION", raising=False)
        assert detect_desktop_environment() == "sway"

    def test_hyprland_via_xdg(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "Hyprland")
        monkeypatch.delenv("DESKTOP_SESSION", raising=False)
        assert detect_desktop_environment() == "hyprland"

    def test_kde_via_desktop_session(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "plasma")
        assert detect_desktop_environment() == "KDE"

    def test_gnome_via_desktop_session(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "gnome")
        assert detect_desktop_environment() == "GNOME"

    def test_none_when_nothing_set(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        # Mock subprocess to return no matching processes
        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="bash\npython\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)
        assert detect_desktop_environment() is None

    def test_fallback_to_process_check(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="bash\nplasmashell\npython\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)
        assert detect_desktop_environment() == "KDE"


# ---------------------------------------------------------------------------
# Persistence status
# ---------------------------------------------------------------------------


class TestGetPersistenceStatus:
    def test_nothing_installed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="bash\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)

        status = get_persistence_status(
            "card0-HDMI-A-1",
            firmware_dir=str(tmp_path / "fw"),
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(tmp_path / "svc"),
        )

        assert status["firmware_edid"] is False
        assert status["firmware_edid_path"] is None
        assert status["systemd_service"] is False
        assert status["systemd_service_enabled"] is False
        assert status["systemd_service_path"] is None
        assert status["edid_override_path"] is None

    def test_firmware_installed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
        monkeypatch.setenv("DESKTOP_SESSION", "")

        fw_dir = tmp_path / "fw"
        fw_dir.mkdir()
        (fw_dir / "card0-HDMI-A-1.bin").write_bytes(VALID_EDID)

        status = get_persistence_status(
            "card0-HDMI-A-1",
            firmware_dir=str(fw_dir),
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(tmp_path / "svc"),
        )

        assert status["firmware_edid"] is True
        assert status["firmware_edid_path"] == str(fw_dir / "card0-HDMI-A-1.bin")
        assert status["desktop_environment"] == "KDE"

    def test_systemd_service_installed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")

        svc_dir = tmp_path / "svc"
        svc_dir.mkdir()
        (svc_dir / "edid-wizard-card0-HDMI-A-1.service").write_text("unit")

        edid_dir = tmp_path / "edid"
        edid_dir.mkdir()
        (edid_dir / "card0-HDMI-A-1.bin").write_bytes(VALID_EDID)

        # Mock systemctl is-enabled to return "enabled"
        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="enabled\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)

        status = get_persistence_status(
            "card0-HDMI-A-1",
            firmware_dir=str(tmp_path / "fw"),
            edid_dir=str(edid_dir),
            service_dir=str(svc_dir),
        )

        assert status["systemd_service"] is True
        assert status["systemd_service_path"] == str(
            svc_dir / "edid-wizard-card0-HDMI-A-1.service"
        )
        assert status["systemd_service_enabled"] is True
        assert status["edid_override_path"] == str(edid_dir / "card0-HDMI-A-1.bin")

    def test_invalid_connector_raises(self, tmp_path):
        with pytest.raises(ValueError, match="Invalid connector name"):
            get_persistence_status(
                "../bad",
                firmware_dir=str(tmp_path),
                edid_dir=str(tmp_path),
                service_dir=str(tmp_path),
            )

    def test_udev_rule_installed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="bash\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)

        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()
        (rules_dir / "90-edid-wizard-card0-HDMI-A-1.rules").write_text("rule")

        status = get_persistence_status(
            "card0-HDMI-A-1",
            firmware_dir=str(tmp_path / "fw"),
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(tmp_path / "svc"),
            rules_dir=str(rules_dir),
        )

        assert status["udev_rule"] is True
        assert "90-edid-wizard-card0-HDMI-A-1.rules" in status["udev_rule_path"]


class TestComputeStateLabel:
    """R-S23-1 EXTENDED-1: state_label derivation from the three hex
    signals (persisted / effective / loaded). Pure function — no I/O.

    Method names embed ``state_label`` so ``pytest -k state_label`` picks
    up every case in this class.
    """

    def test_state_label_all_none_returns_none(self):
        assert _compute_state_label(None, None, None) == "none"

    def test_state_label_loaded_only_when_no_persisted(self):
        # Browser has an EDID loaded but nothing on disk yet.
        assert (
            _compute_state_label(None, None, "DEADBEEF")
            == "loaded_only"
        )

    def test_state_label_loaded_only_ignores_effective_when_persisted_absent(self):
        # Edge case: kernel happens to serve something (effective is
        # set) but we never persisted — the GUI cares about persistence
        # state, so the absence of persisted dominates.
        assert (
            _compute_state_label(None, "AABB", "DEADBEEF")
            == "loaded_only"
        )

    def test_state_label_active_matches_persisted_loaded_none(self):
        # Reboot completed: kernel serves exactly the persisted file.
        assert (
            _compute_state_label("ABCD", "ABCD", None)
            == "active_matches_persisted"
        )

    def test_state_label_active_matches_persisted_loaded_also_matches(self):
        # Browser shows the same EDID as on disk and kernel.
        assert (
            _compute_state_label("ABCD", "ABCD", "ABCD")
            == "active_matches_persisted"
        )

    def test_state_label_persisted_pending_reboot_loaded_none(self):
        # File written, kernel hasn't picked it up yet.
        assert (
            _compute_state_label("ABCD", "1234", None)
            == "persisted_pending_reboot"
        )

    def test_state_label_persisted_pending_reboot_loaded_matches_persisted(self):
        # User just committed; browser still matches persisted, kernel
        # lags until reboot.
        assert (
            _compute_state_label("ABCD", "1234", "ABCD")
            == "persisted_pending_reboot"
        )

    def test_state_label_persisted_pending_reboot_effective_none(self):
        # Headless connector or sysfs read failed — kernel state
        # unknown; file is on disk so still report "pending".
        assert (
            _compute_state_label("ABCD", None, None)
            == "persisted_pending_reboot"
        )

    def test_state_label_persisted_drifted_from_loaded(self):
        # Browser has uncommitted edits that differ from disk.
        assert (
            _compute_state_label("ABCD", "ABCD", "9999")
            == "persisted_drifted_from_loaded"
        )

    def test_state_label_persisted_drifted_takes_precedence_over_active(self):
        # Even if persisted == effective, a divergent loaded_hex means
        # the browser has uncommitted edits — that's the user-visible
        # state we want to surface.
        assert (
            _compute_state_label("ABCD", "ABCD", "BEEF")
            == "persisted_drifted_from_loaded"
        )

    def test_state_label_case_insensitive_equality(self):
        # Lowercase compare: "AB" and "ab" must be treated as equal.
        assert (
            _compute_state_label("AB", "ab", None)
            == "active_matches_persisted"
        )

    def test_state_label_case_insensitive_loaded_match(self):
        # Mixed case across all three should still resolve to a single
        # match-state, not a spurious drift.
        assert (
            _compute_state_label("AbCd", "aBcD", "ABCD")
            == "active_matches_persisted"
        )


def _set_cmdline(monkeypatch, line):
    monkeypatch.setattr("edid_wizard.persist.status.open", lambda *a, **kwargs: io.StringIO(line), raising=False)


class TestPersistenceEvidence:
    @pytest.mark.parametrize("with_registration", [False, True])
    @pytest.mark.parametrize("with_current", [False, True])
    def test_never_substitutes_effective_bytes_for_missing_disk_file(
        self, lab, monkeypatch, with_registration, with_current,
    ):
        _set_cmdline(monkeypatch, get_firmware_kernel_param(PORT) if with_current else "ro quiet")
        if with_registration:
            lab.image.register_firmware_file(str(lab.roots.primary(PORT, "firmware")[0]))
            monkeypatch.setattr(_persist, "_resolve_status_initramfs_backend", lambda: lab.image)
        status = lab.status()
        assert status["firmware_kernel_arg_current_boot"] is with_current
        assert status["firmware_initramfs_snippet"] is with_registration
        assert status["effective_hex"] == VALID_EDID.hex()
        assert status["persisted_hex"] is None and status["persisted_hex_source"] is None
        assert not status["firmware_install_effective"] and not status["apply_verified"]
        if with_current:
            assert status["state_label"] == "mismatch_needs_investigation"

    def test_disk_file_supplies_persisted_bytes_when_drm_differs(self, lab, monkeypatch):
        lab.install("firmware", display_variant())
        _set_cmdline(monkeypatch, get_firmware_kernel_param(PORT))
        status = lab.status()
        assert status["persisted_hex"] == display_variant().hex()
        assert status["persisted_hex_source"] == "disk_file"
        assert status["effective_hex"] == DISPLAY.hex()
        assert status["firmware_install_effective"] and not status["apply_verified"]
        assert status["state_label"] == "persisted_pending_reboot"

    def test_returned_file_matches_its_owner_even_while_unplugged(self, lab, monkeypatch):
        candidate = display_variant()
        result = lab.install("systemd", candidate)
        lab.connected = False
        status = lab.status()
        assert status["effective_hex"] is None and not status["apply_verified"]
        assert status["installation_sha256"] == hashlib.sha256(candidate).hexdigest()
        assert status["persisted_hex"] == candidate.hex() and not status["issues"]

        read_bytes = Path.read_bytes
        reads = 0

        def read(path):
            nonlocal reads
            if path == result.path:
                reads += 1
                if reads > 1:  # File changed between checking the owner and returning its bytes.
                    return DISPLAY
            return read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", read)
        changed = lab.status()
        assert changed["installation_sha256"] == status["installation_sha256"]
        assert changed["persisted_hex"] == DISPLAY.hex()
        assert any("differs from the installation record" in issue for issue in changed["issues"])
        assert changed["state_label"] == "mismatch_needs_investigation"

    def test_unreadable_file_cannot_be_verified(self, lab, monkeypatch):
        result = lab.install("firmware")
        _set_cmdline(monkeypatch, get_firmware_kernel_param(PORT))
        read_bytes = Path.read_bytes

        def read(path):
            if path == result.path:
                raise PermissionError("firmware inaccessible")
            return read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", read)
        status = lab.status()
        assert status["persisted_hex"] is None and not status["firmware_install_effective"]
        assert status["effective_hex"] == DISPLAY.hex() and status["issues"]

    def test_matching_owned_firmware_must_also_be_mapped_and_registered(self, lab, monkeypatch):
        result = lab.install("firmware")
        _set_cmdline(monkeypatch, get_firmware_kernel_param(PORT))
        status = lab.status()
        assert status["state_label"] == "active_matches_persisted"
        assert status["firmware_install_effective"] and status["apply_verified"]
        lab.image.unregister_firmware_file(str(result.path))
        assert not lab.status()["firmware_install_effective"]

    @pytest.mark.parametrize("line", [
        "drm.edid_firmware=DP-2:edid/card0-HDMI-A-1.bin",
        "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin.bak",
        "unrelated=edid/card0-HDMI-A-1.bin",
    ])
    def test_kernel_mapping_requires_exact_connector_path_and_parameter(self, lab, monkeypatch, line):
        _set_cmdline(monkeypatch, line)
        assert not lab.status()["firmware_kernel_arg_current_boot"]

    def test_recovery_delegates_to_the_actual_backend(self, lab, monkeypatch):
        monkeypatch.setattr(_persist, "_resolve_status_bootloader_backend", lambda: lab.loader)
        _set_cmdline(monkeypatch, "ro")
        for state in (False, True):
            lab.loader.recovery = state
            assert lab.status()["firmware_recovery_entry"] is state

    def test_blank_grub_helper_is_insufficient(self, tmp_path, lab, monkeypatch):
        from edid_wizard._bootloader_backends import UpdateGrubBackend

        directory = tmp_path / "grub.d"
        directory.mkdir()
        (directory / "99_edid_wizard_recovery").write_text("#!/bin/sh\n")
        defaults = tmp_path / "grub"
        defaults.write_text("")
        backend = UpdateGrubBackend(grub_default_path=str(defaults), grub_d_dir=str(directory))
        monkeypatch.setattr(_persist, "_resolve_status_bootloader_backend", lambda: backend)
        assert not lab.status()["firmware_recovery_entry"]

    def test_arbitrary_bls_sibling_is_insufficient(self, tmp_path, lab, monkeypatch):
        from edid_wizard._bootloader_backends import GrubbyBackend

        entries = tmp_path / "entries"
        entries.mkdir()
        for filename in ("abc-1.conf", "abc-1-edid-recovery.conf"):
            (entries / filename).write_text("linux /v\noptions ro\n")
        backend = GrubbyBackend(entries_dir=str(entries))
        monkeypatch.setattr(_persist, "_resolve_status_bootloader_backend", lambda: backend)
        assert not lab.status()["firmware_recovery_entry"]


class TestInstallUdevOverride:
    def test_creates_files(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        rules_dir = tmp_path / "rules"

        edid_path, rule_path = install_udev_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), rules_dir=str(rules_dir),
        )

        assert edid_path.read_bytes() == VALID_EDID
        assert rule_path.exists()

    def test_rule_content(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        rules_dir = tmp_path / "rules"

        edid_path, rule_path = install_udev_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), rules_dir=str(rules_dir),
        )

        content = rule_path.read_text()
        assert "card0-HDMI-A-1" in content
        assert edid_path.read_bytes() == VALID_EDID
        assert "edid-wizard-apply@card0-HDMI-A-1.service" in content
        assert 'KERNEL=="card0-HDMI-A-1"' in content
        assert 'ACTION=="add|change"' in content

    def test_rule_filename(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        rules_dir = tmp_path / "rules"

        _, rule_path = install_udev_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), rules_dir=str(rules_dir),
        )

        assert rule_path.name == "90-edid-wizard-card0-HDMI-A-1.rules"

    def test_requires_confirm(self):
        with pytest.raises(ValueError, match="confirm=True"):
            install_udev_override("card0-HDMI-A-1", VALID_EDID)

    def test_validates_connector(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        with pytest.raises(ValueError, match="Invalid connector name"):
            install_udev_override(
                "../bad", VALID_EDID, confirm=True,
                edid_dir=str(tmp_path / "edid"),
                rules_dir=str(tmp_path / "rules"),
            )

    def test_validates_edid_data(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        with pytest.raises(ValueError, match="empty"):
            install_udev_override(
                "card0-HDMI-A-1", b"", confirm=True,
                edid_dir=str(tmp_path / "edid"),
                rules_dir=str(tmp_path / "rules"),
            )

    def test_calls_udevadm(self, tmp_path, monkeypatch):
        mock = _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        rules_dir = tmp_path / "rules"

        install_udev_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), rules_dir=str(rules_dir),
        )

        calls = mock.call_args_list
        assert len(calls) == 2
        assert calls[0].args[0] == ["systemctl", "daemon-reload"]
        assert calls[1].args[0] == ["udevadm", "control", "--reload-rules"]

    def test_card1_connector(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        rules_dir = tmp_path / "rules"

        _, rule_path = install_udev_override(
            "card1-DP-2", VALID_EDID, confirm=True,
            edid_dir=str(edid_dir), rules_dir=str(rules_dir),
        )

        content = rule_path.read_text()
        assert 'KERNEL=="card1-DP-2"' in content
        assert 'KERNEL=="card1"' in content
        assert 'KERNEL=="card0"' not in content


class TestRemoveUdevOverride:
    def test_removes_rule_and_edid(self, lab):
        result = lab.install("udev")
        assert lab.remove("udev")
        assert all(not p.exists() for p in result.paths)

    def test_returns_false_nothing_exists(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        result = remove_udev_override(
            "card0-HDMI-A-1", confirm=True,
            edid_dir=str(tmp_path / "edid"),
            rules_dir=str(tmp_path / "rules"),
        )
        assert result is False

    def test_requires_confirm(self):
        with pytest.raises(ValueError, match="confirm=True"):
            remove_udev_override("card0-HDMI-A-1")

    def test_validates_connector(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        with pytest.raises(ValueError, match="Invalid connector name"):
            remove_udev_override(
                "../bad", confirm=True,
                edid_dir=str(tmp_path / "edid"),
                rules_dir=str(tmp_path / "rules"),
            )


# ---------------------------------------------------------------------------
# Auto-select method
# ---------------------------------------------------------------------------


class TestAutoSelectMethod:
    def test_prefers_systemd_over_udev(self, monkeypatch):
        from edid_wizard.persist import _paths

        monkeypatch.setattr(_paths, "uses_systemd_udev", lambda: True)
        mock = MagicMock(
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        )
        monkeypatch.setattr(subprocess, "run", mock)
        # E3.11: prefer systemd on systemd desktops while keeping udev selectable.
        result = auto_select_method()
        assert result[0] == "systemd"
        assert result[1:] == (None, None, False)

    def test_falls_back_to_udev_when_systemd_inactive(self, monkeypatch):
        from edid_wizard.persist import _paths

        monkeypatch.setattr(_paths, "uses_systemd_udev", lambda: False)
        mock = MagicMock(
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        )
        monkeypatch.setattr(subprocess, "run", mock)
        result = auto_select_method()
        assert result[0] == "udev"
        assert result[1:] == (None, None, False)

    def test_falls_back_to_systemd(self, monkeypatch):
        from edid_wizard.persist import _paths

        monkeypatch.setattr(_paths, "uses_systemd_udev", lambda: False)

        def side_effect(cmd, **kwargs):
            if "udevadm" in cmd:
                raise FileNotFoundError("udevadm")
            return subprocess.CompletedProcess([], 0, b"", b"")

        monkeypatch.setattr(subprocess, "run", side_effect)
        result = auto_select_method()
        assert result[0] == "systemd"
        assert result[1:] == (None, None, False)

    def test_falls_back_to_firmware_raises_when_no_bootloader(self, monkeypatch):
        # W9a contract: lockdown off + neither udevadm nor systemctl
        # available → firmware path probe. With no bootloader tools
        # installed, NoSupportedBootloaderError is raised (previously
        # this case silently returned "firmware" — a phantom contract,
        # since install_firmware_edid would have failed anyway).
        def side_effect(cmd, **kwargs):
            raise FileNotFoundError("not found")

        monkeypatch.setattr(subprocess, "run", side_effect)
        # find_executable returns None for every bootloader/initramfs tool
        # in the unit-test env, so the cascades will all fail.
        monkeypatch.setattr(
            "edid_wizard._subprocess.find_executable",
            lambda name: None,
        )
        monkeypatch.setattr(
            "edid_wizard._bootloader_backends._active_loader_is_systemd_boot",
            lambda *a, **k: False,
        )
        monkeypatch.setattr(
            "edid_wizard.persist.detect_lockdown_mode",
            lambda: None,
        )
        monkeypatch.setattr(
            "edid_wizard._extra_bootloaders._active_loader_product",
            lambda *a, **k: None,
        )
        monkeypatch.setattr(
            "edid_wizard._extra_bootloaders.LIMINE_CONF_CANDIDATES",
            (),
        )
        monkeypatch.setattr(
            "edid_wizard._extra_bootloaders._is_readable_regular_file",
            lambda *a, **k: False,
        )
        from edid_wizard._errors import NoSupportedBootloaderError

        with pytest.raises(NoSupportedBootloaderError):
            auto_select_method()

    def test_r3_bootloader_constructor_raise_surfaces(self, monkeypatch):
        """R3 regression: a BootloaderBackend whose probe() returns True
        but whose __init__ raises RuntimeError must NOT be silently
        skipped + fallen-through-to-next. Pre-W1 auto_select_method
        propagated the RuntimeError directly; post-W1-B refactor it
        was silently swallowed by the cascade primitive's
        on_construct_error=None default. Post-fix: the construct
        failure is surfaced as NoSupportedBootloaderError chained from
        the original RuntimeError.

        Bug shape pinned: a RuntimeError-raising backend silently
        no-ops + falls through to the next cascade entry, so an
        operator-facing config error becomes invisible.
        """
        monkeypatch.setattr(
            "edid_wizard.persist.detect_lockdown_mode",
            lambda: "integrity",
        )

        from edid_wizard._errors import NoSupportedBootloaderError
        from edid_wizard.persist import cascade as _cascade

        class _ExplodingGrubby:
            @classmethod
            def probe(cls) -> bool:
                return True

            def __init__(self) -> None:
                raise RuntimeError("test: constructor exploded")

        # Replace the first entry of the bootloader cascade so we
        # exercise the first_probing_backend call site without
        # touching the real GrubbyBackend module.
        monkeypatch.setattr(
            _cascade, "_BOOTLOADER_BACKEND_CASCADE",
            (_ExplodingGrubby,),
        )

        with pytest.raises(NoSupportedBootloaderError) as exc_info:
            auto_select_method()
        # __cause__ preserves the original RuntimeError so the
        # operator can see WHICH backend broke + WHY.
        assert isinstance(exc_info.value.__cause__, RuntimeError)
        assert "constructor exploded" in str(exc_info.value.__cause__)

    def test_r3_initramfs_constructor_raise_surfaces(self, monkeypatch):
        """R3 regression mirror: same bug shape on the initramfs
        cascade — a probe-True / __init__-raises InitramfsBackend must
        surface, not silently fall through.
        """
        monkeypatch.setattr(
            "edid_wizard.persist.detect_lockdown_mode",
            lambda: "integrity",
        )

        from edid_wizard._errors import NoSupportedInitramfsError
        from edid_wizard.persist import cascade as _cascade

        # Give the bootloader cascade a trivial winner so we reach
        # the initramfs cascade.
        class _OkBootloader:
            supports_recovery_entry = False

            @classmethod
            def probe(cls) -> bool:
                return True

            def __init__(self) -> None:
                pass

        class _ExplodingDracut:
            @classmethod
            def probe(cls) -> bool:
                return True

            def __init__(self) -> None:
                raise RuntimeError("test: initramfs ctor exploded")

        monkeypatch.setattr(
            _cascade, "_BOOTLOADER_BACKEND_CASCADE",
            (_OkBootloader,),
        )
        monkeypatch.setattr(
            _cascade, "_INITRAMFS_BACKEND_CASCADE",
            (_ExplodingDracut,),
        )

        with pytest.raises(NoSupportedInitramfsError) as exc_info:
            auto_select_method()
        assert isinstance(exc_info.value.__cause__, RuntimeError)
        assert "initramfs ctor exploded" in str(exc_info.value.__cause__)


# ---------------------------------------------------------------------------
# W8.H — Fedora 44 + Secure Boot live-test bug fixes
# ---------------------------------------------------------------------------


class TestW8HBug1AutoSelectLockdown:
    """Bug 1: auto_select_method must prefer 'firmware' under kernel lockdown."""

    def test_auto_select_picks_firmware_under_lockdown(self, monkeypatch, lab):
        """When detect_lockdown_mode returns a mode, udev/systemd are
        skipped and the firmware-backend cascade runs."""
        monkeypatch.setattr(
            "edid_wizard.persist.detect_lockdown_mode",
            lambda: "integrity",
        )
        # Stub bootloader + initramfs cascades to win on the first
        # candidate so we can assert ("firmware", ...) is returned.
        monkeypatch.setattr(
            "edid_wizard.persist.GrubbyBackend.probe",
            classmethod(lambda cls: True),
        )
        monkeypatch.setattr(
            "edid_wizard.persist.DracutBackend.probe",
            classmethod(lambda cls: True),
        )
        monkeypatch.setattr(
            "edid_wizard._initramfs_backends.select_image_backend", lambda loader, candidates: lab.image,
        )
        result = auto_select_method()
        assert result[0] == "firmware"
        assert result[1] is not None  # bootloader instance
        assert result[2] is not None  # initramfs instance
        assert result[3] is True       # supports_recovery_entry

    def test_auto_select_keeps_existing_logic_when_no_lockdown(
        self, monkeypatch,
    ):
        """When lockdown is inactive, systemd > udev > firmware precedence applies."""
        from edid_wizard.persist import _paths

        monkeypatch.setattr(
            "edid_wizard.persist.detect_lockdown_mode",
            lambda: None,
        )
        monkeypatch.setattr(_paths, "uses_systemd_udev", lambda: True)
        monkeypatch.setattr(
            subprocess, "run",
            lambda *a, **k: subprocess.CompletedProcess([], 0, b"", b""),
        )
        result = auto_select_method()
        assert result[0] == "systemd"
        monkeypatch.setattr(_paths, "uses_systemd_udev", lambda: False)
        assert auto_select_method()[0] == "udev"


class TestW8HBug2UdevRefusesUnderLockdown:
    """Bug 2: install_udev_override must refuse under lockdown and the
    rule template must no longer silently swallow EPERM."""

    def test_install_udev_refuses_under_lockdown(self, tmp_path, monkeypatch):
        from edid_wizard._errors import LockdownActiveError
        monkeypatch.setattr(
            "edid_wizard.persist.detect_lockdown_mode",
            lambda: "integrity",
        )
        # SEC-C-MAJOR (R-S23-3): exception-type symmetry — both lockdown
        # gates now raise LockdownActiveError (a ValueError subclass).
        with pytest.raises(LockdownActiveError, match="kernel lockdown"):
            install_udev_override(
                "card0-HDMI-A-1", VALID_EDID, confirm=True,
                edid_dir=str(tmp_path / "edid"),
                rules_dir=str(tmp_path / "rules"),
            )
        # The error must point the user at the working alternative.
        with pytest.raises(LockdownActiveError, match="firmware installation"):
            install_udev_override(
                "card0-HDMI-A-1", VALID_EDID, confirm=True,
                edid_dir=str(tmp_path / "edid"),
                rules_dir=str(tmp_path / "rules"),
            )

    def test_udev_rule_template_no_silent_failure(self):
        """The rule template must not contain '|| true' or '2>/dev/null' —
        either one swallows the EPERM that lockdown raises, turning the
        install into a cosmetic no-op."""
        from edid_wizard.persist import _UDEV_RULE_TEMPLATE

        assert "|| true" not in _UDEV_RULE_TEMPLATE
        assert "2>/dev/null" not in _UDEV_RULE_TEMPLATE


class TestFirmwareIntegration:
    def test_install_records_mapping_registration_and_generated_image(self, lab):
        result = lab.install("firmware", bootloader=lab.loader, initramfs=lab.image)
        arg = get_firmware_kernel_param(PORT)
        assert lab.loader.preflights == [arg]
        assert lab.loader.args == {arg}
        assert lab.image.registered == {str(result.path)}
        assert lab.image.regenerate_calls == 1
        assert lab.image.images == {str(result.path): VALID_EDID}
        assert result.activation == "image_verified"
        assert result.backup_path.exists()

    @pytest.mark.parametrize("missing", ["bootloader", "initramfs"])
    def test_missing_backend_never_leaves_file_only_success(self, lab, missing):
        pair = {"bootloader": lab.loader, "initramfs": lab.image}
        del pair[missing]
        with pytest.raises(ValueError, match="both"):
            lab.install("firmware", **pair)
        assert not lab.roots.primary(PORT, "firmware")[0].exists()
        assert not lab.image.registered and not lab.loader.args

    @pytest.mark.parametrize("missing", ["NoSupportedBootloaderError", "NoSupportedInitramfsError"])
    def test_no_legacy_fallback_when_backend_unavailable(self, lab, monkeypatch, missing):
        error = getattr(_persist, missing)
        monkeypatch.setattr(_persist, "firmware_backends", MagicMock(side_effect=error("unavailable")))
        with pytest.raises(error):
            lab.install("firmware")
        assert not lab.roots.primary(PORT, "firmware")[0].exists()
        assert not lab.services.run.called

    def test_remove_reverses_both_registration_and_compiled_payload(self, lab):
        lab.install("firmware")
        assert lab.remove("firmware")
        assert not lab.loader.args and not lab.image.registered and not lab.image.images
        assert lab.image.regenerate_calls == 2
        assert lab.loader.remove_calls == 1 and not lab.loader.recovery

    @pytest.mark.parametrize("owner,step", [
        ("loader", "add_kernel_arg"), ("image", "register_firmware_file"), ("image", "regenerate"),
        ("loader", "install_recovery_entry"),
    ])
    def test_install_compensates_partial_backend_failures(self, lab, monkeypatch, owner, step):
        adapter = getattr(lab, owner)
        real = getattr(adapter, step)

        def fail(*args):
            real(*args)
            raise PermissionError("injected partial write")

        monkeypatch.setattr(adapter, step, fail)
        with pytest.raises(PermissionError, match="partial write"):
            lab.install("firmware")
        assert not lab.loader.args and not lab.loader.recovery
        assert not lab.image.images and not lab.image.registered
        assert all(not p.exists() for p in lab.roots.primary(PORT, "firmware"))

    @pytest.mark.parametrize("owner,step", [
        ("loader", "remove_kernel_arg"), ("image", "unregister_firmware_file"), ("image", "regenerate"),
        ("loader", "remove_recovery_entry"),
    ])
    def test_remove_compensates_partial_backend_failures(self, lab, monkeypatch, owner, step):
        result = lab.install("firmware")
        adapter = getattr(lab, owner)
        real = getattr(adapter, step)

        def fail(*args):
            real(*args)
            raise PermissionError("injected removal failure")

        monkeypatch.setattr(adapter, step, fail)
        with pytest.raises(PermissionError, match="removal failure"):
            lab.remove("firmware")
        assert lab.loader.args == {get_firmware_kernel_param(PORT)} and lab.loader.recovery
        assert lab.image.images == {str(result.path): VALID_EDID}
        assert lab.image.registered == {str(result.path)}
        assert result.path.read_bytes() == VALID_EDID and lab.roots.record(PORT).exists()

    def test_recovery_entry_receives_correct_prefix(self, lab):
        lab.install("firmware")
        assert lab.loader.installed_with == ["drm.edid_firmware="]
        assert lab.loader.has_recovery_entry()

    def test_unadvertised_recovery_is_skipped(self, lab):
        lab.loader.supports_recovery_entry = False
        lab.install("firmware")
        assert not lab.loader.installed_with and not lab.loader.has_recovery_entry()
        lab.remove("firmware")
        assert not lab.loader.remove_calls

    def test_broken_recovery_is_not_silently_accepted(self, lab, monkeypatch):
        monkeypatch.setattr(lab.loader, "install_recovery_entry", MagicMock(side_effect=NotImplementedError))
        with pytest.raises(NotImplementedError):
            lab.install("firmware")
        assert not lab.loader.args and not lab.image.registered
        assert not lab.roots.primary(PORT, "firmware")[0].exists()

    def test_unverified_recovery_rolls_back(self, lab, monkeypatch):
        monkeypatch.setattr(lab.loader, "has_recovery_entry", lambda: False)
        with pytest.raises(_persist.BootloaderInvocationError):
            lab.install("firmware")
        assert not lab.loader.args and not lab.image.registered

    def test_installed_pair_must_match_on_removal(self, lab):
        result = lab.install("firmware")
        with pytest.raises(PersistError, match="original bootloader"):
            lab.remove("firmware", bootloader=MagicMock(), initramfs=lab.image)
        assert result.path.exists() and lab.loader.recovery


class TestW9bMarkerPaths:
    """W9b: per-connector marker file path generators use the udev- prefix
    so they coexist with W8.G bare-form markers without collision."""

    def test_pending_path(self, tmp_path):
        from edid_wizard.persist import _udev_pending_path
        result = _udev_pending_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        assert result == tmp_path / "udev-pending-card1-HDMI-A-1"

    def test_install_bootid_path(self, tmp_path):
        from edid_wizard.persist import _udev_install_bootid_path
        result = _udev_install_bootid_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        assert result == tmp_path / "udev-install-bootid-card1-HDMI-A-1"

    def test_last_apply_bootid_path(self, tmp_path):
        from edid_wizard.persist import _udev_last_apply_bootid_path
        result = _udev_last_apply_bootid_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        assert result == tmp_path / "udev-last-apply-bootid-card1-HDMI-A-1"

    def test_permanent_path(self, tmp_path):
        from edid_wizard.persist import _udev_permanent_path
        result = _udev_permanent_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        assert result == tmp_path / "udev-permanent-card1-HDMI-A-1"

    def test_paths_collision_free_with_w8g(self, tmp_path):
        """W9 design requires udev- prefix prevents collision with W8.G
        bare-form `pending-<connector>` etc."""
        from edid_wizard.persist import (
            _grace_bootid_path,
            _grace_marker_path,
            _udev_install_bootid_path,
            _udev_pending_path,
        )
        w8g_pending = _grace_marker_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        w8g_bootid = _grace_bootid_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        oneshot_pending = _udev_pending_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        oneshot_bootid = _udev_install_bootid_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        # No overlap.
        assert w8g_pending != oneshot_pending
        assert w8g_bootid != oneshot_bootid
        # And neither set has the udev- prefix accidentally appearing in
        # the wrong location.
        assert "udev-" not in w8g_pending.name
        assert oneshot_pending.name.startswith("udev-")


class TestW9bNamingHelpers:
    def test_apply_script_name(self):
        from edid_wizard.persist import _udev_apply_script_name
        assert _udev_apply_script_name("card1-HDMI-A-1") == (
            "edid-wizard-apply-card1-HDMI-A-1"
        )

    def test_apply_service_name(self):
        from edid_wizard.persist import _udev_apply_service_name
        assert _udev_apply_service_name("card1-HDMI-A-1") == (
            "edid-wizard-apply@card1-HDMI-A-1.service"
        )


class TestCheckNoOtherGracePending:
    """W9b: flock-protected cross-mode collision check."""

    def test_passes_when_no_markers(self, tmp_path):
        from edid_wizard.persist import _check_no_other_grace_pending
        with _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            pass
        # No exception = pass.

    def test_refuses_when_w8g_pending_exists(self, tmp_path):
        from edid_wizard.persist import _check_no_other_grace_pending
        (tmp_path / "pending-card1-HDMI-A-1").write_text("", encoding="utf-8")
        with pytest.raises(ValueError, match="grace install pending"), _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            pass

    def test_refuses_when_w8g_install_bootid_exists(self, tmp_path):
        from edid_wizard.persist import _check_no_other_grace_pending
        (tmp_path / "install-bootid-card1-HDMI-A-1").write_text(
            "", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="grace install pending"), _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            pass

    def test_refuses_when_oneshot_pending_exists(self, tmp_path):
        from edid_wizard.persist import _check_no_other_grace_pending
        (tmp_path / "udev-pending-card1-HDMI-A-1").write_text(
            "", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="udev oneshot install pending"), _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            pass

    def test_refuses_when_oneshot_install_bootid_exists(self, tmp_path):
        from edid_wizard.persist import _check_no_other_grace_pending
        (tmp_path / "udev-install-bootid-card1-HDMI-A-1").write_text(
            "", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="udev oneshot install pending"), _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            pass

    def test_refuses_when_oneshot_permanent_exists(self, tmp_path):
        from edid_wizard.persist import _check_no_other_grace_pending
        (tmp_path / "udev-permanent-card1-HDMI-A-1").write_text(
            "", encoding="utf-8"
        )
        with pytest.raises(ValueError, match="udev oneshot install pending"), _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            pass

    def test_refuses_when_lock_already_held(self, tmp_path):
        """Concurrent install attempt → flock LOCK_NB fails →
        BlockingIOError → wrapped as ValueError."""
        from edid_wizard.persist import (
            _check_no_other_grace_pending,
            _install_lock_path,
        )
        # Manually acquire the lock to simulate a concurrent install.
        lock_path = _install_lock_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        tmp_path.mkdir(parents=True, exist_ok=True)
        import fcntl

        held_fd = os.open(
            str(lock_path), os.O_RDWR | os.O_CREAT, 0o600
        )
        fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(ValueError, match="concurrent install"), _check_no_other_grace_pending(
                "card1-HDMI-A-1", state_dir=str(tmp_path)
            ):
                pass
        finally:
            fcntl.flock(held_fd, fcntl.LOCK_UN)
            os.close(held_fd)

    def test_releases_lock_on_exit(self, tmp_path):
        """The advisory lock is released when the context manager exits
        normally, so a subsequent install can acquire it."""
        from edid_wizard.persist import _check_no_other_grace_pending
        with _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            pass
        # Should succeed again with no marker conflicts.
        with _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            pass

    def test_releases_lock_on_exception(self, tmp_path):
        """If the inside of the context raises, the lock still releases."""
        from edid_wizard.persist import _check_no_other_grace_pending
        with pytest.raises(RuntimeError), _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            raise RuntimeError("inside-context failure")
        # Subsequent acquisition succeeds.
        with _check_no_other_grace_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        ):
            pass

    def test_different_connectors_lock_independently(self, tmp_path):
        """Per-connector lock files mean a hold on card1 doesn't block
        card2."""
        from edid_wizard.persist import (
            _check_no_other_grace_pending,
            _install_lock_path,
        )
        lock_path_a = _install_lock_path(
            "card1-HDMI-A-1", state_dir=str(tmp_path)
        )
        tmp_path.mkdir(parents=True, exist_ok=True)
        import fcntl

        held_fd = os.open(
            str(lock_path_a), os.O_RDWR | os.O_CREAT, 0o600
        )
        fcntl.flock(held_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            # card2-DP-1's lock is a different inode → no conflict.
            with _check_no_other_grace_pending(
                "card2-DP-1", state_dir=str(tmp_path)
            ):
                pass
        finally:
            fcntl.flock(held_fd, fcntl.LOCK_UN)
            os.close(held_fd)


# ---------------------------------------------------------------------------
# W9b chunk 2: oneshot udev rule + systemd template + apply script renders

class TestUdevOneshotRuleTemplate:
    def test_render_dispatches_without_waiting_for_hardware_activity(self):
        rule = _persist.render_udev_oneshot_rule(PORT)
        assert "/usr/bin/systemctl --no-block start edid-wizard-apply@card0-HDMI-A-1.service" in rule
        assert "SYSTEMD_WANTS" not in rule and "/bin/sh" not in rule and "edid_override" not in rule

    def test_render_handles_exact_connector_and_card_change_events(self):
        rule = _persist.render_udev_oneshot_rule(PORT)
        assert 'SUBSYSTEM=="drm", ACTION=="add|change", KERNEL=="card0-HDMI-A-1"' in rule
        assert 'ACTION=="change", KERNEL=="card0", ENV{HOTPLUG}=="1"' in rule
        assert "$env{CONNECTOR} = $attr{card0-HDMI-A-1/connector_id}" in rule
        assert "*HDMI-A-1" not in rule and "card0*" not in rule

    def test_render_validates_connector(self):
        from edid_wizard.persist import render_udev_oneshot_rule
        with pytest.raises(ValueError, match="Invalid connector name"):
            render_udev_oneshot_rule("../bad")

    def test_oneshot_rule_filename_distinct_from_existing(self):
        from edid_wizard.persist import _udev_oneshot_rule_name, _udev_rule_name
        regular = _udev_rule_name("card1-HDMI-A-1")
        oneshot = _udev_oneshot_rule_name("card1-HDMI-A-1")
        assert regular != oneshot
        assert "oneshot" in oneshot
        assert oneshot.endswith(".rules")


class TestUdevApplyServiceUnit:
    def test_uses_lowercase_i_in_execstart(self):
        """OQ12 finding: %I un-escapes hyphens into slashes; %i
        preserves the literal hyphens used in connector sysnames."""
        from edid_wizard.persist import render_udev_apply_service_unit
        unit = render_udev_apply_service_unit()
        assert "ExecStart=/usr/local/sbin/edid-wizard-apply-%i" in unit
        assert "Description=EDID Wizard apply for %i" in unit

    def test_oneshot_type_no_remainafterexit(self):
        from edid_wizard.persist import render_udev_apply_service_unit
        unit = render_udev_apply_service_unit()
        assert "Type=oneshot" in unit
        assert "RemainAfterExit=no" in unit

    def test_requires_mounts_for_state_dirs(self):
        from edid_wizard.persist import render_udev_apply_service_unit
        unit = render_udev_apply_service_unit()
        assert "RequiresMountsFor=/var/lib/edid-wizard /etc/edid-wizard" in unit


class TestUdevApplyScriptRender:
    def test_bound_script_uses_exact_per_connector_paths(self, lab):
        result = lab.install("udev")
        script = result.paths[2].read_text()
        assert script.startswith("#!/bin/sh\n")
        assert f"{lab.roots.overrides}/{PORT}.bin" in script
        assert f"exec /usr/bin/python3 -I -m edid_wizard.persist.apply {PORT} " in script
        assert f"--state-dir={lab.roots.state} --installation-id={result.installation_id}\n" in script
        assert "$1" not in script and "$@" not in script

    def test_permanent_apply_does_not_consume_marker(self, lab):
        result = lab.install("udev", display_variant(), oneshot=True)
        assert _persist.confirm_oneshot(PORT, confirm=True, state_dir=lab.roots.state)
        permanent_rule = lab.roots.primary(PORT, "udev")[1]
        before = permanent_rule.read_bytes()
        assert not lab.roots.trial_files(PORT)[3].exists()
        lab.active = DISPLAY
        assert apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
        assert permanent_rule.read_bytes() == before and len(lab.writes) == 2

    def test_pending_consumed_and_application_witness_names_exact_generation(self, lab):
        result = lab.install("udev", display_variant(), oneshot=True)
        pending, installed, applied, permanent, claim = lab.roots.trial_files(PORT)
        assert not pending.exists() and not permanent.exists() and not claim.exists()
        assert installed.read_bytes() == applied.read_bytes()
        witness = json.loads(applied.read_bytes())
        assert witness["installation_id"] == result.installation_id and witness["boot_id"] == lab.boot
        assert witness["connector"] == PORT
        assert not apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
        assert len(lab.writes) == 1

    @pytest.mark.skipif(not Path("/bin/sh").is_file(), reason="POSIX shell syntax checker required")
    def test_sh_n_syntax_check(self, tmp_path):
        """Property test: the rendered script body must be valid POSIX
        shell (caught by `sh -n`)."""
        from edid_wizard.persist import render_udev_apply_script
        body = render_udev_apply_script(
            "card1-HDMI-A-1",
            state_dir=str(tmp_path / "state"),
            edid_dir=str(tmp_path / "edid"),
        )
        r = check_syntax(
            ["/bin/sh", "-n"], input=body, text=True, capture_output=True,
        )
        assert r.returncode == 0, (
            f"sh -n failed:\nstderr: {r.stderr}\nscript:\n{body}"
        )

    def test_validates_connector(self, tmp_path):
        from edid_wizard.persist import render_udev_apply_script
        with pytest.raises(ValueError, match="Invalid connector name"):
            render_udev_apply_script(
                "../bad",
                state_dir=str(tmp_path / "state"),
                edid_dir=str(tmp_path / "edid"),
            )

class TestInstallUdevOverrideOneshot:
    def test_published_paths_and_activation(self, lab):
        result = lab.install("udev", display_variant(), oneshot=True)
        expected = lab.roots.primary(PORT, "udev", oneshot=True) + lab.roots.trial_files(PORT)[1:3]
        assert result.paths == expected and all(p.exists() for p in expected)
        assert lab.writes == [(PORT, display_variant())] and result.apply_verified
        assert not result.trigger_fired and result.activation == "applied"
        assert "trigger" not in [word for call in lab.services.run.call_args_list for word in call.args[0]]
        status = lab.status()
        assert status["pending_confirmation"] and status["udev_rule"] and status["udev_oneshot"]
        assert status["apply_verified"] and status["installation_id"] == result.installation_id

    def test_oneshot_and_install_grace_mutually_exclusive(self, lab):
        with pytest.raises(ValueError, match="mutually exclusive"):
            lab.install("udev", oneshot=True, install_grace=True)
        assert not lab.writes and not lab.services.run.called

    @pytest.mark.parametrize("method", ["firmware", "systemd", "udev"])
    @pytest.mark.parametrize("grace", [True, False])
    def test_oneshot_cannot_displace_earlier_writer(self, lab, method, grace):
        result = lab.install(method, install_grace=grace)
        before = {p: p.read_bytes() for p in result.paths}
        lab.services.run.reset_mock()
        with pytest.raises(ValueError):
            lab.install("udev", display_variant(), oneshot=True)
        assert {p: p.read_bytes() for p in result.paths} == before
        assert not lab.services.run.called and not lab.writes

    @pytest.mark.parametrize("method", ["firmware", "systemd", "udev"])
    @pytest.mark.parametrize("grace", [True, False])
    def test_oneshot_blocks_all_ordinary_and_grace_installs(self, lab, method, grace):
        result = lab.install("udev", display_variant(), oneshot=True)
        before = {p: p.read_bytes() for p in result.paths}
        lab.services.run.reset_mock()
        with pytest.raises(ValueError, match="oneshot install pending.*Confirm.*remove"):
            lab.install(method, install_grace=grace)
        assert {p: p.read_bytes() for p in result.paths} == before
        assert not lab.services.run.called and len(lab.writes) == 1

    @pytest.mark.parametrize("marker", range(5))
    def test_each_single_oneshot_marker_blocks_activation_and_rehearsal(self, lab, marker):
        path = lab.roots.trial_files(PORT)[marker]
        path.parent.mkdir()
        path.write_bytes(b"old")
        with pytest.raises(ValueError, match="oneshot"):
            lab.install("udev", oneshot=True)
        with pytest.raises(ValueError, match="oneshot"):
            lab.rehearse()
        assert path.read_bytes() == b"old"
        assert not lab.services.run.called and not lab.writes

    @pytest.mark.parametrize("marker", range(3))
    def test_cross_mode_collision_has_no_payload_or_service_side_effect(self, lab, marker):
        path = lab.roots.grace_files(PORT)[marker]
        path.parent.mkdir()
        path.write_bytes(b"old")
        with pytest.raises(ValueError, match="grace install pending"):
            lab.install("udev", oneshot=True)
        assert path.read_bytes() == b"old" and not lab.services.run.called
        assert all(not p.exists() for p in lab.roots.primary(PORT, "udev", oneshot=True))

    def test_ordinary_udev_install_has_no_one_shot_markers_or_trigger(self, lab):
        result = lab.install("udev")
        assert all(not p.exists() for p in lab.roots.trial_files(PORT))
        assert not result.trigger_fired and not lab.writes
        assert result.activation == "rules_loaded" and not result.apply_verified

    @pytest.mark.parametrize("oneshot", [False, True])
    def test_service_uses_actual_state_override_and_helper_directories(self, lab, oneshot):
        result = lab.install("udev", oneshot=oneshot)
        unit = result.paths[3].read_text()
        assert f"RequiresMountsFor={lab.roots.state} {lab.roots.overrides} {lab.roots.scripts}" in unit
        assert f"ExecStart={lab.roots.scripts}/edid-wizard-apply-{PORT}\n" in unit
        assert result.paths[3].name == f"edid-wizard-apply@{PORT}.service"

    @pytest.mark.parametrize("failure", [FileNotFoundError("udevadm"), 1, subprocess.TimeoutExpired("udevadm", 30)])
    def test_reload_failures_never_report_trial_success(self, lab, failure):
        lab.services.failures[("udevadm", "control", "--reload-rules")] = failure
        with pytest.raises((FileNotFoundError, PersistError, subprocess.TimeoutExpired)):
            lab.install("udev", oneshot=True)
        assert not lab.writes and not lab.roots.record(PORT).exists()
        assert all(not p.exists() for p in lab.roots.primary(PORT, "udev", oneshot=True))

    def test_trigger_fired_defaults_false(self, tmp_path):
        assert not InstallResult(True, tmp_path / "file", "action").trigger_fired


class TestConfirmOneshotGate:
    @staticmethod
    def keep(lab, **kwargs):
        return _persist.confirm_oneshot(PORT, confirm=True, state_dir=lab.roots.state, **kwargs)

    def test_accept_writes_permanent_marker_and_is_idempotent(self, lab):
        from edid_wizard.persist import _state

        result = lab.install("udev", display_variant(), oneshot=True)
        assert self.keep(lab, expected_installation_id=result.installation_id)
        permanent_rule = lab.roots.primary(PORT, "udev")[1]
        assert permanent_rule.exists()
        assert all(not p.exists() for p in lab.roots.trial_files(PORT))
        record = _state.read_installation(PORT, lab.roots.state)
        assert record is not None and not record.oneshot
        assert not lab.status()["pending_confirmation"]

    @staticmethod
    def _legacy_kept_oneshot(lab):
        from edid_wizard.persist import _io, _state, oneshot

        result = lab.install("udev", display_variant(), oneshot=True)
        roots = lab.roots
        record = _state.read_installation(PORT, roots.state)
        assert record is not None
        permanent = roots.trial_files(PORT)[3]
        backup_digest = record.artifacts.get(str(record.backup))
        with _io.Transaction(roots, PORT, record.files, "udev").protect() as tx:
            tx.retain_backup(PORT, record.installation_id)
            tx.publish(permanent, oneshot.witness(record, record.boot))
            record.activation = "confirmed"
            record.publish(tx, backup_digest=backup_digest)
        return result

    @pytest.mark.parametrize("marker", range(5))
    def test_replacement_requires_intact_confirmed_witnesses_and_no_claims(self, lab, marker):
        result = self._legacy_kept_oneshot(lab)
        trial = lab.roots.trial_files(PORT)
        trial[marker].write_bytes(b"old")
        before = {p: p.read_bytes() for p in (*result.paths, *trial, result.backup_path, lab.roots.record(PORT))
                  if p.exists()}
        assert not lab.status()["apply_verified"]
        lab.services.run.reset_mock()
        with pytest.raises(ConfirmGateError, match="Permanent one-shot marker"):
            lab.install("udev", expected_previous_installation_id=result.installation_id)
        assert {p: p.read_bytes() for p in before} == before
        assert not lab.services.run.called and len(lab.writes) == 1

    def test_confirmed_oneshot_replacement_requires_the_reviewed_id_and_same_dispatcher(self, lab, monkeypatch):
        result = self._legacy_kept_oneshot(lab)
        options = dict(expected_previous_installation_id=result.installation_id)
        lab.services.run.reset_mock()
        with pytest.raises(ConfirmGateError, match="previous installation ID"):
            lab.install("udev")
        with pytest.raises(ConfirmGateError, match="prior installation changed"):
            lab.install("udev", expected_previous_installation_id="0" * 32)
        with pytest.raises(ValueError, match="trial mode"):
            lab.install("udev", oneshot=True, **options)
        monkeypatch.setattr("edid_wizard.persist._paths.uses_systemd_udev", lambda: False)
        with pytest.raises(ValueError, match="Service management changed"):
            lab.install("udev", **options)
        assert not lab.services.run.called and len(lab.writes) == 1
        assert lab.status()["installation_id"] == result.installation_id

    @pytest.mark.parametrize("marker", [1, 2])
    @pytest.mark.parametrize("content", [None, b"", b"\xff", b"old-boot"])
    def test_missing_or_corrupt_evidence_refused(self, lab, marker, content):
        lab.install("udev", oneshot=True)
        path = lab.roots.trial_files(PORT)[marker]
        if content is None:
            path.unlink()
        else:
            path.write_bytes(content)
        with pytest.raises(ConfirmGateError) as exc:
            self.keep(lab)
        assert isinstance(exc.value, ValueError)
        assert not lab.roots.trial_files(PORT)[3].exists()
        record = lab.roots.record(PORT).read_bytes()
        lab.services.run.reset_mock()
        with pytest.raises(ValueError, match="Prior recovery state is incomplete"):
            lab.install("udev")
        assert lab.roots.record(PORT).read_bytes() == record
        assert not lab.services.run.called and len(lab.writes) == 1

    @pytest.mark.parametrize("marker", [0, 4])
    def test_pending_or_interrupted_claim_invalidates_old_witness(self, lab, marker):
        lab.install("udev", oneshot=True)
        trial = lab.roots.trial_files(PORT)
        trial[marker].write_bytes(trial[2].read_bytes())
        with pytest.raises(ConfirmGateError, match="pending|interrupted"):
            self.keep(lab)
        with pytest.raises(ValueError, match="Prior recovery state is incomplete"):
            lab.install("udev")

    def test_changed_binary_cannot_be_kept_even_with_witness(self, lab):
        result = lab.install("udev", oneshot=True)
        result.path.write_bytes(display_variant())
        lab.active = display_variant()
        with pytest.raises(ConfirmGateError, match="changed"):
            self.keep(lab)

    def test_unreadable_apply_witness_raises_typed_error(self, lab, monkeypatch):
        lab.install("udev", oneshot=True)
        applied = lab.roots.trial_files(PORT)[2]
        real = Path.read_bytes

        def read(path):
            if path == applied:
                raise PermissionError("inaccessible evidence")
            return real(path)

        monkeypatch.setattr(Path, "read_bytes", read)
        with pytest.raises(ConfirmGateError, match="inaccessible evidence"):
            self.keep(lab)

    @pytest.mark.parametrize("boot", ["", " ", "68d96755-6411-4352-a86d-c812d025d5eb"])
    def test_refuses_unreadable_current_or_different_boot(self, lab, boot):
        lab.install("udev", oneshot=True)
        lab.boot = boot
        with pytest.raises(ConfirmGateError):
            self.keep(lab)

    def test_refuses_mismatched_identity(self, lab):
        lab.install("udev", oneshot=True)
        with pytest.raises(ConfirmGateError, match="changed"):
            self.keep(lab, expected_installation_id="0" * 32)

    def test_requires_confirm(self, lab):
        with pytest.raises(ValueError, match="confirm=True"):
            _persist.confirm_oneshot(PORT, state_dir=lab.roots.state)

    def test_validates_connector(self, lab):
        with pytest.raises(ValueError, match="Invalid connector name"):
            _persist.confirm_oneshot("../bad", confirm=True, state_dir=lab.roots.state)


class TestIsOneshotInstallPending:
    def test_true_when_install_bootid_present(self, tmp_path):
        from edid_wizard.persist import is_oneshot_install_pending
        (tmp_path / "udev-install-bootid-card1-HDMI-A-1").write_text(
            "x", encoding="utf-8",
        )
        assert is_oneshot_install_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path),
        ) is True

    def test_true_when_permanent_present(self, tmp_path):
        from edid_wizard.persist import is_oneshot_install_pending
        (tmp_path / "udev-permanent-card1-HDMI-A-1").write_text(
            "x", encoding="utf-8",
        )
        assert is_oneshot_install_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path),
        ) is True

    def test_false_when_neither_present(self, tmp_path):
        from edid_wizard.persist import is_oneshot_install_pending
        assert is_oneshot_install_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path),
        ) is False

    def test_false_when_only_w8g_markers_present(self, tmp_path):
        """W8.G bare pending- marker is NOT a W9b oneshot signal."""
        from edid_wizard.persist import is_oneshot_install_pending
        (tmp_path / "pending-card1-HDMI-A-1").write_text(
            "x", encoding="utf-8",
        )
        assert is_oneshot_install_pending(
            "card1-HDMI-A-1", state_dir=str(tmp_path),
        ) is False


# ---------------------------------------------------------------------------
# T4.B.1: S19 install-path hardening
# ---------------------------------------------------------------------------


class TestAtomicWriteBytes:
    """Item 1: atomic writes via temp + os.replace."""

    def test_writes_data(self, tmp_path):
        target = tmp_path / "out.bin"
        _atomic_write_bytes(target, b"hello")
        assert target.read_bytes() == b"hello"

    def test_uses_temp_then_replace(self, tmp_path, monkeypatch):
        """Stage in the same directory under a fresh name, then os.replace."""
        target = tmp_path / "out.bin"
        observed: list[tuple[str, str]] = []

        real_replace = os.replace

        def spy_replace(src, dst):
            observed.append((str(src), str(dst)))
            return real_replace(src, dst)

        monkeypatch.setattr(os, "replace", spy_replace)
        _atomic_write_bytes(target, b"data")

        assert len(observed) == 1 and observed[0][1] == str(target)
        staged = Path(observed[0][0])
        assert staged.parent == target.parent and staged.name.startswith(".edid-") and not staged.exists()
        assert target.read_bytes() == b"data"

    def test_no_partial_file_on_replace_failure(self, tmp_path, monkeypatch):
        """If os.replace fails, target must NOT exist with partial data."""
        target = tmp_path / "out.bin"

        def boom(src, dst):
            raise OSError("simulated replace failure")

        monkeypatch.setattr(os, "replace", boom)
        with pytest.raises(OSError, match="simulated replace failure"):
            _atomic_write_bytes(target, b"data")

        # The target was never created — atomicity preserved.
        assert not target.exists()

    def test_no_leftover_tmp_on_write_failure(self, tmp_path, monkeypatch):
        """A mid-write crash must scrub the tmp file."""
        target = tmp_path / "out.bin"

        # Inject a failure during the fdopen write phase.

        def boom_fdopen(fd, *a, **kw):
            raise OSError("simulated write failure")

        monkeypatch.setattr(os, "fdopen", boom_fdopen)
        with pytest.raises(OSError, match="simulated write failure"):
            _atomic_write_bytes(target, b"data")

        assert not target.exists()
        assert not list(tmp_path.iterdir())


class TestSubprocessTimeouts:
    @pytest.mark.parametrize("method", ["systemd", "udev"])
    @pytest.mark.parametrize("removing", [True, False])
    def test_service_commands_have_exact_timeout(self, lab, method, removing):
        lab.install(method)
        if removing:
            lab.services.run.reset_mock()
            lab.remove(method)
        calls = lab.services.run.call_args_list
        assert calls and all(c.kwargs["timeout"] == 30 for c in calls)

    def test_auto_select_passes_timeout(self, lab):
        auto_select_method()
        calls = lab.services.run.call_args_list
        assert calls and all(c.kwargs["timeout"] == 30 for c in calls)

    def test_get_status_systemctl_passes_timeout(self, lab):
        lab.install("systemd")
        lab.services.run.reset_mock()
        lab.status()
        calls = [c for c in lab.services.run.call_args_list if "is-enabled" in c.args[0]]
        assert calls and all(c.kwargs["timeout"] == 30 for c in calls)

    def test_detect_de_ps_call_passes_timeout(self, lab, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        detect_desktop_environment()
        calls = [c for c in lab.services.run.call_args_list if c.args[0][0] == "ps"]
        assert calls and all(c.kwargs["timeout"] == 30 for c in calls)


class TestGuardedJoin:
    """Item 3: path-traversal guard."""

    def test_safe_join(self, tmp_path):
        result = _guarded_join(tmp_path, "ok.bin")
        assert result == Path(os.path.abspath(tmp_path / "ok.bin"))

    def test_rejects_dotdot(self, tmp_path):
        with pytest.raises(ValueError, match="Path traversal"):
            _guarded_join(tmp_path, "../etc/passwd")

    def test_rejects_absolute_escape(self, tmp_path):
        with pytest.raises(ValueError, match="Path traversal"):
            _guarded_join(tmp_path, "/etc/passwd")

    def test_rejects_dotdot_in_connector_name(self, tmp_path):
        with pytest.raises(ValueError, match="Path traversal"):
            _guarded_join(tmp_path / "fw", "../../etc/foo.bin")


class TestONofollow:
    """Item 4: refuse to write through a symlink at the target."""

    def test_symlink_target_raises_eloop(self, tmp_path):
        # Create a symlink where the EDID would be written.
        outside = tmp_path / "outside.bin"
        target = tmp_path / "linkbomb.bin"
        target.symlink_to(outside)
        # A stale fixed-name staging path must not be followed either.
        tmp_link = Path(str(target) + ".tmp")
        tmp_link.symlink_to(outside)

        with pytest.raises(OSError) as ei:
            _atomic_write_bytes(target, b"x")
        assert ei.value.errno == errno.ELOOP
        # The symlink target must not have been written through.
        assert not outside.exists()

    def test_install_firmware_refuses_symlink(self, tmp_path):
        """End-to-end: install rejects symlink-based attack."""
        fw_dir = tmp_path / "fw"
        fw_dir.mkdir()
        outside = tmp_path / "evil_target"
        tmp_link = fw_dir / "card0-HDMI-A-1.bin"
        tmp_link.symlink_to(outside)

        with pytest.raises(OSError) as ei:
            install_firmware_edid(
                "card0-HDMI-A-1", VALID_EDID, confirm=True,
                firmware_dir=str(fw_dir),
            )
        assert ei.value.errno == errno.ELOOP
        assert not outside.exists()


class TestManagedFileOwnership:
    @pytest.mark.parametrize("method", ["firmware", "systemd", "udev"])
    @pytest.mark.parametrize("with_ids", [False, True])
    def test_no_payload_or_system_directory_is_given_to_sudo_user(self, lab, monkeypatch, method, with_ids):
        monkeypatch.setenv("SUDO_USER", "test")
        for key in ("SUDO_UID", "SUDO_GID"):
            if with_ids:
                monkeypatch.setenv(key, "12345")
            else:
                monkeypatch.delenv(key, raising=False)
        calls = MagicMock()
        monkeypatch.setattr(os, "chown", calls)
        result = lab.install(method, install_grace=True)
        calls.assert_not_called()
        for path in [result.backup_path, lab.roots.record(PORT), *result.paths]:
            assert path.stat().st_uid == path.parent.stat().st_uid
            assert path.read_bytes()


class TestInstallRollback:
    """Item 6: failure in a later step undoes earlier steps."""

    def test_systemd_install_rolls_back_on_subprocess_timeout(
        self, tmp_path, lab,
    ):
        """If `systemctl daemon-reload` times out, the EDID + unit files
        written earlier must be removed (rollback)."""
        edid_dir = tmp_path / "edid"
        svc_dir = tmp_path / "svc"

        reload = ("systemctl", "daemon-reload")
        lab.services.failures[reload] = subprocess.TimeoutExpired(cmd=reload, timeout=30)

        with pytest.raises(subprocess.TimeoutExpired):
            install_systemd_override(
                "card0-HDMI-A-1", VALID_EDID, confirm=True,
                edid_dir=str(edid_dir), service_dir=str(svc_dir),
            )

        # Neither file should remain after rollback.
        assert not (edid_dir / "card0-HDMI-A-1.bin").exists()
        assert not (
            svc_dir / "edid-wizard-card0-HDMI-A-1.service"
        ).exists()
        assert [tuple(call.args[0]) for call in lab.services.run.call_args_list] == [reload, reload]
        assert not lab.roots.journal(PORT).exists()

    def test_udev_install_rolls_back_on_subprocess_timeout(
        self, tmp_path, lab,
    ):
        edid_dir = tmp_path / "edid"
        rules_dir = tmp_path / "rules"

        reload = ("systemctl", "daemon-reload")
        lab.services.failures[reload] = subprocess.TimeoutExpired(cmd=reload, timeout=30)

        with pytest.raises(subprocess.TimeoutExpired):
            install_udev_override(
                "card0-HDMI-A-1", VALID_EDID, confirm=True,
                edid_dir=str(edid_dir), rules_dir=str(rules_dir),
            )

        assert not (edid_dir / "card0-HDMI-A-1.bin").exists()
        assert not (
            rules_dir / "90-edid-wizard-card0-HDMI-A-1.rules"
        ).exists()
        assert [tuple(call.args[0]) for call in lab.services.run.call_args_list] == [reload, reload]
        assert not lab.roots.journal(PORT).exists()

    def test_install_transaction_removes_in_reverse_on_exception(
        self, tmp_path,
    ):
        a = tmp_path / "a"
        b = tmp_path / "b"
        with pytest.raises(RuntimeError, match="boom"), _install_transaction() as created:
            a.write_text("x")
            created.append(a)
            b.write_text("y")
            created.append(b)
            raise RuntimeError("boom")
        assert not a.exists()
        assert not b.exists()

    def test_install_transaction_keeps_files_on_success(self, tmp_path):
        a = tmp_path / "a"
        with _install_transaction() as created:
            a.write_text("x")
            created.append(a)
        assert a.exists()


# ---------------------------------------------------------------------------
# T4.C — InstallResult dataclass + TOCTOU hardening
# ---------------------------------------------------------------------------


class TestInstallResult:
    """T4.C item 2: structured InstallResult returned by install_*."""

    def test_firmware_returns_install_result(self, tmp_path):
        result = install_firmware_edid(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            firmware_dir=str(tmp_path / "fw"),
        )
        assert isinstance(result, InstallResult)
        assert result.success is True
        assert result.rolled_back is False
        assert result.errors == []
        assert result.path == tmp_path / "fw" / "card0-HDMI-A-1.bin"
        assert result.paths == [result.path]
        assert "card0-HDMI-A-1" in result.action

    def test_systemd_returns_install_result(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        result = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(tmp_path / "svc"),
        )
        assert isinstance(result, InstallResult)
        assert result.success is True
        assert len(result.paths) == 2
        # First path is the EDID binary; second is the .service unit.
        assert result.paths[0].suffix == ".bin"
        assert result.paths[1].name.endswith(".service")
        assert result.path == result.paths[0]

    def test_udev_returns_install_result(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        result = install_udev_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "edid"),
            rules_dir=str(tmp_path / "rules"),
        )
        assert isinstance(result, InstallResult)
        assert result.success is True
        assert len(result.paths) == 4
        assert result.paths[1].name.endswith(".rules")

    def test_truthy_on_success_for_legacy_callers(self, tmp_path):
        """Callers that use `if install_firmware_edid(...): ...` still work."""
        result = install_firmware_edid(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            firmware_dir=str(tmp_path / "fw"),
        )
        assert bool(result) is True
        if not result:  # pragma: no cover - sanity check on __bool__
            pytest.fail("InstallResult should be truthy on success")

    def test_falsy_when_success_false(self, tmp_path):
        """Manually-constructed failure result is falsy."""
        r = InstallResult(
            success=False,
            path=tmp_path / "x.bin",
            action="failed",
            errors=["nope"],
        )
        assert bool(r) is False
        assert r.errors == ["nope"]

    def test_iter_yields_paths_for_tuple_unpacking(self, tmp_path, monkeypatch):
        """`a, b = install_systemd_override(...)` legacy form still works."""
        _mock_subprocess_run(monkeypatch)
        result = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(tmp_path / "svc"),
        )
        edid_path, svc_path = result
        assert edid_path == result.paths[0]
        assert svc_path == result.paths[1]

    def test_str_returns_primary_path(self, tmp_path):
        result = install_firmware_edid(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            firmware_dir=str(tmp_path / "fw"),
        )
        assert str(result) == str(result.path)

    def test_fspath_returns_primary_path(self, tmp_path):
        result = install_firmware_edid(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            firmware_dir=str(tmp_path / "fw"),
        )
        assert os.fspath(result) == os.fspath(result.path)

    def test_eq_with_path(self, tmp_path):
        result = install_firmware_edid(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            firmware_dir=str(tmp_path / "fw"),
        )
        assert result == tmp_path / "fw" / "card0-HDMI-A-1.bin"

    def test_eq_with_str(self, tmp_path):
        result = install_firmware_edid(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            firmware_dir=str(tmp_path / "fw"),
        )
        assert result == str(tmp_path / "fw" / "card0-HDMI-A-1.bin")

    def test_eq_with_other_install_result(self, tmp_path):
        p = tmp_path / "x.bin"
        a = InstallResult(success=True, path=p, action="x")
        b = InstallResult(success=True, path=p, action="x")
        assert a == b

    def test_mutable_result_keeps_path_equality_without_a_conflicting_hash(self, tmp_path):
        path = tmp_path / "edid.bin"
        installed = InstallResult(True, path, "install", installation_id="a" * 32)
        replaced = InstallResult(True, path, "install", installation_id="b" * 32)
        assert installed != replaced
        assert installed == path
        assert installed == str(path)
        with pytest.raises(TypeError, match="unhashable"):
            hash(installed)

    def test_default_paths_filled_from_path(self, tmp_path):
        p = tmp_path / "only.bin"
        r = InstallResult(success=True, path=p, action="t")
        assert r.paths == [p]


class TestTOCTOUFixes:
    """T4.C item 1: exists()→open/unlink patterns replaced with O_EXCL
    / try-except idioms so an attacker cannot swap a symlink into the
    race window."""

    def test_remove_firmware_no_exists_call_before_unlink(self, monkeypatch, tmp_path):
        """remove_firmware_edid must NOT consult Path.exists() before
        removing — it should attempt unlink and catch FileNotFoundError."""
        fw_dir = tmp_path / "fw"
        fw_dir.mkdir()
        install_firmware_edid(PORT, VALID_EDID, confirm=True, firmware_dir=str(fw_dir))

        exists_calls: list[Path] = []
        real_exists = Path.exists

        def spy_exists(self):
            exists_calls.append(Path(self))
            return real_exists(self)

        monkeypatch.setattr(Path, "exists", spy_exists)
        result = remove_firmware_edid(
            "card0-HDMI-A-1", confirm=True, firmware_dir=str(fw_dir),
        )
        assert result is True
        # No exists() check on the target file in the unlink path.
        target = fw_dir / "card0-HDMI-A-1.bin"
        assert target not in exists_calls

    def test_remove_firmware_handles_concurrent_unlink(self, tmp_path):
        """If the file vanishes between caller intent and unlink (the
        TOCTOU window), the function must report False without raising."""
        fw_dir = tmp_path / "fw"
        fw_dir.mkdir()
        # No file present at all — simulates concurrent removal.
        result = remove_firmware_edid(
            "card0-HDMI-A-1", confirm=True, firmware_dir=str(fw_dir),
        )
        assert result is False

    def test_remove_systemd_handles_concurrent_unlink(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        svc_dir = tmp_path / "svc"
        edid_dir.mkdir()
        svc_dir.mkdir()
        # Both files missing — no race-free `exists() then unlink` needed.
        result = remove_systemd_override(
            "card0-HDMI-A-1", confirm=True,
            edid_dir=str(edid_dir), service_dir=str(svc_dir),
        )
        assert result is False

    def test_remove_udev_handles_concurrent_unlink(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "edid"
        rules_dir = tmp_path / "rules"
        edid_dir.mkdir()
        rules_dir.mkdir()
        result = remove_udev_override(
            "card0-HDMI-A-1", confirm=True,
            edid_dir=str(edid_dir), rules_dir=str(rules_dir),
        )
        assert result is False

    def test_atomic_write_uses_o_excl(self, tmp_path, monkeypatch):
        """_atomic_write_bytes opens its temp file with O_CREAT|O_EXCL —
        race-proof create-if-not-exists semantics."""
        target = tmp_path / "out.bin"
        captured: list[int] = []
        real_open = os.open

        def spy_open(path, flags, *a, **kw):
            captured.append(flags)
            return real_open(path, flags, *a, **kw)

        monkeypatch.setattr(os, "open", spy_open)
        _atomic_write_bytes(target, b"hi")
        # The first os.open call inside _atomic_write_bytes opens the
        # tmp file with O_EXCL|O_NOFOLLOW.
        assert captured, "Expected at least one os.open call"
        flags = captured[0]
        assert flags & os.O_EXCL, "O_EXCL must be set on tmp create"
        assert flags & os.O_CREAT, "O_CREAT must be set on tmp create"
        assert flags & os.O_NOFOLLOW, "O_NOFOLLOW must be set on tmp create"

    def test_atomic_write_leaves_unrelated_old_staging_name_intact(self, tmp_path):
        target = tmp_path / "out.bin"
        old_staging = tmp_path / "out.bin.tmp"
        old_staging.write_bytes(b"unrelated")
        _atomic_write_bytes(target, b"first")
        _atomic_write_bytes(target, b"second")
        assert target.read_bytes() == b"second"
        assert old_staging.read_bytes() == b"unrelated"
        assert not list(tmp_path.glob(".edid-*"))


class TestRequireRootGate:
    """T4.D — every install/remove entry point refuses non-root callers
    with a clear PermissionError before any filesystem touch."""

    def test_install_firmware_edid_gated(self, monkeypatch, tmp_path):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        with pytest.raises(PermissionError, match="install_firmware_edid"):
            install_firmware_edid(
                "card0-HDMI-A-1", VALID_EDID, confirm=True,
                firmware_dir=str(tmp_path),
            )
        # No file should have been created.
        assert list(tmp_path.iterdir()) == []

    def test_remove_firmware_edid_gated(self, monkeypatch, tmp_path):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        with pytest.raises(PermissionError, match="remove_firmware_edid"):
            remove_firmware_edid(
                "card0-HDMI-A-1", confirm=True,
                firmware_dir=str(tmp_path),
            )

    def test_install_systemd_override_gated(self, monkeypatch, tmp_path):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        e_dir = tmp_path / "edid"
        svc_dir = tmp_path / "systemd"
        with pytest.raises(PermissionError, match="install_systemd_override"):
            install_systemd_override(
                "card0-HDMI-A-1", VALID_EDID, confirm=True,
                edid_dir=str(e_dir), service_dir=str(svc_dir),
            )
        # No directories should have been created.
        assert not e_dir.exists()
        assert not svc_dir.exists()

    def test_remove_systemd_override_gated(self, monkeypatch, tmp_path):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        with pytest.raises(PermissionError, match="remove_systemd_override"):
            remove_systemd_override(
                "card0-HDMI-A-1", confirm=True,
                edid_dir=str(tmp_path / "edid"),
                service_dir=str(tmp_path / "systemd"),
            )

    def test_install_udev_override_gated(self, monkeypatch, tmp_path):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        e_dir = tmp_path / "edid"
        r_dir = tmp_path / "rules"
        with pytest.raises(PermissionError, match="install_udev_override"):
            install_udev_override(
                "card0-HDMI-A-1", VALID_EDID, confirm=True,
                edid_dir=str(e_dir), rules_dir=str(r_dir),
            )
        assert not e_dir.exists()
        assert not r_dir.exists()

    def test_remove_udev_override_gated(self, monkeypatch, tmp_path):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        with pytest.raises(PermissionError, match="remove_udev_override"):
            remove_udev_override(
                "card0-HDMI-A-1", confirm=True,
                edid_dir=str(tmp_path / "edid"),
                rules_dir=str(tmp_path / "rules"),
            )

    def test_gate_runs_after_input_validation(self, monkeypatch, tmp_path):
        """Pure-input errors (bad connector, bad data) still surface as
        ValueError even when not root — the gate doesn't mask them."""
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        # Bad connector name -> ValueError, not PermissionError.
        with pytest.raises(ValueError, match="Invalid connector name"):
            install_firmware_edid(
                "../bad", VALID_EDID, confirm=True,
                firmware_dir=str(tmp_path),
            )
        # Bad EDID data -> ValueError, not PermissionError.
        with pytest.raises(ValueError):
            install_firmware_edid(
                "card0-HDMI-A-1", b"\x00" * 100, confirm=True,
                firmware_dir=str(tmp_path),
            )


# ---------------------------------------------------------------------------
# M4.A — Byte-level mutation-kill suites
# ---------------------------------------------------------------------------


class TestInstallSystemdOverrideByteLevel:
    """M4.A: pin exact .service file bytes, daemon-reload args, chown UID/GID,
    and InstallResult field values for install_systemd_override."""

    def test_service_file_exact_content(self, lab):
        result = lab.install("systemd")
        edid, service = result.paths
        expected = (
            "[Unit]\n"
            "Description=EDID Wizard override for card0-HDMI-A-1\n"
            "After=local-fs.target systemd-udevd.service edid-wizard-grace-revert-card0-HDMI-A-1.service\n"
            "Before=display-manager.service\n"
            f"RequiresMountsFor={edid} {lab.roots.state} /usr/bin/python3\n"
            f"ConditionPathExists={edid}\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart=/usr/bin/python3 -I -m edid_wizard.persist.apply {PORT} "
            f"--state-dir={lab.roots.state} --installation-id={result.installation_id}\n"
            "# The helper validates the original EDID and backs up "
            "/sys/kernel/debug/dri/0/HDMI-A-1/edid_override before writing.\n\n"
            "[Install]\n"
            "WantedBy=multi-user.target\n"
        )
        assert service.read_text() == expected

    def test_service_file_contains_specific_after_line(
        self, tmp_path, monkeypatch,
    ):
        _mock_subprocess_run(monkeypatch)
        _, service_path = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        text = service_path.read_text()
        assert "Before=display-manager.service" in text
        assert "After=local-fs.target" in text
        assert "WantedBy=multi-user.target" in text
        assert "RemainAfterExit=yes" not in text

    def test_edid_file_bytes_match_exactly(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        edid_path, _ = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        assert edid_path.read_bytes() == VALID_EDID
        assert len(edid_path.read_bytes()) == len(VALID_EDID)

    def test_first_edid_install_publishes_exclusively_from_staged_file(self, tmp_path, monkeypatch):
        """An atomic hard link creates each complete file without clobbering a late arrival."""
        _mock_subprocess_run(monkeypatch)
        observed: list[tuple[str, str]] = []
        real_link = os.link

        def spy(src, dst):
            assert not os.path.lexists(dst)
            observed.append((str(src), str(dst)))
            real_link(src, dst)
            assert os.path.samefile(src, dst)

        monkeypatch.setattr(os, "link", spy)
        edid_path, service_path = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        for path in (edid_path, service_path):
            sources = [Path(src) for src, dst in observed if dst == str(path)]
            assert len(sources) == 1 and sources[0].parent == path.parent
            assert sources[0].name.startswith(".edid-") and not sources[0].exists()

    def test_daemon_reload_invoked_with_exact_args(
        self, tmp_path, monkeypatch,
    ):
        mock = _mock_subprocess_run(monkeypatch)
        install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        # First call: daemon-reload with exactly these args
        first_call = mock.call_args_list[0]
        assert first_call.args[0] == ["systemctl", "daemon-reload"]
        # Must not have shell=True
        assert first_call.kwargs.get("shell", False) is False

    def test_enable_call_uses_exact_service_name(self, tmp_path, monkeypatch):
        mock = _mock_subprocess_run(monkeypatch)
        install_systemd_override(
            "card1-DP-2", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        enable_call = mock.call_args_list[2]
        assert enable_call.args[0] == [
            "systemctl", "enable", "edid-wizard-card1-DP-2.service",
        ]

    def test_install_result_success_field_true(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        result = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        assert result.success is True
        assert bool(result) is True
        assert result.rolled_back is False
        assert result.errors == []

    def test_install_result_paths_order(self, tmp_path, monkeypatch):
        """paths must be [edid_path, service_path] in that order."""
        _mock_subprocess_run(monkeypatch)
        result = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        assert len(result.paths) == 2
        assert result.paths[0].name == "card0-HDMI-A-1.bin"
        assert result.paths[1].name == "edid-wizard-card0-HDMI-A-1.service"
        # Path field is the primary path = edid_path
        assert result.path == result.paths[0]

    def test_install_result_action_string_exact(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        result = install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        assert result.action == "install_systemd_override:card0-HDMI-A-1"

    def test_sudo_cannot_grant_payload_ownership(self, lab, monkeypatch):
        monkeypatch.setenv("SUDO_UID", "12345")
        monkeypatch.setenv("SUDO_GID", "12345")
        chown = MagicMock()
        monkeypatch.setattr(os, "chown", chown)
        lab.install("systemd")
        chown.assert_not_called()

    def test_no_chown_when_no_sudo_env(self, tmp_path, monkeypatch):
        """When SUDO_UID/SUDO_GID/SUDO_USER are absent, chown isn't called."""
        _mock_subprocess_run(monkeypatch)
        monkeypatch.delenv("SUDO_UID", raising=False)
        monkeypatch.delenv("SUDO_GID", raising=False)
        monkeypatch.delenv("SUDO_USER", raising=False)

        chowns: list = []

        def spy(path, uid, gid):
            chowns.append((path, uid, gid))

        monkeypatch.setattr(os, "chown", spy)
        install_systemd_override(
            "card0-HDMI-A-1", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        assert chowns == []

    def test_card1_dp2_writes_correct_card_num_in_unit(
        self, tmp_path, monkeypatch,
    ):
        """card_num substitution in template uses extracted card number."""
        _mock_subprocess_run(monkeypatch)
        _, service_path = install_systemd_override(
            "card1-DP-2", VALID_EDID, confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        text = service_path.read_text()
        assert "/dri/1/DP-2/edid_override" in text
        assert "/dri/0/" not in text
        assert "Description=EDID Wizard override for card1-DP-2" in text

    def test_timeout_on_daemon_reload_propagates_and_rolls_back(
        self, tmp_path, monkeypatch, lab,
    ):
        """Two timeouts restore both files but retain the unresolved service reload."""
        edid_dir = tmp_path / "e"
        svc_dir = tmp_path / "s"

        def boom(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, timeout=30)

        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "run", boom)
            with pytest.raises(PersistError, match="service reload ID") as failure:
                install_systemd_override(
                    "card0-HDMI-A-1", VALID_EDID, confirm=True,
                    edid_dir=str(edid_dir), service_dir=str(svc_dir),
                )
            assert isinstance(failure.value.__cause__, subprocess.TimeoutExpired)
        # Rollback removed both files
        assert not (edid_dir / "card0-HDMI-A-1.bin").exists()
        assert not (svc_dir / "edid-wizard-card0-HDMI-A-1.service").exists()
        identifier = _persist.service_reload_id(PORT, state_dir=lab.roots.state)
        assert identifier and lab.roots.journal(PORT).exists()
        name = "edid-wizard-card0-HDMI-A-1.service"
        states = iter(["loaded", "not-found"])

        def manager(cmd, **kwargs):
            if cmd == ["systemctl", "is-enabled", name]:
                return subprocess.CompletedProcess(cmd, 1, "", "missing unit")
            if cmd == ["systemctl", "show", "--property=LoadState", "--value", name]:
                return subprocess.CompletedProcess(cmd, 0, next(states), "")
            return lab.services.dispatch(cmd, **kwargs)

        lab.services.run.side_effect = manager
        with pytest.raises(PersistError, match="determine activation"):
            _persist.retry_service_reload(
                PORT, expected_recovery_id=identifier, state_dir=lab.roots.state, confirm=True,
            )
        assert _persist.service_reload_id(PORT, state_dir=lab.roots.state) == identifier
        assert _persist.retry_service_reload(
            PORT, expected_recovery_id=identifier, state_dir=lab.roots.state, confirm=True,
        )
        assert not lab.roots.journal(PORT).exists() and not lab.services.enabled


class TestDetectDesktopEnvironmentByteLevel:
    """M4.A: pin XDG fallback chain ordering and exact return strings."""

    def test_xdg_takes_priority_over_session(self, monkeypatch):
        """XDG_CURRENT_DESKTOP wins over DESKTOP_SESSION."""
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
        monkeypatch.setenv("DESKTOP_SESSION", "gnome")
        assert detect_desktop_environment() == "KDE"

    def test_xdg_mixed_case_kde(self, monkeypatch):
        """Mixed-case 'KDE' should be matched (case-insensitive via .lower)."""
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "Kde")
        monkeypatch.delenv("DESKTOP_SESSION", raising=False)
        assert detect_desktop_environment() == "KDE"

    def test_xdg_lowercase_gnome(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "gnome")
        monkeypatch.delenv("DESKTOP_SESSION", raising=False)
        assert detect_desktop_environment() == "GNOME"

    def test_session_plasma_returns_kde(self, monkeypatch):
        """DESKTOP_SESSION=plasma -> 'KDE' return string."""
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "plasma")
        assert detect_desktop_environment() == "KDE"

    def test_session_sway_returns_sway(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "sway")
        assert detect_desktop_environment() == "sway"

    def test_session_hyprland_returns_hyprland(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "hyprland")
        assert detect_desktop_environment() == "hyprland"

    def test_process_check_gnome_shell(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="init\ngnome-shell\nsh\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)
        assert detect_desktop_environment() == "GNOME"

    def test_process_check_sway(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="sway\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)
        assert detect_desktop_environment() == "sway"

    def test_process_check_hyprland(self, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="Hyprland\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)
        assert detect_desktop_environment() == "hyprland"

    def test_ps_invoked_with_exact_args(self, monkeypatch):
        """Pin the ps command-line arguments."""
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        seen: list = []

        def fake_run(cmd, **kw):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "bash\n", "")

        monkeypatch.setattr(subprocess, "run", fake_run)
        detect_desktop_environment()
        assert ["ps", "-eo", "comm", "--no-headers"] in seen

    def test_returns_none_when_ps_fails(self, monkeypatch):
        """When ps process returns nonzero, no DE detected."""
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 1, stdout="plasmashell\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)
        # rc != 0 means process check is skipped, so None returned
        assert detect_desktop_environment() is None

    def test_returns_none_when_ps_missing(self, monkeypatch):
        """FileNotFoundError on ps must yield None, not raise."""
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")

        def fake_run(cmd, **kw):
            raise FileNotFoundError("ps not installed")

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert detect_desktop_environment() is None


class TestRemoveSystemdOverrideByteLevel:
    """M4.A: pin systemctl disable args and removed-flag semantics."""

    def test_disable_uses_exact_service_name(self, lab):
        lab.install("systemd", connector="card2-DP-3")
        lab.services.run.reset_mock()
        assert lab.remove("systemd", connector="card2-DP-3")
        assert lab.services.run.call_args_list[1].args[0] == [
            "systemctl", "disable", "edid-wizard-card2-DP-3.service",
        ]

    def test_removes_only_owned_edid_when_unit_missing(self, lab):
        result = lab.install("systemd")
        result.paths[1].unlink()
        assert lab.remove("systemd")
        assert not result.path.exists() and not lab.services.enabled

    def test_neither_present_returns_false(self, tmp_path, monkeypatch):
        _mock_subprocess_run(monkeypatch)
        result = remove_systemd_override(
            "card0-HDMI-A-1", confirm=True,
            edid_dir=str(tmp_path / "e"), service_dir=str(tmp_path / "s"),
        )
        assert result is False
        # Result is the exact bool False, not falsy something else
        assert result is not None
        assert result == False  # noqa: E712

    def test_systemctl_not_invoked_when_service_absent(
        self, tmp_path, monkeypatch,
    ):
        """Service file missing -> systemctl disable not called."""
        mock = _mock_subprocess_run(monkeypatch)
        edid_dir = tmp_path / "e"
        edid_dir.mkdir()
        (edid_dir / "card0-HDMI-A-1.bin").write_bytes(VALID_EDID)
        remove_systemd_override(
            "card0-HDMI-A-1", confirm=True,
            edid_dir=str(edid_dir), service_dir=str(tmp_path / "s"),
        )
        assert mock.call_args_list == []


class TestGetPersistenceStatusByteLevel:
    """M4.A: pin is-enabled stdout parsing and bool returns."""

    def test_is_enabled_disabled_returns_false(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        svc_dir = tmp_path / "svc"
        svc_dir.mkdir()
        (svc_dir / "edid-wizard-card0-HDMI-A-1.service").write_text("u")

        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="disabled\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)

        status = get_persistence_status(
            "card0-HDMI-A-1",
            firmware_dir=str(tmp_path / "fw"),
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(svc_dir),
        )
        # systemctl says "disabled" -> not enabled
        assert status["systemd_service_enabled"] is False
        # But service file present
        assert status["systemd_service"] is True

    def test_is_enabled_exact_match_required(self, tmp_path, monkeypatch):
        """Only the exact string 'enabled' (after strip) means enabled."""
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "")
        monkeypatch.setenv("DESKTOP_SESSION", "")
        svc_dir = tmp_path / "svc"
        svc_dir.mkdir()
        (svc_dir / "edid-wizard-card0-HDMI-A-1.service").write_text("u")

        mock = MagicMock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="enabled-runtime\n", stderr="",
            ),
        )
        monkeypatch.setattr(subprocess, "run", mock)
        status = get_persistence_status(
            "card0-HDMI-A-1",
            firmware_dir=str(tmp_path / "fw"),
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(svc_dir),
        )
        # "enabled-runtime" != "enabled" exact match
        assert status["systemd_service_enabled"] is False


class TestListFirmwareEdidsByteLevel:
    """M4.A: list_firmware_edids dict-shape pin."""

    def test_file_attrs_exact(self, tmp_path):
        (tmp_path / "card0-HDMI-A-1.bin").write_bytes(b"\x00" * 256)
        (tmp_path / "card0-DP-1.bin").write_bytes(b"\x00" * 128)
        out = list_firmware_edids(firmware_dir=str(tmp_path))
        # Sorted alphabetically by filename
        assert [e["connector"] for e in out] == [
            "card0-DP-1", "card0-HDMI-A-1",
        ]
        # Size is exact byte count
        sizes = {e["connector"]: e["size"] for e in out}
        assert sizes == {"card0-DP-1": 128, "card0-HDMI-A-1": 256}

    def test_ignores_non_bin_files(self, tmp_path):
        (tmp_path / "card0-HDMI-A-1.bin").write_bytes(b"\x00" * 128)
        (tmp_path / "README.txt").write_text("hi")
        (tmp_path / "card0-DP-1.foo").write_bytes(b"x")
        out = list_firmware_edids(firmware_dir=str(tmp_path))
        assert len(out) == 1
        assert out[0]["connector"] == "card0-HDMI-A-1"


class TestValidateEdidDataDelegation:
    """M4.A: _validate_edid_data is a thin wrapper — must propagate raises."""

    def test_empty_data_raises(self):
        with pytest.raises(ValueError):
            _validate_edid_data(b"")

    def test_bad_length_raises(self):
        with pytest.raises(ValueError):
            _validate_edid_data(b"\x00" * 100)

    def test_valid_edid_does_not_raise(self):
        # No return value, but must not raise
        _validate_edid_data(VALID_EDID)


class TestAtomicPublicationErrors:
    @pytest.mark.parametrize("number", [errno.ELOOP, errno.EACCES])
    def test_exclusive_staging_failure_preserves_original_and_errno(self, tmp_path, monkeypatch, number):
        target = tmp_path / "f.bin"
        target.write_bytes(b"original")

        def fake_open(*a, **kw):
            raise OSError(number, "injected open failure")

        monkeypatch.setattr("tempfile.mkstemp", fake_open)
        with pytest.raises(OSError) as ei:
            _atomic_write_bytes(target, b"x")
        assert ei.value.errno == number
        assert target.read_bytes() == b"original"


class TestAnnotationImports:
    def test_persist_uses_future_annotations(self):
        assert hasattr(_persist, "_guarded_join")
        assert hasattr(_persist, "_atomic_write_bytes")
        assert not hasattr(_persist, "_drop_to_invoking_user")

    def test_system_uses_future_annotations(self):
        from edid_wizard import system
        assert hasattr(system, "write_edid_to_drm")


class TestGraceInstallArtifacts:
    @pytest.mark.parametrize("method", ["firmware", "systemd", "udev"])
    def test_grace_unit_binds_generation_and_directories_without_shell_script(self, lab, method):
        result = lab.install(method, install_grace=True)
        marker, install_boot, trial, unit = lab.roots.grace_files(PORT)
        assert not trial.exists() and install_boot.read_text().strip() == lab.boot
        assert _persist._parse_grace_marker_method(marker) == method
        assert json.loads(marker.read_bytes())["installation_id"] == result.installation_id
        text = unit.read_text()
        assert f"-I -m edid_wizard grace-revert {PORT} --installation-id={result.installation_id}" in text
        assert f"--state-dir={lab.roots.state}" in text
        assert f"--service-dir={lab.roots.services}" in text
        assert "TimeoutStartSec=1200" in text
        assert f"ConditionPathExists={install_boot}" in text
        assert unit.name in lab.services.enabled
        assert not _persist._grace_script_path(PORT, script_dir=lab.roots.scripts).exists()

    @pytest.mark.parametrize("method", ["firmware", "systemd", "udev"])
    def test_install_without_grace_does_not_install_recovery_unit_or_markers(self, lab, method):
        lab.install(method)
        assert all(not p.exists() for p in lab.roots.grace_files(PORT))


class TestRunGraceRevert:
    @staticmethod
    def run(lab, result):
        return _persist.run_grace_revert(PORT, state_dir=lab.roots.state, installation_id=result.installation_id)

    def test_install_boot_is_a_noop(self, lab):
        result = lab.install("systemd", install_grace=True)
        assert self.run(lab, result) == "skip-install-boot"
        assert not lab.roots.grace_files(PORT)[2].exists() and result.path.exists()

    @pytest.mark.parametrize("method", ["systemd", "firmware", "udev"])
    def test_trial_and_second_boot_use_the_recorded_backend(self, lab, method):
        result = lab.install(method, install_grace=True)
        assert lab.reboot(result) == "record-test-boot"
        trial = lab.roots.grace_files(PORT)[2]
        assert trial.read_text().strip() == lab.boot
        assert self.run(lab, result) == "skip-test-boot"
        assert result.path.exists()
        assert lab.reboot(result) == "reverted"
        assert not result.path.exists() and not trial.exists()
        if method == "firmware":
            assert lab.resolutions[-1] == {"bootloader_name": "Loader", "initramfs_name": "Image"}
            assert not lab.image.registered and not lab.loader.args

    def test_missing_confirmation_marker_cannot_be_interpreted_as_keep(self, lab):
        result = lab.install("systemd", install_grace=True)
        lab.reboot(result)
        marker, installed, trial, unit = lab.roots.grace_files(PORT)
        marker.unlink()
        with pytest.raises((OSError, ConfirmGateError)):
            lab.reboot(result)
        assert installed.exists() and trial.exists() and unit.exists() and result.path.exists()

    def test_idle_invocation_cannot_mark_future_trial(self, lab):
        assert _persist.run_grace_revert(PORT, state_dir=lab.roots.state) == "not-installed"
        assert not Path(lab.roots.state).exists()

    def test_recovery_needs_the_installed_identity(self, lab):
        lab.install("systemd", install_grace=True)
        with pytest.raises(ConfirmGateError, match="ID"):
            _persist.run_grace_revert(PORT, state_dir=lab.roots.state)

    def test_unreadable_boot_id_cannot_advance_recovery(self, lab):
        result = lab.install("systemd", install_grace=True)
        lab.boot = ""
        with pytest.raises(ConfirmGateError, match="boot_id"):
            self.run(lab, result)
        assert not lab.roots.grace_files(PORT)[2].exists()


class TestRehearsalGraceRevert:
    @pytest.mark.parametrize("method", ["firmware", "systemd", "udev"])
    def test_rehearsal_publishes_unit_and_markers_only(self, lab, method):
        result = lab.rehearse(method)
        marker, installed, trial, unit = lab.roots.grace_files(PORT)
        assert result.path == unit and marker.exists() and installed.exists() and not trial.exists()
        assert f"--rehearse --rehearsal-marker-dir={lab.roots.rehearsal}" in unit.read_text()
        assert all(not path.exists() for path in lab.roots.primary(PORT, method))
        assert not lab.loader.preflights and not lab.image.regenerate_calls and not lab.writes

    @pytest.mark.parametrize("keep", [False, True])
    def test_rehearsal_logs_in_declared_directory_and_disarms(self, lab, keep):
        result = lab.rehearse()
        assert lab.reboot(result, rehearse=True) == "record-test-boot"
        assert not list(Path(lab.roots.rehearsal).glob("*.log"))
        if keep:
            assert _persist.confirm_grace(PORT, state_dir=lab.roots.state, confirm=True)
            outcome = "committed"
        else:
            assert lab.reboot(result, rehearse=True) == "reverted-rehearse"
            outcome = "reverted"
        logs = list(Path(lab.roots.rehearsal).glob(f"rehearsal-{outcome}-{PORT}-*.log"))
        assert len(logs) == 1 and f"outcome=would-{outcome}" in logs[0].read_text()
        assert not lab.roots.record(PORT).exists() and not lab.services.enabled


class TestConfirmAndRemoveGrace:
    def test_confirm_disarms_and_retains_payload(self, lab):
        result = lab.install("systemd", install_grace=True)
        assert lab.reboot(result) == "record-test-boot"
        with pytest.raises(ConfirmGateError, match="exact installed"):
            _persist.confirm_grace(PORT, state_dir=lab.roots.state, confirm=True)
        assert apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
        assert _persist.confirm_grace(PORT, state_dir=lab.roots.state, confirm=True)
        assert result.path.exists() and all(not p.exists() for p in lab.roots.grace_files(PORT))
        assert lab.services.enabled == {result.paths[1].name}

    def test_confirm_grace_idempotent_when_missing(self, lab):
        assert not _persist.confirm_grace(PORT, state_dir=lab.roots.state, confirm=True)

    def test_confirm_grace_requires_confirm(self, lab):
        with pytest.raises(ValueError, match="confirm=True"):
            _persist.confirm_grace(PORT, state_dir=lab.roots.state)

    def test_remove_grace_unit_cleans_all_rehearsal_artifacts(self, lab):
        result = lab.rehearse()
        lab.reboot(result, rehearse=True)
        assert _persist.remove_grace_unit(PORT, state_dir=lab.roots.state)
        assert all(not p.exists() for p in lab.roots.grace_files(PORT))
        assert not _persist.remove_grace_unit(PORT, state_dir=lab.roots.state)

    def test_cannot_disarm_an_unconfirmed_payload(self, lab):
        lab.install("systemd", install_grace=True)
        with pytest.raises(ConfirmGateError):
            _persist.remove_grace_unit(PORT, state_dir=lab.roots.state)
        assert lab.roots.grace_files(PORT)[0].exists()


class TestGraceTransactionRollback:
    def test_failed_arming_removes_all_files_and_units(self, lab):
        unit = lab.roots.grace_files(PORT)[-1]
        lab.services.failures[("systemctl", "enable", unit.name)] = subprocess.TimeoutExpired("systemctl", 30)
        with pytest.raises(subprocess.TimeoutExpired):
            lab.install("systemd", install_grace=True)
        assert not lab.services.enabled
        assert all(not p.exists() for p in lab.roots.grace_files(PORT))
        assert all(not p.exists() for p in lab.roots.primary(PORT, "systemd"))


class TestRenderGraceUnit:
    """R-S25-1: rendered systemd unit drives `edid-wizard grace-revert`
    instead of a POSIX shell script."""

    def test_unit_has_no_tty_or_wall_directives(self):
        from edid_wizard.persist import render_grace_unit

        unit = render_grace_unit("card0-HDMI-A-1")
        for forbidden in (
            "StandardInput=tty",
            "TTYPath=",
            "TTYVHangup",
            "/dev/tty1",
            "/dev/tty3",
            "ExecStartPre=/usr/bin/wall",
            "_grace-confirm",
            "--confirm-word",
            "--word ",
        ):
            assert forbidden not in unit, (
                f"forbidden directive in unit: {forbidden}\nunit:\n{unit}"
            )

    def test_unit_execstart_calls_grace_revert_cli_subcommand(self):
        from edid_wizard.persist import render_grace_unit

        unit = render_grace_unit("card0-HDMI-A-1")
        assert "ExecStart=" in unit
        assert "-I -m edid_wizard grace-revert card0-HDMI-A-1" in unit

    def test_unit_boot_ordering_runs_before_display_manager(self):
        from edid_wizard.persist import render_grace_unit

        unit = render_grace_unit("card0-HDMI-A-1")
        assert "After=local-fs.target" in unit
        assert "Before=" in unit
        assert "display-manager.service" in unit

    def test_rehearse_unit_passes_rehearse_flag(self):
        from edid_wizard.persist import render_grace_unit

        unit = render_grace_unit("card0-HDMI-A-1", rehearse=True)
        assert "--rehearse" in unit
        assert "--rehearsal-marker-dir=" in unit


class TestGraceUnitNoShellOuts:
    """R-S25-1 regression — historical-bug pin per
    feedback_regression_check_needs_historical_bug_test.

    The pre-R-S25-1 grace-revert helper was a POSIX shell script whose
    firmware-method branch shelled out to literal `grubby --update-kernel=ALL
    --remove-args=...` and `dracut --regenerate-all --force`. On non-Fedora
    distros (Arch/Debian/Ubuntu) those commands were absent; the script
    printed a warning and proceeded, silently leaving the kernel-cmdline
    arg + initramfs-embedded firmware in place. The fix routes revert
    through `remove_firmware_edid` (backend cascade), so the unit body
    no longer contains those literal shell-outs.
    """

    def test_grace_unit_does_not_shell_out_to_grubby_or_dracut(self):
        from edid_wizard.persist import render_grace_unit

        for connector in ("card0-HDMI-A-1", "card0-DP-1", "card1-eDP-1"):
            for rehearse in (False, True):
                unit = render_grace_unit(connector, rehearse=rehearse)
                assert "grubby" not in unit, (
                    f"R-S25-1 regression: grubby shell-out in unit body "
                    f"for {connector} (rehearse={rehearse}):\n{unit}"
                )
                assert "dracut --regenerate-all" not in unit, (
                    f"R-S25-1 regression: dracut --regenerate-all shell-out "
                    f"in unit body for {connector} (rehearse={rehearse}):\n"
                    f"{unit}"
                )

    def test_render_grace_script_symbol_removed(self):
        """R-S25-1: render_grace_script is gone — the POSIX script no
        longer exists. Importing it must fail."""
        from edid_wizard import persist as _p
        assert not hasattr(_p, "render_grace_script"), (
            "R-S25-1: render_grace_script must be removed — its body "
            "contained the hardcoded grubby/dracut shell-outs that "
            "silently no-op'd on non-Fedora distros."
        )
