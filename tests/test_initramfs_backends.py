"""Tests for W9a InitramfsBackend protocol + concrete classes."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from edid_wizard import _initramfs_backends as images
from edid_wizard._bootloader_backends import BootloaderBackend, BootTarget
from edid_wizard._errors import InitramfsRegenerateError, NoSupportedInitramfsError
from edid_wizard._initramfs_backends import (
    BoosterBackend,
    DracutBackend,
    InitramfsBackend,
    MkinitcpioBackend,
    UpdateInitramfsBackend,
    _assert_safe_firmware_path,
)


def _completed(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class TestDracutProbe:
    def test_probe_present(self) -> None:
        with patch("edid_wizard._subprocess.find_executable", return_value="/usr/sbin/dracut"):
            assert DracutBackend.probe() is True

    def test_probe_absent(self) -> None:
        with patch("edid_wizard._subprocess.find_executable", return_value=None):
            assert DracutBackend.probe() is False


class TestDracutRegenerate:
    def test_invokes_selected_image_only(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path / "conf"))
        image = tmp_path / "initramfs-6.12.img"
        assert backend.bind_images((image,))
        with (
            patch.object(images._subproc, "find_executable", side_effect=lambda name: name),
            patch(
                "edid_wizard._initramfs_backends._run",
                return_value=_completed(0),
            ) as mock_run,
        ):
            backend.regenerate()
        assert mock_run.call_args.args[0] == ["dracut", "--force", str(image), "6.12"]

    def test_nonzero_exit_raises(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path / "conf"))
        image = tmp_path / "initramfs-6.12.img"
        assert backend.bind_images((image,))
        with (
            patch(
                "edid_wizard._initramfs_backends._run",
                return_value=_completed(1, stderr=b"oops"),
            ),
            pytest.raises(InitramfsRegenerateError) as ei,
        ):
            backend.regenerate()
        assert "exit 1" in str(ei.value)
        assert "oops" in str(ei.value)

    def test_timeout_raises(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path / "conf"))
        image = tmp_path / "initramfs-6.12.img"
        assert backend.bind_images((image,))
        with (
            patch(
                "edid_wizard._initramfs_backends._run",
                side_effect=subprocess.TimeoutExpired(cmd=["dracut"], timeout=60.0),
            ),
            pytest.raises(InitramfsRegenerateError) as ei,
        ):
            backend.regenerate()
        assert "timed out" in str(ei.value)


class TestDracutRegisterFirmware:
    def test_writes_install_items_snippet(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path))
        backend.register_firmware_file("/lib/firmware/edid/card1-HDMI-A-1.bin")
        conf = tmp_path / "edid-wizard-card1-HDMI-A-1.conf"
        assert conf.exists()
        assert 'install_items+=" /lib/firmware/edid/card1-HDMI-A-1.bin "' in conf.read_text(encoding="utf-8")

    def test_unregister_removes_snippet(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path))
        path = "/lib/firmware/edid/card1-HDMI-A-1.bin"
        backend.register_firmware_file(path)
        assert (tmp_path / "edid-wizard-card1-HDMI-A-1.conf").exists()
        backend.unregister_firmware_file(path)
        assert not (tmp_path / "edid-wizard-card1-HDMI-A-1.conf").exists()

    def test_unregister_missing_is_idempotent(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path))
        # No error when the snippet doesn't exist.
        backend.unregister_firmware_file("/lib/firmware/edid/x.bin")

    def test_creates_conf_d_when_missing(self, tmp_path: Path) -> None:
        target = tmp_path / "nested" / "dracut.conf.d"
        backend = DracutBackend(conf_d=str(target))
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        assert (target / "edid-wizard-x.conf").exists()


class TestUpdateInitramfsBackend:
    def test_probe_present(self, tmp_path: Path) -> None:
        wrapper = tmp_path / "update-initramfs"
        wrapper.write_text("#!/bin/sh\nexec mkinitramfs \"$@\"\n", encoding="utf-8")
        hook_fn = tmp_path / "hook-functions"
        hook_fn.write_text("# initramfs-tools hook-functions\n", encoding="utf-8")
        with (
            patch("edid_wizard._subprocess.find_executable", return_value=str(wrapper)),
            patch.object(UpdateInitramfsBackend, "_HOOK_FUNCTIONS", hook_fn),
        ):
            assert UpdateInitramfsBackend.probe() is True

    def test_probe_rejects_dracut_compat_wrapper(self, tmp_path: Path) -> None:
        wrapper = tmp_path / "update-initramfs"
        wrapper.write_text(
            "#!/bin/sh\n# Taken from initramfs-tools and adapted for dracut\n"
            "dracut --force \"$initramfs\" \"$version\"\n",
            encoding="utf-8",
        )
        hook_fn = tmp_path / "hook-functions"
        hook_fn.write_text("# present\n", encoding="utf-8")
        with (
            patch("edid_wizard._subprocess.find_executable", return_value=str(wrapper)),
            patch.object(UpdateInitramfsBackend, "_HOOK_FUNCTIONS", hook_fn),
        ):
            assert UpdateInitramfsBackend.probe() is False

    def test_probe_rejects_missing_hook_functions(self, tmp_path: Path) -> None:
        wrapper = tmp_path / "update-initramfs"
        wrapper.write_text("#!/bin/sh\nexec mkinitramfs \"$@\"\n", encoding="utf-8")
        missing = tmp_path / "missing-hook-functions"
        with (
            patch("edid_wizard._subprocess.find_executable", return_value=str(wrapper)),
            patch.object(UpdateInitramfsBackend, "_HOOK_FUNCTIONS", missing),
        ):
            assert UpdateInitramfsBackend.probe() is False

    def test_regenerate_invokes_selected_kernel(self, tmp_path: Path) -> None:
        backend = UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))
        assert backend.bind_images((tmp_path / "initrd.img-6.12",))
        with (
            patch.object(images._subproc, "find_executable", side_effect=lambda name: name),
            patch(
                "edid_wizard._initramfs_backends._run",
                return_value=_completed(0),
            ) as mock_run,
        ):
            backend.regenerate()
        assert mock_run.call_args.args[0] == ["update-initramfs", "-u", "-k", "6.12", "-b", str(tmp_path)]

    def test_register_writes_executable_hook(self, tmp_path: Path) -> None:
        backend = UpdateInitramfsBackend(hooks_dir=str(tmp_path))
        path = "/lib/firmware/edid/card1-HDMI-A-1.bin"
        backend.register_firmware_file(path)
        hook = tmp_path / "edid-wizard-card1-HDMI-A-1"
        assert hook.exists()
        content = hook.read_text(encoding="utf-8")
        assert "copy_file firmware /lib/firmware/edid/card1-HDMI-A-1.bin" in content
        assert "hook-functions" in content
        # initramfs-tools requires the hook to be executable.
        assert os.access(hook, os.X_OK)
        if os.name == "posix":
            assert hook.stat().st_mode & 0o111

    def test_unregister_removes_hook(self, tmp_path: Path) -> None:
        backend = UpdateInitramfsBackend(hooks_dir=str(tmp_path))
        path = "/lib/firmware/edid/foo.bin"
        backend.register_firmware_file(path)
        assert (tmp_path / "edid-wizard-foo").exists()
        backend.unregister_firmware_file(path)
        assert not (tmp_path / "edid-wizard-foo").exists()


class TestMkinitcpioBackend:
    def test_probe_present(self) -> None:
        with patch("edid_wizard._subprocess.find_executable", return_value="/usr/bin/mkinitcpio"):
            assert MkinitcpioBackend.probe() is True

    def test_regenerate_invokes_selected_preset(self, tmp_path: Path) -> None:
        backend = MkinitcpioBackend(
            conf_path=str(tmp_path / "conf"), conf_d=str(tmp_path / "conf.d"), presets_dir=str(tmp_path)
        )
        image = tmp_path / "linux.img"
        preset = tmp_path / "linux.preset"
        preset.write_text(f'PRESETS=("default")\ndefault_image="{image.as_posix()}"\n')
        assert backend.bind_images((image,))
        with (
            patch.object(images._subproc, "find_executable", side_effect=lambda name: name),
            patch(
                "edid_wizard._initramfs_backends._run",
                return_value=_completed(0),
            ) as mock_run,
        ):
            backend.regenerate()
        assert mock_run.call_args.args[0] == ["mkinitcpio", "-p", str(preset)]

    def test_register_uses_drop_in_when_dir_exists(self, tmp_path: Path) -> None:
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text("# untouched\n", encoding="utf-8")
        backend = MkinitcpioBackend(conf_d=str(conf_d), conf_path=str(conf_file))
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        drop_in = conf_d / "edid-wizard-x.conf"
        assert drop_in.exists()
        assert "FILES+=(/lib/firmware/edid/x.bin)" in drop_in.read_text(encoding="utf-8")
        # Monolithic conf untouched.
        assert conf_file.read_text(encoding="utf-8") == "# untouched\n"

    def test_register_falls_back_to_marked_block(self, tmp_path: Path) -> None:
        # conf_d does NOT exist → fallback path.
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text("HOOKS=(base udev)\n", encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),
            conf_path=str(conf_file),
        )
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        text = conf_file.read_text(encoding="utf-8")
        assert "# BEGIN edid-wizard managed firmware" in text
        assert "FILES+=(/lib/firmware/edid/x.bin)" in text
        assert "HOOKS=(base udev)" in text  # original preserved

    def test_register_fallback_is_idempotent(self, tmp_path: Path) -> None:
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text("", encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),
            conf_path=str(conf_file),
        )
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        text = conf_file.read_text(encoding="utf-8")
        assert text.count("FILES+=(/lib/firmware/edid/x.bin)") == 1

    def test_unregister_drop_in(self, tmp_path: Path) -> None:
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        backend = MkinitcpioBackend(
            conf_d=str(conf_d),
            conf_path=str(tmp_path / "mkinitcpio.conf"),
        )
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        assert (conf_d / "edid-wizard-x.conf").exists()
        backend.unregister_firmware_file("/lib/firmware/edid/x.bin")
        assert not (conf_d / "edid-wizard-x.conf").exists()

    def test_unregister_fallback_block(self, tmp_path: Path) -> None:
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text("", encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),
            conf_path=str(conf_file),
        )
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        backend.unregister_firmware_file("/lib/firmware/edid/x.bin")
        text = conf_file.read_text(encoding="utf-8")
        assert "/lib/firmware/edid/x.bin" not in text


class TestBoosterBackend:
    def test_probe_present(self) -> None:
        with patch("edid_wizard._subprocess.find_executable", return_value="/usr/bin/booster"):
            assert BoosterBackend.probe() is True

    def test_regenerate_invokes_booster_build(self, tmp_path: Path) -> None:
        image = tmp_path / "booster-linux.img"
        config = tmp_path / "booster.yaml"
        modules = tmp_path / "modules"
        (modules / "6.12").mkdir(parents=True)
        (modules / "6.12" / "pkgbase").write_text("linux\n")
        backend = BoosterBackend(config_path=str(config), modules_dir=str(modules))
        with (
            patch.object(images._subproc, "find_executable", side_effect=lambda name: name),
            patch(
                "edid_wizard._initramfs_backends._run",
                return_value=_completed(0),
            ) as mock_run,
        ):
            with pytest.raises(InitramfsRegenerateError, match="selected output"):
                backend.regenerate()
            mock_run.assert_not_called()
            assert backend.bind_images((image,))
            backend.regenerate()
        assert mock_run.call_args.args[0] == [
            "booster",
            "build",
            "--force",
            "--kernel-version",
            "6.12",
            "--config",
            str(config),
            str(image),
        ]

    def test_register_writes_extra_files_block(self, tmp_path: Path, caplog) -> None:
        # R-S27-BOOSTER-SCHEMA: comma-string scalar shape.
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("# user config\n", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        with caplog.at_level("WARNING", logger="edid_wizard._initramfs_backends"):
            backend.register_firmware_file("/lib/firmware/edid/card1-HDMI-A-1.bin")
        text = cfg.read_text(encoding="utf-8")
        assert "# BEGIN edid-wizard managed firmware" in text
        assert "# END edid-wizard managed firmware" in text
        assert "extra_files: /lib/firmware/edid/card1-HDMI-A-1.bin" in text
        # YAML list-form must be absent.
        assert "  - /lib/firmware/edid/card1-HDMI-A-1.bin" not in text
        assert "# user config" in text
        assert not any("OQ9-unverified" in r.message or "OQ9" in r.message for r in caplog.records)

    def test_register_idempotent(self, tmp_path: Path) -> None:
        # R-S27-BOOSTER-SCHEMA: comma-string scalar shape.
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        text = cfg.read_text(encoding="utf-8")
        # Path appears exactly once on the scalar line.
        assert text.count("/lib/firmware/edid/x.bin") == 1
        assert "extra_files: /lib/firmware/edid/x.bin" in text

    def test_register_supports_multiple_files(self, tmp_path: Path) -> None:
        # R-S27-BOOSTER-SCHEMA: comma-separated scalar, no spaces between commas.
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        backend.register_firmware_file("/lib/firmware/edid/a.bin")
        backend.register_firmware_file("/lib/firmware/edid/b.bin")
        text = cfg.read_text(encoding="utf-8")
        assert "extra_files: /lib/firmware/edid/a.bin,/lib/firmware/edid/b.bin" in text
        # YAML list-form must be absent.
        assert "- /lib/firmware/edid/a.bin" not in text
        assert "- /lib/firmware/edid/b.bin" not in text
        # Only one extra_files: key (the managed one).
        assert text.count("extra_files:") == 1

    def test_unregister_removes_path(self, tmp_path: Path) -> None:
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        backend.unregister_firmware_file("/lib/firmware/edid/x.bin")
        text = cfg.read_text(encoding="utf-8")
        assert "/lib/firmware/edid/x.bin" not in text
        # Block still present (empty), or removed — either is fine for
        # this test. Verify the path itself is gone.

    def test_unregister_when_missing_is_noop(self, tmp_path: Path) -> None:
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("# user config\n", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        # No prior register — unregister should not raise.
        backend.unregister_firmware_file("/lib/firmware/edid/x.bin")
        # User config preserved.
        assert "# user config" in cfg.read_text(encoding="utf-8")

    def test_register_creates_config_when_missing(self, tmp_path: Path) -> None:
        cfg = tmp_path / "nested" / "booster.yaml"
        backend = BoosterBackend(config_path=str(cfg))
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        assert cfg.exists()
        assert "extra_files:" in cfg.read_text(encoding="utf-8")

    def test_unregister_all_emits_no_extra_files_line(self, tmp_path: Path) -> None:
        """R-S27-BOOSTER-SCHEMA: when the managed list becomes empty
        (all paths unregistered), the rendered marker block must NOT
        contain an `extra_files:` line at all — neither a bare key nor
        an empty scalar. Booster's loader rejects a malformed empty
        scalar and an empty list-form would be syntactically wrong
        anyway under the comma-string schema."""
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("network:\n  dhcp: true\n", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        backend.unregister_firmware_file("/lib/firmware/edid/x.bin")
        text = cfg.read_text(encoding="utf-8")
        # Markers may or may not survive — but if the block is
        # present, it must NOT contain an `extra_files:` line.
        begin = "# BEGIN edid-wizard managed firmware"
        end = "# END edid-wizard managed firmware"
        if begin in text and end in text:
            block = text[text.index(begin) : text.index(end) + len(end)]
            assert "extra_files:" not in block
        # User content preserved.
        assert "network:" in text

    def test_extra_files_emits_comma_string_not_yaml_list(self, tmp_path: Path) -> None:
        """R-S27-BOOSTER-SCHEMA regression: pin the LITERAL pre-fix
        YAML list-form shape as a contract-violation. The historical
        bug emitted

            extra_files:
              - /lib/firmware/edid/a.bin
              - /lib/firmware/edid/b.bin

        which fails to bind to booster's `UserConfig.ExtraFiles`
        (declared as Go `string` with `yaml:"extra_files,omitempty"`,
        loaded via `parseCommaList(c.ExtraFiles)`). A YAML sequence
        node leaves the string field empty and the firmware is never
        embedded in the initramfs. The fix emits the canonical
        comma-separated scalar form

            extra_files: /lib/firmware/edid/a.bin,/lib/firmware/edid/b.bin

        Per memory feedback_regression_check_needs_historical_bug_test
        this test pins both the absent (historical) shape and the
        present (canonical) shape with literal regexes.
        """
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        # Single path.
        backend.register_firmware_file("/lib/firmware/edid/a.bin")
        text = cfg.read_text(encoding="utf-8")
        # Historical YAML-list shape MUST be absent.
        assert re.search(r"extra_files:\s*\n\s+-\s+/", text) is None, (
            "regression: extra_files: emitted as YAML sequence — the "
            "pre-R-S27 list-form shape that fails to bind to booster's "
            "UserConfig.ExtraFiles string field"
        )
        # Canonical comma-scalar shape MUST be present.
        assert re.search(r"extra_files: /[^\n,]+(,/[^\n,]+)*", text), (
            "regression: extra_files: not emitted as canonical comma-separated scalar string"
        )
        # Multi-path.
        backend.register_firmware_file("/lib/firmware/edid/b.bin")
        text = cfg.read_text(encoding="utf-8")
        assert re.search(r"extra_files:\s*\n\s+-\s+/", text) is None
        m = re.search(r"extra_files: (/[^\n,]+(?:,/[^\n,]+)+)", text)
        assert m is not None, "multi-path comma-string shape missing"
        # Exactly two paths, no spaces between commas.
        assert m.group(1) == ("/lib/firmware/edid/a.bin,/lib/firmware/edid/b.bin")


@pytest.mark.parametrize("source", [
    "extra_files: /etc/keys/key#1,/etc/keep\n",
    "extra_files: '/etc/keys/key#1,/etc/keep'\n",
    "extra_files: /keep\n  ,/second\n",
    "extra_files: # nested\n  - /keep\n",
    "  extra_files: /keep\n",
    "--- # multiple documents\nextra_files: /keep\n",
    "  # BEGIN edid-wizard managed firmware\ncompression: zstd\n  # END edid-wizard managed firmware\n",
    "# BEGIN edid-wizard managed firmware\n# Original scalar invalid\n# END edid-wizard managed firmware\n",
    "# BEGIN edid-wizard managed firmware\n"
    "extra_files: /lib/firmware/edid/x.bin,\n# END edid-wizard managed firmware\n",
], ids=("hash", "quoted-hash", "multiline", "nested", "indented", "document", "markers", "saved", "entries"))
def test_booster_never_truncates_an_unsupported_scalar(tmp_path: Path, source: str) -> None:
    config = tmp_path / "booster.yaml"
    config.write_bytes(source.encode())
    builder = BoosterBackend(config_path=str(config))
    target = "/lib/firmware/edid/x.bin"
    assert not builder.is_firmware_file_registered(target)
    for change in (builder.register_firmware_file, builder.unregister_firmware_file):
        with pytest.raises(InitramfsRegenerateError):
            change(target)
        assert config.read_bytes() == source.encode()


@pytest.mark.parametrize("quote", ["", "'", '"'])
def test_booster_keeps_original_line_and_comment_on_removal(tmp_path: Path, quote: str) -> None:
    original = (
        "# See # BEGIN edid-wizard managed firmware below\r\n"
        f"extra_files: {quote}/keep,fsck{quote} # END edid-wizard managed firmware\r\n"
        "compression: zstd"
    ).encode()
    config = tmp_path / "booster.yaml"
    config.write_bytes(original)
    builder = BoosterBackend(config_path=str(config))
    target = "/lib/firmware/edid/card0-DP-1.bin"
    builder.register_firmware_file(target)
    assert f"extra_files: /keep,fsck,{target}" in config.read_text().splitlines()
    assert builder.is_firmware_file_registered(target)
    builder.unregister_firmware_file(target)
    assert config.read_bytes() == original


class TestSafeFirmwarePathValidator:
    """B4-M defense-in-depth: backends must reject paths with shell/YAML
    metachars before baking them into rendered config files. Latent: no
    current caller can produce a malicious path (validate_connector +
    _guarded_join constrain the chain), but the backends must not trust
    the upstream invariant.
    """

    _CANONICAL = "/lib/firmware/edid/card1-HDMI-A-1.bin"

    def test_validator_accepts_canonical_path(self) -> None:
        # Must not raise.
        _assert_safe_firmware_path(self._CANONICAL)

    @pytest.mark.parametrize(
        "metachar",
        [";", '"', ")", "(", " ", "\n", "$", "`"],
    )
    def test_validator_rejects_shell_metachar(self, metachar: str) -> None:
        malicious = f"/lib/firmware/edid/x{metachar}.bin"
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            _assert_safe_firmware_path(malicious)

    def test_validator_rejects_traversal(self) -> None:
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            _assert_safe_firmware_path("/lib/firmware/edid/../etc/x.bin")

    def test_validator_rejects_wrong_prefix(self) -> None:
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            _assert_safe_firmware_path("/etc/passwd")

    def test_validator_rejects_wrong_extension(self) -> None:
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            _assert_safe_firmware_path("/lib/firmware/edid/x.txt")

    def test_validator_rejects_non_str(self) -> None:
        with pytest.raises(ValueError, match="must be str"):
            _assert_safe_firmware_path(b"/lib/firmware/edid/x.bin")  # type: ignore[arg-type]

    def test_validator_rejects_empty(self) -> None:
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            _assert_safe_firmware_path("")

    # Shell-injection payload exercised against every backend's register
    # + unregister surface. Each call must raise BEFORE any filesystem
    # write occurs.
    _MALICIOUS = "/lib/firmware/edid/x; rm -rf /.bin"

    def test_dracut_register_rejects_malicious(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path))
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            backend.register_firmware_file(self._MALICIOUS)
        # No file leaked into the conf.d.
        assert list(tmp_path.iterdir()) == []

    def test_dracut_unregister_rejects_malicious(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path))
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            backend.unregister_firmware_file(self._MALICIOUS)

    def test_update_initramfs_register_rejects_malicious(self, tmp_path: Path) -> None:
        backend = UpdateInitramfsBackend(hooks_dir=str(tmp_path))
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            backend.register_firmware_file(self._MALICIOUS)
        assert list(tmp_path.iterdir()) == []

    def test_update_initramfs_unregister_rejects_malicious(self, tmp_path: Path) -> None:
        backend = UpdateInitramfsBackend(hooks_dir=str(tmp_path))
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            backend.unregister_firmware_file(self._MALICIOUS)

    def test_mkinitcpio_register_rejects_malicious(self, tmp_path: Path) -> None:
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text("# untouched\n", encoding="utf-8")
        backend = MkinitcpioBackend(conf_d=str(conf_d), conf_path=str(conf_file))
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            backend.register_firmware_file(self._MALICIOUS)
        # Drop-in dir untouched; monolithic conf untouched.
        assert list(conf_d.iterdir()) == []
        assert conf_file.read_text(encoding="utf-8") == "# untouched\n"

    def test_mkinitcpio_unregister_rejects_malicious(self, tmp_path: Path) -> None:
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        backend = MkinitcpioBackend(
            conf_d=str(conf_d),
            conf_path=str(tmp_path / "mkinitcpio.conf"),
        )
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            backend.unregister_firmware_file(self._MALICIOUS)

    def test_booster_register_rejects_malicious(self, tmp_path: Path) -> None:
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("# user config\n", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            backend.register_firmware_file(self._MALICIOUS)
        # User config untouched.
        assert cfg.read_text(encoding="utf-8") == "# user config\n"

    def test_booster_unregister_rejects_malicious(self, tmp_path: Path) -> None:
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("# user config\n", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        with pytest.raises(ValueError, match="Unsafe firmware path"):
            backend.unregister_firmware_file(self._MALICIOUS)

    def test_canonical_path_still_works_at_each_backend(self, tmp_path: Path) -> None:
        """Regression: the validator does not break the canonical happy path."""
        # Dracut
        d_dir = tmp_path / "dracut.conf.d"
        DracutBackend(conf_d=str(d_dir)).register_firmware_file(self._CANONICAL)
        assert (d_dir / "edid-wizard-card1-HDMI-A-1.conf").exists()
        # UpdateInitramfs
        u_dir = tmp_path / "hooks"
        UpdateInitramfsBackend(hooks_dir=str(u_dir)).register_firmware_file(self._CANONICAL)
        assert (u_dir / "edid-wizard-card1-HDMI-A-1").exists()
        # Mkinitcpio (drop-in path)
        m_dir = tmp_path / "mkconf.d"
        m_dir.mkdir()
        m_conf = tmp_path / "mkinitcpio.conf"
        m_conf.write_text("", encoding="utf-8")
        MkinitcpioBackend(conf_d=str(m_dir), conf_path=str(m_conf)).register_firmware_file(self._CANONICAL)
        assert (m_dir / "edid-wizard-card1-HDMI-A-1.conf").exists()
        # Booster
        b_cfg = tmp_path / "booster.yaml"
        BoosterBackend(config_path=str(b_cfg)).register_firmware_file(self._CANONICAL)
        assert "card1-HDMI-A-1.bin" in b_cfg.read_text(encoding="utf-8")


class TestAuditMinorRegressions:
    """R-S22 audit-fix MINOR sweep: regression tests for B2-M1, B2-M2,
    and B2-m4 against the W9a initramfs backends. Each test exercises
    a specific failure mode the audit identified.
    """

    def test_booster_unregister_does_not_create_config_when_absent(self, tmp_path: Path) -> None:
        """B2-M1: on a system without /etc/booster.yaml, calling
        unregister_firmware_file must be a true no-op — it must NOT
        synthesise a fresh booster.yaml with an empty marked block."""
        cfg = tmp_path / "booster.yaml"
        assert not cfg.exists()
        backend = BoosterBackend(config_path=str(cfg))
        backend.unregister_firmware_file("/lib/firmware/edid/x.bin")
        # The file must not have been created.
        assert not cfg.exists()
        # And nothing else in the directory either.
        assert list(tmp_path.iterdir()) == []

    def test_mkinitcpio_unregister_fallback_pristine_conf_no_block(self, tmp_path: Path) -> None:
        """B2-M2: in the fallback branch (no conf.d drop-in dir),
        calling unregister against a pristine mkinitcpio.conf with
        no prior managed block must NOT inject an empty marked
        block into the user's config."""
        conf_file = tmp_path / "mkinitcpio.conf"
        original = "HOOKS=(base udev autodetect modconf block filesystems)\n"
        conf_file.write_text(original, encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),
            conf_path=str(conf_file),
        )
        backend.unregister_firmware_file("/lib/firmware/edid/x.bin")
        text = conf_file.read_text(encoding="utf-8")
        # Original content untouched verbatim.
        assert text == original
        # Specifically: no marker injected.
        assert "BEGIN edid-wizard" not in text
        assert "END edid-wizard" not in text

    def test_booster_extract_managed_ignores_bare_items_without_key(self, tmp_path: Path) -> None:
        """B2-m4: `- foo` lines inside the marker but with NO
        preceding `extra_files:` key must NOT be extracted as managed
        paths. Under R-S27-BOOSTER-SCHEMA the canonical scalar form is
        `extra_files: <comma-string>` so list-form items are never
        claimed regardless of whether a key precedes them.
        """
        cfg = tmp_path / "booster.yaml"
        cfg.write_text(
            "# BEGIN edid-wizard managed firmware\n"
            "  - /lib/firmware/edid/orphan-a.bin\n"
            "  - /lib/firmware/edid/orphan-b.bin\n"
            "# END edid-wizard managed firmware\n",
            encoding="utf-8",
        )
        backend = BoosterBackend(config_path=str(cfg))
        extracted = backend._extract_managed(cfg.read_text(encoding="utf-8"))
        assert extracted == []

        # Canonical comma-string scalar (R-S27-BOOSTER-SCHEMA) is harvested.
        cfg.write_text(
            "# BEGIN edid-wizard managed firmware\n"
            "extra_files: /lib/firmware/edid/real.bin\n"
            "# END edid-wizard managed firmware\n",
            encoding="utf-8",
        )
        assert backend._extract_managed(cfg.read_text(encoding="utf-8")) == ["/lib/firmware/edid/real.bin"]


