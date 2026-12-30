"""Tests for Secure Boot UKI assessment, LimineBackend, and RefindBackend."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import _bootloader_backends as bb
from edid_wizard import _extra_bootloaders as extra
from edid_wizard import _subprocess as subproc
from edid_wizard._errors import BootloaderInvocationError
from edid_wizard._platform_contract import SECURE_BOOT_GUID
from edid_wizard.persist import firmware as persist_firmware

ARG_HDMI = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
ARG_DP = "drm.edid_firmware=DP-1:edid/card0-DP-1.bin"
FW_DP = "/lib/firmware/edid/card0-DP-1.bin"
LOADER_INFO_GUID = bb._SYSTEMD_BOOT_GUID


def _completed(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _efivar_str(text: str) -> bytes:
    return b"\x07\x00\x00\x00" + text.encode("utf-16-le") + b"\x00\x00"


def _write_loader_info(efivars: Path, product: str) -> None:
    (efivars / f"LoaderInfo-{LOADER_INFO_GUID}").write_bytes(_efivar_str(product))


def _write_secure_boot(efivars: Path, payload: bytes) -> None:
    (efivars / f"SecureBoot-{SECURE_BOOT_GUID}").write_bytes(payload)


def _make_sbctl_keys(root: Path) -> Path:
    db_dir = root / "db"
    db_dir.mkdir(parents=True, exist_ok=True)
    (db_dir / "db.key").write_bytes(b"PRIVATE-KEY")
    (db_dir / "db.pem").write_bytes(b"PUBLIC-CERT")
    return root


def _sbctl_status_proc(
    *,
    installed: bool = True,
    setup_mode: bool = False,
    secure_boot: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    payload = json.dumps(
        {"installed": installed, "setup_mode": setup_mode, "secure_boot": secure_boot}
    ).encode("utf-8")
    return _completed(0, payload)


# ---------------------------------------------------------------------------
# Secure Boot detection, UKI signer detection, and safety assessment
# ---------------------------------------------------------------------------


class TestSecureBootAndUkiSafety:
    def test_detect_secure_boot_states(self, tmp_path: Path) -> None:
        # Absent -> None.
        assert extra.detect_secure_boot(str(tmp_path)) is None

        # Enabled -> True.
        _write_secure_boot(tmp_path, b"\x07\x00\x00\x00\x01")
        assert extra.detect_secure_boot(str(tmp_path)) is True

        # Disabled -> False.
        _write_secure_boot(tmp_path, b"\x07\x00\x00\x00\x00")
        assert extra.detect_secure_boot(str(tmp_path)) is False

        # Malformed / truncated -> None.
        _write_secure_boot(tmp_path, b"\x07\x00\x00")
        assert extra.detect_secure_boot(str(tmp_path)) is None

        # Invalid value byte -> None.
        _write_secure_boot(tmp_path, b"\x07\x00\x00\x00\x02")
        assert extra.detect_secure_boot(str(tmp_path)) is None

        # Symlink -> None.
        sb_path = tmp_path / f"SecureBoot-{SECURE_BOOT_GUID}"
        sb_path.unlink()
        other = tmp_path / "real-sb"
        other.write_bytes(b"\x07\x00\x00\x00\x01")
        sb_path.symlink_to(other)
        assert extra.detect_secure_boot(str(tmp_path)) is None

    def test_detect_uki_signer(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        keys_dir = _make_sbctl_keys(tmp_path / "keys")

        # Missing sbctl binary.
        assert extra.detect_uki_signer(sbctl_bin="", sbctl_key_dirs=(str(keys_dir),)) is None
        monkeypatch.setattr(shutil, "which", lambda name: None)
        assert extra.detect_uki_signer(sbctl_key_dirs=(str(keys_dir),)) is None

        # sbctl present, but no keys.
        empty_keys = tmp_path / "empty-keys"
        empty_keys.mkdir()
        assert extra.detect_uki_signer(sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(empty_keys),)) is None

        # sbctl present with only db.key (missing db.pem).
        partial = tmp_path / "partial"
        (partial / "db").mkdir(parents=True)
        (partial / "db" / "db.key").write_bytes(b"KEY")
        assert extra.detect_uki_signer(sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(partial),)) is None

        # 0-byte db.key or 0-byte db.pem is rejected.
        empty_key = tmp_path / "empty-key"
        (empty_key / "db").mkdir(parents=True)
        (empty_key / "db" / "db.key").write_bytes(b"")
        (empty_key / "db" / "db.pem").write_bytes(b"CERT")
        assert extra.detect_uki_signer(sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(empty_key),)) is None

        empty_pem = tmp_path / "empty-pem"
        (empty_pem / "db").mkdir(parents=True)
        (empty_pem / "db" / "db.key").write_bytes(b"KEY")
        (empty_pem / "db" / "db.pem").write_bytes(b"")
        assert extra.detect_uki_signer(sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(empty_pem),)) is None

        # Symlink db.key is rejected.
        sym_keys = tmp_path / "sym-keys"
        (sym_keys / "db").mkdir(parents=True)
        (sym_keys / "db" / "db.key").symlink_to(keys_dir / "db" / "db.key")
        (sym_keys / "db" / "db.pem").write_bytes(b"CERT")
        assert extra.detect_uki_signer(sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(sym_keys),)) is None

        # sbctl present with full non-empty db/db.key + db/db.pem.
        assert extra.detect_uki_signer(sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(keys_dir),)) == "sbctl"

    def test_assess_uki_safety_all_four_states(self, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        keys_dir = _make_sbctl_keys(tmp_path / "keys")
        empty_keys = tmp_path / "no-keys"
        empty_keys.mkdir()

        # 1. Secure Boot OFF -> allowed even without sbctl.
        _write_secure_boot(efivars, b"\x07\x00\x00\x00\x00")
        sb_off = extra.assess_uki_safety(
            efivars_root=str(efivars), sbctl_bin="", sbctl_key_dirs=(str(empty_keys),),
        )
        assert sb_off.enabled is False
        assert sb_off.uki_signer is None
        assert sb_off.can_rebuild_uki is True

        # 2. Secure Boot ON + sbctl keys + enrolled in sbctl status --json -> allowed.
        _write_secure_boot(efivars, b"\x07\x00\x00\x00\x01")
        with patch.object(extra, "_run", return_value=_sbctl_status_proc()) as mock_sbctl:
            sb_signed = extra.assess_uki_safety(
                efivars_root=str(efivars), sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(keys_dir),),
            )
        mock_sbctl.assert_called_once_with(["/usr/bin/sbctl", "status", "--json"])
        assert sb_signed.enabled is True
        assert sb_signed.uki_signer == "sbctl"
        assert sb_signed.can_rebuild_uki is True

        # 2b. Secure Boot ON + sbctl keys, but not enrolled / setup mode / sbctl status failure -> blocked.
        assert extra._sbctl_keys_enrolled("") is False
        for side_effect in (
            [_sbctl_status_proc(installed=False, setup_mode=False, secure_boot=True)],
            [_sbctl_status_proc(installed=True, setup_mode=True, secure_boot=True)],
            [_sbctl_status_proc(installed=True, setup_mode=False, secure_boot=False)],
            [_completed(1, stderr=b"sbctl failed")],
            [_completed(0, b"not-json")],
            [_completed(0, b"[]")],
            [subprocess.TimeoutExpired(["sbctl", "status", "--json"], 30.0)],
            [OSError("sbctl missing")],
        ):
            with patch.object(extra, "_run", side_effect=side_effect):
                sb_unenrolled = extra.assess_uki_safety(
                    efivars_root=str(efivars), sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(keys_dir),),
                )
            assert sb_unenrolled.enabled is True
            assert sb_unenrolled.uki_signer == "sbctl"
            assert sb_unenrolled.can_rebuild_uki is False
            assert "not enrolled" in sb_unenrolled.reason

        # 3. Secure Boot ON + no keys -> blocked with refusal reason.
        sb_blocked = extra.assess_uki_safety(
            efivars_root=str(efivars), sbctl_bin="", sbctl_key_dirs=(str(empty_keys),),
        )
        assert sb_blocked.enabled is True
        assert sb_blocked.uki_signer is None
        assert sb_blocked.can_rebuild_uki is False
        assert "Secure Boot" in sb_blocked.reason

        # 4. Secure Boot unknown (None) -> blocked fail-closed.
        (efivars / f"SecureBoot-{SECURE_BOOT_GUID}").unlink()
        sb_unknown = extra.assess_uki_safety(
            efivars_root=str(efivars), sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(keys_dir),),
        )
        assert sb_unknown.enabled is None
        assert sb_unknown.can_rebuild_uki is False
        assert "Could not determine" in sb_unknown.reason


class TestBootctlLoaderProductHelper:
    def test_run_and_bootctl_product_parsing(self) -> None:
        sample = (
            "System:\n"
            "  Firmware: UEFI 2.80\n"
            "\n"
            "Current Boot Loader:\n"
            "  Product: Limine 8.6.0\n"
            "  Features: Boot counting\n"
        )
        # Mock _subprocess.run directly to execute _extra_bootloaders._run.
        with patch.object(subproc, "run", return_value=_completed(0, sample.encode("utf-8"))) as mock_sub:
            assert extra._bootctl_loader_product() == "Limine 8.6.0"
        mock_sub.assert_called_once()

        # Timeout with partial stdout still extracts Product.
        exc = subprocess.TimeoutExpired(["bootctl", "status"], 30.0, output=sample.encode("utf-8"))
        with patch.object(extra, "_run", side_effect=exc):
            assert extra._bootctl_loader_product() == "Limine 8.6.0"

        # OSError -> None.
        with patch.object(extra, "_run", side_effect=FileNotFoundError("bootctl")):
            assert extra._bootctl_loader_product() is None

        # Blank / other section without Product -> None.
        with patch.object(extra, "_run", return_value=_completed(0, b"Boot Loader:\nOther:\n  Product: X\n")):
            assert extra._bootctl_loader_product() is None


# ---------------------------------------------------------------------------
# LimineBackend
# ---------------------------------------------------------------------------


_SAMPLE_LIMINE = (
    "timeout: 0\n"
    "\n"
    "/Arch Linux\n"
    "    protocol: linux\n"
    "    path: boot():/vmlinuz-linux\n"
    "    module_path: boot():/intel-ucode.img\n"
    "    module_path: boot():/initramfs-linux.img\n"
    "    cmdline: root=UUID=1234 rw quiet\n"
)


class TestLimineBackend:
    def test_probe_loader_info_competing_veto_and_config_fallback(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        conf = tmp_path / "limine.conf"
        conf.write_text(_SAMPLE_LIMINE, encoding="utf-8")
        monkeypatch.setattr(extra, "LIMINE_CONF_CANDIDATES", (str(conf),))

        # LoaderInfo identifies Limine -> True (directly exercises _read_efi_loader_info).
        _write_loader_info(efivars, "Limine 8.6.0")
        assert extra.LimineBackend.probe(efivars_root=str(efivars)) is True

        # Competing or unrecognized loaders veto even though limine.conf exists.
        for competitor in ("systemd-boot 256", "GNU GRUB 2.12", "rEFInd 0.14.2", "Clover r5158", "Syslinux 6.04"):
            _write_loader_info(efivars, competitor)
            assert extra.LimineBackend.probe(efivars_root=str(efivars)) is False

        # Absent LoaderInfo + no bootctl product -> falls back to readable limine.conf.
        (efivars / f"LoaderInfo-{LOADER_INFO_GUID}").unlink()
        with patch.object(extra, "_bootctl_loader_product", return_value=None):
            assert extra.LimineBackend.probe(efivars_root=str(efivars)) is True
            conf.unlink()
            assert extra.LimineBackend.probe(efivars_root=str(efivars)) is False

    def test_config_path_discovery_and_symlink_refusal(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        conf = tmp_path / "limine.conf"
        conf.write_text(_SAMPLE_LIMINE, encoding="utf-8")
        backend = extra.LimineBackend(config_path=str(conf), boot_root=str(tmp_path))
        assert backend.config_path == conf

        monkeypatch.setattr(extra, "LIMINE_CONF_CANDIDATES", (str(conf),))
        auto_backend = extra.LimineBackend(boot_root=str(tmp_path))
        assert auto_backend.config_path == conf

        # Symlink candidate is refused.
        link = tmp_path / "symlink-limine.conf"
        link.symlink_to(conf)
        monkeypatch.setattr(extra, "LIMINE_CONF_CANDIDATES", (str(link),))
        with pytest.raises(BootloaderInvocationError, match="symlink"):
            _ = auto_backend.config_path

        # Missing candidates raise.
        monkeypatch.setattr(extra, "LIMINE_CONF_CANDIDATES", (str(tmp_path / "absent.conf"),))
        with pytest.raises(BootloaderInvocationError, match="No readable Limine"):
            _ = auto_backend.config_path

        # Symlink explicit config is refused on preflight/add.
        sym_backend = extra.LimineBackend(config_path=str(link), boot_root=str(tmp_path))
        with pytest.raises(BootloaderInvocationError, match="symlink"):
            sym_backend.preflight(ARG_HDMI)

        # Directory instead of regular file is refused.
        dir_backend = extra.LimineBackend(config_path=str(tmp_path), boot_root=str(tmp_path))
        with pytest.raises(BootloaderInvocationError, match="not a regular file"):
            dir_backend.preflight(ARG_HDMI)

    def test_add_merge_timeout_remove_and_cmdline_insertion(self, tmp_path: Path) -> None:
        # Entry without cmdline: line gets one inserted, plus managed timeout: 10 when timeout omitted.
        no_cmdline = (
            "/+Submenu\n"
            "    //Linux Entry\n"
            "        protocol: linux\n"
            "        kernel_path: boot():/vmlinuz-linux\n"
            "        module_path: boot():/initramfs-linux.img\n"
        )
        conf_no_cmd = tmp_path / "no-cmdline.conf"
        conf_no_cmd.write_text(no_cmdline, encoding="utf-8")
        be_no_cmd = extra.LimineBackend(config_path=str(conf_no_cmd), boot_root=str(tmp_path))
        be_no_cmd.preflight(ARG_HDMI)
        be_no_cmd.add_kernel_arg(ARG_HDMI)
        text = conf_no_cmd.read_text(encoding="utf-8")
        assert f"cmdline: {ARG_HDMI}" in text
        assert "# BEGIN edid-wizard managed recovery menu" in text
        assert "timeout: 10" in text

        # Standard config with timeout: 0 -> add HDMI, merge DP, remove HDMI, remove DP.
        conf = tmp_path / "limine.conf"
        conf.write_text(_SAMPLE_LIMINE, encoding="utf-8")
        backend = extra.LimineBackend(config_path=str(conf), boot_root=str(tmp_path))

        backend.preflight(ARG_HDMI)
        backend.add_kernel_arg(ARG_HDMI)
        assert backend.has_kernel_arg(ARG_HDMI) is True
        text1 = conf.read_text(encoding="utf-8")
        assert "timeout: 10" in text1
        assert ARG_HDMI in text1

        # Idempotent re-add leaves file identical.
        backend.add_kernel_arg(ARG_HDMI)
        assert conf.read_text(encoding="utf-8") == text1

        # Add peer connector -> merged single drm.edid_firmware=.
        backend.add_kernel_arg(ARG_DP)
        assert backend.has_kernel_arg(ARG_HDMI) is True
        assert backend.has_kernel_arg(ARG_DP) is True
        text2 = conf.read_text(encoding="utf-8")
        assert "HDMI-A-1:edid/card0-HDMI-A-1.bin,DP-1:edid/card0-DP-1.bin" in text2

        # Conflicting mapping on same connector is refused by preflight.
        with pytest.raises(BootloaderInvocationError, match="Conflicting"):
            backend.preflight("drm.edid_firmware=HDMI-A-1:edid/card0-other.bin")

        # Remove first connector -> peer remains and managed timeout stays active.
        backend.remove_kernel_arg(ARG_HDMI)
        assert backend.has_kernel_arg(ARG_HDMI) is False
        assert backend.has_kernel_arg(ARG_DP) is True
        assert "timeout: 10" in conf.read_text(encoding="utf-8")

        # Remove last connector -> managed timeout block removed.
        backend.remove_kernel_arg(ARG_DP)
        assert backend.has_kernel_arg(ARG_DP) is False
        final_text = conf.read_text(encoding="utf-8")
        assert "# BEGIN edid-wizard managed recovery menu" not in final_text
        assert "drm.edid_firmware=" not in final_text

        # Short positive timeout (< 10 s) gets raised to 10 s.
        c_short = tmp_path / "limine-short.conf"
        c_short.write_text(_SAMPLE_LIMINE.replace("timeout: 0\n", "timeout: 5\n"), encoding="utf-8")
        be_short = extra.LimineBackend(config_path=str(c_short), boot_root=str(tmp_path))
        be_short.add_kernel_arg(ARG_HDMI)
        assert "# BEGIN edid-wizard managed recovery menu" in c_short.read_text(encoding="utf-8")
        assert "timeout: 10" in c_short.read_text(encoding="utf-8")

        # Config with timeout: no or positive timeout: 10 does not get managed timeout block.
        for preset in ("timeout: no\n", "timeout: 10\n"):
            c2 = tmp_path / f"limine-{preset.split()[1]}.conf"
            c2.write_text(_SAMPLE_LIMINE.replace("timeout: 0\n", preset), encoding="utf-8")
            be2 = extra.LimineBackend(config_path=str(c2), boot_root=str(tmp_path))
            be2.add_kernel_arg(ARG_HDMI)
            assert "# BEGIN edid-wizard managed recovery menu" not in c2.read_text(encoding="utf-8")

    def test_recovery_entry_and_has_kernel_arg_for_removal(self, tmp_path: Path) -> None:
        conf = tmp_path / "limine.conf"
        conf.write_text(_SAMPLE_LIMINE, encoding="utf-8")
        backend = extra.LimineBackend(config_path=str(conf), boot_root=str(tmp_path))

        backend.add_kernel_arg(ARG_HDMI)
        assert backend.has_recovery_entry() is False

        backend.install_recovery_entry("drm.edid_firmware=")
        assert backend.has_recovery_entry() is True
        body = conf.read_text(encoding="utf-8")
        assert "# BEGIN edid-wizard recovery" in body
        assert "/EDID Wizard Recovery (Arch Linux)" in body
        rec_section = body.split("# BEGIN edid-wizard recovery", 1)[1]
        assert "drm.edid_firmware=" not in rec_section
        assert "root=UUID=1234 rw quiet" in rec_section

        backend.remove_recovery_entry()
        assert backend.has_recovery_entry() is False
        assert "# BEGIN edid-wizard recovery" not in conf.read_text(encoding="utf-8")
        # Idempotent remove when absent.
        backend.remove_recovery_entry()

        # has_kernel_arg with custom firmware_class.path: normal returns None, for_removal=True returns True.
        custom = _SAMPLE_LIMINE.replace(
            "root=UUID=1234 rw quiet",
            f"root=UUID=1234 firmware_class.path=/custom {ARG_HDMI}",
        )
        conf.write_text(custom, encoding="utf-8")
        assert backend.has_kernel_arg(ARG_HDMI) is None
        assert backend.has_kernel_arg(ARG_HDMI, for_removal=True) is True

    def test_boot_targets_initrd_paths_transaction_and_mappings(self, tmp_path: Path) -> None:
        boot = tmp_path / "boot"
        boot.mkdir()
        (boot / "vmlinuz-linux").write_bytes(b"kernel")
        (boot / "intel-ucode.img").write_bytes(b"ucode")
        (boot / "initramfs-linux.img").write_bytes(b"initrd")

        conf = boot / "limine.conf"
        conf.write_text(
            _SAMPLE_LIMINE.replace("boot():/vmlinuz-linux", "boot():/boot/vmlinuz-linux"),
            encoding="utf-8",
        )
        backend = extra.LimineBackend(config_path=str(conf), boot_root=str(boot))

        targets = backend.boot_targets()
        assert len(targets) == 1
        assert targets[0].kernel == boot / "vmlinuz-linux"
        assert targets[0].initrd == boot / "initramfs-linux.img"
        assert targets[0].microcode == (boot / "intel-ucode.img",)
        assert backend.initrd_paths() == (boot / "initramfs-linux.img",)

        # Transaction rollback restores original file contents on error.
        original_text = conf.read_text(encoding="utf-8")
        with pytest.raises(RuntimeError, match="boom"), backend.transaction():
            backend.add_kernel_arg(ARG_HDMI)
            backend.install_recovery_entry("drm.edid_firmware=")
            raise RuntimeError("boom")
        assert conf.read_text(encoding="utf-8") == original_text

        # Expected/verified firmware mappings and stored kernel arg lookup.
        backend.add_kernel_arg(ARG_DP)
        expected = bb.expected_firmware_mappings(backend, ARG_HDMI, remove=False)
        assert expected is not None
        assert FW_DP in expected.peer_paths
        backend.add_kernel_arg(ARG_HDMI)
        assert bb.verify_firmware_mappings(backend, expected) is True
        assert bb.has_stored_kernel_arg(backend, ARG_HDMI) is True

        # Tampering with limine.conf causes verify_firmware_mappings to raise.
        conf.write_text(original_text, encoding="utf-8")
        with pytest.raises(BootloaderInvocationError):
            bb.verify_firmware_mappings(backend, expected)

    def test_foreign_volume_uris_and_default_boot_root(self, tmp_path: Path) -> None:
        # Foreign volume prefixes are rejected by _resolve_limine_uri and boot_targets().
        for foreign in (
            "uuid(1234-5678):/vmlinuz-linux",
            "guid(abc-def):/boot/vmlinuz-linux",
            "hdd(1:2):/vmlinuz-linux",
        ):
            with pytest.raises(BootloaderInvocationError, match="foreign volume prefix"):
                extra._resolve_limine_uri(tmp_path, foreign)
            conf = tmp_path / "foreign-limine.conf"
            conf.write_text(_SAMPLE_LIMINE.replace("boot():/vmlinuz-linux", foreign), encoding="utf-8")
            with pytest.raises(BootloaderInvocationError, match="foreign volume prefix"):
                extra.LimineBackend(config_path=str(conf), boot_root=str(tmp_path)).boot_targets()

        with pytest.raises(BootloaderInvocationError, match="Cannot resolve Limine image URI"):
            extra._resolve_limine_uri(tmp_path, "relative/vmlinuz-linux")

        # Default boot_root derives /efi from /efi/limine/limine.conf and /boot from /boot/limine.conf.
        efi_dir = tmp_path / "efi"
        efi_limine_dir = efi_dir / "limine"
        efi_limine_dir.mkdir(parents=True)
        (efi_dir / "vmlinuz-linux").write_bytes(b"kernel")
        (efi_dir / "intel-ucode.img").write_bytes(b"ucode")
        (efi_dir / "initramfs-linux.img").write_bytes(b"initrd")
        efi_conf = efi_limine_dir / "limine.conf"
        efi_conf.write_text(_SAMPLE_LIMINE, encoding="utf-8")
        efi_be = extra.LimineBackend(config_path=str(efi_conf))
        assert efi_be._resolve_boot_root() == efi_dir
        assert efi_be.boot_targets()[0].kernel == efi_dir / "vmlinuz-linux"

        boot_dir = tmp_path / "boot"
        boot_dir.mkdir()
        boot_conf = boot_dir / "limine.conf"
        boot_conf.write_text(_SAMPLE_LIMINE, encoding="utf-8")
        boot_be = extra.LimineBackend(config_path=str(boot_conf))
        assert boot_be._resolve_boot_root() == boot_dir

    def test_multi_os_btrfs_snapshot_isolation_and_duplicate_cmdline(self, tmp_path: Path) -> None:
        multi_conf = tmp_path / "multi-limine.conf"
        multi_conf.write_text(
            "timeout: 5\n"
            "\n"
            "/Arch Main\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux\n"
            "    module_path: boot():/initramfs-linux.img\n"
            "    cmdline: root=UUID=1111 rootflags=subvol=/@ rw quiet\n"
            "\n"
            "/Arch Snapshot\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux-snap\n"
            "    module_path: boot():/initramfs-linux-snap.img\n"
            "    cmdline: root=UUID=1111 rootflags=subvol=/@snapshots/1 rw quiet\n",
            encoding="utf-8",
        )
        proc_cmdline = tmp_path / "proc-cmdline"
        proc_cmdline.write_text("root=UUID=1111 rootflags=subvol=/@ rw quiet\n", encoding="utf-8")

        # Matching /proc/cmdline scopes edits, queries, and boot_targets() strictly to the running OS/subvol.
        be = extra.LimineBackend(
            config_path=str(multi_conf),
            boot_root=str(tmp_path),
            proc_cmdline_path=str(proc_cmdline),
        )
        be.preflight(ARG_HDMI)
        be.add_kernel_arg(ARG_HDMI)
        assert be.has_kernel_arg(ARG_HDMI) is True
        updated = multi_conf.read_text(encoding="utf-8")
        main_section, snap_section = updated.split("/Arch Snapshot", 1)
        assert ARG_HDMI in main_section
        assert ARG_HDMI not in snap_section
        targets = be.boot_targets()
        assert len(targets) == 1 and targets[0].kernel == tmp_path / "vmlinuz-linux"

        # Exercise standalone subvol=/subvolid= parsing in _limine_cmdline_identity.
        assert extra._limine_cmdline_identity(["root=UUID=1 subvol=/@home subvolid=257"]) == (
            "root=UUID=1",
            "subvol=/@home,subvolid=257",
        )
        assert extra._limine_cmdline_identity(["root=UUID=1 rootflags=subvolid=256"]) == (
            "root=UUID=1",
            "subvolid=256",
        )

        # Missing, empty-identity, or non-matching /proc/cmdline is rejected.
        missing_be = extra.LimineBackend(
            config_path=str(multi_conf),
            boot_root=str(tmp_path),
            proc_cmdline_path=str(tmp_path / "missing-cmdline"),
        )
        with pytest.raises(BootloaderInvocationError, match="multiple OS roots or Btrfs snapshots"):
            missing_be.preflight(ARG_HDMI)

        proc_cmdline.write_text("quiet splash\n", encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match="multiple OS roots or Btrfs snapshots"):
            be.preflight(ARG_HDMI)

        proc_cmdline.write_text("root=UUID=9999 rw\n", encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match="multiple OS roots or Btrfs snapshots"):
            be.preflight(ARG_HDMI)

        # Duplicate cmdline:/kernel_cmdline: keys in a single entry are rejected.
        dup_conf = tmp_path / "dup-cmdline.conf"
        dup_conf.write_text(
            "/Arch Linux\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux\n"
            "    cmdline: root=UUID=1234 rw\n"
            "    kernel_cmdline: quiet\n",
            encoding="utf-8",
        )
        with pytest.raises(BootloaderInvocationError, match="duplicate cmdline/kernel_cmdline"):
            extra.LimineBackend(config_path=str(dup_conf), boot_root=str(tmp_path)).preflight(ARG_HDMI)

    def test_default_entry_and_manual_mapping_timeout_cleanup(self, tmp_path: Path) -> None:
        # Global default_entry selects the primary entry for recovery cloning and verification.
        two_entries = (
            "timeout: 5\n"
            "default_entry: 2\n"
            "\n"
            "/Arch Primary\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux\n"
            "    module_path: boot():/initramfs-linux.img\n"
            "    cmdline: root=UUID=1234 rw quiet\n"
            "\n"
            "/Arch LTS\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux-lts\n"
            "    module_path: boot():/initramfs-linux-lts.img\n"
            "    cmdline: root=UUID=1234 rw quiet\n"
        )
        conf = tmp_path / "default-entry.conf"
        conf.write_text(two_entries, encoding="utf-8")
        be = extra.LimineBackend(config_path=str(conf), boot_root=str(tmp_path))

        be.preflight(ARG_HDMI)
        be.add_kernel_arg(ARG_HDMI)
        be.install_recovery_entry("drm.edid_firmware=")
        assert be.has_recovery_entry() is True
        assert "/EDID Wizard Recovery (Arch LTS)" in conf.read_text(encoding="utf-8")

        # Switching default_entry to entry 1 invalidates recovery built from entry 2.
        conf.write_text(conf.read_text(encoding="utf-8").replace("default_entry: 2", "default_entry: 1"), "utf-8")
        assert be.has_recovery_entry() is False

        # Invalid, out-of-range, non-Linux, and non-matching default_entry values are rejected.
        for bad_val, pattern in (
            ("abc", "Invalid default_entry"),
            ("0", "Out-of-range default_entry"),
            ("5", "out of range"),
        ):
            bad_conf = tmp_path / f"bad-default-{bad_val}.conf"
            bad_conf.write_text(two_entries.replace("default_entry: 2", f"default_entry: {bad_val}"), "utf-8")
            with pytest.raises(BootloaderInvocationError, match=pattern):
                extra.LimineBackend(config_path=str(bad_conf), boot_root=str(tmp_path)).preflight(ARG_HDMI)

        non_linux_conf = tmp_path / "non-linux-default.conf"
        non_linux_conf.write_text(
            "default_entry: 2\n"
            "/Arch Linux\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux\n"
            "    cmdline: root=UUID=1234\n"
            "/Windows\n"
            "    protocol: efi_chainload\n"
            "    path: boot():/EFI/Microsoft/Boot/bootmgfw.efi\n",
            encoding="utf-8",
        )
        with pytest.raises(BootloaderInvocationError, match="not a Linux entry"):
            extra.LimineBackend(config_path=str(non_linux_conf), boot_root=str(tmp_path)).preflight(ARG_HDMI)

        mismatch_conf = tmp_path / "mismatch-default.conf"
        mismatch_conf.write_text(
            "default_entry: 2\n"
            "/Arch One\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-one\n"
            "    cmdline: root=UUID=1111\n"
            "/Arch Two\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-two\n"
            "    cmdline: root=UUID=2222\n",
            encoding="utf-8",
        )
        proc_cmd = tmp_path / "proc-cmd"
        proc_cmd.write_text("root=UUID=1111 rw\n", encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match="does not match the running system"):
            extra.LimineBackend(
                config_path=str(mismatch_conf),
                boot_root=str(tmp_path),
                proc_cmdline_path=str(proc_cmd),
            ).preflight(ARG_HDMI)

        # Managed recovery menu (timeout: 10) is removed with the last wizard mapping, even with a manual mapping.
        manual_conf = tmp_path / "manual-limine.conf"
        manual_conf.write_text(
            _SAMPLE_LIMINE.replace(
                "root=UUID=1234 rw quiet",
                "root=UUID=1234 rw quiet drm.edid_firmware=VGA-1:edid/manual.bin",
            ),
            encoding="utf-8",
        )
        manual_be = extra.LimineBackend(config_path=str(manual_conf), boot_root=str(tmp_path))
        manual_be.add_kernel_arg(ARG_HDMI)
        assert "# BEGIN edid-wizard managed recovery menu" in manual_conf.read_text(encoding="utf-8")
        assert "timeout: 10" in manual_conf.read_text(encoding="utf-8")

        expected_manual_only = bb.expected_firmware_mappings(manual_be, ARG_HDMI, remove=True)
        assert persist_firmware._should_remove_recovery_entry(manual_be, expected_manual_only) is True
        assert persist_firmware._should_remove_recovery_entry(manual_be, None) is True

        manual_be.add_kernel_arg(ARG_DP)
        expected_peer_left = bb.expected_firmware_mappings(manual_be, ARG_HDMI, remove=True)
        assert persist_firmware._should_remove_recovery_entry(manual_be, expected_peer_left) is False
        manual_be.remove_kernel_arg(ARG_DP)

        manual_be.remove_kernel_arg(ARG_HDMI)
        after_text = manual_conf.read_text(encoding="utf-8")
        assert "drm.edid_firmware=VGA-1:edid/manual.bin" in after_text
        assert "# BEGIN edid-wizard managed recovery menu" not in after_text
        assert "timeout: 10" not in after_text


# ---------------------------------------------------------------------------
# RefindBackend
# ---------------------------------------------------------------------------


_SAMPLE_REFIND_LINUX = (
    '"Boot with standard options"  "root=UUID=1234 rw initrd=\\intel-ucode.img initrd=\\initramfs-linux.img"\n'
    '"Boot to single-user mode"    "root=UUID=1234 rw initrd=\\initramfs-linux.img single"\n'
)
_SAMPLE_REFIND_CONF = (
    "# rEFInd configuration\n"
    "timeout -1\n"
    "use_graphics_for linux\n"
)


class TestRefindBackend:
    def test_probe(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        linux_conf = tmp_path / "refind_linux.conf"
        linux_conf.write_text(_SAMPLE_REFIND_LINUX, encoding="utf-8")
        monkeypatch.setattr(extra, "REFIND_LINUX_CONF_PATH", str(linux_conf))

        _write_loader_info(efivars, "rEFInd 0.14.2")
        assert extra.RefindBackend.probe(efivars_root=str(efivars)) is True

        linux_conf.unlink()
        assert extra.RefindBackend.probe(efivars_root=str(efivars)) is False

        linux_conf.write_text(_SAMPLE_REFIND_LINUX, encoding="utf-8")
        _write_loader_info(efivars, "GRUB 2.12")
        assert extra.RefindBackend.probe(efivars_root=str(efivars)) is False

    def test_add_merge_timeout_remove_and_preserve_initrd(self, tmp_path: Path) -> None:
        boot = tmp_path / "boot"
        boot.mkdir()
        (boot / "vmlinuz-linux").write_bytes(b"kernel")
        (boot / "intel-ucode.img").write_bytes(b"ucode")
        (boot / "initramfs-linux.img").write_bytes(b"initrd")
        linux_conf = boot / "refind_linux.conf"
        refind_conf = boot / "refind.conf"
        linux_conf.write_text(_SAMPLE_REFIND_LINUX, encoding="utf-8")
        refind_conf.write_text(_SAMPLE_REFIND_CONF, encoding="utf-8")

        backend = extra.RefindBackend(
            linux_conf_path=str(linux_conf),
            refind_conf_path=str(refind_conf),
            boot_root=str(boot),
        )
        backend.preflight(ARG_HDMI)
        backend.add_kernel_arg(ARG_HDMI)
        assert backend.has_kernel_arg(ARG_HDMI) is True

        linux_text = linux_conf.read_text(encoding="utf-8")
        assert r"initrd=\intel-ucode.img" in linux_text
        assert r"initrd=\initramfs-linux.img" in linux_text
        assert ARG_HDMI in linux_text
        assert "timeout 10" in refind_conf.read_text(encoding="utf-8")

        # Add peer connector -> merged in all normal stanzas.
        backend.add_kernel_arg(ARG_DP)
        assert backend.has_kernel_arg(ARG_HDMI) is True
        assert backend.has_kernel_arg(ARG_DP) is True
        assert "HDMI-A-1:edid/card0-HDMI-A-1.bin,DP-1:edid/card0-DP-1.bin" in linux_conf.read_text(encoding="utf-8")

        # Conflicting mapping on same connector fails preflight.
        with pytest.raises(BootloaderInvocationError, match="Conflicting"):
            backend.preflight("drm.edid_firmware=HDMI-A-1:edid/card0-other.bin")

        # Remove first connector -> peer remains, managed timeout stays.
        backend.remove_kernel_arg(ARG_HDMI)
        assert backend.has_kernel_arg(ARG_HDMI) is False
        assert backend.has_kernel_arg(ARG_DP) is True
        assert "timeout 10" in refind_conf.read_text(encoding="utf-8")

        # Remove last connector -> managed timeout removed from refind.conf.
        backend.remove_kernel_arg(ARG_DP)
        assert backend.has_kernel_arg(ARG_DP) is False
        assert "# BEGIN edid-wizard managed recovery menu" not in refind_conf.read_text(encoding="utf-8")
        assert "drm.edid_firmware=" not in linux_conf.read_text(encoding="utf-8")

        # Short, immediate, or invalid timeouts get raised to 10 s.
        for need_menu in ("timeout -1\n", "timeout 5\n", "timeout bogus\n"):
            refind_conf.write_text(need_menu, encoding="utf-8")
            backend.add_kernel_arg(ARG_HDMI)
            assert "# BEGIN edid-wizard managed recovery menu" in refind_conf.read_text(encoding="utf-8")
            assert "timeout 10" in refind_conf.read_text(encoding="utf-8")
            backend.remove_kernel_arg(ARG_HDMI)

        # Indefinite wait (timeout 0), >= 10 s, and omitted timeout (20 s default) stay untouched.
        for untouched in ("timeout 0\n", "timeout 10\n", "timeout 20\n", "use_graphics_for linux\n"):
            refind_conf.write_text(untouched, encoding="utf-8")
            backend.add_kernel_arg(ARG_HDMI)
            assert "# BEGIN edid-wizard managed recovery menu" not in refind_conf.read_text(encoding="utf-8")
            backend.remove_kernel_arg(ARG_HDMI)

    def test_recovery_stanza_for_removal_and_symlinks(self, tmp_path: Path) -> None:
        boot = tmp_path / "boot"
        boot.mkdir()
        (boot / "vmlinuz-linux").write_bytes(b"kernel")
        (boot / "intel-ucode.img").write_bytes(b"ucode")
        (boot / "initramfs-linux.img").write_bytes(b"initrd")
        linux_conf = boot / "refind_linux.conf"
        refind_conf = boot / "refind.conf"
        linux_conf.write_text(_SAMPLE_REFIND_LINUX, encoding="utf-8")
        refind_conf.write_text(_SAMPLE_REFIND_CONF, encoding="utf-8")

        backend = extra.RefindBackend(
            linux_conf_path=str(linux_conf),
            refind_conf_path=str(refind_conf),
            boot_root=str(boot),
        )
        backend.add_kernel_arg(ARG_HDMI)
        assert backend.has_recovery_entry() is False

        backend.install_recovery_entry("drm.edid_firmware=")
        assert backend.has_recovery_entry() is True
        text = linux_conf.read_text(encoding="utf-8")
        assert "# BEGIN edid-wizard recovery" in text
        rec_part = text.split("# BEGIN edid-wizard recovery", 1)[1]
        assert '"EDID Wizard Recovery"' in rec_part
        assert r"initrd=\initramfs-linux.img" in rec_part
        assert "drm.edid_firmware=" not in rec_part

        backend.remove_recovery_entry()
        assert backend.has_recovery_entry() is False
        assert "# BEGIN edid-wizard recovery" not in linux_conf.read_text(encoding="utf-8")
        backend.remove_recovery_entry()  # idempotent

        # has_kernel_arg with custom firmware_class.path -> None normally, True with for_removal=True.
        linux_conf.write_text(
            f'"Standard" "root=UUID=1234 firmware_class.path=/custom initrd=\\initramfs-linux.img {ARG_HDMI}"\n',
            encoding="utf-8",
        )
        assert backend.has_kernel_arg(ARG_HDMI) is None
        assert backend.has_kernel_arg(ARG_HDMI, for_removal=True) is True

        # Malformed stanza line fails preflight.
        bad_conf = tmp_path / "bad_refind.conf"
        bad_conf.write_text("not a quoted stanza\n", encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match="Malformed stanza"):
            extra.RefindBackend(linux_conf_path=str(bad_conf)).preflight(ARG_HDMI)

        # Symlink refusal on refind_linux.conf and refind.conf.
        linux_conf.write_text(_SAMPLE_REFIND_LINUX, encoding="utf-8")
        sym_linux = tmp_path / "sym_linux.conf"
        sym_linux.symlink_to(linux_conf)
        with pytest.raises(BootloaderInvocationError, match="symlink"):
            extra.RefindBackend(linux_conf_path=str(sym_linux)).preflight(ARG_HDMI)

        sym_refind = tmp_path / "sym_refind.conf"
        sym_refind.symlink_to(refind_conf)
        with pytest.raises(BootloaderInvocationError, match="symlink"):
            extra.RefindBackend(linux_conf_path=str(linux_conf), refind_conf_path=str(sym_refind)).preflight(ARG_HDMI)

    def test_boot_targets_transaction_rollback_and_mappings(self, tmp_path: Path) -> None:
        boot = tmp_path / "boot"
        boot.mkdir()
        (boot / "vmlinuz-linux").write_bytes(b"kernel")
        (boot / "intel-ucode.img").write_bytes(b"ucode")
        (boot / "initramfs-linux.img").write_bytes(b"initrd")

        linux_conf = boot / "refind_linux.conf"
        refind_conf = boot / "refind.conf"
        linux_conf.write_text(
            '"Standard" "root=UUID=1234 initrd=\\boot\\intel-ucode.img initrd=\\boot\\initramfs-linux.img"\n',
            encoding="utf-8",
        )
        refind_conf.write_text(_SAMPLE_REFIND_CONF, encoding="utf-8")

        backend = extra.RefindBackend(
            linux_conf_path=str(linux_conf),
            refind_conf_path=str(refind_conf),
            boot_root=str(boot),
        )
        targets = backend.boot_targets()
        assert len(targets) == 1
        assert targets[0].kernel == boot / "vmlinuz-linux"
        assert targets[0].initrd == boot / "initramfs-linux.img"
        assert targets[0].microcode == (boot / "intel-ucode.img",)
        assert backend.initrd_paths() == (boot / "initramfs-linux.img",)

        # Rollback restores BOTH refind_linux.conf and refind.conf.
        orig_linux = linux_conf.read_text(encoding="utf-8")
        orig_refind = refind_conf.read_text(encoding="utf-8")
        with pytest.raises(RuntimeError, match="rollback"), backend.transaction():
            backend.add_kernel_arg(ARG_HDMI)
            backend.install_recovery_entry("drm.edid_firmware=")
            raise RuntimeError("rollback")
        assert linux_conf.read_text(encoding="utf-8") == orig_linux
        assert refind_conf.read_text(encoding="utf-8") == orig_refind

        # Wave 2A expected_firmware_mappings / verify_firmware_mappings / has_stored_kernel_arg.
        backend.add_kernel_arg(ARG_DP)
        expected = bb.expected_firmware_mappings(backend, ARG_HDMI, remove=False)
        assert expected is not None
        assert FW_DP in expected.peer_paths
        backend.add_kernel_arg(ARG_HDMI)
        assert bb.verify_firmware_mappings(backend, expected) is True
        assert bb.has_stored_kernel_arg(backend, ARG_HDMI) is True

        # Drift causes verify_firmware_mappings to raise.
        linux_conf.write_text(orig_linux, encoding="utf-8")
        with pytest.raises(BootloaderInvocationError):
            bb.verify_firmware_mappings(backend, expected)

    def test_rejects_missing_initrd_dynamic_macro_and_uncovered_kernels(self, tmp_path: Path) -> None:
        boot = tmp_path / "boot"
        boot.mkdir()
        (boot / "vmlinuz-linux").write_bytes(b"kernel")
        (boot / "initramfs-linux.img").write_bytes(b"initrd")
        linux_conf = boot / "refind_linux.conf"

        # Normal stanza omitting initrd= is rejected on preflight() and boot_targets().
        linux_conf.write_text('"Standard" "root=UUID=1234 rw quiet"\n', encoding="utf-8")
        be = extra.RefindBackend(linux_conf_path=str(linux_conf), boot_root=str(boot))
        with pytest.raises(BootloaderInvocationError, match="omits an explicit initrd="):
            be.preflight(ARG_HDMI)
        with pytest.raises(BootloaderInvocationError, match="omits an explicit initrd="):
            be.boot_targets()

        # Empty initrd= value is rejected.
        linux_conf.write_text('"Standard" "root=UUID=1234 initrd="\n', encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match="empty initrd="):
            be.boot_targets()

        # Dynamic %v macro in a normal stanza is rejected on preflight() and boot_targets().
        linux_conf.write_text('"Standard" "root=UUID=1234 initrd=\\initramfs-%v.img"\n', encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match="unsupported dynamic %v macro"):
            be.preflight(ARG_HDMI)
        with pytest.raises(BootloaderInvocationError, match="unsupported dynamic %v macro"):
            be.boot_targets()

        # Uncovered vmlinuz* regular file in boot_root is rejected.
        (boot / "vmlinuz-linux-lts").write_bytes(b"lts-kernel")
        linux_conf.write_text('"Standard" "root=UUID=1234 initrd=\\initramfs-linux.img"\n', encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match="vmlinuz-linux-lts"):
            be.preflight(ARG_HDMI)
        with pytest.raises(BootloaderInvocationError, match="vmlinuz-linux-lts"):
            be.boot_targets()

        # Covering all kernels (including initrd.img-<ver> style) succeeds cleanly.
        (boot / "initramfs-linux-lts.img").write_bytes(b"lts-initrd")
        (boot / "vmlinuz-6.12.0").write_bytes(b"deb-kernel")
        (boot / "initrd.img-6.12.0").write_bytes(b"deb-initrd")
        linux_conf.write_text(
            '"Arch" "root=UUID=1234 initrd=\\initramfs-linux.img"\n'
            '"LTS"  "root=UUID=1234 initrd=\\initramfs-linux-lts.img"\n'
            '"Deb"  "root=UUID=1234 initrd=\\initrd.img-6.12.0"\n',
            encoding="utf-8",
        )
        be.preflight(ARG_HDMI)
        targets = be.boot_targets()
        assert {t.kernel.name for t in targets} == {"vmlinuz-linux", "vmlinuz-linux-lts", "vmlinuz-6.12.0"}

    def test_manual_mapping_removes_managed_timeout_and_recovery_policy(self, tmp_path: Path) -> None:
        boot = tmp_path / "boot"
        boot.mkdir()
        (boot / "vmlinuz-linux").write_bytes(b"kernel")
        (boot / "initramfs-linux.img").write_bytes(b"initrd")
        linux_conf = boot / "refind_linux.conf"
        refind_conf = boot / "refind.conf"
        linux_conf.write_text(
            '"Standard" "root=UUID=1234 initrd=\\initramfs-linux.img drm.edid_firmware=VGA-1:edid/manual.bin"\n',
            encoding="utf-8",
        )
        refind_conf.write_text(_SAMPLE_REFIND_CONF, encoding="utf-8")

        be = extra.RefindBackend(
            linux_conf_path=str(linux_conf),
            refind_conf_path=str(refind_conf),
            boot_root=str(boot),
        )
        be.add_kernel_arg(ARG_HDMI)
        assert "# BEGIN edid-wizard managed recovery menu" in refind_conf.read_text(encoding="utf-8")
        assert "timeout 10" in refind_conf.read_text(encoding="utf-8")

        expected_manual_only = bb.expected_firmware_mappings(be, ARG_HDMI, remove=True)
        assert persist_firmware._should_remove_recovery_entry(be, expected_manual_only) is True

        be.add_kernel_arg(ARG_DP)
        expected_peer_left = bb.expected_firmware_mappings(be, ARG_HDMI, remove=True)
        assert persist_firmware._should_remove_recovery_entry(be, expected_peer_left) is False
        be.remove_kernel_arg(ARG_DP)

        # Removing the last wizard mapping strips the managed timeout block even while manual mapping stays.
        be.remove_kernel_arg(ARG_HDMI)
        assert "drm.edid_firmware=VGA-1:edid/manual.bin" in linux_conf.read_text(encoding="utf-8")
        assert "# BEGIN edid-wizard managed recovery menu" not in refind_conf.read_text(encoding="utf-8")
        assert "timeout 10" not in refind_conf.read_text(encoding="utf-8")


class TestE4ExtraBootloadersFixes:
    def test_e4_1_permission_errors_for_sbctl_limine_and_refind(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        _write_secure_boot(efivars, b"\x07\x00\x00\x00\x01")
        keys_dir = _make_sbctl_keys(tmp_path / "keys")
        real_open = Path.open

        def deny_key_open(self: Path, *args, **kwargs):
            if self.name == "db.key":
                raise PermissionError("db.key is root-only")
            return real_open(self, *args, **kwargs)

        monkeypatch.setattr(Path, "open", deny_key_open)
        with pytest.raises(PermissionError, match="db.key"):
            extra.detect_uki_signer(sbctl_bin="/usr/bin/sbctl", sbctl_key_dirs=(str(keys_dir),))

        state = extra.assess_uki_safety(
            efivars_root=str(efivars),
            sbctl_bin="/usr/bin/sbctl",
            sbctl_key_dirs=(str(keys_dir),),
        )
        assert state.enabled is True
        assert state.uki_signer == "sbctl"
        assert state.can_rebuild_uki is False
        assert "administrator privileges" in state.reason
        assert "no configured UKI signing tool" not in state.reason

        # sbctl status permission denied also reports administrator privileges.
        monkeypatch.setattr(Path, "open", real_open)
        with patch.object(extra, "_run", return_value=_completed(1, stderr=b"Permission denied")):
            enroll_state = extra.assess_uki_safety(
                efivars_root=str(efivars),
                sbctl_bin="/usr/bin/sbctl",
                sbctl_key_dirs=(str(keys_dir),),
            )
        assert enroll_state.can_rebuild_uki is False
        assert "administrator privileges" in enroll_state.reason

        # Limine and rEFInd propagate PermissionError on unreadable config files.
        limine_conf = tmp_path / "limine.conf"
        limine_conf.write_text(_SAMPLE_LIMINE, encoding="utf-8")
        refind_conf = tmp_path / "refind_linux.conf"
        refind_conf.write_text(_SAMPLE_REFIND_LINUX, encoding="utf-8")

        def deny_conf_open(self: Path, *args, **kwargs):
            if self in (limine_conf, refind_conf):
                raise PermissionError(f"cannot open {self}")
            return real_open(self, *args, **kwargs)

        monkeypatch.setattr(extra, "LIMINE_CONF_CANDIDATES", (str(limine_conf),))
        monkeypatch.setattr(extra, "REFIND_LINUX_CONF_PATH", str(refind_conf))
        monkeypatch.setattr(Path, "open", deny_conf_open)
        with (
            patch.object(extra, "_active_loader_product", return_value=None),
            pytest.raises(PermissionError),
        ):
            extra.LimineBackend.probe(efivars_root=str(efivars))
        with (
            patch.object(extra, "_active_loader_product", return_value="rEFInd 0.14.2"),
            pytest.raises(PermissionError),
        ):
            extra.RefindBackend.probe(efivars_root=str(efivars))

    def test_e4_10_limine_candidates_blake2b_hashes_and_nested_default_entry(self, tmp_path: Path) -> None:
        assert "/boot/efi/limine/limine.conf" in extra.LIMINE_CONF_CANDIDATES
        assert "/efi/limine/limine.conf" in extra.LIMINE_CONF_CANDIDATES

        digest = "a" * 128
        assert extra._resolve_limine_uri(tmp_path, f"boot():/vmlinuz-linux-cachyos#{digest}") == (
            "/vmlinuz-linux-cachyos"
        )
        with pytest.raises(BootloaderInvocationError, match="integrity hash"):
            extra._resolve_limine_uri(tmp_path, "boot():/vmlinuz-linux#deadbeef")

        # Hashed module_path is refused in preflight; hashed kernel_path is preserved on recovery.
        cachy_conf = tmp_path / "limine.conf"
        cachy_text = (
            "timeout: 5\n"
            "default_entry: 2\n"
            "\n"
            "/+CachyOS\n"
            "    //linux-cachyos\n"
            "        protocol: linux\n"
            f"        kernel_path: boot():/vmlinuz-linux-cachyos#{digest}\n"
            f"        module_path: boot():/initramfs-linux-cachyos.img#{digest}\n"
            "        cmdline: root=UUID=1234 rw\n"
            "    //linux-cachyos-lts\n"
            "        protocol: linux\n"
            f"        kernel_path: boot():/vmlinuz-linux-cachyos-lts#{digest}\n"
            "        module_path: boot():/initramfs-linux-cachyos-lts.img\n"
            "        cmdline: root=UUID=1234 rw\n"
        )
        cachy_conf.write_text(cachy_text, encoding="utf-8")
        be = extra.LimineBackend(config_path=str(cachy_conf), boot_root=str(tmp_path))
        with pytest.raises(BootloaderInvocationError, match="BLAKE2b"):
            be.preflight(ARG_HDMI)

        # Without module_path hash, nested default_entry: 2 and path syntax select //linux-cachyos
        # and preserve the kernel_path hash on recovery.
        cachy_no_mod_hash = cachy_text.replace(f"initramfs-linux-cachyos.img#{digest}", "initramfs-linux-cachyos.img")
        cachy_conf.write_text(cachy_no_mod_hash, encoding="utf-8")
        be.preflight(ARG_HDMI)
        be.add_kernel_arg(ARG_HDMI)
        be.install_recovery_entry("drm.edid_firmware=")
        assert be.has_recovery_entry() is True
        updated = cachy_conf.read_text(encoding="utf-8")
        assert "/EDID Wizard Recovery (linux-cachyos)" in updated
        assert f"kernel_path: boot():/vmlinuz-linux-cachyos#{digest}" in updated.split(
            "# BEGIN edid-wizard recovery", 1
        )[1]

        # Path-based default_entry works too.
        cachy_conf.write_text(
            cachy_no_mod_hash.replace("default_entry: 2", "default_entry: CachyOS/linux-cachyos-lts"),
            encoding="utf-8",
        )
        primary = be._primary_linux_entry(cachy_conf.read_text(encoding="utf-8"), cachy_conf)
        assert primary.name == "linux-cachyos-lts"

        # Pointing default_entry at the /+CachyOS directory header gives a clear error.
        cachy_conf.write_text(cachy_no_mod_hash.replace("default_entry: 2", "default_entry: 1"), encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match="directory/group header"):
            be.preflight(ARG_HDMI)

        # Collapsed group hides its child so default_entry: 2 skips //Sub and picks /Arch Linux.
        collapsed = (
            "default_entry: 2\n"
            "/Windows Group\n"
            "    //Sub Entry\n"
            "        protocol: efi_chainload\n"
            "        path: boot():/EFI/Microsoft/Boot/bootmgfw.efi\n"
            "/Arch Linux\n"
            "    protocol: linux\n"
            "    path: boot():/vmlinuz-linux\n"
            "    cmdline: root=UUID=1234 rw\n"
        )
        collapsed_conf = tmp_path / "collapsed.conf"
        collapsed_conf.write_text(collapsed, encoding="utf-8")
        c_be = extra.LimineBackend(config_path=str(collapsed_conf), boot_root=str(tmp_path))
        assert c_be._primary_linux_entry(collapsed, collapsed_conf).name == "Arch Linux"

    def test_e4_21_limine_and_refind_diagnostics(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setattr(extra, "LIMINE_CONF_CANDIDATES", (str(tmp_path / "a.conf"), str(tmp_path / "b.conf")))
        with pytest.raises(BootloaderInvocationError, match="a.conf"):
            _ = extra.LimineBackend(boot_root=str(tmp_path)).config_path

        bad_refind = tmp_path / "refind_linux.conf"
        bad_refind.write_text("bad stanza\n", encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match='"Label" "options"'):
            extra.RefindBackend(linux_conf_path=str(bad_refind)).preflight(ARG_HDMI)
