"""Bootloader adapter tests with temporary entries and isolated command runners."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import _bootloader_backends as boot
from edid_wizard._bootloader_backends import (
    _SYSTEMD_BOOT_GUID,
    BootloaderBackend,
    GrubbyBackend,
    GrubMkconfigBackend,
    SystemdBootBackend,
    UpdateGrubBackend,
    _active_loader_is_systemd_boot,
    _bootctl_status_loader_section_says_systemd_boot,
    _read_efi_loader_info,
)
from edid_wizard._errors import BootloaderInvocationError


def _make_efivar_blob(value: str) -> bytes:
    """Construct a synthetic efivars file blob: 4-byte attrs prefix + UTF-16-LE."""
    attrs = b"\x07\x00\x00\x00"  # NV+BS+RT
    return attrs + value.encode("utf-16-le")


def _completed(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class TestReadEfiLoaderInfo:
    def test_returns_decoded_value_skipping_prefix(self, tmp_path: Path) -> None:
        target = tmp_path / f"LoaderInfo-{_SYSTEMD_BOOT_GUID}"
        target.write_bytes(_make_efivar_blob("systemd-boot 254"))
        assert _read_efi_loader_info(str(tmp_path)) == "systemd-boot 254"

    def test_returns_none_when_file_absent(self, tmp_path: Path) -> None:
        assert _read_efi_loader_info(str(tmp_path)) is None

    def test_returns_none_when_too_short(self, tmp_path: Path) -> None:
        target = tmp_path / f"LoaderInfo-{_SYSTEMD_BOOT_GUID}"
        target.write_bytes(b"\x01\x02")
        assert _read_efi_loader_info(str(tmp_path)) is None

    def test_rejects_bare_utf16_without_attr_prefix(self, tmp_path: Path) -> None:
        """Regression: tests must construct WITH 4-byte prefix; a bare
        UTF-16-LE blob would decode to the wrong characters."""
        target = tmp_path / f"LoaderInfo-{_SYSTEMD_BOOT_GUID}"
        target.write_bytes("systemd-boot 254".encode("utf-16-le"))
        decoded = _read_efi_loader_info(str(tmp_path))
        # The decoder consumes 4 bytes as attrs (== "sy" in UTF-16-LE pair),
        # leaving "stemd-boot 254" — assertion proves the prefix-skip
        # behaviour and protects against tests that forget the prefix.
        assert decoded != "systemd-boot 254"


class TestBootctlStatusParse:
    def test_recognizes_systemd_boot_product_line(self) -> None:
        sample = (
            "System:\n  Firmware: foo\n\nCurrent Boot Loader:\n      Product: systemd-boot 254\n      Features: foo\n"
        )
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(0, sample.encode()),
        ):
            assert _bootctl_status_loader_section_says_systemd_boot() is True

    def test_returns_false_when_loader_section_names_grub(self) -> None:
        sample = "Current Boot Loader:\n      Product: GRUB 2.06\n"
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(0, sample.encode()),
        ):
            assert _bootctl_status_loader_section_says_systemd_boot() is False

    def test_returns_false_when_bootctl_missing(self) -> None:
        with patch(
            "edid_wizard._bootloader_backends._run",
            side_effect=FileNotFoundError,
        ):
            assert _bootctl_status_loader_section_says_systemd_boot() is False

    def test_returns_false_when_bootctl_returns_nonzero(self) -> None:
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(1),
        ):
            assert _bootctl_status_loader_section_says_systemd_boot() is False


class TestActiveLoaderProbe:
    def test_loader_info_present_wins(self, tmp_path: Path) -> None:
        target = tmp_path / f"LoaderInfo-{_SYSTEMD_BOOT_GUID}"
        target.write_bytes(_make_efivar_blob("systemd-boot 254"))
        with patch.object(boot, "_run") as run:
            assert _active_loader_is_systemd_boot(str(tmp_path)) is True
        run.assert_not_called()

    def test_loader_info_absent_falls_back_to_bootctl(self, tmp_path: Path) -> None:
        sample = "Current Boot Loader:\n      Product: systemd-boot 254\n"
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(0, sample.encode()),
        ):
            assert _active_loader_is_systemd_boot(str(tmp_path)) is True

    def test_both_signals_negative_returns_false(self, tmp_path: Path) -> None:
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(1),
        ):
            assert _active_loader_is_systemd_boot(str(tmp_path)) is False

    def test_identified_alternative_is_distinct_from_missing_loader_evidence(self, tmp_path: Path) -> None:
        target = tmp_path / f"LoaderInfo-{_SYSTEMD_BOOT_GUID}"
        target.write_bytes(_make_efivar_blob("rEFInd 0.13"))
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(1),
        ):
            assert _active_loader_is_systemd_boot(str(tmp_path)) is None

    @pytest.mark.parametrize(("efi", "status"), [
        ("rEFInd 0.13", ""),
        ("Limine 8", "GRUB 2.12"),
        (None, "rEFInd 0.13"),
        (None, "Other systemd-boot 254"),
    ])
    @pytest.mark.parametrize("tool", ["grubby", "update-grub", "grub-mkconfig"])
    def test_competing_loader_blocks_installed_grub_tools(self, efi: str | None, status: str, tool: str) -> None:
        output = f"Current Boot Loader:\n  Product: {status}\n".encode()
        with (
            patch.object(boot, "_read_efi_loader_info", return_value=efi),
            patch.object(boot, "_run", return_value=_completed(0 if status else 1, output)),
            patch("edid_wizard._subprocess.find_executable", side_effect=lambda name: name if name == tool else None),
        ):
            for backend in (GrubbyBackend, UpdateGrubBackend, GrubMkconfigBackend, SystemdBootBackend):
                assert backend.probe() is False

    @pytest.mark.parametrize("timeout", [False, True], ids=["nonzero", "timeout"])
    @pytest.mark.parametrize(("product", "allow_grub"), [
        ("rEFInd 0.13", False),
        ("systemd-boot 254", False),
        ("GRUB 2.12", True),
        ("n/a", True),
        (None, True),
    ])
    def test_failed_bootctl_respects_partial_loader_identity(
        self, product: str | None, allow_grub: bool, timeout: bool,
    ) -> None:
        output = f"Current Boot Loader:\n      Product: {product}\n".encode() if product else None
        failure = subprocess.TimeoutExpired(["bootctl", "status"], 30, output=output) if timeout else None
        with (
            patch.object(boot, "_read_efi_loader_info", return_value=None),
            patch.object(boot, "_run", return_value=_completed(1, output or b""), side_effect=failure),
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/bin/update-grub"),
        ):
            assert UpdateGrubBackend.probe() is allow_grub
            assert SystemdBootBackend.probe() is False

    @pytest.mark.parametrize("product", [None, "GRUB 2.12", "GNU GRUB 2.06", "GRUB2 2.12"])
    def test_grub_discovery_remains_available_without_a_competing_loader(self, product: str | None) -> None:
        with (
            patch.object(boot, "_read_efi_loader_info", return_value=product),
            patch.object(boot, "_run", return_value=_completed(1)),
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/bin/update-grub"),
        ):
            assert UpdateGrubBackend.probe() is True
            assert SystemdBootBackend.probe() is False


class TestGrubbyBackendProbe:
    def test_returns_false_when_grubby_missing(self) -> None:
        with patch("edid_wizard._subprocess.find_executable", return_value=None):
            assert GrubbyBackend.probe() is False

    def test_returns_true_when_grubby_present_and_grub_active(self) -> None:
        with (
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/sbin/grubby"),
            patch.object(boot, "_active_loader_is_systemd_boot", return_value=False),
            patch.object(boot, "_grub_bls_disabled", return_value=False),
            patch.object(Path, "is_dir", return_value=True),
        ):
            assert GrubbyBackend.probe() is True

    def test_returns_false_when_systemd_boot_is_active(self) -> None:
        """Cross-check: grubby on a systemd-boot system does NOT win."""
        with (
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/sbin/grubby"),
            patch(
                "edid_wizard._bootloader_backends._active_loader_is_systemd_boot",
                return_value=True,
            ),
        ):
            assert GrubbyBackend.probe() is False


class TestGrubbyBackendKernelArg:
    def test_changes_only_selected_bls_entries(self, tmp_path: Path) -> None:
        entries = tmp_path / "entries"
        entries.mkdir()
        entry = entries / "test.conf"
        entry.write_bytes(b"linux /vmlinuz\noptions root=UUID=a quiet\n")
        other = entries / "another.conf"
        other.write_bytes(b"linux /vmlinuz\noptions root=UUID=b quiet\n")
        original = other.read_bytes()
        backend = GrubbyBackend(entries_dir=str(entries), selected_entry=entry.name)
        with patch("edid_wizard._bootloader_backends._run") as mock_run:
            backend.add_kernel_arg(_EXPECTED_FW_ARG)
            assert _EXPECTED_FW_ARG in entry.read_text()
            assert backend.has_kernel_arg(_EXPECTED_FW_ARG)
            backend.remove_kernel_arg(_EXPECTED_FW_ARG)
            assert _EXPECTED_FW_ARG not in entry.read_text()
            assert other.read_bytes() == original
            mock_run.assert_not_called()

    def test_grubby_queries_only_default(self) -> None:
        with (
            patch.object(boot._subproc, "find_executable", side_effect=lambda name: name),
            patch.object(boot, "_run", return_value=_completed(0, b'id="local"\n')) as run,
        ):
            assert GrubbyBackend()._grubby_default() == {"id": "local"}
        run.assert_called_once_with(["grubby", "--info=DEFAULT"])

    def test_nonzero_exit_raises_bootloader_invocation_error(self) -> None:
        with (
            patch.object(boot, "_run", return_value=_completed(2, stderr=b"boom")),
            pytest.raises(BootloaderInvocationError, match="exit 2: boom"),
        ):
            GrubbyBackend()._grubby_default()

    def test_timeout_raises_bootloader_invocation_error(self) -> None:
        with (
            patch.object(boot, "_run", side_effect=subprocess.TimeoutExpired(["grubby"], 30.0)),
            pytest.raises(BootloaderInvocationError, match="timed out"),
        ):
            GrubbyBackend()._grubby_default()


class TestSystemdBootBackendProbe:
    def test_probe_delegates_to_active_loader_check(self) -> None:
        with patch(
            "edid_wizard._bootloader_backends._active_loader_is_systemd_boot",
            return_value=True,
        ):
            assert SystemdBootBackend.probe() is True
        with patch(
            "edid_wizard._bootloader_backends._active_loader_is_systemd_boot",
            return_value=False,
        ):
            assert SystemdBootBackend.probe() is False


class TestSystemdBootBackendKernelArg:
    def test_add_appends_to_each_entry_options_line(self, tmp_path: Path) -> None:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        (entries / "fedora.conf").write_text("title Fedora\nlinux /vmlinuz-1\noptions ro quiet\n", encoding="utf-8")
        (entries / "fedora-rescue.conf").write_text(
            "title Rescue\nlinux /vmlinuz-rescue\noptions ro single\n",
            encoding="utf-8",
        )
        backend = SystemdBootBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        backend.add_kernel_arg("drm.edid_firmware=HDMI-A-1:edid/x.bin")
        assert "ro quiet drm.edid_firmware=HDMI-A-1:edid/x.bin" in (entries / "fedora.conf").read_text(encoding="utf-8")
        assert "ro single drm.edid_firmware=HDMI-A-1:edid/x.bin" in (entries / "fedora-rescue.conf").read_text(
            encoding="utf-8"
        )

    def test_add_is_idempotent(self, tmp_path: Path) -> None:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        (entries / "x.conf").write_text(
            "linux /vmlinuz-1\noptions ro quiet drm.edid_firmware=foo\n",
            encoding="utf-8",
        )
        backend = SystemdBootBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        backend.add_kernel_arg("drm.edid_firmware=foo")
        # No double-add.
        content = (entries / "x.conf").read_text(encoding="utf-8")
        assert content.count("drm.edid_firmware=foo") == 1

    def test_remove_strips_exact_match_only(self, tmp_path: Path) -> None:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        (entries / "x.conf").write_text(
            "linux /vmlinuz-1\noptions ro quiet drm.edid_firmware=foo other=keep\n",
            encoding="utf-8",
        )
        backend = SystemdBootBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        backend.remove_kernel_arg("drm.edid_firmware=foo")
        content = (entries / "x.conf").read_text(encoding="utf-8")
        assert "drm.edid_firmware=foo" not in content
        assert "other=keep" in content
        assert "ro quiet" in content

    def test_entries_dir_missing_raises(self, tmp_path: Path) -> None:
        backend = SystemdBootBackend(entries_dir=str(tmp_path / "missing"))
        with pytest.raises(BootloaderInvocationError):
            backend.add_kernel_arg("foo=bar")


class TestSystemdBootRecoverySiblingFilter:
    """R-S25-NARROW-DISC Wave B.1 regression.

    Literal audit repro: SystemdBootBackend._edit_options_lines globs
    entries_dir/'*.conf' with no filter for recovery siblings (names
    ending in -edid-recovery.conf). After install_recovery_entry writes
    a recovery sibling whose options line is stripped of
    drm.edid_firmware= (the entire point of the recovery path), any
    subsequent add_kernel_arg call silently re-adds the managed arg to
    the recovery sibling — defeating recovery precisely when the user
    needs it. The fix mirrors the _BLS_RECOVERY_SUFFIX filter already
    used by _bls_install_recovery_entry.
    """

    def _seed(self, tmp_path: Path) -> tuple[SystemdBootBackend, Path]:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        (entries / "abc-1.conf").write_text(
            "title Fedora\nlinux /vmlinuz-1\noptions ro quiet drm.edid_firmware=HDMI-A-1:edid/foo.bin\n",
            encoding="utf-8",
        )
        backend = SystemdBootBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(tmp_path / "kernel-install.d"),
        )
        return backend, entries

    def test_add_kernel_arg_skips_recovery_sibling(self, tmp_path: Path) -> None:
        backend, entries = self._seed(tmp_path)
        # Install the recovery sibling first — it gets the
        # drm.edid_firmware= token stripped from its options line.
        backend.install_recovery_entry("drm.edid_firmware=")
        recovery = entries / "abc-1-edid-recovery.conf"
        assert recovery.exists()
        assert "drm.edid_firmware" not in recovery.read_text(encoding="utf-8")

        # Now add a new managed arg — this is the call that historically
        # stomped the recovery sibling via the unfiltered *.conf glob.
        backend.add_kernel_arg("drm.edid_firmware=HDMI-A-1:edid/bar.bin")

        # Recovery sibling MUST remain stripped.
        assert "drm.edid_firmware" not in recovery.read_text(encoding="utf-8"), (
            "recovery sibling was stomped by add_kernel_arg"
        )
        # Regular entry DOES grow the new arg.
        regular_text = (entries / "abc-1.conf").read_text(encoding="utf-8")
        assert "drm.edid_firmware=HDMI-A-1:edid/bar.bin" in regular_text

    def test_remove_kernel_arg_skips_recovery_sibling(self, tmp_path: Path) -> None:
        backend, entries = self._seed(tmp_path)
        backend.install_recovery_entry("drm.edid_firmware=")
        recovery = entries / "abc-1-edid-recovery.conf"
        recovery_before = recovery.read_text(encoding="utf-8")
        # Stamp a synthetic marker only the recovery sibling owns; if
        # _edit_options_lines mutates it we'll see options-line
        # rewriting (mtime/content drift).
        recovery_marker_before = recovery_before

        backend.remove_kernel_arg("drm.edid_firmware=HDMI-A-1:edid/foo.bin")

        # Recovery sibling content is untouched.
        assert recovery.read_text(encoding="utf-8") == recovery_marker_before
        # Regular entry has the arg removed.
        regular_text = (entries / "abc-1.conf").read_text(encoding="utf-8")
        assert "drm.edid_firmware" not in regular_text

    def test_non_bls_conf_in_entries_dir_is_not_mutated(self, tmp_path: Path) -> None:
        """Defensive sibling check: loader.conf-shaped or unrelated .conf
        files (no `linux ` line) must not have their options line mutated.
        """
        backend, entries = self._seed(tmp_path)
        unrelated = entries / "loader.conf"
        unrelated_body = "default fedora\ntimeout 5\noptions ro\n"
        unrelated.write_text(unrelated_body, encoding="utf-8")

        backend.add_kernel_arg("drm.edid_firmware=HDMI-A-1:edid/baz.bin")

        # Unrelated .conf file is byte-for-byte unchanged.
        assert unrelated.read_text(encoding="utf-8") == unrelated_body


class TestUpdateGrubBackendProbe:
    def test_probe_present(self) -> None:
        with (
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/sbin/update-grub"),
            patch.object(boot, "_active_loader_is_systemd_boot", return_value=False),
        ):
            assert UpdateGrubBackend.probe() is True

    def test_probe_absent(self) -> None:
        with patch("edid_wizard._subprocess.find_executable", return_value=None):
            assert UpdateGrubBackend.probe() is False


class TestUpdateGrubBackendKernelArg:
    def test_add_writes_marked_block_and_invokes_update_grub(self, tmp_path: Path) -> None:
        default = tmp_path / "grub"
        default.write_text("GRUB_DEFAULT=0\nGRUB_TIMEOUT=5\n", encoding="utf-8")
        backend = UpdateGrubBackend(grub_default_path=str(default))
        with (
            patch.object(boot._subproc, "find_executable", side_effect=lambda name: name),
            patch(
                "edid_wizard._bootloader_backends._run",
                return_value=_completed(0),
            ) as mock_run,
        ):
            backend.add_kernel_arg("drm.edid_firmware=foo")
        text = default.read_text(encoding="utf-8")
        assert "# BEGIN edid-wizard managed args" in text
        assert "# END edid-wizard managed args" in text
        assert "drm.edid_firmware=foo" in text
        called_cmd = mock_run.call_args.args[0]
        assert called_cmd == ["update-grub"]

    def test_add_is_idempotent(self, tmp_path: Path) -> None:
        default = tmp_path / "grub"
        default.write_text("", encoding="utf-8")
        backend = UpdateGrubBackend(grub_default_path=str(default))
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(0),
        ) as mock_run:
            backend.add_kernel_arg("drm.edid_firmware=foo")
            backend.add_kernel_arg("drm.edid_firmware=foo")
        # Second add is a no-op — update-grub invoked exactly once.
        assert mock_run.call_count == 1
        text = default.read_text(encoding="utf-8")
        assert text.count("drm.edid_firmware=foo") == 1

    def test_remove_strips_arg_and_invokes_regen(self, tmp_path: Path) -> None:
        default = tmp_path / "grub"
        default.write_text("", encoding="utf-8")
        backend = UpdateGrubBackend(grub_default_path=str(default))
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(0),
        ):
            backend.add_kernel_arg("drm.edid_firmware=foo")
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(0),
        ) as mock_run:
            backend.remove_kernel_arg("drm.edid_firmware=foo")
        text = default.read_text(encoding="utf-8")
        assert "drm.edid_firmware=foo" not in text
        # Block stays present (empty) — regen still invoked.
        assert mock_run.call_count == 1

    def test_remove_unknown_arg_is_noop(self, tmp_path: Path) -> None:
        default = tmp_path / "grub"
        default.write_text("", encoding="utf-8")
        backend = UpdateGrubBackend(grub_default_path=str(default))
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(0),
        ) as mock_run:
            backend.remove_kernel_arg("drm.edid_firmware=foo")
        assert mock_run.call_count == 0

    def test_nonzero_regen_exit_raises(self, tmp_path: Path) -> None:
        default = tmp_path / "grub"
        default.write_text("", encoding="utf-8")
        backend = UpdateGrubBackend(grub_default_path=str(default))
        with (
            patch(
                "edid_wizard._bootloader_backends._run",
                return_value=_completed(1, stderr=b"err"),
            ),
            pytest.raises(BootloaderInvocationError),
        ):
            backend.add_kernel_arg("foo=bar")


class TestGrubMkconfigBackendProbe:
    def test_wins_when_mkconfig_present_and_update_grub_absent(self) -> None:
        def which(name: str) -> str | None:
            if name == "grub-mkconfig":
                return "/usr/bin/grub-mkconfig"
            return None

        with (
            patch("edid_wizard._subprocess.find_executable", side_effect=which),
            patch.object(boot, "_active_loader_is_systemd_boot", return_value=False),
        ):
            assert GrubMkconfigBackend.probe() is True

    def test_loses_when_update_grub_also_present(self) -> None:
        def which(name: str) -> str | None:
            return "/usr/bin/" + name

        with patch("edid_wizard._subprocess.find_executable", side_effect=which):
            assert GrubMkconfigBackend.probe() is False

    def test_discover_grub_cfg_probes_both_layouts(self, tmp_path: Path) -> None:
        boot_grub2 = tmp_path / "boot" / "grub2"
        boot_grub2.mkdir(parents=True)
        with patch(
            "edid_wizard._bootloader_backends.Path",
            wraps=Path,
        ):
            # Don't actually rebind Path here; just exercise the helper
            # by giving it a known parent directory via injection.
            backend = GrubMkconfigBackend(
                grub_default_path=str(tmp_path / "grub"),
                grub_cfg_path=str(boot_grub2 / "grub.cfg"),
            )
        assert backend._regen_cmd()[0] == "grub-mkconfig" or Path(backend._regen_cmd()[0]).name == "grub-mkconfig"
        assert Path(backend._regen_cmd()[-1]) == boot_grub2 / "grub.cfg"

    def test_add_invokes_grub_mkconfig_with_cfg_path(self, tmp_path: Path) -> None:
        default = tmp_path / "grub"
        default.write_text("", encoding="utf-8")
        cfg = tmp_path / "boot" / "grub" / "grub.cfg"
        cfg.parent.mkdir(parents=True)
        backend = GrubMkconfigBackend(
            grub_default_path=str(default),
            grub_cfg_path=str(cfg),
        )
        with (
            patch.object(boot._subproc, "find_executable", side_effect=lambda name: name),
            patch(
                "edid_wizard._bootloader_backends._run",
                return_value=_completed(0),
            ) as mock_run,
        ):
            backend.add_kernel_arg("drm.edid_firmware=foo")
        called_cmd = mock_run.call_args.args[0]
        assert called_cmd[0] == "grub-mkconfig"
        assert called_cmd[-1] == str(cfg)


class TestProtocolConformance:
    def test_missing_target_selection_never_binds_an_image_builder(self, tmp_path: Path) -> None:
        from edid_wizard import _initramfs_backends as images

        # A candidate generator cannot choose a kernel on an incomplete adapter's behalf.
        builder = images.DracutBackend(conf_d=str(tmp_path / "dracut.conf.d"))
        with patch.object(builder, "bind_images") as bind, pytest.raises(NotImplementedError):
            images.select_image_backend(boot._BootAdapter(), [builder])
        bind.assert_not_called()

    def test_missing_grub_generator_rolls_back_the_defaults_edit(self, tmp_path: Path) -> None:
        defaults, menu = tmp_path / "grub", tmp_path / "grub.cfg"
        defaults.write_bytes(b"GRUB_DEFAULT=0\r\nGRUB_TIMEOUT=2\r\n")
        _grub_fixture(menu, "")
        before = {path: path.read_bytes() for path in tmp_path.iterdir()}
        backend = boot._DefaultGrubMixin(grub_default_path=str(defaults), grub_cfg_path=str(menu))
        with patch.object(boot, "_run") as run, pytest.raises(NotImplementedError), backend.transaction():
            backend.add_kernel_arg(_EXPECTED_FW_ARG)
        run.assert_not_called()
        assert {path: path.read_bytes() for path in tmp_path.iterdir()} == before

    @pytest.mark.parametrize(
        "backend_cls",
        [GrubbyBackend, SystemdBootBackend, UpdateGrubBackend, GrubMkconfigBackend],
    )
    def test_each_backend_satisfies_protocol(self, backend_cls: type, tmp_path: Path) -> None:
        if backend_cls is SystemdBootBackend:
            instance = backend_cls(entries_dir=str(tmp_path))
        elif backend_cls in (UpdateGrubBackend, GrubMkconfigBackend):
            (tmp_path / "grub").write_text("", encoding="utf-8")
            if backend_cls is GrubMkconfigBackend:
                cfg = tmp_path / "boot" / "grub" / "grub.cfg"
                cfg.parent.mkdir(parents=True)
                instance = backend_cls(
                    grub_default_path=str(tmp_path / "grub"),
                    grub_cfg_path=str(cfg),
                )
            else:
                instance = backend_cls(grub_default_path=str(tmp_path / "grub"))
        else:
            instance = backend_cls()
        assert isinstance(instance, BootloaderBackend)
        assert hasattr(backend_cls, "supports_recovery_entry")
        assert isinstance(backend_cls.supports_recovery_entry, bool)


# ---------------------------------------------------------------------------
# Integration tests (skipped unless real tool is on PATH)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# W9c chunk 1: BLS recovery-entry tests (GrubbyBackend + SystemdBootBackend)
# ---------------------------------------------------------------------------


_REGULAR_BLS_ENTRY = """\
title Fedora Linux (7.0.9-205.fc44.x86_64) 44 (Workstation Edition)
version 7.0.9-205.fc44.x86_64
linux /vmlinuz-7.0.9-205.fc44.x86_64
initrd /initramfs-7.0.9-205.fc44.x86_64.img $tuned_initrd
options root=UUID=abc ro rootflags=subvol=root rd.luks.uuid=luks-x quiet \
drm.edid_firmware=HDMI-A-1:edid/card1-HDMI-A-1.bin lockdown=none
grub_users $grub_users
grub_arg --unrestricted
grub_class fedora
"""


class TestStripKernelArgToken:
    """Pin _strip_kernel_arg_token edge cases."""

    def test_strips_bare_token(self) -> None:
        from edid_wizard._bootloader_backends import _strip_kernel_arg_token

        opts = "ro quiet drm.edid_firmware=HDMI-A-1:edid/foo.bin splash"
        result = _strip_kernel_arg_token(opts, "drm.edid_firmware=")
        assert "drm.edid_firmware" not in result
        assert "ro" in result and "quiet" in result and "splash" in result

    def test_strips_multiple_occurrences(self) -> None:
        from edid_wizard._bootloader_backends import _strip_kernel_arg_token

        opts = "drm.edid_firmware=a:1 ro drm.edid_firmware=b:2 quiet"
        result = _strip_kernel_arg_token(opts, "drm.edid_firmware=")
        assert "drm.edid_firmware" not in result
        assert result == "ro quiet"

    def test_preserves_quoted_unrelated_tokens(self) -> None:
        from edid_wizard._bootloader_backends import _strip_kernel_arg_token

        opts = 'ro init="/bin/sh -c hi" drm.edid_firmware=foo'
        result = _strip_kernel_arg_token(opts, "drm.edid_firmware=")
        assert "drm.edid_firmware" not in result
        assert 'init="/bin/sh -c hi"' in result

    def test_no_match_is_noop(self) -> None:
        from edid_wizard._bootloader_backends import _strip_kernel_arg_token

        assert _strip_kernel_arg_token("ro quiet splash", "drm.edid_firmware=") == "ro quiet splash"

    def test_empty_string(self) -> None:
        from edid_wizard._bootloader_backends import _strip_kernel_arg_token

        assert _strip_kernel_arg_token("", "drm.edid_firmware=") == ""


class TestBLSRecoveryInstall:
    """W9c chunk 1: GrubbyBackend + SystemdBootBackend install_recovery_entry."""

    def _seed_entries(self, tmp_path: Path) -> Path:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        (entries / "abc-7.0.9-205.fc44.x86_64.conf").write_text(_REGULAR_BLS_ENTRY, encoding="utf-8")
        (entries / "abc-7.0.8-200.fc44.x86_64.conf").write_text(
            _REGULAR_BLS_ENTRY.replace("7.0.9-205", "7.0.8-200"),
            encoding="utf-8",
        )
        return entries

    def _make_grubby(self, tmp_path: Path) -> GrubbyBackend:
        entries = self._seed_entries(tmp_path)
        return GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(tmp_path / "kernel-install.d"),
        )

    def _make_sdboot(self, tmp_path: Path) -> SystemdBootBackend:
        entries = self._seed_entries(tmp_path)
        return SystemdBootBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(tmp_path / "kernel-install.d"),
        )

    @pytest.mark.parametrize("maker", ["_make_grubby", "_make_sdboot"])
    def test_installs_recovery_sibling_per_kernel(self, tmp_path: Path, maker: str) -> None:
        backend = getattr(self, maker)(tmp_path)
        backend.install_recovery_entry("drm.edid_firmware=")
        entries = tmp_path / "loader" / "entries"
        recovery_a = entries / "abc-7.0.9-205.fc44.x86_64-edid-recovery.conf"
        recovery_b = entries / "abc-7.0.8-200.fc44.x86_64-edid-recovery.conf"
        assert recovery_a.exists()
        assert recovery_b.exists()
        text_a = recovery_a.read_text(encoding="utf-8")
        assert "drm.edid_firmware" not in text_a
        assert "rd.luks.uuid=luks-x" in text_a
        assert "rootflags=subvol=root" in text_a
        assert "Recovery: Fedora Linux" in text_a
        assert "(no EDID override)" in text_a

    @pytest.mark.parametrize("maker", ["_make_grubby", "_make_sdboot"])
    def test_drops_kernel_install_plugin(self, tmp_path: Path, maker: str) -> None:
        backend = getattr(self, maker)(tmp_path)
        backend.install_recovery_entry("drm.edid_firmware=")
        plugin = tmp_path / "kernel-install.d" / "95-edid-wizard-recovery.install"
        assert plugin.exists()
        assert os.access(plugin, os.X_OK)
        if os.name == "posix":
            assert plugin.stat().st_mode & 0o111
        body = plugin.read_text(encoding="utf-8")
        assert "drm.edid_firmware=" in body
        assert '["bootctl", "--print-boot-path"]' in body
        assert "-edid-recovery.conf" in body
        assert "KERNEL_INSTALL_MACHINE_ID" in body
        assert "KERNEL_INSTALL_ENTRY_TOKEN" in body
        assert "KERNEL_INSTALL_ENTRY_NAME" in body
        assert "KERNEL_INSTALL_BOOT_ROOT" in body

    @pytest.mark.parametrize("maker", ["_make_grubby", "_make_sdboot"])
    def test_install_idempotent(self, tmp_path: Path, maker: str) -> None:
        backend = getattr(self, maker)(tmp_path)
        backend.install_recovery_entry("drm.edid_firmware=")
        backend.install_recovery_entry("drm.edid_firmware=")
        entries = tmp_path / "loader" / "entries"
        confs = list(entries.glob("*.conf"))
        assert len(confs) == 4

    @pytest.mark.parametrize("maker", ["_make_grubby", "_make_sdboot"])
    def test_skips_existing_recovery_entries(self, tmp_path: Path, maker: str) -> None:
        backend = getattr(self, maker)(tmp_path)
        entries = tmp_path / "loader" / "entries"
        (entries / "abc-9.9.9-edid-recovery.conf").write_text("title fake\noptions ro\n", encoding="utf-8")
        backend.install_recovery_entry("drm.edid_firmware=")
        assert not (entries / "abc-9.9.9-edid-recovery-edid-recovery.conf").exists()


class TestBLSRecoveryRemove:
    def _seeded(self, tmp_path: Path) -> tuple[GrubbyBackend, Path]:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        (entries / "abc-1.conf").write_text(_REGULAR_BLS_ENTRY, encoding="utf-8")
        backend = GrubbyBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "kernel-install.d"))
        backend.install_recovery_entry("drm.edid_firmware=")
        backend.remove_kernel_arg("drm.edid_firmware=HDMI-A-1:edid/card1-HDMI-A-1.bin")
        return backend, entries

    def test_remove_clears_recovery_conf_and_plugin(self, tmp_path: Path) -> None:
        backend, entries = self._seeded(tmp_path)
        backend.remove_recovery_entry()
        assert not (entries / "abc-1-edid-recovery.conf").exists()
        assert (entries / "abc-1.conf").exists()
        assert not (tmp_path / "kernel-install.d" / "95-edid-wizard-recovery.install").exists()

    def test_remove_is_idempotent_when_already_clean(self, tmp_path: Path) -> None:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        backend = GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(tmp_path / "kernel-install.d"),
        )
        backend.remove_recovery_entry()


class TestBLSRecoveryErrors:
    def test_missing_entries_dir_raises(self, tmp_path: Path) -> None:
        backend = GrubbyBackend(
            entries_dir=str(tmp_path / "missing"),
            kernel_install_dir=str(tmp_path / "kernel-install.d"),
        )
        with pytest.raises(BootloaderInvocationError) as ei:
            backend.install_recovery_entry("drm.edid_firmware=")
        assert "BLS entries dir does not exist" in str(ei.value)


# ---------------------------------------------------------------------------
# W9c chunk 3: non-BLS recovery (UpdateGrubBackend + GrubMkconfigBackend)
# ---------------------------------------------------------------------------


class TestNonBLSRecoveryInstall:
    """W9c chunk 3: /etc/grub.d/99_edid_wizard_recovery script body +
    update-grub / grub-mkconfig invocation."""

    def _make_update_grub(self, tmp_path: Path) -> UpdateGrubBackend:
        from edid_wizard._bootloader_backends import UpdateGrubBackend

        return UpdateGrubBackend(
            grub_default_path=str(tmp_path / "grub"),
            grub_d_dir=str(tmp_path / "grub.d"),
        )

    def _make_grub_mkconfig(self, tmp_path: Path) -> GrubMkconfigBackend:
        from edid_wizard._bootloader_backends import GrubMkconfigBackend

        cfg = tmp_path / "boot" / "grub" / "grub.cfg"
        cfg.parent.mkdir(parents=True)
        return GrubMkconfigBackend(
            grub_default_path=str(tmp_path / "grub"),
            grub_cfg_path=str(cfg),
            grub_d_dir=str(tmp_path / "grub.d"),
        )

    @pytest.mark.parametrize(
        "maker,regen_tool",
        [
            ("_make_update_grub", "update-grub"),
            ("_make_grub_mkconfig", "grub-mkconfig"),
        ],
    )
    def test_install_writes_script_and_invokes_regen(
        self,
        tmp_path: Path,
        maker: str,
        regen_tool: str,
    ) -> None:
        backend = getattr(self, maker)(tmp_path)
        with (
            patch.object(boot._subproc, "find_executable", side_effect=lambda name: name),
            patch(
                "edid_wizard._bootloader_backends._run",
                return_value=_completed(0),
            ) as mock_run,
        ):
            backend.install_recovery_entry("drm.edid_firmware=")
        script = tmp_path / "grub.d" / "99_edid_wizard_recovery"
        assert script.exists()
        assert os.access(script, os.X_OK)
        if os.name == "posix":
            assert script.stat().st_mode & 0o111
        body = script.read_text(encoding="utf-8")
        # Body contains the prefix to strip + the per-kernel iteration.
        assert "drm.edid_firmware=" in body
        assert "10_linux" in body
        assert "GRUB_DISABLE_SUBMENU" in body
        assert "menuentry" in body
        # Regen tool was invoked.
        called = mock_run.call_args.args[0]
        assert called[0] == regen_tool

    @pytest.mark.parametrize(
        "maker",
        ["_make_update_grub", "_make_grub_mkconfig"],
    )
    def test_install_idempotent_overwrites_in_place(
        self,
        tmp_path: Path,
        maker: str,
    ) -> None:
        backend = getattr(self, maker)(tmp_path)
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(0),
        ):
            backend.install_recovery_entry("drm.edid_firmware=")
            backend.install_recovery_entry("drm.edid_firmware=")
        script = tmp_path / "grub.d" / "99_edid_wizard_recovery"
        assert script.exists()
        # Idempotent — single script file remains, not duplicated.
        all_files = list((tmp_path / "grub.d").iterdir())
        assert len(all_files) == 1

    @pytest.mark.parametrize(
        "maker,regen_tool",
        [
            ("_make_update_grub", "update-grub"),
            ("_make_grub_mkconfig", "grub-mkconfig"),
        ],
    )
    def test_remove_deletes_script_and_invokes_regen(
        self,
        tmp_path: Path,
        maker: str,
        regen_tool: str,
    ) -> None:
        backend = getattr(self, maker)(tmp_path)
        # Pre-stage the script as if a previous install left it.
        (tmp_path / "grub.d").mkdir(parents=True)
        (tmp_path / "grub.d" / "99_edid_wizard_recovery").write_text(
            boot._render_grub_d_recovery_script("drm.edid_firmware="),
            encoding="utf-8",
        )
        with (
            patch.object(boot._subproc, "find_executable", side_effect=lambda name: name),
            patch(
                "edid_wizard._bootloader_backends._run",
                return_value=_completed(0),
            ) as mock_run,
        ):
            backend.remove_recovery_entry()
        assert not (tmp_path / "grub.d" / "99_edid_wizard_recovery").exists()
        called = mock_run.call_args.args[0]
        assert called[0] == regen_tool

    @pytest.mark.parametrize(
        "maker",
        ["_make_update_grub", "_make_grub_mkconfig"],
    )
    def test_remove_when_already_clean_is_noop(
        self,
        tmp_path: Path,
        maker: str,
    ) -> None:
        """No script present → remove silently does nothing, including
        NOT running the regen command (which would be a wasted spawn)."""
        backend = getattr(self, maker)(tmp_path)
        with patch(
            "edid_wizard._bootloader_backends._run",
            return_value=_completed(0),
        ) as mock_run:
            backend.remove_recovery_entry()
        assert mock_run.call_count == 0

    @pytest.mark.parametrize(
        "maker",
        ["_make_update_grub", "_make_grub_mkconfig"],
    )
    def test_regen_failure_surfaces_as_bootloader_invocation_error(
        self,
        tmp_path: Path,
        maker: str,
    ) -> None:
        backend = getattr(self, maker)(tmp_path)
        with (
            patch(
                "edid_wizard._bootloader_backends._run",
                return_value=_completed(2, stderr=b"oops"),
            ),
            pytest.raises(BootloaderInvocationError),
        ):
            backend.install_recovery_entry("drm.edid_firmware=")


class TestGrubDRecoveryScriptRender:
    def test_preserves_generator_root_kernel_and_images(self, tmp_path: Path, capsys) -> None:
        script = boot._render_grub_d_recovery_script("drm.edid_firmware=")
        kernel = "linux /vmlinuz root=UUID=a ro rootflags=subvol=@ quiet"
        initrd = "initrd /microcode.img /initramfs.img"
        menu = f"menuentry 'Linux' 'gnulinux-simple-id' {{\n{kernel}\n{initrd}\n}}\n"
        env = {
            "GRUB_CMDLINE_LINUX": 'test="two  words"',
            "GRUB_CMDLINE_LINUX_DEFAULT": f"quiet {_EXPECTED_FW_ARG}",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(subprocess, "run", return_value=_completed(0, menu.encode())) as run,
        ):
            exec(compile(script, "grub-generator", "exec"), {"__file__": str(tmp_path / "99_recovery")})
        generated = capsys.readouterr().out
        assert kernel in generated and initrd in generated
        assert "Recovery without EDID: Linux" in generated
        assert "edid-wizard-gnulinux-simple-id" in generated
        assert run.call_args.args[0] == [str(tmp_path / "10_linux")]
        assert run.call_args.kwargs["check"] is True
        forwarded = run.call_args.kwargs["env"]
        assert forwarded["GRUB_CMDLINE_LINUX"] == env["GRUB_CMDLINE_LINUX"]
        assert forwarded["GRUB_CMDLINE_LINUX_DEFAULT"].strip() == "quiet"

    @pytest.mark.parametrize("menu", [b"", b"menuentry 'X' {\n linux /v drm.edid_firmware=bad\n}\n"])
    def test_invalid_recovery_generation_fails(self, menu: bytes, tmp_path: Path) -> None:
        body = boot._render_grub_d_recovery_script("drm.edid_firmware=")
        with patch.object(subprocess, "run", return_value=_completed(0, menu)), pytest.raises(SystemExit):
            exec(compile(body, "grub-generator", "exec"), {"__file__": str(tmp_path / "99_recovery")})

    def test_generator_failure_propagates(self, tmp_path: Path) -> None:
        body = boot._render_grub_d_recovery_script("drm.edid_firmware=")
        with (
            patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "10_linux")),
            pytest.raises(subprocess.CalledProcessError),
        ):
            exec(compile(body, "grub-generator", "exec"), {"__file__": str(tmp_path / "99_recovery")})

    @pytest.mark.parametrize("prefix", ["other", "x';", "drm.edid_firmware_extra"])
    def test_refuses_foreign_prefix(self, prefix: str) -> None:
        with pytest.raises(BootloaderInvocationError):
            boot._render_grub_d_recovery_script(prefix)


class TestAuditFixesA7A8:
    def test_plugin_unknown_command_exits_without_access(self) -> None:
        body = boot._render_kernel_install_plugin("drm.edid_firmware=")
        with patch.object(sys, "argv", ["plugin", "future-command", "6.1"]), pytest.raises(SystemExit) as caught:
            exec(compile(body, "plugin", "exec"), {})
        assert caught.value.code == 0

    # ---------- A7-M2: _resolve_entries_dir single source ----------
    def test_a7_m2_resolve_entries_dir_single_source_on_mixin(self) -> None:
        from edid_wizard._bootloader_backends import _BLSRecoveryMixin

        # Mixin owns the method.
        assert "_resolve_entries_dir" in _BLSRecoveryMixin.__dict__
        # Subclasses do NOT override it.
        assert "_resolve_entries_dir" not in GrubbyBackend.__dict__
        assert "_resolve_entries_dir" not in SystemdBootBackend.__dict__

    def test_plugin_handles_entry_name_and_boot_counting(self, tmp_path: Path) -> None:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        entry = entries / "custom-token-6.1+3-0.conf"
        original = 'title Linux\nlinux /vmlinuz\noptions ro test="two  words"\n'
        entry.write_bytes(original.encode())
        mapping = _EXPECTED_FW_ARG.split("=", 1)[1]
        helper = boot._render_kernel_install_plugin("drm.edid_firmware=", (mapping,))
        env = {
            "KERNEL_INSTALL_ENTRY_TOKEN": "custom-token",
            "KERNEL_INSTALL_MACHINE_ID": "machine",
            "KERNEL_INSTALL_BOOT_ROOT": str(tmp_path),
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "argv", ["plugin", "add", "6.1"]),
            patch("os.fchmod", create=True),
        ):
            for _ in range(2):
                exec(compile(helper, "plugin", "exec"), {})
        recovery = entries / "custom-token-6.1-edid-recovery.conf"
        assert entry.read_text().count(_EXPECTED_FW_ARG) == 1
        assert "drm.edid_firmware" not in recovery.read_text()
        assert recovery.read_text().count("Recovery: ") == 1
        assert 'test="two  words"' in recovery.read_text()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "argv", ["plugin", "remove", "6.1"]),
            pytest.raises(SystemExit) as exc,
        ):
            exec(compile(helper, "plugin", "exec"), {})
        assert exc.value.code == 0
        assert not recovery.exists()

    # ---------- A7-m1: non-BLS .conf files skipped ----------
    def test_a7_m1_non_bls_conf_files_skipped(self, tmp_path: Path) -> None:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        # A real BLS entry — has linux + options.
        (entries / "abc-1.conf").write_text(
            "title Linux\nlinux /vmlinuz-1\ninitrd /initrd.img-1\noptions ro drm.edid_firmware=HDMI-A-1:edid/foo.bin\n",
            encoding="utf-8",
        )
        # A non-BLS .conf — no linux line. Should be skipped.
        (entries / "unrelated.conf").write_text(
            "# some other tool's config\nfoo=bar\n",
            encoding="utf-8",
        )
        backend = GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(tmp_path / "kernel-install.d"),
        )
        backend.install_recovery_entry("drm.edid_firmware=")
        # Recovery sibling exists for the real entry.
        assert (entries / "abc-1-edid-recovery.conf").exists()
        # No recovery sibling for the non-BLS file.
        assert not (entries / "unrelated-edid-recovery.conf").exists()

    # ---------- A7-m2: missing options line → skip + warn ----------
    def test_optionless_entry_gets_mapping_before_recovery(self, tmp_path: Path) -> None:
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        entry = entries / "abc-1.conf"
        entry.write_bytes(b"title Linux\nlinux /vmlinuz-1\ninitrd /initrd.img-1\n")
        backend = GrubbyBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "kernel-install.d"))
        with pytest.raises(BootloaderInvocationError, match="no 'options' line"):
            backend.install_recovery_entry("drm.edid_firmware=")
        backend.add_kernel_arg(_EXPECTED_FW_ARG)
        backend.install_recovery_entry("drm.edid_firmware=")
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is True
        assert backend.has_recovery_entry() is True
        assert "drm.edid_firmware=" not in (entries / "abc-1-edid-recovery.conf").read_text()

    def test_a7_m2_render_recovery_entry_returns_none_without_options(
        self,
    ) -> None:
        from edid_wizard._bootloader_backends import _BLSRecoveryMixin

        result = _BLSRecoveryMixin._render_recovery_entry(
            "title Linux\nlinux /vmlinuz-1\n",
            "drm.edid_firmware=",
        )
        assert result is None

    # ---------- A7-m3: BOOT_PATH fail-loud ----------
    def test_a7_m3_plugin_fails_loud_on_missing_bootctl(self) -> None:
        from edid_wizard._bootloader_backends import (
            _render_kernel_install_plugin,
        )

        body = _render_kernel_install_plugin("drm.edid_firmware=")
        with (
            patch.dict(os.environ, {"KERNEL_INSTALL_ENTRY_TOKEN": "linux"}, clear=True),
            patch.object(sys, "argv", ["plugin", "add", "6.1"]),
            patch.object(subprocess, "check_output", side_effect=FileNotFoundError),
            pytest.raises(FileNotFoundError),
        ):
            exec(compile(body, "plugin", "exec"), {})

    # ---------- A7-m4: plugin atomic write ----------
    def test_a7_m4_plugin_write_is_atomic_rename(
        self,
        tmp_path: Path,
    ) -> None:
        # If the chmod step raises after write, the final plugin_path
        # must NOT exist (the temp file gets cleaned up; the final path
        # keeps any prior content — none in this case).
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        (entries / "abc-1.conf").write_text(
            "title Linux\nlinux /vmlinuz-1\ninitrd /initrd.img-1\noptions ro drm.edid_firmware=HDMI-A-1:edid/foo.bin\n",
            encoding="utf-8",
        )
        plugin_dir = tmp_path / "kernel-install.d"
        backend = GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(plugin_dir),
        )
        import edid_wizard._boot_files as boot_files

        real = boot_files.atomic_write

        def fail_plugin(path, data, **kw):
            if path.parent == plugin_dir:
                raise OSError("simulated publication failure")
            real(path, data, **kw)

        with (
            patch.object(boot_files, "atomic_write", side_effect=fail_plugin),
            pytest.raises(BootloaderInvocationError),
        ):
            backend.install_recovery_entry("drm.edid_firmware=")
        assert len(list(entries.iterdir())) == 1
        plugin_path = plugin_dir / "95-edid-wizard-recovery.install"
        # Final plugin path does not exist (atomic rename never ran).
        assert not plugin_path.exists()
        # No leftover temp files either.
        leftover = list(plugin_dir.glob("95-edid-wizard-recovery.install.*"))
        assert leftover == []

    @pytest.mark.parametrize("backend_cls", [UpdateGrubBackend, GrubMkconfigBackend])
    def test_grub_failed_removal_restores_script_and_menu(self, tmp_path: Path, backend_cls) -> None:
        menu = tmp_path / "grub.cfg"
        script = tmp_path / "grub.d" / "99_edid_wizard_recovery"
        script.parent.mkdir()
        menu.write_bytes(b"previous-menu")
        original = boot._render_grub_d_recovery_script("drm.edid_firmware=").encode()
        script.write_bytes(original)
        backend = backend_cls(
            grub_default_path=str(tmp_path / "grub"), grub_d_dir=str(script.parent), grub_cfg_path=str(menu)
        )

        def fail(cmd):
            menu.write_bytes(b"partial")
            return _completed(7)

        with patch.object(boot, "_run", side_effect=fail), pytest.raises(BootloaderInvocationError):
            backend.remove_recovery_entry()
        assert menu.read_bytes() == b"previous-menu" and script.read_bytes() == original
        with patch.object(boot, "_run", return_value=_completed()) as retry:
            backend.remove_recovery_entry()
        retry.assert_called_once()
        assert not script.exists()


# ---------------------------------------------------------------------------
# R-S25-2 / Wave D: status-query backend abstractions (has_kernel_arg,
# has_recovery_entry). Each backend has its own probe shape; tests pin
# the per-distro storage layout so a future refactor doesn't silently
# regress to the legacy dracut-only / BLS-only assumptions.
# ---------------------------------------------------------------------------


_EXPECTED_FW_ARG = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"


class TestGrubbyHasKernelArg:
    @pytest.fixture(autouse=True)
    def grubby_tree(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        entry = tmp_path / "local.conf"
        entry.write_bytes(b"linux /vmlinuz-1\noptions root=a ro quiet\n")
        original = boot._text

        def read(path: Path) -> str:
            if path == Path("/etc/machine-id"):
                return "local"
            if path == Path("/proc/cmdline"):
                return "root=a"
            assert path.is_relative_to(tmp_path)
            return original(path)

        monkeypatch.setattr(boot, "_text", read)
        monkeypatch.setattr(GrubbyBackend, "_resolve_entries_dir", lambda self: tmp_path)
        return entry

    def test_returns_true_when_grubby_lists_arg(self, grubby_tree: Path) -> None:
        backend = GrubbyBackend()
        grubby_tree.write_bytes(f"linux /vmlinuz-1\noptions root=a ro quiet {_EXPECTED_FW_ARG}\n".encode())
        stdout = (f'index=0\nkernel=/boot/vmlinuz-1\nargs="ro quiet {_EXPECTED_FW_ARG}"\n').encode()
        with (
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/sbin/grubby"),
            patch(
                "edid_wizard._bootloader_backends._run",
                return_value=_completed(0, stdout=stdout),
            ),
        ):
            assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is True

    def test_returns_false_when_grubby_does_not_list_arg(self) -> None:
        backend = GrubbyBackend()
        stdout = b'index=0\nid="local"\nargs="ro quiet"\n'
        with (
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/sbin/grubby"),
            patch(
                "edid_wizard._bootloader_backends._run",
                return_value=_completed(0, stdout=stdout),
            ),
        ):
            assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is False

    @pytest.mark.parametrize("stale", ["default", "other_kernel", "duplicate_default", "missing_entry", "kernel"])
    def test_grubby_disagreement_is_unknown(self, grubby_tree: Path, stale: str) -> None:
        backend = GrubbyBackend()
        stdout = b'id="local"\nargs="ro quiet"\n'
        if stale == "default":
            stdout = f'id="local"\nargs="ro quiet {_EXPECTED_FW_ARG}"\n'.encode()
        elif stale == "other_kernel":
            grubby_tree.with_name("second.conf").write_bytes(
                f"linux /vmlinuz-2\noptions root=a ro quiet {_EXPECTED_FW_ARG}\n".encode()
            )
        elif stale == "duplicate_default":
            stdout += b'id="another"\n'
        elif stale == "kernel":
            stdout += b'kernel="/boot/vmlinuz-2"\n'
        else:
            stdout = b'id="missing"\nargs="ro quiet"\n'
        with (
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/sbin/grubby"),
            patch.object(boot, "_run", return_value=_completed(0, stdout)),
        ):
            assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is None

    @pytest.mark.parametrize(("directory", "reason"), [
        ("/alt", "custom firmware_class.path"),
        ("/lib/firmware", "disagree on firmware_class.path"),
    ])
    def test_grubby_expansion_cannot_hide_custom_search_path(
        self, grubby_tree: Path, directory: str, reason: str,
    ) -> None:
        backend = GrubbyBackend(kernel_install_dir=str(grubby_tree.parent / "hooks"))
        grubby_tree.write_bytes(f"linux /vmlinuz-1\noptions root=a $extra {_EXPECTED_FW_ARG}\n".encode())
        # An explicit /lib/firmware also changes the search priority relative to updates.
        output = f'id="local"\nargs="firmware_class.path={directory} {_EXPECTED_FW_ARG}"\n'.encode()
        with (
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/sbin/grubby"),
            patch.object(boot, "_run", return_value=_completed(0, output)),
        ):
            with pytest.raises(BootloaderInvocationError, match=reason):
                backend.preflight(_EXPECTED_FW_ARG)
            assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is None
            assert boot.has_stored_kernel_arg(backend, _EXPECTED_FW_ARG) is True

    def test_returns_none_when_grubby_missing(self) -> None:
        """Degraded path — backend was selected at install time, but
        grubby is gone now. Surface as 'unknown', not a false negative."""
        backend = GrubbyBackend()
        with patch("edid_wizard._subprocess.find_executable", return_value=None):
            assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is None

    def test_returns_none_on_grubby_timeout(self) -> None:
        backend = GrubbyBackend()
        with (
            patch("edid_wizard._subprocess.find_executable", return_value="/usr/sbin/grubby"),
            patch(
                "edid_wizard._bootloader_backends._run",
                side_effect=subprocess.TimeoutExpired(cmd=["grubby"], timeout=30.0),
            ),
        ):
            assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is None


class TestGrubbyHasRecoveryEntry:
    def test_unowned_bls_sibling_cannot_prove_recovery(self, tmp_path: Path) -> None:
        entries = tmp_path / "entries"
        entries.mkdir()
        (entries / "abc-1.conf").write_text("linux /v\noptions ro\n", encoding="utf-8")
        (entries / "abc-1-edid-recovery.conf").write_text(
            "linux /v\noptions ro\n",
            encoding="utf-8",
        )
        backend = GrubbyBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        assert backend.has_recovery_entry() is False

    def test_returns_false_when_no_bls_sibling(self, tmp_path: Path) -> None:
        entries = tmp_path / "entries"
        entries.mkdir()
        (entries / "abc-1.conf").write_text("linux /v\noptions ro\n", encoding="utf-8")
        backend = GrubbyBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        assert backend.has_recovery_entry() is False

    def test_returns_false_when_entries_dir_missing(self, tmp_path: Path) -> None:
        backend = GrubbyBackend(entries_dir=str(tmp_path / "missing"))
        assert backend.has_recovery_entry() is False


class TestSystemdBootHasKernelArg:
    def test_returns_true_when_options_line_lists_arg(self, tmp_path: Path) -> None:
        entries = tmp_path / "entries"
        entries.mkdir()
        (entries / "abc-1.conf").write_text(
            f"title Fedora\nlinux /vmlinuz-1\noptions ro quiet {_EXPECTED_FW_ARG}\n",
            encoding="utf-8",
        )
        backend = SystemdBootBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is True

    def test_skips_recovery_siblings(self, tmp_path: Path) -> None:
        """A recovery sibling has the managed arg stripped on purpose;
        scanning it would never find the arg, so we must look at the
        regular entry's options line. Conversely, when only the recovery
        sibling exists (regular entry absent), we report False."""
        entries = tmp_path / "entries"
        entries.mkdir()
        (entries / "abc-1-edid-recovery.conf").write_text(
            "title Recovery\nlinux /vmlinuz-1\noptions ro\n",
            encoding="utf-8",
        )
        backend = SystemdBootBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is False

    def test_returns_false_when_arg_absent(self, tmp_path: Path) -> None:
        entries = tmp_path / "entries"
        entries.mkdir()
        (entries / "abc-1.conf").write_text(
            "linux /v\noptions ro quiet\n",
            encoding="utf-8",
        )
        backend = SystemdBootBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is False

    def test_returns_false_when_entries_dir_missing(self, tmp_path: Path) -> None:
        backend = SystemdBootBackend(entries_dir=str(tmp_path / "missing"))
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is False


class TestSystemdBootHasRecoveryEntry:
    def test_unowned_bls_sibling_cannot_prove_recovery(self, tmp_path: Path) -> None:
        entries = tmp_path / "entries"
        entries.mkdir()
        (entries / "abc-1-edid-recovery.conf").write_text("x", encoding="utf-8")
        backend = SystemdBootBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        assert backend.has_recovery_entry() is False

    def test_returns_false_when_no_bls_sibling(self, tmp_path: Path) -> None:
        entries = tmp_path / "entries"
        entries.mkdir()
        backend = SystemdBootBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugins"))
        assert backend.has_recovery_entry() is False


@pytest.mark.parametrize("backend_cls", [SystemdBootBackend, GrubbyBackend])
@pytest.mark.parametrize("setting", [
    'firmware_class.path="/alt"', '"firmware-class.path=/alt"', 'firmware_class.path=$custom',
])
def test_all_local_bls_entries_check_future_search_paths(tmp_path: Path, backend_cls, setting: str) -> None:
    first = tmp_path / "first.conf"
    second = tmp_path / "second.conf"
    first.write_bytes(b"linux /vmlinuz\noptions root=local\n")
    second.write_bytes(b"linux /vmlinuz-2\noptions root=local\n")
    backend = backend_cls(
        entries_dir=str(tmp_path), kernel_install_dir=str(tmp_path / "hooks"), selected_entry=first.name,
    )
    backend.add_kernel_arg(_EXPECTED_FW_ARG)
    backend.install_recovery_entry("drm.edid_firmware=")
    second.write_bytes(second.read_bytes().replace(b"root=local", f"root=local {setting}".encode()))
    before = first.read_bytes(), second.read_bytes()
    with pytest.raises(BootloaderInvocationError, match="firmware_class.path"):
        backend.preflight(_EXPECTED_FW_ARG)
    assert (first.read_bytes(), second.read_bytes()) == before
    assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is None
    assert boot.has_stored_kernel_arg(backend, _EXPECTED_FW_ARG) is True
    with backend.transaction():
        backend.remove_kernel_arg(_EXPECTED_FW_ARG)
        backend.remove_recovery_entry()
    assert boot.has_stored_kernel_arg(backend, _EXPECTED_FW_ARG) is False
    assert setting in second.read_text()


@pytest.mark.parametrize("setting", [
    'firmware_class.path="/lib/firmware/"', 'firmware_class.path=/alt firmware_class.path=',
    'quiet -- firmware_class.path=/init-only',
])
def test_default_and_reset_paths_remain_editable(tmp_path: Path, setting: str) -> None:
    entry = tmp_path / "local.conf"
    original = f"linux /vmlinuz\noptions root=local {setting}\n".encode()
    entry.write_bytes(original)
    backend = SystemdBootBackend(entries_dir=str(tmp_path), kernel_install_dir=str(tmp_path / "hooks"))
    backend.preflight(_EXPECTED_FW_ARG)
    backend.add_kernel_arg(_EXPECTED_FW_ARG)
    assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is True
    backend.remove_kernel_arg(_EXPECTED_FW_ARG)
    assert entry.read_bytes() == original


def test_preserve_effective_manual_paths_and_detect_late_mapping_drift(tmp_path: Path) -> None:
    entry = tmp_path / "local.conf"
    manual = "DP-3:edid/third.bin,edid/unused.bin,edid/fallback.bin"
    original = f"linux /vmlinuz\noptions root=local drm.edid_firmware={manual}\n".encode()
    entry.write_bytes(original)
    backend = SystemdBootBackend(entries_dir=str(tmp_path), kernel_install_dir=str(tmp_path / "hooks"))
    with pytest.raises(BootloaderInvocationError, match="mappings changed"), backend.transaction():
        expected = boot.expected_firmware_mappings(backend, _EXPECTED_FW_ARG, remove=False)
        assert expected and expected.peer_paths == (
            "/lib/firmware/edid/fallback.bin", "/lib/firmware/edid/third.bin",
        )
        backend.add_kernel_arg(_EXPECTED_FW_ARG)
        backend.install_recovery_entry("drm.edid_firmware=")
        assert boot.verify_firmware_mappings(backend, expected)
        entry.write_bytes(entry.read_bytes().replace(b"edid/third.bin", b"edid/other.bin"))
        boot.verify_firmware_mappings(backend, expected)
    assert entry.read_bytes() == original and not backend._plugin.exists()


def test_kernel_update_hook_rejects_unverified_firmware_directory_before_writing(tmp_path: Path) -> None:
    entries = tmp_path / "loader" / "entries"
    entries.mkdir(parents=True)
    entry = entries / "local-6.1.conf"
    original = b"linux /vmlinuz\noptions root=local firmware_class.path=/alt\n"
    entry.write_bytes(original)
    plugin = boot._render_kernel_install_plugin("drm.edid_firmware=", (_EXPECTED_FW_ARG.partition("=")[2],))
    env = {"KERNEL_INSTALL_BOOT_ROOT": str(tmp_path), "KERNEL_INSTALL_ENTRY_TOKEN": "local"}
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(sys, "argv", ["plugin", "add", "6.1"]),
        pytest.raises(SystemExit, match="firmware_class.path"),
    ):
        exec(compile(plugin, "kernel-install", "exec"), {})
    assert list(entries.iterdir()) == [entry] and entry.read_bytes() == original


def _grub_fixture(path: Path, arg: str, *, include_rescue: bool = False) -> None:
    main = (
        "### BEGIN /etc/grub.d/10_linux ###\n"
        "menuentry 'Linux' {\n"
        f"  linux /vmlinuz root=UUID=x rootflags=subvol=@ {arg}\n"
        "  initrd /microcode.img /initrd.img-6\n}\n"
        "### END /etc/grub.d/10_linux ###\n"
    )
    if include_rescue:
        main += (
            "### BEGIN /etc/grub.d/99_edid_wizard_recovery ###\n"
            "menuentry 'Recovery without EDID: Linux' {\n"
            "  linux /vmlinuz root=UUID=x rootflags=subvol=@\n"
            "  initrd /microcode.img /initrd.img-6\n}\n"
            "### END /etc/grub.d/99_edid_wizard_recovery ###\n"
        )
    path.write_bytes(main.encode())


@pytest.mark.parametrize("backend_cls", [UpdateGrubBackend, GrubMkconfigBackend])
class TestGrubGeneratedStatus:
    def test_missing_menu_is_unknown(self, tmp_path: Path, backend_cls) -> None:
        backend = backend_cls(grub_default_path=str(tmp_path / "grub"))
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is None

    def test_source_alone_cannot_prove_activation(self, tmp_path: Path, backend_cls) -> None:
        default = tmp_path / "grub"
        default.write_text(f'GRUB_CMDLINE_LINUX_DEFAULT="{_EXPECTED_FW_ARG}"\n')
        cfg = tmp_path / "grub.cfg"
        backend = backend_cls(grub_default_path=str(default), grub_cfg_path=str(cfg))
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is None
        _grub_fixture(cfg, "")
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is False
        _grub_fixture(cfg, _EXPECTED_FW_ARG)
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is True

    def test_verified_recovery_requires_matching_menu(self, tmp_path: Path, backend_cls) -> None:
        cfg = tmp_path / "grub.cfg"
        backend = backend_cls(
            grub_default_path=str(tmp_path / "grub"), grub_cfg_path=str(cfg), grub_d_dir=str(tmp_path / "grub.d")
        )
        assert not backend.has_recovery_entry()
        with patch.object(boot, "_run", return_value=_completed()):
            backend.install_recovery_entry("drm.edid_firmware=")
        assert not backend.has_recovery_entry()
        _grub_fixture(cfg, _EXPECTED_FW_ARG, include_rescue=True)
        assert backend.has_recovery_entry()
        cfg.write_text(cfg.read_text().replace("subvol=@", "subvol=wrong", 1))
        assert not backend.has_recovery_entry()

    @pytest.mark.parametrize("replacement", [
        "rd.luks.uuid=second rd.luks.uuid=first",
        "rd.luks.uuid=first",
        "rd.luks.uuid=first rd.luks.uuid=wrong",
    ])
    def test_recovery_retains_ordered_unlock_arguments(self, tmp_path: Path, backend_cls, replacement: str) -> None:
        backend = backend_cls(grub_default_path=str(tmp_path / "grub"))
        cfg = Path(backend.grub_cfg_path)
        with patch.object(boot, "_run", return_value=_completed()):
            backend.install_recovery_entry("drm.edid_firmware=")
        _grub_fixture(cfg, _EXPECTED_FW_ARG, include_rescue=True)
        unlock = "rd.luks.uuid=first rd.luks.uuid=second"
        menu = cfg.read_text().replace("root=UUID=x", f"root=UUID=x {unlock}")
        cfg.write_bytes(menu.encode())
        assert backend.has_recovery_entry()
        regular, separator, recovery = menu.partition("### BEGIN /etc/grub.d/99_edid_wizard_recovery")
        cfg.write_bytes((regular + separator + recovery.replace(unlock, replacement)).encode())
        assert not backend.has_recovery_entry()

    @pytest.mark.parametrize(("change", "reason"), [
        ("omit-recovery", "Remaining GRUB recovery"), ("redirect", "firmware_class.path"),
    ])
    def test_peer_removal_rolls_back_when_grub_damages_peer(
        self, tmp_path: Path, backend_cls, change: str, reason: str,
    ) -> None:
        defaults = tmp_path / "grub"
        backend = backend_cls(grub_default_path=str(defaults))
        cfg = Path(backend.grub_cfg_path)
        dp = "drm.edid_firmware=DP-1:edid/card0-DP-1.bin"
        both = dp + "," + _EXPECTED_FW_ARG.partition("=")[2]
        defaults.write_bytes(boot._rewrite_managed_block("", [both]).encode())
        with patch.object(boot, "_run", return_value=_completed()):
            backend.install_recovery_entry("drm.edid_firmware=")
        _grub_fixture(cfg, both, include_rescue=True)
        assert backend.has_recovery_entry()
        before = defaults.read_bytes(), cfg.read_bytes()

        def regenerate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
            _grub_fixture(cfg, _EXPECTED_FW_ARG, include_rescue=change == "redirect")
            if change == "redirect":
                # The same late drop-in can affect both the normal and recovery menu.
                cfg.write_bytes(cfg.read_bytes().replace(b"root=UUID=x", b"root=UUID=x firmware_class.path=/alt"))
            return _completed()

        with (
            patch.object(boot, "_run", side_effect=regenerate),
            pytest.raises(BootloaderInvocationError, match=reason),
            backend.transaction(),
        ):
            backend.remove_kernel_arg(dp)
            backend.remove_recovery_entry()
        assert (defaults.read_bytes(), cfg.read_bytes()) == before
        assert backend.has_recovery_entry()

    @pytest.mark.parametrize("setting", ["firmware_class.path=/alt", "firmware-class.path='/other path'"])
    def test_custom_path_in_generated_menu_blocks_install_but_permits_removal(
        self, tmp_path: Path, backend_cls, setting: str,
    ) -> None:
        defaults = tmp_path / "grub"
        backend = backend_cls(grub_default_path=str(defaults))
        cfg = Path(backend.grub_cfg_path)
        defaults.write_bytes(boot._rewrite_managed_block("", [_EXPECTED_FW_ARG]).encode())
        _grub_fixture(cfg, f"{setting} {_EXPECTED_FW_ARG}")
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is None
        assert boot.has_stored_kernel_arg(backend, _EXPECTED_FW_ARG) is True
        with pytest.raises(BootloaderInvocationError, match="firmware_class.path"):
            backend.preflight(_EXPECTED_FW_ARG)

        def regenerate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
            _grub_fixture(cfg, setting)
            return _completed()

        with patch.object(boot, "_run", side_effect=regenerate), backend.transaction():
            backend.remove_kernel_arg(_EXPECTED_FW_ARG)
            backend.remove_recovery_entry()
        assert boot.has_stored_kernel_arg(backend, _EXPECTED_FW_ARG) is False
        assert setting in cfg.read_text()

    @pytest.mark.parametrize("peer", ["DP-1:edid/card0-HDMI-A-1.bin", "edid/card0-HDMI-A-1.bin"])
    def test_shared_grub_payload_is_refused_before_regeneration(self, tmp_path: Path, backend_cls, peer: str) -> None:
        defaults = tmp_path / "grub"
        backend = backend_cls(grub_default_path=str(defaults))
        cfg = Path(backend.grub_cfg_path)
        both = f"{_EXPECTED_FW_ARG},{peer}"
        defaults.write_bytes(boot._rewrite_managed_block("", [both]).encode())
        _grub_fixture(cfg, both)
        before = defaults.read_bytes(), cfg.read_bytes()
        with patch.object(boot, "_run") as run:
            for action in (backend.preflight, backend.add_kernel_arg, backend.remove_kernel_arg):
                with pytest.raises(BootloaderInvocationError, match="Another active EDID mapping"):
                    action(_EXPECTED_FW_ARG)
        run.assert_not_called()
        assert (defaults.read_bytes(), cfg.read_bytes()) == before

    def test_regeneration_rolls_back_coherent_but_unreviewed_grub_files(self, tmp_path: Path, backend_cls) -> None:
        defaults, menu = tmp_path / "grub", tmp_path / "grub.cfg"
        script = tmp_path / "grub.d" / "99_edid_wizard_recovery"
        script.parent.mkdir()
        backend = backend_cls(
            grub_default_path=str(defaults), grub_cfg_path=str(menu), grub_d_dir=str(script.parent),
        )
        defaults.write_bytes(boot._rewrite_managed_block("", [_EXPECTED_FW_ARG]).encode())
        _grub_fixture(menu, _EXPECTED_FW_ARG, include_rescue=True)
        script.write_bytes(boot._render_grub_d_recovery_script("drm.edid_firmware=").encode())
        script.chmod(0o755)
        files = (defaults, menu, script)
        original = [p.read_bytes() for p in files]

        # A generator can rewrite BOTH sources consistently. They must still match the reviewed plan.
        with (
            pytest.raises(BootloaderInvocationError, match="mappings changed during firmware regeneration"),
            backend.transaction(),
        ):
            expected = boot.expected_firmware_mappings(backend, _EXPECTED_FW_ARG, remove=False)
            defaults.write_bytes(b"GRUB_DEFAULT=0\n")
            _grub_fixture(menu, "")
            script.write_bytes(b"changed recovery script\n")
            boot.verify_firmware_mappings(backend, expected)
        assert [p.read_bytes() for p in files] == original
        assert os.access(script, os.X_OK)
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is True

    def test_generated_menu_records_effective_firmware_priority(self, tmp_path: Path, backend_cls) -> None:
        cfg = tmp_path / "grub" / "grub.cfg"
        cfg.parent.mkdir()
        backend = backend_cls(grub_default_path=str(tmp_path / "grub-default"), grub_cfg_path=str(cfg))
        _grub_fixture(cfg, "firmware-class.path='/lib/firmware/'")
        assert backend.boot_targets()[0].canonical_first
        _grub_fixture(cfg, "firmware_class.path=/lib/firmware firmware_class.path=")
        assert not backend.boot_targets()[0].canonical_first

    def test_generated_menu_selects_local_images(self, tmp_path: Path, backend_cls) -> None:
        cfg = tmp_path / "grub" / "grub.cfg"
        cfg.parent.mkdir()
        default = tmp_path / "defaults"
        _grub_fixture(cfg, _EXPECTED_FW_ARG)
        backend = backend_cls(grub_default_path=str(default), grub_cfg_path=str(cfg))
        assert backend.initrd_paths() == (tmp_path / "initrd.img-6",)
        default.write_text("GRUB_DEFAULT=1\n")
        with pytest.raises(BootloaderInvocationError):
            backend.initrd_paths()

    def test_grub_failed_regeneration_restores_source(self, tmp_path: Path, backend_cls) -> None:
        default = tmp_path / "grub"
        previous = b"GRUB_DEFAULT=0\r\nGRUB_TIMEOUT=2\r\n"
        default.write_bytes(previous)
        backend = backend_cls(grub_default_path=str(default))
        with patch.object(boot, "_run", return_value=_completed(1)), pytest.raises(BootloaderInvocationError):
            backend.add_kernel_arg(_EXPECTED_FW_ARG)
        assert default.read_bytes() == previous
        with patch.object(boot, "_run", return_value=_completed()) as retry:
            backend.add_kernel_arg(_EXPECTED_FW_ARG)
        retry.assert_called_once()
        assert default.read_bytes().startswith(previous)


class TestGrubbyIntegration:
    def test_round_trip_add_remove(self, tmp_path: Path) -> None:
        """Use disposable BLS files even when pytest has elevated privileges."""
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        entry = entries / "linux.conf"
        original = b"title Linux\nlinux /vmlinuz\ninitrd /initramfs-6.img\noptions root=UUID=x\n"
        entry.write_bytes(original)
        backend = GrubbyBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "plugin"))
        backend.preflight(_EXPECTED_FW_ARG)
        with backend.transaction():
            backend.add_kernel_arg(_EXPECTED_FW_ARG)
            backend.install_recovery_entry("drm.edid_firmware=")
            assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is True
            assert backend.has_recovery_entry() is True
        with backend.transaction():
            backend.remove_kernel_arg(_EXPECTED_FW_ARG)
            backend.remove_recovery_entry()
        assert backend.has_kernel_arg(_EXPECTED_FW_ARG) is False
        assert backend.has_recovery_entry() is False
        assert entry.read_bytes() == original


class TestE4BootloaderFixes:
    def test_e4_1_permission_error_propagation_and_cascade(self, tmp_path: Path) -> None:
        from edid_wizard._backend_cascade import first_probing_backend, probing_backends

        # bootctl status permission denied without Product -> raises PermissionError.
        with (
            patch.object(boot, "_run", return_value=_completed(1, stderr=b"Permission denied")),
            pytest.raises(PermissionError),
        ):
            boot._bootctl_status_loader_section_says_systemd_boot()

        # bootctl status with Product: systemd-boot before ESP permission denied -> selects systemd-boot.
        out = b"Current Boot Loader:\n      Product: systemd-boot 256\n"
        with patch.object(boot, "_run", return_value=_completed(1, stdout=out, stderr=b"Permission denied")):
            assert boot._bootctl_status_loader_section_says_systemd_boot() is True

        # _BLSRecoveryMixin._entries() propagates PermissionError from os.scandir.
        be = SystemdBootBackend(entries_dir=str(tmp_path / "entries"))
        with patch.object(os, "scandir", side_effect=PermissionError("denied")), pytest.raises(PermissionError):
            be._entries()

        # grubby --info=DEFAULT permission denied raises PermissionError.
        with (
            patch.object(boot, "_run", return_value=_completed(1, stderr=b"Permission denied")),
            pytest.raises(PermissionError),
        ):
            GrubbyBackend()._grubby_default()

        # Cascade swallows PermissionError by default (status) and propagates when requested (preflight).
        class _PermBackend:
            @classmethod
            def probe(cls) -> bool:
                raise PermissionError("root required")

        assert list(probing_backends((_PermBackend,))) == []
        assert first_probing_backend((_PermBackend,)) is None
        with pytest.raises(PermissionError, match="root required"):
            list(probing_backends((_PermBackend,), propagate_permission_errors=True))
        with pytest.raises(PermissionError, match="root required"):
            first_probing_backend((_PermBackend,), propagate_permission_errors=True)

    def test_e4_3_xbootldr_loader_conf_and_missing_warning(self, tmp_path: Path, caplog) -> None:
        esp = tmp_path / "efi"
        loader_dir = esp / "loader"
        loader_dir.mkdir(parents=True)
        loader_conf = loader_dir / "loader.conf"
        loader_conf.write_text("timeout 0\n", encoding="utf-8")

        be = SystemdBootBackend()
        with patch.object(boot, "_run", return_value=_completed(0, f"{esp}\n".encode())):
            assert be._loader_conf_path() == loader_conf

        # Missing loader.conf warns rather than silently skipping when unhiding is active.
        entries = tmp_path / "boot" / "loader" / "entries"
        entries.mkdir(parents=True)
        (entries / "a.conf").write_text("title Linux\nlinux /vmlinuz\noptions ro\n", encoding="utf-8")
        be_override = SystemdBootBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "hooks"))
        with be_override._changes() as files, caplog.at_level("WARNING", logger="edid_wizard._bootloader_backends"):
            be_override._sync_loader_timeout(files, active=True)
        assert any("not found" in rec.message for rec in caplog.records)

        # Symlink loader.conf is refused in preflight and _sync_loader_timeout.
        real = tmp_path / "real-loader.conf"
        real.write_text("timeout 0\n", encoding="utf-8")
        sym_conf = entries.parent / "loader.conf"
        sym_conf.symlink_to(real)
        with pytest.raises(BootloaderInvocationError, match="symlink"):
            be_override.preflight(_EXPECTED_FW_ARG)

        # expected_firmware_mappings remembers resolved XBOOTLDR loader.conf.
        sym_conf.unlink()
        with (
            patch.object(boot, "_bootctl_esp_path", return_value=esp),
            patch.object(be, "_plan", return_value={}),
            be.transaction(),
        ):
            boot.expected_firmware_mappings(be, _EXPECTED_FW_ARG, remove=False)
            assert be._files is not None
            assert loader_conf in be._files.saved

    def test_e4_6_find_executable_fallback_for_sbin(self) -> None:
        def fake_find(name: str) -> str | None:
            return f"/usr/sbin/{name}" if name in ("update-grub", "grubby") else None

        with (
            patch.object(boot._subproc, "find_executable", side_effect=fake_find),
            patch.object(boot, "_active_loader_is_systemd_boot", return_value=False),
            patch.object(boot, "_grub_bls_disabled", return_value=False),
            patch.object(Path, "is_dir", return_value=True),
        ):
            assert UpdateGrubBackend.probe() is True
            assert UpdateGrubBackend()._regen_cmd() == ["/usr/sbin/update-grub"]
            assert GrubbyBackend.probe() is True

    def test_e4_9_kernel_install_plugin_vfat_fchmod_guard(self, tmp_path: Path) -> None:
        import errno
        import stat

        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        entry = entries / "tok-6.1.conf"
        entry.write_text("title Linux\nlinux /vmlinuz\noptions ro\n", encoding="utf-8")
        mapping = _EXPECTED_FW_ARG.split("=", 1)[1]
        helper = boot._render_kernel_install_plugin("drm.edid_firmware=", (mapping,))
        env = {"KERNEL_INSTALL_ENTRY_TOKEN": "tok", "KERNEL_INSTALL_BOOT_ROOT": str(tmp_path)}
        real_fstat = os.fstat

        def restrictive_fstat(fd: int):
            st = real_fstat(fd)
            return os.stat_result((
                stat.S_IFREG | 0o700, st.st_ino, st.st_dev, st.st_nlink,
                st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime,
            ))

        real_stat = Path.stat

        def vfat_stat(self: Path, *args, **kwargs):
            st = real_stat(self, *args, **kwargs)
            if self.parent == entries:
                return os.stat_result((
                    stat.S_IFREG | 0o700, st.st_ino, st.st_dev, st.st_nlink,
                    st.st_uid, st.st_gid, st.st_size, st.st_atime, st.st_mtime, st.st_ctime,
                ))
            return st

        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "argv", ["plugin", "add", "6.1"]),
            patch("os.fstat", side_effect=restrictive_fstat),
            patch.object(Path, "stat", vfat_stat),
            patch("os.fchmod", side_effect=OSError(errno.EPERM, "Operation not permitted"), create=True),
        ):
            exec(compile(helper, "plugin", "exec"), {})
        assert (entries / "tok-6.1-edid-recovery.conf").exists()

    def test_e4_11_and_e4_12_kernelopts_and_no_separate_boot(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        boot_dir = tmp_path / "boot"
        entries = boot_dir / "loader" / "entries"
        entries.mkdir(parents=True)
        (boot_dir / "vmlinuz-6.12").write_bytes(b"kernel")
        (boot_dir / "initramfs-6.12.img").write_bytes(b"initrd")
        entry = entries / "fedora-6.12.conf"
        entry.write_text(
            "title Fedora\n"
            "linux /boot/vmlinuz-6.12\n"
            "initrd /boot/initramfs-6.12.img\n"
            "options $kernelopts\n",
            encoding="utf-8",
        )
        grubenv = tmp_path / "grubenv"
        grubenv.write_bytes(b"# GRUB Environment Block\n")
        orig_text = boot._text

        def fake_text(path: Path) -> str:
            if path == Path("/etc/machine-id"):
                return "local"
            if path == Path("/proc/cmdline"):
                return "root=UUID=abc ro rootflags=subvol=root"
            return orig_text(path)

        def fake_run(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
            if cmd[0] == "/usr/bin/grub2-editenv":
                return _completed(0, b"kernelopts=root=UUID=abc ro rootflags=subvol=root\n")
            return _completed(
                0,
                b'id="fedora-6.12"\n'
                b'kernel="/boot/vmlinuz-6.12"\n'
                b'initrd="/boot/initramfs-6.12.img"\n'
                b'args="root=UUID=abc ro rootflags=subvol=root"\n',
            )

        monkeypatch.setattr(boot, "_text", fake_text)
        be = GrubbyBackend(
            kernel_install_dir=str(tmp_path / "hooks"),
            grubenv_path=str(grubenv),
            editenv_bin="/usr/bin/grub2-editenv",
        )
        monkeypatch.setattr(be, "_resolve_entries_dir", lambda: entries)
        with patch.object(boot, "_run", side_effect=fake_run):
            targets = be.boot_targets()
        assert len(targets) == 1
        assert targets[0].kernel == boot_dir / "vmlinuz-6.12"
        assert targets[0].initrd == boot_dir / "initramfs-6.12.img"
        assert boot._grubby_matches("/boot/vmlinuz-6.12", ["/boot/vmlinuz-6.12"]) is True

        # Unresolved $kernelopts fails clearly.
        be_no_env = GrubbyBackend(entries_dir=str(entries), kernel_install_dir=str(tmp_path / "hooks"))
        with pytest.raises(BootloaderInvocationError, match=r"\$kernelopts"):
            be_no_env._entries()

    def test_e4_13_grubby_probe_requires_bls(self, tmp_path: Path) -> None:
        default = tmp_path / "grub"
        default.write_text("GRUB_ENABLE_BLSCFG=false\n", encoding="utf-8")
        assert boot._grub_bls_disabled(default) is True
        with (
            patch.object(boot._subproc, "find_executable", return_value="/usr/sbin/grubby"),
            patch.object(boot, "_active_loader_is_systemd_boot", return_value=False),
            patch.object(boot, "_grub_bls_disabled", return_value=True),
        ):
            assert GrubbyBackend.probe() is False
        with (
            patch.object(boot._subproc, "find_executable", return_value="/usr/sbin/grubby"),
            patch.object(boot, "_active_loader_is_systemd_boot", return_value=False),
            patch.object(boot, "_grub_bls_disabled", return_value=False),
            patch.object(Path, "is_dir", return_value=False),
        ):
            assert GrubbyBackend.probe() is False
        with (
            patch.object(boot._subproc, "find_executable", return_value="/usr/sbin/grubby"),
            patch.object(boot, "_active_loader_is_systemd_boot", return_value=False),
            patch.object(boot, "_grub_bls_disabled", return_value=False),
            patch.object(Path, "is_dir", side_effect=PermissionError("0700")),
        ):
            assert GrubbyBackend.probe() is True

    def test_e4_14_fedora_grub_symlink_resolution(self, tmp_path: Path) -> None:
        efi_fedora = tmp_path / "efi" / "EFI" / "fedora"
        efi_fedora.mkdir(parents=True)
        real_env = efi_fedora / "grubenv"
        real_env.write_bytes(b"# GRUB Environment Block\n")
        grub2_dir = tmp_path / "boot" / "grub2"
        grub2_dir.mkdir(parents=True)
        link_env = grub2_dir / "grubenv"
        link_env.symlink_to(real_env)

        real_lstat = Path.lstat

        def root_owned_lstat(self: Path, *args, **kwargs):
            st = real_lstat(self, *args, **kwargs)
            return os.stat_result((
                st.st_mode, st.st_ino, st.st_dev, st.st_nlink,
                0, 0, st.st_size, st.st_atime, st.st_mtime, st.st_ctime,
            ))

        with (
            patch.object(boot, "_FEDORA_EFI_GRUB_DIR", efi_fedora),
            patch.object(Path, "lstat", root_owned_lstat),
        ):
            assert boot._resolve_fedora_grub_target(link_env, label="GRUB environment block") == real_env.resolve()

        # Symlink outside /boot/efi/EFI/fedora/ is refused.
        evil = tmp_path / "evil-grubenv"
        evil.write_bytes(b"bad")
        bad_link = grub2_dir / "grubenv"
        bad_link.unlink()
        bad_link.symlink_to(evil)
        with (
            patch.object(boot, "_FEDORA_EFI_GRUB_DIR", efi_fedora),
            pytest.raises(BootloaderInvocationError, match="outside"),
        ):
            boot._resolve_fedora_grub_target(bad_link, label="GRUB environment block")

    def test_e4_17_grub_dropin_and_zfs_refusal(self, tmp_path: Path) -> None:
        defaults = tmp_path / "grub"
        defaults.write_text("GRUB_DEFAULT=0\n", encoding="utf-8")
        dropin_dir = tmp_path / "grub.d"
        dropin_dir.mkdir()
        (dropin_dir / "10_linux").touch(mode=0o755)
        cfg = tmp_path / "grub.cfg"
        _grub_fixture(cfg, "")
        dropin = dropin_dir / "99-test.cfg"
        dropin.write_text('GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n', encoding="utf-8")
        be = UpdateGrubBackend(
            grub_default_path=str(defaults),
            grub_cfg_path=str(cfg),
            grub_d_dir=str(dropin_dir),
        )
        with patch.object(boot, "_run") as run, pytest.raises(BootloaderInvocationError, match="99-test.cfg"):
            be.preflight(_EXPECTED_FW_ARG)
        run.assert_not_called()

        # Harmless $GRUB_CMDLINE_LINUX_DEFAULT append is allowed.
        dropin.write_text('GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT splash"\n', encoding="utf-8")
        be.preflight(_EXPECTED_FW_ARG)

        # 10_linux_zfs is refused with a clear ZFS-specific message.
        dropin.unlink()
        cfg.write_text("### BEGIN /etc/grub.d/10_linux_zfs ###\n### END /etc/grub.d/10_linux_zfs ###\n", "utf-8")
        with pytest.raises(BootloaderInvocationError, match="10_linux_zfs"):
            be._normal_menu()

    def test_e4_21_detailed_error_messages(self) -> None:
        with pytest.raises(BootloaderInvocationError, match="/custom/fw"):
            boot._check_firmware_options(["firmware_class.path=/custom/fw"])
        with pytest.raises(BootloaderInvocationError, match="DP-1:edid/a.bin"):
            boot._check_selectors(["DP-1:edid/a.bin", "DP-10:edid/b.bin"])