class TestMkinitcpioRewriteBlockTerminator:
    """R-S25-NARROW-DISC B.2: MkinitcpioBackend._rewrite_block must
    refuse to rewrite a /etc/mkinitcpio.conf with unpaired BEGIN/END
    markers. The legacy state machine flipped `in_block=True` on BEGIN
    and only cleared it on END — a missing END meant every line from
    BEGIN through EOF was silently dropped, producing an unbootable
    initramfs on the next `mkinitcpio -P`.

    Pins the LITERAL audit minimal_repro_sketch per memory feedback
    `feedback_regression_check_needs_historical_bug_test`.
    """

    # Literal repro from audit (MODULES + BEGIN + FILES + HOOKS +
    # COMPRESSION, END marker absent). Reproduces the silent-drop of
    # HOOKS= and COMPRESSION= that would brick the next initramfs.
    _AUDIT_REPRO_TEXT = (
        "MODULES=(vfio_pci)\n"
        "# BEGIN edid-wizard managed firmware\n"
        "FILES+=(/lib/firmware/edid/card0-HDMI-A-1.bin)\n"
        "HOOKS=(base udev autodetect modconf block filesystems fsck)\n"
        'COMPRESSION="zstd"\n'
    )

    def test_register_refuses_unpaired_begin(self, tmp_path: Path) -> None:
        """The literal audit input: BEGIN present, END absent. The fix
        is to raise InitramfsRegenerateError rather than rewrite — bias
        toward refusing to touch a malformed conf."""
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text(self._AUDIT_REPRO_TEXT, encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),  # force fallback path
            conf_path=str(conf_file),
        )
        with pytest.raises(InitramfsRegenerateError) as ei:
            backend.register_firmware_file("/lib/firmware/edid/card1-DP-1.bin")
        msg = str(ei.value)
        # Must name the file and surface the marker imbalance.
        assert "malformed managed block" in msg
        assert "BEGIN" in msg and "END" in msg
        # CRITICALLY: the file must NOT have been rewritten — the
        # user's HOOKS= and COMPRESSION= lines must be preserved
        # verbatim. This is the data-loss envelope the audit named.
        text = conf_file.read_text(encoding="utf-8")
        assert text == self._AUDIT_REPRO_TEXT
        assert "HOOKS=(base udev autodetect modconf block filesystems fsck)" in text
        assert 'COMPRESSION="zstd"' in text

    def test_unregister_refuses_unpaired_begin(self, tmp_path: Path) -> None:
        """Same protection on the unregister path — a stale or
        corrupted conf must not be silently mangled."""
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text(self._AUDIT_REPRO_TEXT, encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),
            conf_path=str(conf_file),
        )
        with pytest.raises(InitramfsRegenerateError) as ei:
            backend.unregister_firmware_file("/lib/firmware/edid/card0-HDMI-A-1.bin")
        assert "malformed managed block" in str(ei.value)
        # File untouched.
        assert conf_file.read_text(encoding="utf-8") == self._AUDIT_REPRO_TEXT

    def test_register_refuses_unpaired_end(self, tmp_path: Path) -> None:
        """Mirror case: END present, BEGIN absent. Same refusal."""
        text = 'HOOKS=(base udev)\n# END edid-wizard managed firmware\nCOMPRESSION="zstd"\n'
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text(text, encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),
            conf_path=str(conf_file),
        )
        with pytest.raises(InitramfsRegenerateError):
            backend.register_firmware_file("/lib/firmware/edid/card1-DP-1.bin")
        assert conf_file.read_text(encoding="utf-8") == text

    def test_register_refuses_duplicate_begin(self, tmp_path: Path) -> None:
        """Nested/duplicated BEGIN markers are also refused — the
        rewrite logic does not model nested blocks."""
        text = (
            "HOOKS=(base udev)\n"
            "# BEGIN edid-wizard managed firmware\n"
            "FILES+=(/lib/firmware/edid/a.bin)\n"
            "# BEGIN edid-wizard managed firmware\n"
            "FILES+=(/lib/firmware/edid/b.bin)\n"
            "# END edid-wizard managed firmware\n"
            "# END edid-wizard managed firmware\n"
        )
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text(text, encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),
            conf_path=str(conf_file),
        )
        with pytest.raises(InitramfsRegenerateError) as ei:
            backend.register_firmware_file("/lib/firmware/edid/card1-DP-1.bin")
        assert "malformed managed block" in str(ei.value)
        assert conf_file.read_text(encoding="utf-8") == text

    def test_register_refuses_end_before_begin(self, tmp_path: Path) -> None:
        """END preceding BEGIN is treated as malformed."""
        text = "# END edid-wizard managed firmware\nHOOKS=(base udev)\n# BEGIN edid-wizard managed firmware\n"
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text(text, encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),
            conf_path=str(conf_file),
        )
        with pytest.raises(InitramfsRegenerateError):
            backend.register_firmware_file("/lib/firmware/edid/card1-DP-1.bin")
        assert conf_file.read_text(encoding="utf-8") == text

    def test_register_happy_path_still_works(self, tmp_path: Path) -> None:
        """Regression sanity: a properly paired block (or no block at
        all) must still register as before."""
        conf_file = tmp_path / "mkinitcpio.conf"
        conf_file.write_text(
            "HOOKS=(base udev)\n",
            encoding="utf-8",
        )
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing"),
            conf_path=str(conf_file),
        )
        # First registration adds a fresh paired block.
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        text = conf_file.read_text(encoding="utf-8")
        assert "# BEGIN edid-wizard managed firmware" in text
        assert "# END edid-wizard managed firmware" in text
        assert "FILES+=(/lib/firmware/edid/x.bin)" in text
        # Second registration adds another path — markers stay paired.
        backend.register_firmware_file("/lib/firmware/edid/y.bin")
        text = conf_file.read_text(encoding="utf-8")
        assert text.count("# BEGIN edid-wizard managed firmware") == 1
        assert text.count("# END edid-wizard managed firmware") == 1


