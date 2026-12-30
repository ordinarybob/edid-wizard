"""Tests for immutable host detection, rpm-ostree backends, and cascade/API integration."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from edid_wizard import _bootloader_backends as bb
from edid_wizard import _extra_bootloaders as extra_bl
from edid_wizard import _immutable as imm
from edid_wizard import _initramfs_backends as ib
from edid_wizard import _ostree_backends as ostree
from edid_wizard import _platform_contract as platform_contract
from edid_wizard import _subprocess as subproc
from edid_wizard import _uki_backends as uki
from edid_wizard import persist, system
from edid_wizard._boot_files import BootRollbackError
from edid_wizard._errors import (
    BootloaderInvocationError,
    InitramfsRegenerateError,
    NoSupportedInitramfsError,
    PersistError,
)
from edid_wizard._platform_contract import (
    OSTREE_FIRMWARE_DIR,
    OSTREE_MARKER_PATH,
    STEAMOS_INSTALL_PREFIX,
    HostEnvironment,
    SecureBootState,
)
from edid_wizard.layout import MAX_EDID
from edid_wizard.persist import _paths as persist_paths
from edid_wizard.persist import _state as persist_state
from edid_wizard.persist import cascade as persist_cascade
from edid_wizard.persist import firmware as persist_firmware
from edid_wizard.persist import status as persist_status

ARG_HDMI = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
ARG_DP = "drm.edid_firmware=DP-1:edid/card0-DP-1.bin"
FW_HDMI = "/lib/firmware/edid/card0-HDMI-A-1.bin"
FW_DP = "/lib/firmware/edid/card0-DP-1.bin"


def _completed(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class _FakeRpmOstree:
    """Stateful fake runner for ``rpm-ostree kargs`` and ``rpm-ostree status --json``."""

    def __init__(
        self,
        initial_kargs: list[str] | None = None,
        *,
        deployments: list[dict[str, Any]] | None = None,
    ) -> None:
        self.kargs: list[str] = list(initial_kargs) if initial_kargs is not None else ["quiet", "rhgb"]
        self.deployments: list[dict[str, Any]] = (
            list(deployments)
            if deployments is not None
            else [{"booted": True, "kernel-version": "6.12.4-200.fc41.x86_64"}]
        )
        self.calls: list[list[str]] = []
        self.fail_on_call: int | None = None
        self.fail_with: BaseException | None = None

    def __call__(self, cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
        del timeout
        self.calls.append(list(cmd))
        if self.fail_on_call is not None and len(self.calls) == self.fail_on_call:
            if self.fail_with is not None:
                raise self.fail_with
            return _completed(1, stderr=b"injected rpm-ostree error")

        if cmd[1:] == ["kargs"]:
            return _completed(0, (" ".join(self.kargs) + "\n").encode("utf-8"))

        if len(cmd) >= 3 and cmd[1] == "kargs":
            for opt in cmd[2:]:
                if opt.startswith("--append-if-missing="):
                    tok = opt.removeprefix("--append-if-missing=")
                    if tok not in self.kargs:
                        self.kargs.append(tok)
                elif opt.startswith("--delete-if-present="):
                    tok = opt.removeprefix("--delete-if-present=")
                    self.kargs = [item for item in self.kargs if item != tok]
                elif opt.startswith("--replace="):
                    spec = opt.removeprefix("--replace=")
                    key, _, rest = spec.partition("=")
                    if "=" in rest:
                        old_val, _, new_val = rest.partition("=")
                        old_tok = f"{key}={old_val}"
                        new_tok = f"{key}={new_val}"
                        self.kargs = [new_tok if item == old_tok else item for item in self.kargs]
                    else:
                        new_tok = f"{key}={rest}"
                        replaced = False
                        updated: list[str] = []
                        for item in self.kargs:
                            if not replaced and item.startswith(f"{key}="):
                                updated.append(new_tok)
                                replaced = True
                            else:
                                updated.append(item)
                        self.kargs = updated
                else:
                    return _completed(1, stderr=f"unexpected kargs option: {opt}".encode())
            return _completed(0)

        if cmd[1:] == ["status", "--json"]:
            payload = json.dumps({"deployments": self.deployments}).encode("utf-8")
            return _completed(0, payload)

        if len(cmd) >= 2 and cmd[1] == "initramfs":
            target = ostree._target_initramfs_deployment({"deployments": self.deployments})
            if target is not None:
                if len(cmd) >= 3 and cmd[2] == "--disable":
                    target["initramfs-enabled"] = False
                    target["regenerate-initramfs"] = False
                    target["initramfs-args"] = []
                elif len(cmd) >= 3 and cmd[2] == "--enable":
                    target["initramfs-enabled"] = True
                    target["initramfs-args"] = [item.removeprefix("--arg=") for item in cmd[3:]]
            return _completed(0)

        return _completed(1, stderr=f"unexpected command: {cmd}".encode())


# ---------------------------------------------------------------------------
# Platform contracts
# ---------------------------------------------------------------------------


class TestPlatformContracts:
    def test_host_environment_to_dict(self) -> None:
        env = HostEnvironment(
            kind="steamos",
            ostree_booted=False,
            steamos=True,
            usr_readonly=True,
            firmware_dir_readonly=True,
            recommended_install_prefix=STEAMOS_INSTALL_PREFIX,
            firmware_supported=False,
            firmware_refusal_reason="SteamOS A/B root",
        )
        assert OSTREE_MARKER_PATH == "/run/ostree-booted"
        assert env.to_dict() == {
            "kind": "steamos",
            "ostree_booted": False,
            "steamos": True,
            "usr_readonly": True,
            "firmware_dir_readonly": True,
            "recommended_install_prefix": STEAMOS_INSTALL_PREFIX,
            "firmware_supported": False,
            "firmware_refusal_reason": "SteamOS A/B root",
        }

    def test_secure_boot_state_to_dict(self) -> None:
        state = SecureBootState(
            enabled=True,
            uki_signer="sbctl",
            can_rebuild_uki=True,
            reason="Verified sbctl signing keys",
        )
        assert state.to_dict() == {
            "enabled": True,
            "uki_signer": "sbctl",
            "can_rebuild_uki": True,
            "reason": "Verified sbctl signing keys",
        }


# ---------------------------------------------------------------------------
# Immutable host detection
# ---------------------------------------------------------------------------


class TestParseOsRelease:
    def test_parses_comments_blank_quotes_escapes_and_malformed(self) -> None:
        sample = (
            "\n"
            "# Comment line\n"
            "   # Indented comment\n"
            "MALFORMED_LINE_NO_EQUALS\n"
            "=missing_key\n"
            "ID=steamos\n"
            'PRETTY_NAME="SteamOS \\"Holo\\" \\$1 \\\\path \\`ok\\`"\n'
            "VARIANT_ID='single-quoted \\\"raw\\\"'\n"
            "  VERSION_ID = 3.6  \n"
        )
        parsed = imm.parse_os_release(sample)
        assert parsed == {
            "ID": "steamos",
            "PRETTY_NAME": 'SteamOS "Holo" $1 \\path `ok`',
            "VARIANT_ID": 'single-quoted \\"raw\\"',
            "VERSION_ID": "3.6",
        }


class TestIsPathReadonly:
    def test_rdonly_set_and_clear(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(os, "ST_RDONLY", 1, raising=False)
        monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_flag=1), raising=False)
        assert imm.is_path_readonly(tmp_path) is True

        monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_flag=0), raising=False)
        assert imm.is_path_readonly(tmp_path) is False

    def test_ancestor_walk_on_file_not_found(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        seen: list[Path] = []
        target = tmp_path / "missing" / "deep" / "file"

        def fake_statvfs(path: Path) -> Any:
            seen.append(path)
            if path != tmp_path:
                raise FileNotFoundError(str(path))
            return SimpleNamespace(f_flag=1)

        monkeypatch.setattr(os, "ST_RDONLY", 1, raising=False)
        monkeypatch.setattr(os, "statvfs", fake_statvfs, raising=False)
        assert imm.is_path_readonly(target) is True
        assert seen[-1] == tmp_path
        assert len(seen) >= 2

    def test_returns_false_on_missing_root_oserror_or_no_statvfs(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        monkeypatch.setattr(os, "ST_RDONLY", 1, raising=False)

        def always_not_found(path: Path) -> Any:
            raise FileNotFoundError(str(path))

        monkeypatch.setattr(os, "statvfs", always_not_found, raising=False)
        assert imm.is_path_readonly(tmp_path / "never") is False

        def raise_perm(path: Path) -> Any:
            raise PermissionError(str(path))

        monkeypatch.setattr(os, "statvfs", raise_perm, raising=False)
        assert imm.is_path_readonly(tmp_path) is False

        monkeypatch.setattr(os, "statvfs", None, raising=False)
        assert imm.is_path_readonly(tmp_path) is False


class TestDetectHostEnvironment:
    def test_standard_host(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        os_rel = tmp_path / "os-release"
        os_rel.write_text('ID=fedora\nVARIANT_ID="workstation"\n', encoding="utf-8")
        monkeypatch.setattr(imm, "is_path_readonly", lambda p: False)

        env = imm.detect_host_environment(
            ostree_marker=str(tmp_path / "no-ostree"),
            os_release_path=str(os_rel),
            usr_path=str(tmp_path / "usr"),
            firmware_path=str(tmp_path / "fw"),
            steamos_readonly_bin="",
            rpm_ostree_bin="",
        )
        assert env.kind == "standard"
        assert env.ostree_booted is False
        assert env.steamos is False
        assert env.usr_readonly is False
        assert env.firmware_dir_readonly is False
        assert env.recommended_install_prefix == "/opt/edid-wizard"
        assert env.firmware_supported is True
        assert env.firmware_refusal_reason is None

    def test_rpm_ostree_host(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        marker = tmp_path / "ostree-booted"
        marker.write_text("", encoding="utf-8")
        os_rel = tmp_path / "os-release"
        os_rel.write_text("ID=fedora\nVARIANT_ID=silverblue\n", encoding="utf-8")
        monkeypatch.setattr(imm, "is_path_readonly", lambda p: True)

        env = imm.detect_host_environment(
            ostree_marker=str(marker),
            os_release_path=str(os_rel),
            usr_path=str(tmp_path / "usr"),
            firmware_path=str(tmp_path / "fw"),
            steamos_readonly_bin="",
            rpm_ostree_bin="/usr/bin/rpm-ostree",
        )
        assert env.kind == "rpm-ostree"
        assert env.ostree_booted is True
        assert env.steamos is False
        assert env.usr_readonly is True
        assert env.firmware_dir_readonly is True
        assert env.recommended_install_prefix == "/usr"
        assert env.firmware_supported is True
        assert env.firmware_refusal_reason is None

    def test_steamos_via_os_release(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        os_rel = tmp_path / "os-release"
        os_rel.write_text("ID=steamos\nID_LIKE=arch\n", encoding="utf-8")
        monkeypatch.setattr(imm, "is_path_readonly", lambda p: True)

        env = imm.detect_host_environment(
            ostree_marker=str(tmp_path / "no-ostree"),
            os_release_path=str(os_rel),
            usr_path=str(tmp_path / "usr"),
            firmware_path=str(tmp_path / "fw"),
            steamos_readonly_bin="",
            rpm_ostree_bin="",
        )
        assert env.kind == "steamos"
        assert env.steamos is True
        assert env.recommended_install_prefix == STEAMOS_INSTALL_PREFIX
        assert env.firmware_supported is False
        assert env.firmware_refusal_reason is not None
        assert "SteamOS" in env.firmware_refusal_reason

    def test_steamos_via_binary_and_which_fallback(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(imm, "is_path_readonly", lambda p: False)
        env = imm.detect_host_environment(
            ostree_marker=str(tmp_path / "no-ostree"),
            os_release_path=str(tmp_path / "missing-os-release"),
            usr_path=str(tmp_path / "usr"),
            firmware_path=str(tmp_path / "fw"),
            steamos_readonly_bin="/usr/bin/steamos-readonly",
            rpm_ostree_bin="",
        )
        assert env.kind == "steamos"
        assert env.steamos is True
        assert env.firmware_supported is False

        def fake_which(name: str) -> str | None:
            return "/usr/bin/steamos-readonly" if name == "steamos-readonly" else None

        monkeypatch.setattr(shutil, "which", fake_which)
        env_which = imm.detect_host_environment(
            ostree_marker=str(tmp_path / "no-ostree"),
            os_release_path=str(tmp_path / "missing-os-release"),
            usr_path=str(tmp_path / "usr"),
            firmware_path=str(tmp_path / "fw"),
        )
        assert env_which.kind == "steamos"

    @pytest.mark.parametrize(("usr_ro", "fw_ro"), [(True, False), (False, True)])
    def test_immutable_other_when_usr_or_firmware_readonly(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, usr_ro: bool, fw_ro: bool,
    ) -> None:
        usr_path = str(tmp_path / "usr")
        fw_path = str(tmp_path / "fw")
        os_rel = tmp_path / "os-release"
        os_rel.write_text("ID=nixos\n", encoding="utf-8")
        monkeypatch.setattr(imm, "is_path_readonly", lambda p: usr_ro if str(p) == usr_path else fw_ro)

        env = imm.detect_host_environment(
            ostree_marker=str(tmp_path / "no-ostree"),
            os_release_path=str(os_rel),
            usr_path=usr_path,
            firmware_path=fw_path,
            steamos_readonly_bin="",
            rpm_ostree_bin="",
        )
        assert env.kind == "immutable-other"
        assert env.usr_readonly is usr_ro
        assert env.firmware_dir_readonly is fw_ro
        assert env.recommended_install_prefix == STEAMOS_INSTALL_PREFIX
        assert env.firmware_supported is False
        assert env.firmware_refusal_reason is not None


class TestCheckFirmwareHostAllowed:
    def test_allows_standard_and_rpm_ostree(self, monkeypatch: pytest.MonkeyPatch) -> None:
        std = HostEnvironment("standard", False, False, False, False, "/opt/edid-wizard", True, None)
        atomic = HostEnvironment("rpm-ostree", True, False, True, True, "/usr", True, None)
        assert imm.check_firmware_host_allowed(std) is std
        assert imm.check_firmware_host_allowed(atomic) is atomic

        monkeypatch.setattr(imm, "detect_host_environment", lambda: std)
        assert imm.check_firmware_host_allowed() is std

    def test_blocks_steamos_and_immutable_other(self) -> None:
        steamos_env = HostEnvironment(
            "steamos", False, True, True, True, STEAMOS_INSTALL_PREFIX, False, "SteamOS refusal",
        )
        with pytest.raises(PersistError, match="SteamOS refusal"):
            imm.check_firmware_host_allowed(steamos_env)

        other_env = HostEnvironment(
            "immutable-other", False, False, True, False, STEAMOS_INSTALL_PREFIX, False, None,
        )
        with pytest.raises(PersistError, match="read-only host"):
            imm.check_firmware_host_allowed(other_env)


# ---------------------------------------------------------------------------
# RpmOstreeBootBackend
# ---------------------------------------------------------------------------


class TestRpmOstreeHelpers:
    def test_subprocess_wrappers_and_kernel_release_helpers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Exercise _ostree_backends._run directly by mocking _subprocess.run.
        with patch.object(subproc, "run", return_value=_completed(0, b"quiet\n")) as mock_sub:
            res = ostree._run(["rpm-ostree", "kargs"], timeout=12.0)
        assert res.stdout == b"quiet\n"
        mock_sub.assert_called_once_with(["rpm-ostree", "kargs"], timeout=12.0)

        # Error conversions for _run_boot and _run_initramfs.
        with (
            patch.object(ostree, "_run", side_effect=subprocess.TimeoutExpired(["rpm-ostree"], 30.0)),
            pytest.raises(BootloaderInvocationError, match="timed out"),
        ):
            ostree._run_boot(["rpm-ostree", "kargs"], "Read kargs")
        with (
            patch.object(ostree, "_run", side_effect=OSError("missing")),
            pytest.raises(BootloaderInvocationError, match="cannot run"),
        ):
            ostree._run_boot(["rpm-ostree", "kargs"], "Read kargs")
        with (
            patch.object(ostree, "_run", return_value=_completed(1, stderr=b"boom")),
            pytest.raises(BootloaderInvocationError, match="boom"),
        ):
            ostree._run_boot(["rpm-ostree", "kargs"], "Read kargs")

        with (
            patch.object(ostree, "_run", side_effect=subprocess.TimeoutExpired(["rpm-ostree"], 300.0)),
            pytest.raises(InitramfsRegenerateError, match="timed out"),
        ):
            ostree._run_initramfs(["rpm-ostree", "initramfs"], "Regen")
        with (
            patch.object(ostree, "_run", side_effect=OSError("enoent")),
            pytest.raises(InitramfsRegenerateError, match="cannot run"),
        ):
            ostree._run_initramfs(["rpm-ostree", "initramfs"], "Regen")
        with (
            patch.object(ostree, "_run", return_value=_completed(2, stderr=b"bad initramfs")),
            pytest.raises(InitramfsRegenerateError, match="bad initramfs"),
        ):
            ostree._run_initramfs(["rpm-ostree", "initramfs"], "Regen")

        # _host_kernel_release with and without os.uname.
        monkeypatch.setattr(os, "uname", lambda: SimpleNamespace(release="6.12.1-ostree"), raising=False)
        assert ostree._host_kernel_release() == "6.12.1-ostree"
        monkeypatch.setattr(os, "uname", None, raising=False)
        monkeypatch.setattr(platform, "release", lambda: "6.11.0-fallback")
        assert ostree._host_kernel_release() == "6.11.0-fallback"

        # Token & deployment helpers.
        assert ostree._pre_init_tokens(["quiet", "--", "initarg"]) == ["quiet"]
        assert ostree._pre_init_tokens(["quiet", "splash"]) == ["quiet", "splash"]
        assert ostree._tokens_as_rows(["quiet", "with space"]) == ["quiet", '"with space"']

        assert ostree._booted_deployment({"deployments": "bad"}) is None
        assert ostree._target_initramfs_deployment({"deployments": "bad"}) is None
        staged_dep = {"staged": True, "initramfs-enabled": True}
        booted_dep = {"booted": True, "initramfs-enabled": False}
        assert ostree._target_initramfs_deployment({"deployments": [staged_dep, booted_dep]}) is staged_dep
        pending_dep = {"booted": False, "initramfs-args": ["--include", "/a", "/b"]}
        assert ostree._target_initramfs_deployment({"deployments": [pending_dep, booted_dep]}) is pending_dep
        # Pending deployments[0] is selected unconditionally when booted_index > 0, even without initramfs keys.
        bare_pending = {"booted": False, "id": "pending-0"}
        booted_with_initramfs = {
            "booted": True,
            "initramfs-enabled": True,
            "initramfs-args": ["--include", "/a", "/b"],
        }
        assert (
            ostree._target_initramfs_deployment({"deployments": [bare_pending, booted_with_initramfs]})
            is bare_pending
        )
        assert ostree._target_initramfs_deployment({"deployments": [booted_dep]}) is booted_dep
        assert ostree._target_initramfs_deployment({"deployments": [{"booted": False}]}) is None

        assert ostree._deployment_initramfs_enabled({"regenerate-initramfs": True}) is True
        assert ostree._deployment_initramfs_args({"initramfs-args": "bad"}) == []
        assert ostree._deployment_initramfs_args(
            {"initramfs-args": ["--arg=--include", "--arg=/a", "--arg=/b", 123]},
        ) == ["--include", "/a", "/b"]
        assert ostree._deployment_has_include({"initramfs-args": "bad"}, "/a", "/b") is False
        assert ostree._deployment_has_include(
            {"initramfs-args": ["--arg=--include", "--arg=/a", "--arg=/b"]}, "/a", "/b",
        ) is True
        assert ostree._deployment_has_include(
            {"initramfs-args": ["-I", "/a", "/b"]}, "/a", "/b",
        ) is True


class TestRpmOstreeBootBackend:
    def test_probe(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        marker = tmp_path / "ostree-booted"
        monkeypatch.setattr(ostree, "OSTREE_MARKER_PATH", str(marker))
        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/rpm-ostree" if name == "rpm-ostree" else None)
        assert ostree.RpmOstreeBootBackend.probe() is False

        marker.write_text("", encoding="utf-8")
        assert ostree.RpmOstreeBootBackend.probe() is True

        monkeypatch.setattr(shutil, "which", lambda name: None)
        assert ostree.RpmOstreeBootBackend.probe() is False

    def test_preflight_cases(self) -> None:
        backend = ostree.RpmOstreeBootBackend()

        # Clean kargs + booted deployment passes.
        fake = _FakeRpmOstree(["quiet", "root=/dev/vda3"])
        with patch.object(ostree, "_run", side_effect=fake):
            backend.preflight(ARG_HDMI)

        # Peer connector with separate file passes.
        fake_peer = _FakeRpmOstree(["quiet", ARG_DP])
        with patch.object(ostree, "_run", side_effect=fake_peer):
            backend.preflight(ARG_HDMI)

        # Conflicting peer mapping sharing the exact same EDID file fails.
        fake_shared = _FakeRpmOstree(["quiet", "drm.edid_firmware=DP-1:edid/card0-HDMI-A-1.bin"])
        with (
            patch.object(ostree, "_run", side_effect=fake_shared),
            pytest.raises(BootloaderInvocationError, match="separate file"),
        ):
            backend.preflight(ARG_HDMI)

        # Invalid kernel arguments fail validation.
        for bad_arg in (
            "not_edid=1",
            "drm.edid_firmware=",
            "drm.edid_firmware=HDMI-A-1:edid/../evil.bin",
            "drm.edid_firmware=HDMI-A-1:badpath.bin",
        ):
            with (
                patch.object(ostree, "_run", side_effect=fake),
                pytest.raises(BootloaderInvocationError),
            ):
                backend.preflight(bad_arg)

        # EDID option after `--` init separator fails.
        fake_init = _FakeRpmOstree(["quiet", "--", ARG_DP])
        with (
            patch.object(ostree, "_run", side_effect=fake_init),
            pytest.raises(BootloaderInvocationError, match="after --"),
        ):
            backend.preflight(ARG_HDMI)

        # Hyphenated alias `drm.edid-firmware=` fails.
        fake_alias = _FakeRpmOstree(["quiet", "drm.edid-firmware=DP-1:edid/card0-DP-1.bin"])
        with (
            patch.object(ostree, "_run", side_effect=fake_alias),
            pytest.raises(BootloaderInvocationError, match="drm.edid-firmware="),
        ):
            backend.preflight(ARG_HDMI)

        # Multiple drm.edid_firmware= tokens fail.
        fake_multi = _FakeRpmOstree(["quiet", ARG_DP, ARG_HDMI])
        with (
            patch.object(ostree, "_run", side_effect=fake_multi),
            pytest.raises(BootloaderInvocationError, match="Multiple"),
        ):
            backend.preflight(ARG_HDMI)

        # Unbooted deployment fails.
        fake_unbooted = _FakeRpmOstree(["quiet"], deployments=[{"booted": False}])
        with (
            patch.object(ostree, "_run", side_effect=fake_unbooted),
            pytest.raises(BootloaderInvocationError, match="No booted deployment"),
        ):
            backend.preflight(ARG_HDMI)

        # Unclosed quote in kargs fails.
        with (
            patch.object(ostree, "_run", return_value=_completed(0, b'quiet "unclosed\n')),
            pytest.raises(BootloaderInvocationError, match="Unclosed quote"),
        ):
            backend.preflight(ARG_HDMI)

        # Non-JSON / non-dict status fails.
        def bad_json_runner(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            if cmd[1:] == ["kargs"]:
                return _completed(0, b"quiet\n")
            return _completed(0, b"not-json")

        with (
            patch.object(ostree, "_run", side_effect=bad_json_runner),
            pytest.raises(BootloaderInvocationError, match="Invalid JSON"),
        ):
            backend.preflight(ARG_HDMI)

        def list_json_runner(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            if cmd[1:] == ["kargs"]:
                return _completed(0, b"quiet\n")
            return _completed(0, b"[]")

        with (
            patch.object(ostree, "_run", side_effect=list_json_runner),
            pytest.raises(BootloaderInvocationError, match="Expected JSON object"),
        ):
            backend.preflight(ARG_HDMI)

    def test_add_merge_idempotent_remove_and_query(self) -> None:
        backend = ostree.RpmOstreeBootBackend()
        fake = _FakeRpmOstree(["quiet"])

        with patch.object(ostree, "_run", side_effect=fake):
            assert backend.has_kernel_arg(ARG_HDMI) is False
            assert backend.current_mappings() == ()

            # First add appends.
            backend.add_kernel_arg(ARG_HDMI)
            assert backend.has_kernel_arg(ARG_HDMI) is True
            assert backend.current_mappings() == ("HDMI-A-1:edid/card0-HDMI-A-1.bin",)
            assert any(c == ["rpm-ostree", "kargs", f"--append-if-missing={ARG_HDMI}"] for c in fake.calls)

            # Second identical add is idempotent (no additional mutation).
            before_count = len(fake.calls)
            backend.add_kernel_arg(ARG_HDMI)
            assert len(fake.calls) == before_count + 1  # only the read `kargs` call

            # Adding a second connector merges via --replace.
            backend.add_kernel_arg(ARG_DP)
            assert backend.has_kernel_arg(ARG_HDMI) is True
            assert backend.has_kernel_arg(ARG_DP) is True
            assert backend.current_mappings() == (
                "HDMI-A-1:edid/card0-HDMI-A-1.bin",
                "DP-1:edid/card0-DP-1.bin",
            )

            # Removing one connector keeps the peer via --replace.
            backend.remove_kernel_arg(ARG_HDMI)
            assert backend.has_kernel_arg(ARG_HDMI) is False
            assert backend.has_kernel_arg(ARG_DP) is True
            assert backend.current_mappings() == ("DP-1:edid/card0-DP-1.bin",)

            # Removing absent connector is a no-op.
            before_rm = len(fake.calls)
            backend.remove_kernel_arg(ARG_HDMI)
            assert len(fake.calls) == before_rm + 1

            # Removing last connector uses --delete-if-present.
            backend.remove_kernel_arg(ARG_DP)
            assert backend.has_kernel_arg(ARG_DP) is False
            assert backend.current_mappings() == ()
            assert any(c == ["rpm-ostree", "kargs", f"--delete-if-present={ARG_DP}"] for c in fake.calls)

            # Removing when no EDID token exists is a no-op.
            backend.remove_kernel_arg(ARG_DP)

    def test_has_kernel_arg_and_current_mappings_degraded_and_alias(self) -> None:
        backend = ostree.RpmOstreeBootBackend()
        alias_fake = _FakeRpmOstree(["quiet", "drm.edid-firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"])
        with patch.object(ostree, "_run", side_effect=alias_fake):
            assert backend.has_kernel_arg(ARG_HDMI) is None
            with pytest.raises(BootloaderInvocationError, match="drm.edid-firmware="):
                backend.current_mappings()

        with patch.object(ostree, "_run", return_value=_completed(1, stderr=b"err")):
            assert backend.has_kernel_arg(ARG_HDMI) is None

    def test_recovery_boot_targets_and_initrd_paths(self, tmp_path: Path) -> None:
        backend = ostree.RpmOstreeBootBackend(grubenv_path=str(tmp_path / "missing-grubenv"))
        fake = _FakeRpmOstree(["quiet"])

        with patch.object(ostree, "_run", side_effect=fake):
            backend.install_recovery_entry("drm.edid_firmware=")
            assert backend.has_recovery_entry() is True
            backend.remove_recovery_entry()
            targets = backend.boot_targets()
            assert len(targets) == 1
            assert targets[0].kernel == Path("/usr/lib/modules/6.12.4-200.fc41.x86_64/vmlinuz")
            assert targets[0].initrd == Path("/usr/lib/modules/6.12.4-200.fc41.x86_64/initramfs.img")
            assert backend.initrd_paths() == ()

        # Degraded status -> has_recovery_entry False, boot_targets falls back to host release.
        with patch.object(ostree, "_run", return_value=_completed(1, stderr=b"failed")):
            assert backend.has_recovery_entry() is False
            fallback_targets = backend.boot_targets()
            assert len(fallback_targets) == 1
            assert fallback_targets[0].kernel.name == "vmlinuz"

    def test_transaction_rollback_and_nesting(self) -> None:
        backend = ostree.RpmOstreeBootBackend()

        # Case 1: started without EDID, added inside transaction, error rolls back via --delete-if-present.
        fake1 = _FakeRpmOstree(["quiet"])
        with patch.object(ostree, "_run", side_effect=fake1):
            with pytest.raises(RuntimeError, match="abort"), backend.transaction():
                with backend.transaction():  # nested re-entry
                    backend.add_kernel_arg(ARG_HDMI)
                assert backend.has_kernel_arg(ARG_HDMI) is True
                raise RuntimeError("abort")
            assert backend.has_kernel_arg(ARG_HDMI) is False

        # Case 2: started with HDMI, replaced with HDMI+DP, error reverts via --replace.
        fake2 = _FakeRpmOstree(["quiet", ARG_HDMI])
        with patch.object(ostree, "_run", side_effect=fake2):
            with pytest.raises(RuntimeError, match="abort"), backend.transaction():
                backend.add_kernel_arg(ARG_DP)
                assert len(backend.current_mappings()) == 2
                raise RuntimeError("abort")
            assert backend.current_mappings() == ("HDMI-A-1:edid/card0-HDMI-A-1.bin",)

        # Case 3: started with HDMI, removed inside transaction, error restores via --append-if-missing.
        fake3 = _FakeRpmOstree(["quiet", ARG_HDMI])
        with patch.object(ostree, "_run", side_effect=fake3):
            with pytest.raises(RuntimeError, match="abort"), backend.transaction():
                backend.remove_kernel_arg(ARG_HDMI)
                assert backend.has_kernel_arg(ARG_HDMI) is False
                raise RuntimeError("abort")
            assert backend.has_kernel_arg(ARG_HDMI) is True

        # Case 4: revert failure raises BootRollbackError.
        fake4 = _FakeRpmOstree(["quiet"])
        with (
            patch.object(ostree, "_run", side_effect=fake4),
            pytest.raises(BootRollbackError, match="Could not restore rpm-ostree kargs"),
            backend.transaction(),
        ):
            backend.add_kernel_arg(ARG_HDMI)
            fake4.fail_on_call = len(fake4.calls) + 2  # fail on --delete-if-present
            raise RuntimeError("primary failure")

    def test_rejects_double_dash_and_scans_all_tokens_on_rollback(self) -> None:
        backend = ostree.RpmOstreeBootBackend()

        # Existing kargs containing `--` are rejected on both preflight() and add_kernel_arg().
        fake_dash = _FakeRpmOstree(["quiet", "--", "systemd.unit=multi-user.target"])
        with (
            patch.object(ostree, "_run", side_effect=fake_dash),
            pytest.raises(BootloaderInvocationError, match="contain '--'"),
        ):
            backend.preflight(ARG_HDMI)
        with (
            patch.object(ostree, "_run", side_effect=fake_dash),
            pytest.raises(BootloaderInvocationError, match="contain '--'"),
        ):
            backend.add_kernel_arg(ARG_HDMI)

        # Rollback scans ALL tokens (including any appended after `--`).
        fake_tx = _FakeRpmOstree(["quiet", "--", "initarg"])
        with patch.object(ostree, "_run", side_effect=fake_tx):
            with pytest.raises(RuntimeError, match="abort"), backend.transaction():
                fake_tx.kargs.append(ARG_HDMI)
                raise RuntimeError("abort")
            assert ARG_HDMI not in fake_tx.kargs
            assert ["rpm-ostree", "kargs", f"--delete-if-present={ARG_HDMI}"] in fake_tx.calls

        # Exercise remaining _revert_edid_tokens branches (no-op, empty cur_val, empty pre_val, multi-token).
        fake_noop = _FakeRpmOstree(["quiet", ARG_HDMI])
        with patch.object(ostree, "_run", side_effect=fake_noop):
            before = len(fake_noop.calls)
            backend._revert_edid_tokens([ARG_HDMI])
            assert len(fake_noop.calls) == before + 1

        fake_empty_cur = _FakeRpmOstree(["quiet", "drm.edid_firmware="])
        with patch.object(ostree, "_run", side_effect=fake_empty_cur):
            backend._revert_edid_tokens([ARG_HDMI])
            assert fake_empty_cur.kargs == ["quiet", ARG_HDMI]

        fake_empty_pre = _FakeRpmOstree(["quiet", ARG_HDMI])
        with patch.object(ostree, "_run", side_effect=fake_empty_pre):
            backend._revert_edid_tokens(["drm.edid_firmware="])
            assert fake_empty_pre.kargs == ["quiet", "drm.edid_firmware="]

        extra_tok = "drm.edid_firmware=VGA-1:edid/manual.bin"
        fake_multi = _FakeRpmOstree(["quiet", ARG_HDMI, extra_tok])
        with patch.object(ostree, "_run", side_effect=fake_multi):
            backend._revert_edid_tokens([ARG_HDMI, ARG_DP])
            assert fake_multi.kargs == ["quiet", ARG_HDMI, ARG_DP]

    def test_rejects_conflicting_selector_mapping_and_allows_idempotent_readd(self) -> None:
        backend = ostree.RpmOstreeBootBackend()
        fake_conflict = _FakeRpmOstree(["quiet", "drm.edid_firmware=DP-1:edid/custom.bin"])

        with (
            patch.object(ostree, "_run", side_effect=fake_conflict),
            pytest.raises(BootloaderInvocationError, match="Conflicting existing mapping DP-1:edid/custom.bin"),
        ):
            backend.preflight(ARG_DP)

        with (
            patch.object(ostree, "_run", side_effect=fake_conflict),
            pytest.raises(BootloaderInvocationError, match="Conflicting existing mapping DP-1:edid/custom.bin"),
        ):
            backend.add_kernel_arg(ARG_DP)

        # Idempotent re-add of the exact same selector mapping is allowed with no mutation.
        fake_same = _FakeRpmOstree(["quiet", ARG_DP])
        with patch.object(ostree, "_run", side_effect=fake_same):
            backend.preflight(ARG_DP)
            before = len(fake_same.calls)
            backend.add_kernel_arg(ARG_DP)
            assert len(fake_same.calls) == before + 1
            assert fake_same.kargs == ["quiet", ARG_DP]


# ---------------------------------------------------------------------------
# RpmOstreeInitramfsBackend
# ---------------------------------------------------------------------------


class TestRpmOstreeInitramfsBackend:
    def test_probe(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        marker = tmp_path / "ostree-booted"
        monkeypatch.setattr(ostree, "OSTREE_MARKER_PATH", str(marker))
        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/rpm-ostree" if name == "rpm-ostree" else None)
        assert ostree.RpmOstreeInitramfsBackend.probe() is False
        marker.write_text("", encoding="utf-8")
        assert ostree.RpmOstreeInitramfsBackend.probe() is True

    def test_register_unregister_and_staging_paths(self, tmp_path: Path) -> None:
        staging = tmp_path / "staging"
        dracut_d = tmp_path / "dracut.conf.d"
        backend = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(staging),
            dracut_conf_dir=str(dracut_d),
        )

        # Accepts /lib/firmware/edid/..., OSTREE_FIRMWARE_DIR/..., and custom staging_dir/...
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        backend.register_firmware_file(FW_HDMI)
        assert backend.is_firmware_file_registered(FW_HDMI) is True
        assert backend.is_firmware_file_registered(f"{OSTREE_FIRMWARE_DIR}/card0-HDMI-A-1.bin") is True
        assert backend.is_firmware_file_registered(f"{staging.as_posix()}/card0-HDMI-A-1.bin") is True

        drop_in = dracut_d / "90-edid-wizard-card0-HDMI-A-1.conf"
        assert drop_in.is_file()
        assert drop_in.read_text(encoding="utf-8") == f'install_items+=" {staging.as_posix()}/card0-HDMI-A-1.bin "\n'

        # Idempotent re-register and unregister.
        backend.register_firmware_file(FW_HDMI)
        backend.unregister_firmware_file(FW_HDMI)
        assert not drop_in.exists()
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        backend.unregister_firmware_file(FW_HDMI)  # idempotent when absent

    def test_rejects_unsafe_paths_symlinks_and_unrecognized_dropins(self, tmp_path: Path) -> None:
        staging = tmp_path / "staging"
        dracut_d = tmp_path / "dracut.conf.d"
        dracut_d.mkdir()
        backend = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(staging),
            dracut_conf_dir=str(dracut_d),
        )

        for bad_path in (
            123,
            "/etc/passwd",
            "/lib/firmware/edid/../evil.bin",
            "/lib/firmware/edid/bad name.bin",
            "/lib/firmware/edid/card0-HDMI-A-1.txt",
            f"{staging.as_posix()}/sub/card0-HDMI-A-1.bin",
        ):
            with pytest.raises(ValueError):
                backend.register_firmware_file(bad_path)  # type: ignore[arg-type]

        # Unrecognized drop-in content is refused on register, unregister, and regenerate.
        drop_in = dracut_d / "90-edid-wizard-card0-HDMI-A-1.conf"
        drop_in.write_text('install_items+=" /some/foreign/file "\n', encoding="utf-8")
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        with pytest.raises(InitramfsRegenerateError, match="unrecognized"):
            backend.register_firmware_file(FW_HDMI)
        with pytest.raises(InitramfsRegenerateError, match="unrecognized"):
            backend.unregister_firmware_file(FW_HDMI)
        with pytest.raises(InitramfsRegenerateError, match="Unrecognized content"):
            backend.regenerate()
        drop_in.unlink()

        # Symlink drop-in is refused everywhere.
        target_file = tmp_path / "target.conf"
        target_file.write_text("foreign\n", encoding="utf-8")
        drop_in.symlink_to(target_file)
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        with pytest.raises(InitramfsRegenerateError, match="symlink"):
            backend.register_firmware_file(FW_HDMI)
        with pytest.raises(InitramfsRegenerateError, match="symlink"):
            backend.unregister_firmware_file(FW_HDMI)
        with pytest.raises(InitramfsRegenerateError, match="symlink"), backend.transaction(FW_HDMI):
            pass
        with pytest.raises(InitramfsRegenerateError, match="symlink"):
            backend.regenerate()

    def test_transaction_rollback_target_releases_and_regenerate(self, tmp_path: Path) -> None:
        staging = tmp_path / "staging"
        dracut_d = tmp_path / "dracut.conf.d"
        backend = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(staging),
            dracut_conf_dir=str(dracut_d),
        )

        # Rollback removes newly written drop-in on failure.
        fake_tx = _FakeRpmOstree()
        with (
            patch.object(ostree, "_run", side_effect=fake_tx),
            pytest.raises(RuntimeError, match="rollback"),
            backend.transaction(FW_HDMI),
        ):
            backend.register_firmware_file(FW_HDMI)
            assert backend.is_firmware_file_registered(FW_HDMI) is True
            raise RuntimeError("rollback")
        assert backend.is_firmware_file_registered(FW_HDMI) is False

        # Target kernel releases returns non-empty 1-tuple.
        releases = backend.target_kernel_releases()
        assert len(releases) == 1 and bool(releases[0])

        # Regenerate passes --enable and --arg=--include pairs.
        backend.register_firmware_file(FW_HDMI)
        backend.register_firmware_file(FW_DP)
        fake = _FakeRpmOstree()
        with patch.object(ostree, "_run", side_effect=fake):
            backend.regenerate()
        expected_cmd = [
            "rpm-ostree",
            "initramfs",
            "--enable",
            "--arg=--include",
            f"--arg={staging.as_posix()}/card0-DP-1.bin",
            f"--arg={FW_DP}",
            "--arg=--include",
            f"--arg={staging.as_posix()}/card0-HDMI-A-1.bin",
            f"--arg={FW_HDMI}",
        ]
        assert fake.calls[-1] == expected_cmd

    def test_regenerate_preserves_user_args_strips_managed_and_disables_when_empty(
        self, tmp_path: Path,
    ) -> None:
        staging = tmp_path / "staging"
        dracut_d = tmp_path / "dracut.conf.d"
        backend = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(staging),
            dracut_conf_dir=str(dracut_d),
        )
        staged_hdmi = f"{staging.as_posix()}/card0-HDMI-A-1.bin"
        staged_dp = f"{staging.as_posix()}/card0-DP-1.bin"
        ostree_old = f"{OSTREE_FIRMWARE_DIR}/card0-OLD-1.bin"

        # Exercise helper predicates directly.
        assert backend._is_managed_include_pair(staged_hdmi, FW_HDMI) is True
        assert backend._is_managed_include_pair(ostree_old, "/lib/firmware/edid/card0-OLD-1.bin") is True
        assert backend._is_managed_include_pair("/etc/crypttab", "/etc/crypttab") is False
        assert backend._is_managed_include_pair("/etc/custom/foo.bin", FW_HDMI) is False

        raw_args = [
            "-I",
            "/etc/crypttab",
            "--add-drivers",
            "vfio-pci",
            "--include",
            staged_hdmi,
            FW_HDMI,
            "-I",
            ostree_old,
            "/lib/firmware/edid/card0-OLD-1.bin",
            "--include",
            "/etc/custom.conf",
            "/etc/custom.conf",
        ]
        assert backend._strip_managed_includes(raw_args) == [
            "-I",
            "/etc/crypttab",
            "--add-drivers",
            "vfio-pci",
            "--include",
            "/etc/custom.conf",
            "/etc/custom.conf",
        ]

        # Exercise _status_json and _read_initramfs_state error paths.
        with (
            patch.object(ostree, "_run", return_value=_completed(0, b"bad-json")),
            pytest.raises(InitramfsRegenerateError, match="Invalid JSON"),
        ):
            backend._status_json()
        with (
            patch.object(ostree, "_run", return_value=_completed(0, b"[]")),
            pytest.raises(InitramfsRegenerateError, match="Expected JSON object"),
        ):
            backend._status_json()
        with (
            patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[{"booted": False}])),
            pytest.raises(InitramfsRegenerateError, match="No target deployment"),
        ):
            backend._read_initramfs_state()

        # Pre-existing user args are preserved while stale managed includes are replaced.
        user_args = ["-I", "/etc/crypttab", "--add-drivers", "vfio-pci"]
        fake_user = _FakeRpmOstree(
            deployments=[
                {
                    "booted": True,
                    "initramfs-enabled": True,
                    "initramfs-args": [*user_args, "--include", staged_hdmi, FW_HDMI, "-I", ostree_old, FW_DP],
                }
            ]
        )
        backend.register_firmware_file(FW_DP)
        with patch.object(ostree, "_run", side_effect=fake_user):
            assert backend._read_initramfs_state()[0] is True
            backend.regenerate()
        assert fake_user.calls[-1] == [
            "rpm-ostree",
            "initramfs",
            "--enable",
            "--arg=-I",
            "--arg=/etc/crypttab",
            "--arg=--add-drivers",
            "--arg=vfio-pci",
            "--arg=--include",
            f"--arg={staged_dp}",
            f"--arg={FW_DP}",
        ]

        # Removing the last EDID drop-in while user args exist keeps --enable with user args only.
        backend.unregister_firmware_file(FW_DP)
        with patch.object(ostree, "_run", side_effect=fake_user):
            backend.regenerate()
        assert fake_user.calls[-1] == [
            "rpm-ostree",
            "initramfs",
            "--enable",
            "--arg=-I",
            "--arg=/etc/crypttab",
            "--arg=--add-drivers",
            "--arg=vfio-pci",
        ]

        # Removing the last EDID drop-in when no user args remain calls --disable.
        fake_no_user = _FakeRpmOstree(
            deployments=[
                {
                    "booted": True,
                    "initramfs-enabled": True,
                    "initramfs-args": ["--include", staged_dp, FW_DP],
                }
            ]
        )
        with patch.object(ostree, "_run", side_effect=fake_no_user):
            backend.regenerate()
        assert fake_no_user.calls[-1] == ["rpm-ostree", "initramfs", "--disable"]

    def test_transaction_rolls_back_initramfs_state_and_handles_restore_failure(self, tmp_path: Path) -> None:
        staging = tmp_path / "staging"
        dracut_d = tmp_path / "dracut.conf.d"
        backend = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(staging),
            dracut_conf_dir=str(dracut_d),
        )

        # Case 1: prior initramfs was disabled -> rollback invokes --disable and removes drop-in.
        fake_disabled = _FakeRpmOstree(
            deployments=[{"booted": True, "initramfs-enabled": False, "initramfs-args": []}],
        )
        with (
            patch.object(ostree, "_run", side_effect=fake_disabled),
            pytest.raises(RuntimeError, match="post-regen failure"),
            backend.transaction(FW_HDMI),
        ):
            with backend.transaction(FW_DP):  # nested re-entry
                backend.register_firmware_file(FW_HDMI)
                backend.regenerate()
            raise RuntimeError("post-regen failure")
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        assert fake_disabled.calls[-1] == ["rpm-ostree", "initramfs", "--disable"]

        # Case 2: prior initramfs had user args -> rollback restores exact prior user args.
        prior_args = ["-I", "/etc/crypttab", "--add-drivers", "vfio-pci"]
        fake_user = _FakeRpmOstree(
            deployments=[{"booted": True, "initramfs-enabled": True, "initramfs-args": list(prior_args)}],
        )
        with (
            patch.object(ostree, "_run", side_effect=fake_user),
            pytest.raises(RuntimeError, match="post-regen failure"),
            backend.transaction(FW_HDMI),
        ):
            backend.register_firmware_file(FW_HDMI)
            backend.regenerate()
            raise RuntimeError("post-regen failure")
        assert backend.is_firmware_file_registered(FW_HDMI) is False
        assert fake_user.calls[-1] == [
            "rpm-ostree",
            "initramfs",
            "--enable",
            "--arg=-I",
            "--arg=/etc/crypttab",
            "--arg=--add-drivers",
            "--arg=vfio-pci",
        ]
        assert fake_user.deployments[0]["initramfs-args"] == prior_args

        # Case 3: rollback restore command fails -> raises BootRollbackError.
        fake_fail = _FakeRpmOstree(
            deployments=[{"booted": True, "initramfs-enabled": True, "initramfs-args": list(prior_args)}],
        )
        with (
            patch.object(ostree, "_run", side_effect=fake_fail),
            pytest.raises(BootRollbackError, match="Could not restore rpm-ostree initramfs"),
            backend.transaction(FW_HDMI),
        ):
            backend.register_firmware_file(FW_HDMI)
            backend.regenerate()
            fake_fail.fail_on_call = len(fake_fail.calls) + 1
            raise RuntimeError("primary failure")

        # Case 4: initial status fails on transaction entry, captured on regenerate, then restored.
        fake_delayed = _FakeRpmOstree(
            deployments=[{"booted": True, "initramfs-enabled": False, "initramfs-args": []}],
        )
        fake_delayed.fail_on_call = 1
        with (
            patch.object(ostree, "_run", side_effect=fake_delayed),
            pytest.raises(RuntimeError, match="after-capture"),
            backend.transaction(FW_HDMI),
        ):
            backend.register_firmware_file(FW_HDMI)
            backend.regenerate()
            raise RuntimeError("after-capture")
        assert fake_delayed.calls[-1] == ["rpm-ostree", "initramfs", "--disable"]

        # Case 5: regenerated flag set without captured prior state raises BootRollbackError.
        with (
            patch.object(ostree, "_run", return_value=_completed(1, stderr=b"unavailable")),
            pytest.raises(BootRollbackError, match="prior state unavailable"),
            backend.transaction(FW_HDMI),
        ):
            backend._tx_regenerated = True
            raise RuntimeError("boom")

    def test_verify_firmware_file_outcomes(self, tmp_path: Path) -> None:
        staging = tmp_path / "staging"
        staging.mkdir()
        dracut_d = tmp_path / "dracut.conf.d"
        backend = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(staging),
            dracut_conf_dir=str(dracut_d),
        )
        staged_str = f"{staging.as_posix()}/card0-HDMI-A-1.bin"
        staged_file = staging / "card0-HDMI-A-1.bin"

        # 1. Absent from target deployment -> False (regardless of drop-in or staged file state).
        disabled_dep = {"booted": True, "initramfs-enabled": False}
        enabled_other_dep = {
            "booted": True,
            "initramfs-enabled": True,
            "initramfs-args": ["--include", f"{staging.as_posix()}/card0-DP-1.bin", FW_DP],
        }
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[disabled_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is False
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[enabled_other_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is False

        # Bare pending deployments[0] (no initramfs-* keys) supersedes a booted deployment carrying include -> False.
        good_dep = {
            "booted": True,
            "initramfs-enabled": True,
            "initramfs-args": ["--include", staged_str, FW_HDMI],
        }
        bare_pending = {"booted": False, "id": "pending-0"}
        backend.register_firmware_file(FW_HDMI)
        staged_file.write_bytes(b"\x00\xff\xff\xff" * 32)
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[bare_pending, good_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is False

        # 2. Present in deployment + drop-in registered + valid staged file -> True.
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[good_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is True

        # Matching pending/staged deployment with --arg= prefix and -I form -> True.
        pending_dep = {
            "staged": True,
            "regenerate-initramfs": True,
            "initramfs-args": ["--arg=--include", f"--arg={staged_str}", f"--arg={FW_HDMI}"],
        }
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[pending_dep, disabled_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is True

        short_flag_dep = {
            "booted": True,
            "initramfs-enabled": True,
            "initramfs-args": ["-I", staged_str, FW_HDMI],
        }
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[short_flag_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is True

        # 3. Inconsistent state (deployment carries include while drop-in or staged file is invalid) -> None.
        # Drop-in removed while deployment still carries --include -> fail closed (None).
        backend.unregister_firmware_file(FW_HDMI)
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[good_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is None

        # Re-register drop-in and test invalid staged files (missing, empty, oversized, symlink) -> None.
        backend.register_firmware_file(FW_HDMI)
        staged_file.unlink()
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[good_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is None

        staged_file.write_bytes(b"")
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[good_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is None

        staged_file.write_bytes(b"\x00" * (MAX_EDID + 1))
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[good_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is None

        staged_file.unlink()
        real_edid = tmp_path / "real.bin"
        real_edid.write_bytes(b"\x00\xff\xff\xff" * 32)
        staged_file.symlink_to(real_edid)
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[good_dep])):
            assert backend.verify_firmware_file(FW_HDMI) is None

        # 4. Status query failure (malformed JSON, non-dict, no booted deployment, error) -> None.
        staged_file.unlink()
        staged_file.write_bytes(b"\x00\xff\xff\xff" * 32)
        with patch.object(ostree, "_run", return_value=_completed(0, b"bad json")):
            assert backend.verify_firmware_file(FW_HDMI) is None
        with patch.object(ostree, "_run", return_value=_completed(0, b"[]")):
            assert backend.verify_firmware_file(FW_HDMI) is None
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[{"booted": False}])):
            assert backend.verify_firmware_file(FW_HDMI) is None
        with patch.object(ostree, "_run", return_value=_completed(1, stderr=b"rpm-ostree failed")):
            assert backend.verify_firmware_file(FW_HDMI) is None


# ---------------------------------------------------------------------------
# Wave 2A / 2B cascade, mapping verification, status, and API integration
# ---------------------------------------------------------------------------


class TestCascadeAndPlatformIntegration:
    def test_cascade_ordering_and_membership(self) -> None:
        bl = persist_cascade._BOOTLOADER_BACKEND_CASCADE
        im = persist_cascade._INITRAMFS_BACKEND_CASCADE

        assert ostree.RpmOstreeBootBackend in bl
        assert uki.UkiBootBackend in bl
        assert extra_bl.LimineBackend in bl
        assert extra_bl.RefindBackend in bl
        assert bl.index(ostree.RpmOstreeBootBackend) < bl.index(bb.GrubbyBackend)
        assert bl.index(uki.UkiBootBackend) < bl.index(bb.SystemdBootBackend)

        assert ostree.RpmOstreeInitramfsBackend in im
        assert uki.UkiInitramfsBackend in im

    def test_effective_firmware_dir_resolves_ostree_staging(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        custom = str(tmp_path / "custom-fw")
        assert persist_paths.effective_firmware_dir(custom) == custom
        assert persist_paths.effective_firmware_dir(bootloader=ostree.RpmOstreeBootBackend()) == OSTREE_FIRMWARE_DIR
        assert (
            persist_paths.effective_firmware_dir(initramfs=ostree.RpmOstreeInitramfsBackend())
            == OSTREE_FIRMWARE_DIR
        )

        atomic_env = HostEnvironment("rpm-ostree", True, False, True, True, "/usr", True, None)
        monkeypatch.setattr(imm, "detect_host_environment", lambda: atomic_env)
        assert persist_paths.effective_firmware_dir() == OSTREE_FIRMWARE_DIR

        std_env = HostEnvironment("standard", False, False, False, False, "/opt/edid-wizard", True, None)
        monkeypatch.setattr(imm, "detect_host_environment", lambda: std_env)
        assert persist_paths.effective_firmware_dir() == persist_paths.FIRMWARE_DIR

    def test_firmware_backends_blocked_on_steamos_and_immutable_other(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        steamos_env = HostEnvironment(
            "steamos", False, True, True, True, STEAMOS_INSTALL_PREFIX, False, "SteamOS blocks firmware",
        )
        monkeypatch.setattr(imm, "detect_host_environment", lambda: steamos_env)
        if hasattr(persist_cascade, "detect_host_environment"):
            monkeypatch.setattr(persist_cascade, "detect_host_environment", lambda: steamos_env)
        with pytest.raises(PersistError, match="SteamOS"):
            persist_cascade.firmware_backends()

        other_env = HostEnvironment(
            "immutable-other", False, False, True, False, STEAMOS_INSTALL_PREFIX, False, "Read-only /usr",
        )
        monkeypatch.setattr(imm, "detect_host_environment", lambda: other_env)
        if hasattr(persist_cascade, "detect_host_environment"):
            monkeypatch.setattr(persist_cascade, "detect_host_environment", lambda: other_env)
        with pytest.raises(PersistError, match="Read-only"):
            persist_cascade.firmware_backends()

    def test_firmware_target_preflight_blocks_steamos_and_immutable_other_with_explicit_backends(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        loader = extra_bl.LimineBackend(config_path=str(tmp_path / "limine.conf"), boot_root=str(tmp_path))
        image = ib.DracutBackend(conf_d=str(tmp_path / "dracut.conf.d"))
        target = persist_firmware.FirmwareTarget(loader=loader, image=image, arg=ARG_HDMI, path=FW_HDMI)

        steamos_env = HostEnvironment(
            "steamos", False, True, True, True, STEAMOS_INSTALL_PREFIX, False, "SteamOS blocks firmware",
        )
        monkeypatch.setattr(imm, "detect_host_environment", lambda: steamos_env)
        with pytest.raises(PersistError, match="SteamOS"):
            target.preflight(replacing=False)

        # SteamOS admin_cli fallback recommends /var/opt/edid-wizard/bin/edid-wizard.
        def _deny_trusted(*_args: object) -> None:
            raise PersistError("untrusted")

        monkeypatch.setattr(persist_state, "_trusted_paths", _deny_trusted)
        assert persist_state.admin_cli() == f"{STEAMOS_INSTALL_PREFIX}/bin/edid-wizard"

        other_env = HostEnvironment(
            "immutable-other", False, False, True, False, STEAMOS_INSTALL_PREFIX, False, "Read-only /usr",
        )
        monkeypatch.setattr(imm, "detect_host_environment", lambda: other_env)
        with pytest.raises(PersistError, match="Read-only"):
            target.preflight(replacing=False)

    def test_select_and_require_matching_loader_for_rpm_ostree(self, tmp_path: Path) -> None:
        loader = ostree.RpmOstreeBootBackend()
        ostree_img = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(tmp_path / "staging"),
            dracut_conf_dir=str(tmp_path / "dracut.conf.d"),
        )
        dracut_img = ib.DracutBackend(conf_d=str(tmp_path / "dracut"))

        selected = ib.select_image_backend(loader, [dracut_img, ostree_img])
        assert selected is ostree_img
        ib.require_matching_loader(loader, ostree_img)

        with pytest.raises(NoSupportedInitramfsError):
            ib.select_image_backend(loader, [dracut_img])
        with pytest.raises(NoSupportedInitramfsError):
            ib.require_matching_loader(loader, dracut_img)

        limine = extra_bl.LimineBackend(config_path=str(tmp_path / "limine.conf"), boot_root=str(tmp_path))
        with pytest.raises(NoSupportedInitramfsError):
            ib.require_matching_loader(limine, ostree_img)

    def test_expected_and_verify_firmware_mappings_for_rpm_ostree(self) -> None:
        loader = ostree.RpmOstreeBootBackend()
        fake = _FakeRpmOstree(["quiet", ARG_DP])

        with patch.object(ostree, "_run", side_effect=fake):
            expected = bb.expected_firmware_mappings(loader, ARG_HDMI, remove=False)
            assert expected is not None
            assert FW_DP in expected.peer_paths

            loader.add_kernel_arg(ARG_HDMI)
            assert bb.verify_firmware_mappings(loader, expected) is True
            assert bb.has_stored_kernel_arg(loader, ARG_HDMI) is True

            # Drift after expected_firmware_mappings must raise BootloaderInvocationError.
            fake.kargs = ["quiet", ARG_DP]
            with pytest.raises(BootloaderInvocationError):
                bb.verify_firmware_mappings(loader, expected)

    def test_capabilities_and_persistence_status_expose_host_and_secure_boot(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        pytest.importorskip("flask")
        from edid_wizard.web import app as web_app
        from tests.web_helpers import CONNECTOR, authenticated_client

        host_env = HostEnvironment(
            kind="rpm-ostree",
            ostree_booted=True,
            steamos=False,
            usr_readonly=True,
            firmware_dir_readonly=True,
            recommended_install_prefix="/usr",
            firmware_supported=True,
            firmware_refusal_reason=None,
        )
        sb_state = SecureBootState(
            enabled=True,
            uki_signer="sbctl",
            can_rebuild_uki=True,
            reason="Verified sbctl keys",
        )

        monkeypatch.setattr(imm, "detect_host_environment", lambda: host_env)
        monkeypatch.setattr(extra_bl, "assess_uki_safety", lambda **kw: sb_state)
        for mod in (web_app, persist_status):
            if hasattr(mod, "detect_host_environment"):
                monkeypatch.setattr(mod, "detect_host_environment", lambda: host_env)
            if hasattr(mod, "assess_uki_safety"):
                monkeypatch.setattr(mod, "assess_uki_safety", lambda **kw: sb_state)

        app = web_app.create_app()
        client = authenticated_client(app)
        resp = client.get("/api/capabilities")
        assert resp.status_code == 200
        caps = resp.get_json()
        assert caps["host_environment"] == host_env.to_dict()
        assert caps["secure_boot"] == sb_state.to_dict()

        monkeypatch.setattr(system, "connector_connected", lambda c: False)
        monkeypatch.setattr(persist, "_resolve_status_bootloader_backend", lambda: None)
        monkeypatch.setattr(persist, "_resolve_status_initramfs_backend", lambda: None)
        monkeypatch.setattr(persist, "detect_desktop_environment", lambda: "unknown")

        st = persist.get_persistence_status(
            CONNECTOR,
            firmware_dir=str(tmp_path / "fw"),
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(tmp_path / "svc"),
            rules_dir=str(tmp_path / "rules"),
            state_dir=str(tmp_path / "state"),
        )
        assert st["host_environment"] == host_env.to_dict()
        assert st["secure_boot"] == sb_state.to_dict()

    def test_persistence_status_surfaces_unmanaged_ostree_firmware(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        connector = "card0-HDMI-A-1"
        host_env = HostEnvironment(
            kind="rpm-ostree",
            ostree_booted=True,
            steamos=False,
            usr_readonly=True,
            firmware_dir_readonly=True,
            recommended_install_prefix="/usr",
            firmware_supported=True,
            firmware_refusal_reason=None,
        )
        sb_state = SecureBootState(
            enabled=False,
            uki_signer=None,
            can_rebuild_uki=True,
            reason="Secure Boot disabled",
        )
        ostree_fw_dir = tmp_path / "etc-edid-wizard-firmware"
        ostree_fw_dir.mkdir()
        unmanaged_fw = ostree_fw_dir / f"{connector}.bin"
        unmanaged_fw.write_bytes(b"\x00\xff\xff\xff\xff\xff\xff\x00" + b"\x00" * 120)

        monkeypatch.setattr(imm, "detect_host_environment", lambda: host_env)
        monkeypatch.setattr(persist_status, "detect_host_environment", lambda: host_env)
        monkeypatch.setattr(persist_status, "assess_uki_safety", lambda **kw: sb_state)
        monkeypatch.setattr(platform_contract, "OSTREE_FIRMWARE_DIR", str(ostree_fw_dir))
        monkeypatch.setattr(persist_status, "check_unmanaged_firmware", lambda c: None)
        monkeypatch.setattr(system, "connector_connected", lambda c: False)
        monkeypatch.setattr(persist, "_resolve_status_bootloader_backend", lambda: None)
        monkeypatch.setattr(persist, "_resolve_status_initramfs_backend", lambda: None)
        monkeypatch.setattr(persist, "detect_desktop_environment", lambda: "unknown")

        # Default firmware_dir resolves via effective_firmware_dir() so unmanaged ostree firmware is surfaced.
        st_unmanaged = persist.get_persistence_status(
            connector,
            edid_dir=str(tmp_path / "edid"),
            service_dir=str(tmp_path / "svc"),
            rules_dir=str(tmp_path / "rules"),
            state_dir=str(tmp_path / "state"),
        )
        assert st_unmanaged["firmware_edid"] is True
        assert st_unmanaged["firmware_edid_path"] == str(unmanaged_fw)
        assert any("Unmanaged or incomplete installation" in issue for issue in st_unmanaged["issues"])
        assert st_unmanaged["state_label"] == "mismatch_needs_investigation"


class TestE4OstreeFixes:
    def test_e4_2_mutating_kargs_timeout_and_batched_rollback(self) -> None:
        backend = ostree.RpmOstreeBootBackend()
        timeouts: list[tuple[list[str], float]] = []
        fake = _FakeRpmOstree(["quiet"])

        def recording(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            timeouts.append((list(cmd), timeout))
            return fake(cmd, timeout=timeout)

        with patch.object(ostree, "_run", side_effect=recording):
            backend.add_kernel_arg(ARG_HDMI)
            backend.remove_kernel_arg(ARG_HDMI)
        assert timeouts[0] == (["rpm-ostree", "kargs"], 30.0)
        assert timeouts[1][1] == 300.0
        assert timeouts[3][1] == 300.0

        # Multi-token rollback executes a SINGLE batched rpm-ostree kargs call with timeout=300.0.
        timeouts.clear()
        extra_tok = "drm.edid_firmware=VGA-1:edid/manual.bin"
        fake_multi = _FakeRpmOstree(["quiet", ARG_HDMI, extra_tok])

        def recording_multi(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
            timeouts.append((list(cmd), timeout))
            return fake_multi(cmd, timeout=timeout)

        with patch.object(ostree, "_run", side_effect=recording_multi):
            backend._revert_edid_tokens([ARG_HDMI, ARG_DP])
        mutate_calls = [(cmd, t) for cmd, t in timeouts if len(cmd) > 2]
        assert len(mutate_calls) == 1
        assert mutate_calls[0][1] == 300.0
        assert f"--delete-if-present={extra_tok}" in mutate_calls[0][0]
        assert f"--append-if-missing={ARG_DP}" in mutate_calls[0][0]
        assert fake_multi.kargs == ["quiet", ARG_HDMI, ARG_DP]

    def test_e4_7_preserves_preexisting_initramfs_enable_on_removal(self, tmp_path: Path) -> None:
        staging = tmp_path / "staging"
        dracut_d = tmp_path / "dracut.conf.d"
        dracut_d.mkdir()
        (dracut_d / "custom-luks.conf").write_text('install_items+=" /etc/crypttab "\n', encoding="utf-8")
        backend = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(staging),
            dracut_conf_dir=str(dracut_d),
        )
        fake = _FakeRpmOstree(
            deployments=[{"booted": True, "initramfs-enabled": True, "initramfs-args": []}],
        )
        with patch.object(ostree, "_run", side_effect=fake):
            backend.register_firmware_file(FW_HDMI)
            backend.regenerate()
            backend.unregister_firmware_file(FW_HDMI)
            backend.regenerate()
        assert fake.deployments[0]["initramfs-enabled"] is True
        assert fake.calls[-1] == ["rpm-ostree", "initramfs", "--enable"]

        # When EDID Wizard turned initramfs on (disabled -> enabled) and no foreign drop-in exists,
        # final removal cleanly runs --disable.
        dracut_clean = tmp_path / "dracut-clean"
        backend_clean = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(staging),
            dracut_conf_dir=str(dracut_clean),
        )
        fake_clean = _FakeRpmOstree(
            deployments=[{"booted": True, "initramfs-enabled": False, "initramfs-args": []}],
        )
        with patch.object(ostree, "_run", side_effect=fake_clean):
            backend_clean.register_firmware_file(FW_HDMI)
            backend_clean.regenerate()
            backend_clean.unregister_firmware_file(FW_HDMI)
            backend_clean.regenerate()
        assert fake_clean.deployments[0]["initramfs-enabled"] is False
        assert fake_clean.calls[-1] == ["rpm-ostree", "initramfs", "--disable"]

    def test_e4_18_verify_firmware_checks_bytes_checksum_and_initramfs(self, tmp_path: Path) -> None:
        import hashlib

        from tests.test_uki_backends import _build_initrd_cpio

        staging = tmp_path / "staging"
        staging.mkdir()
        dracut_d = tmp_path / "dracut.conf.d"
        boot_ostree = tmp_path / "boot-ostree"
        dep_dir = boot_ostree / "fedora-abc123"
        dep_dir.mkdir(parents=True)
        payload = b"\x00\xff\xff\xff\xff\xff\xff\x00" + b"\x42" * 120
        digest = hashlib.sha256(payload).hexdigest()
        staged_str = f"{staging.as_posix()}/card0-HDMI-A-1.bin"
        (staging / "card0-HDMI-A-1.bin").write_bytes(payload)

        initrd_path = dep_dir / "initramfs-6.12.4.img"
        initrd_path.write_bytes(_build_initrd_cpio({"lib/firmware/edid/card0-HDMI-A-1.bin": payload}))
        dep = {
            "booted": True,
            "osname": "fedora",
            "bootcsum": "abc123",
            "kernel-version": "6.12.4",
            "initramfs-enabled": True,
            "initramfs-args": ["--include", staged_str, FW_HDMI],
        }
        backend = ostree.RpmOstreeInitramfsBackend(
            firmware_staging_dir=str(staging),
            dracut_conf_dir=str(dracut_d),
            boot_ostree_dir=str(boot_ostree),
        )
        backend.register_firmware_file(FW_HDMI)
        with patch.object(ostree, "_run", side_effect=_FakeRpmOstree(deployments=[dep])):
            assert backend.verify_firmware_file(FW_HDMI, expected_bytes=payload, expected_sha256=digest) is True
            assert backend.verify_firmware_file(FW_HDMI, expected_bytes=b"\x01" * 128) is None
            assert backend.verify_firmware_file(FW_HDMI, expected_sha256="0" * 64) is None

            # Corrupt staged file while keeping valid size -> mismatch vs initramfs returns None.
            (staging / "card0-HDMI-A-1.bin").write_bytes(b"\x99" * 128)
            assert backend.verify_firmware_file(FW_HDMI) is None

            # Restore staged file, remove initramfs -> returns False.
            (staging / "card0-HDMI-A-1.bin").write_bytes(payload)
            initrd_path.unlink()
            assert backend.verify_firmware_file(FW_HDMI) is False

    def test_e4_23_has_recovery_entry_checks_grubenv_menu_auto_hide(self, tmp_path: Path) -> None:
        grubenv = tmp_path / "grubenv"
        grubenv.write_bytes(b"# GRUB Environment Block\n")
        backend = ostree.RpmOstreeBootBackend(
            grubenv_path=str(grubenv),
            editenv_bin="/usr/bin/grub2-editenv",
        )
        fake = _FakeRpmOstree()
        for hidden_val, expected in (("1", False), ("2", False), ("0", True)):
            with (
                patch.object(ostree, "_run", side_effect=fake),
                patch.object(bb, "_run", return_value=_completed(0, f"menu_auto_hide={hidden_val}\n".encode())),
            ):
                assert backend.has_recovery_entry() is expected