class TestBoosterRewriteBlockTerminator:
    """R-S25-NARROW-DISC B.3: BoosterBackend._rewrite_block must refuse
    to rewrite a /etc/booster.yaml with unpaired BEGIN/END markers.
    Mirror of B.2 in the booster YAML world — silent tail-drop here
    would leave a syntactically-valid but semantically-empty config and
    the next `booster build` would silently regress the user's boot
    config (no compression, no modules_force_load, no network).

    Pins the LITERAL audit minimal_repro_sketch.
    """

    # Literal repro from audit (network + modules + BEGIN + extra_files
    # + compression, END marker absent).
    _AUDIT_REPRO_TEXT = (
        "network:\n"
        "  dhcp: true\n"
        "modules_force_load:\n"
        "  - i915\n"
        "# BEGIN edid-wizard managed firmware\n"
        "extra_files:\n"
        "  - /lib/firmware/edid/card0-HDMI-A-1.bin\n"
        "compression: zstd\n"
        "compression_level: 3\n"
    )

    def test_register_refuses_unpaired_begin(self, tmp_path: Path) -> None:
        """Literal audit input: BEGIN present, END absent. Refuse the
        rewrite so `compression: zstd` and `compression_level: 3` are
        not silently dropped from the YAML tail."""
        cfg = tmp_path / "booster.yaml"
        cfg.write_text(self._AUDIT_REPRO_TEXT, encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        with pytest.raises(InitramfsRegenerateError) as ei:
            backend.register_firmware_file("/lib/firmware/edid/card1-DP-1.bin")
        msg = str(ei.value)
        assert "malformed managed block" in msg
        assert "BEGIN" in msg and "END" in msg
        # CRITICALLY: file untouched — the compression keys survive.
        text = cfg.read_text(encoding="utf-8")
        assert text == self._AUDIT_REPRO_TEXT
        assert "compression: zstd" in text
        assert "compression_level: 3" in text
        assert "modules_force_load:" in text

    def test_unregister_refuses_unpaired_begin(self, tmp_path: Path) -> None:
        cfg = tmp_path / "booster.yaml"
        cfg.write_text(self._AUDIT_REPRO_TEXT, encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        with pytest.raises(InitramfsRegenerateError):
            backend.unregister_firmware_file("/lib/firmware/edid/card0-HDMI-A-1.bin")
        assert cfg.read_text(encoding="utf-8") == self._AUDIT_REPRO_TEXT

    def test_register_refuses_duplicate_begin(self, tmp_path: Path) -> None:
        text = (
            "network:\n"
            "  dhcp: true\n"
            "# BEGIN edid-wizard managed firmware\n"
            "# BEGIN edid-wizard managed firmware\n"
            "extra_files:\n"
            "  - /lib/firmware/edid/a.bin\n"
            "# END edid-wizard managed firmware\n"
            "# END edid-wizard managed firmware\n"
        )
        cfg = tmp_path / "booster.yaml"
        cfg.write_text(text, encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        with pytest.raises(InitramfsRegenerateError):
            backend.register_firmware_file("/lib/firmware/edid/card1-DP-1.bin")
        assert cfg.read_text(encoding="utf-8") == text

    def test_register_happy_path_still_works(self, tmp_path: Path) -> None:
        """Regression sanity: paired blocks still round-trip correctly
        (R-S27-BOOSTER-SCHEMA: comma-string scalar form)."""
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("network:\n  dhcp: true\n", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        backend.register_firmware_file("/lib/firmware/edid/x.bin")
        text = cfg.read_text(encoding="utf-8")
        assert "# BEGIN edid-wizard managed firmware" in text
        assert "# END edid-wizard managed firmware" in text
        assert "extra_files: /lib/firmware/edid/x.bin" in text
        assert "network:" in text


# NOTE: TestBoosterExtractManagedNarrowCondition (R-S25-NARROW-DISC B.4
# saw_extra_files-latch tests) deleted under R-S27-BOOSTER-SCHEMA. The
# legacy state-machine with the `saw_extra_files` latch is gone; the
# canonical comma-string scalar form (`extra_files: /a,/b`) cannot latch
# the same bug class — there is no separate "key seen" state for a
# prefix-matched `extra_files_disabled:` to falsely trigger. See the
# new test_extra_files_emits_comma_string_not_yaml_list regression
# below for the positive contract pin.


class _IncompleteGenerator(images._FileHookBackend):
    """Satisfies the public protocol but supplies neither an image matcher nor a hook."""

    @classmethod
    def probe(cls) -> bool:
        return True

    def regenerate(self) -> None:
        pytest.fail("An incomplete generator must never run")


class TestProtocolConformance:
    def test_incomplete_candidate_cannot_authorize_an_earlier_match(self, tmp_path: Path) -> None:
        kernel = tmp_path / "vmlinuz-6.12"
        image = tmp_path / "initramfs-6.12.img"
        kernel.write_bytes(b"kernel")
        image.write_bytes(b"original")
        loader = Mock(spec=BootloaderBackend)
        loader.boot_targets.return_value = (BootTarget(kernel, image, ()),)
        known = DracutBackend(conf_d=str(tmp_path / "conf"))
        incomplete = _IncompleteGenerator()
        assert isinstance(incomplete, InitramfsBackend)
        with pytest.raises(NotImplementedError):
            images.select_image_backend(loader, [known, incomplete])
        for candidate in (known, incomplete):
            with pytest.raises(NoSupportedInitramfsError, match="Select the image builder"):
                images.require_matching_loader(loader, candidate)
        assert image.read_bytes() == b"original"

    @pytest.mark.parametrize("method", [
        "is_firmware_file_registered", "register_firmware_file", "unregister_firmware_file",
    ])
    def test_missing_hook_neither_claims_registration_nor_starts_a_write(self, method: str) -> None:
        generator = _IncompleteGenerator()
        with patch.object(generator, "_changes") as changes, pytest.raises(NotImplementedError):
            getattr(generator, method)(_FW_PATH)
        changes.assert_not_called()

    def test_unbound_builder_has_no_firmware_verdict_or_permission_to_install(self, tmp_path: Path) -> None:
        generator = DracutBackend(conf_d=str(tmp_path))
        assert generator.verify_firmware_file(_FW_PATH) is None
        with pytest.raises(InitramfsRegenerateError, match="Select and verify"), generator.transaction(_FW_PATH):
            pytest.fail("An unbound generator must not begin an installation")

    @pytest.mark.parametrize(
        "backend_cls",
        [DracutBackend, UpdateInitramfsBackend, MkinitcpioBackend, BoosterBackend],
    )
    def test_each_backend_satisfies_protocol(self, backend_cls: type, tmp_path: Path) -> None:
        if backend_cls is DracutBackend:
            instance = backend_cls(conf_d=str(tmp_path))
        elif backend_cls is UpdateInitramfsBackend:
            instance = backend_cls(hooks_dir=str(tmp_path))
        elif backend_cls is MkinitcpioBackend:
            instance = backend_cls(
                conf_d=str(tmp_path / "conf.d"),
                conf_path=str(tmp_path / "mkinitcpio.conf"),
            )
        else:
            instance = backend_cls()
        assert isinstance(instance, InitramfsBackend)


# ---------------------------------------------------------------------------
# R-S25-2: is_firmware_file_registered — per-backend storage probe.
# Each backend's probe is shaped by the schema register_firmware_file
# writes; tests pin both the registered and not-registered cases.
# ---------------------------------------------------------------------------


_FW_PATH = "/lib/firmware/edid/card0-HDMI-A-1.bin"


@pytest.mark.parametrize("problem", ["missing-parent", "missing-init", "directory-link", "parent-component"])
def test_unusable_initramfs_cannot_verify_firmware_or_prove_absence(tmp_path: Path, problem: str) -> None:
    from tests.persist_lab import DISPLAY
    from tests.test_boot_transactions import FILE, _archive, _parents, _record

    output = tmp_path / "initramfs-6.img"
    output.write_bytes(_archive(DISPLAY, merged=False))
    backend = DracutBackend(conf_d=str(tmp_path / "dracut"))
    assert backend.bind_images((output,))
    name = FILE.lstrip("/")
    init = _record("init", b"valid", mode=0o100755)
    parents = _parents(name)
    if problem == "missing-parent":
        parents = _record("lib", b"", mode=0o040755) + _record("lib/firmware/edid", b"", mode=0o040755)
    elif problem == "missing-init":
        init = b""
    elif problem == "directory-link":
        name = "usr/" + name
        parents = _parents(name) + _parents("lib/firmware/edid")
        parents += _record("lib/firmware/edid", b"../../usr/lib/firmware/edid", mode=0o120777)
    else:
        name = name.replace("/edid/", "/edid/../edid/")
    damaged = init + parents + _record(name, DISPLAY) + _record("TRAILER!!!", b"")

    with patch.object(Path, "read_bytes", return_value=DISPLAY):
        assert backend.verify_firmware_file(FILE) is True
        assert backend.verify_firmware_file(_FW_PATH) is False
        output.write_bytes(damaged)
        assert backend.verify_firmware_file(FILE) is None
        assert backend.verify_firmware_file(_FW_PATH) is None


def test_dracut_rechecks_registration_before_rebuilding_image(tmp_path: Path) -> None:
    from edid_wizard.persist import firmware
    from tests.persist_lab import DISPLAY
    from tests.test_boot_transactions import DP, FILE, PREFIX, _archive, _backend

    loader, entry = _backend(tmp_path, f"linux /vmlinuz-6\ninitrd /initramfs-6.img\noptions ro {DP}\n")
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    output = tmp_path / "initramfs-6.img"
    output.write_bytes(_archive(DISPLAY))
    dracut = DracutBackend(conf_d=str(tmp_path / "dracut"))
    builder = images.select_image_backend(loader, [dracut])
    loader.install_recovery_entry(PREFIX)
    builder.register_firmware_file(FILE)
    target = firmware.FirmwareTarget(loader, builder, DP, FILE)
    before = entry.read_bytes(), output.read_bytes()
    hook, _ = dracut._hook(FILE)
    external = b"# managed separately\n"
    inspect = builder.is_firmware_file_registered

    def replace_after_read(path: str) -> bool:
        found = inspect(path)
        if path == FILE and found:
            hook.write_bytes(external)
        return found

    with (
        patch.object(builder, "is_firmware_file_registered", side_effect=replace_after_read),
        patch.object(images, "_run") as build,
        pytest.raises(InitramfsRegenerateError, match="registration changed before building") as exc,
        target.transaction(),
    ):
        target.install()
    assert FILE in str(exc.value)
    build.assert_not_called()
    assert hook.read_bytes() == external and not builder.is_firmware_file_registered(FILE)
    assert (entry.read_bytes(), output.read_bytes()) == before


class TestDracutIsFirmwareFileRegistered:
    def test_foreign_hook_is_neither_recognized_nor_overwritten(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path))
        hook = tmp_path / "edid-wizard-card0-HDMI-A-1.conf"
        original = b"# independently managed\n"
        hook.write_bytes(original)
        with pytest.raises(InitramfsRegenerateError, match="Refusing to overwrite"):
            backend.register_firmware_file(_FW_PATH)
        assert hook.read_bytes() == original
        hook.write_bytes(b"\xff")
        assert backend.is_firmware_file_registered(_FW_PATH) is False
        assert hook.read_bytes() == b"\xff"

    def test_returns_true_when_install_items_drop_in_present(
        self,
        tmp_path: Path,
    ) -> None:
        backend = DracutBackend(conf_d=str(tmp_path))
        backend.register_firmware_file(_FW_PATH)
        assert backend.is_firmware_file_registered(_FW_PATH) is True

    def test_returns_false_when_no_drop_in(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path))
        assert backend.is_firmware_file_registered(_FW_PATH) is False

    def test_returns_false_when_drop_in_lists_different_path(
        self,
        tmp_path: Path,
    ) -> None:
        backend = DracutBackend(conf_d=str(tmp_path))
        other = "/lib/firmware/edid/card1-DP-1.bin"
        backend.register_firmware_file(other)
        assert backend.is_firmware_file_registered(_FW_PATH) is False

    def test_returns_false_when_conf_d_missing(self, tmp_path: Path) -> None:
        backend = DracutBackend(conf_d=str(tmp_path / "missing"))
        assert backend.is_firmware_file_registered(_FW_PATH) is False


class TestUpdateInitramfsIsFirmwareFileRegistered:
    def test_returns_true_when_hook_invokes_copy_file_firmware(
        self,
        tmp_path: Path,
    ) -> None:
        backend = UpdateInitramfsBackend(hooks_dir=str(tmp_path))
        backend.register_firmware_file(_FW_PATH)
        assert backend.is_firmware_file_registered(_FW_PATH) is True

    def test_returns_false_when_no_hook(self, tmp_path: Path) -> None:
        backend = UpdateInitramfsBackend(hooks_dir=str(tmp_path))
        assert backend.is_firmware_file_registered(_FW_PATH) is False

    def test_returns_false_when_hook_for_different_path(
        self,
        tmp_path: Path,
    ) -> None:
        backend = UpdateInitramfsBackend(hooks_dir=str(tmp_path))
        backend.register_firmware_file("/lib/firmware/edid/card1-DP-1.bin")
        assert backend.is_firmware_file_registered(_FW_PATH) is False


class TestMkinitcpioIsFirmwareFileRegistered:
    def test_drop_in_present_returns_true(self, tmp_path: Path) -> None:
        """Drop-in schema (preferred): `FILES+=(<path>)` lives in a
        per-slug .conf under /etc/mkinitcpio.conf.d/."""
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        conf = tmp_path / "mkinitcpio.conf"
        conf.write_text("HOOKS=(base udev)\n", encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(conf_d),
            conf_path=str(conf),
        )
        backend.register_firmware_file(_FW_PATH)
        assert backend.is_firmware_file_registered(_FW_PATH) is True

    def test_drop_in_absent_returns_false(self, tmp_path: Path) -> None:
        conf_d = tmp_path / "conf.d"
        conf_d.mkdir()
        conf = tmp_path / "mkinitcpio.conf"
        conf.write_text("HOOKS=(base udev)\n", encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(conf_d),
            conf_path=str(conf),
        )
        assert backend.is_firmware_file_registered(_FW_PATH) is False

    def test_fallback_managed_block_present_returns_true(
        self,
        tmp_path: Path,
    ) -> None:
        """Fallback schema (older mkinitcpio without drop-in support):
        managed block in /etc/mkinitcpio.conf."""
        conf = tmp_path / "mkinitcpio.conf"
        conf.write_text("HOOKS=(base udev)\n", encoding="utf-8")
        # No conf_d → forces fallback path.
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing_conf_d"),
            conf_path=str(conf),
        )
        backend.register_firmware_file(_FW_PATH)
        assert backend.is_firmware_file_registered(_FW_PATH) is True

    def test_fallback_managed_block_other_path_returns_false(
        self,
        tmp_path: Path,
    ) -> None:
        conf = tmp_path / "mkinitcpio.conf"
        conf.write_text("HOOKS=(base udev)\n", encoding="utf-8")
        backend = MkinitcpioBackend(
            conf_d=str(tmp_path / "missing_conf_d"),
            conf_path=str(conf),
        )
        backend.register_firmware_file("/lib/firmware/edid/card1-DP-1.bin")
        assert backend.is_firmware_file_registered(_FW_PATH) is False


class TestBoosterIsFirmwareFileRegistered:
    """Schema pin: the BoosterBackend probe uses the `extra_files:`
    field — same field `register_firmware_file` writes. Tests round-trip
    register → is_registered to lock the schema."""

    def test_registered_path_returns_true(self, tmp_path: Path) -> None:
        cfg = tmp_path / "booster.yaml"
        backend = BoosterBackend(config_path=str(cfg))
        backend.register_firmware_file(_FW_PATH)
        assert backend.is_firmware_file_registered(_FW_PATH) is True

    def test_unregistered_returns_false(self, tmp_path: Path) -> None:
        cfg = tmp_path / "booster.yaml"
        cfg.write_text("# empty booster yaml\n", encoding="utf-8")
        backend = BoosterBackend(config_path=str(cfg))
        assert backend.is_firmware_file_registered(_FW_PATH) is False

    def test_other_path_registered_returns_false(self, tmp_path: Path) -> None:
        cfg = tmp_path / "booster.yaml"
        backend = BoosterBackend(config_path=str(cfg))
        backend.register_firmware_file("/lib/firmware/edid/card1-DP-1.bin")
        assert backend.is_firmware_file_registered(_FW_PATH) is False

    def test_missing_config_file_returns_false(self, tmp_path: Path) -> None:
        backend = BoosterBackend(config_path=str(tmp_path / "missing.yaml"))
        assert backend.is_firmware_file_registered(_FW_PATH) is False

    def test_managed_block_schema_uses_extra_files_key(
        self,
        tmp_path: Path,
    ) -> None:
        """Schema pin (R-S27-BOOSTER-SCHEMA): a hand-rolled booster.yaml
        with our marker block + the canonical `extra_files: <comma-string>`
        scalar also resolves True. Locks the field name so a future
        refactor to `hardware_firmware:` or any other key would be
        caught."""
        cfg = tmp_path / "booster.yaml"
        cfg.write_text(
            f"# BEGIN edid-wizard managed firmware\nextra_files: {_FW_PATH}\n# END edid-wizard managed firmware\n",
            encoding="utf-8",
        )
        backend = BoosterBackend(config_path=str(cfg))
        assert backend.is_firmware_file_registered(_FW_PATH) is True

class TestE4InitramfsFixes:
    def test_e4_6_sbin_resolution_in_probe_and_regenerate(self, tmp_path: Path) -> None:
        image = tmp_path / "initrd.img-6.8.0-45-generic"
        fake_sbin = tmp_path / "sbin" / "update-initramfs"
        fake_sbin.parent.mkdir(parents=True, exist_ok=True)
        fake_sbin.write_text("#!/bin/sh\nexec mkinitramfs \"$@\"\n", encoding="utf-8")
        hook_fn = tmp_path / "hook-functions"
        hook_fn.write_text("# initramfs-tools hook-functions\n", encoding="utf-8")
        backend = UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))
        assert backend.bind_images((image,))
        with (
            patch.object(images._subproc, "find_executable", return_value=str(fake_sbin)),
            patch.object(UpdateInitramfsBackend, "_HOOK_FUNCTIONS", hook_fn),
        ):
            assert UpdateInitramfsBackend.probe() is True
            with patch.object(images, "_run", return_value=_completed(0)) as mock_run:
                backend.regenerate()
        assert mock_run.call_args.args[0][0] == str(fake_sbin)

    def test_e4_16_dracut_opensuse_debian_and_pop_os_update_initramfs(self, tmp_path: Path) -> None:
        # openSUSE and Debian/Ubuntu dracut image names.
        dracut = DracutBackend(conf_d=str(tmp_path / "dracut.conf.d"))
        suse_img = tmp_path / "initrd-6.11.0-1-default"
        deb_img = tmp_path / "initrd.img-6.8.0-45-generic"
        assert dracut.bind_images((suse_img,))
        assert dracut.target_kernel_releases() == ("6.11.0-1-default",)
        assert dracut.bind_images((deb_img,))
        assert dracut.target_kernel_releases() == ("6.8.0-45-generic",)

        # Pop!_OS unversioned /EFI/Pop_OS-<uuid>/initrd.img paired with kernel HdrS header.
        pop_dir = tmp_path / "EFI" / "Pop_OS-1234"
        pop_dir.mkdir(parents=True)
        pop_kernel = pop_dir / "vmlinuz.efi"
        buf = bytearray(0x600)
        buf[0x1F1] = 2
        buf[0x202:0x206] = b"HdrS"
        buf[0x20E:0x210] = (0x100).to_bytes(2, "little")
        ver = b"6.9.3-76060903-generic (pop@build)\x00"
        buf[0x300 : 0x300 + len(ver)] = ver
        pop_kernel.write_bytes(bytes(buf))
        pop_initrd = pop_dir / "initrd.img"
        pop_initrd.write_bytes(b"initrd")
        loader = Mock(spec=BootloaderBackend)
        loader.boot_targets.return_value = (BootTarget(pop_kernel, pop_initrd, ()),)
        update = UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))
        selected = images.select_image_backend(loader, [dracut, update])
        assert selected is update
        assert selected.target_kernel_releases() == ("6.9.3-76060903-generic",)

    def test_e4_21_specific_errors_for_mkinitcpio_booster_and_selection(self, tmp_path: Path) -> None:
        image = tmp_path / "linux.img"
        preset = tmp_path / "linux.preset"
        preset.write_text(
            f'PRESETS=("default")\ndefault_image="{image.as_posix()}"\ndefault_uki="/efi/linux.efi"\n',
            encoding="utf-8",
        )
        mk = MkinitcpioBackend(
            conf_path=str(tmp_path / "mk.conf"),
            conf_d=str(tmp_path / "mk.conf.d"),
            presets_dir=str(tmp_path),
        )
        with pytest.raises(InitramfsRegenerateError, match="default_uki"):
            mk.bind_images((image,))

        booster_cfg = tmp_path / "booster.yaml"
        booster_cfg.write_text("extra_files:\n  - /etc/foo\n", encoding="utf-8")
        booster = BoosterBackend(config_path=str(booster_cfg))
        with pytest.raises(InitramfsRegenerateError, match="extra_files: /path/a,/path/b"):
            booster.register_firmware_file(_FW_PATH)

        missing = tmp_path / "missing-initrd.img"
        loader = Mock(spec=BootloaderBackend)
        loader.boot_targets.return_value = (BootTarget(tmp_path / "vmlinuz", missing, ()),)
        with pytest.raises(NoSupportedInitramfsError, match="missing-initrd.img"):
            images.select_image_backend(loader, [DracutBackend(conf_d=str(tmp_path / "dr"))])
