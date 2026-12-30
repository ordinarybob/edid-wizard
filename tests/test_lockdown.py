"""End-to-end + unit tests for kernel-lockdown diagnostic.

Exercises cmd_write against mocked write_edid_to_drm raising the
various EPERM forms the kernel produces under kernel_lockdown, and
unit-tests the edid_wizard._lockdown detector helpers directly.

Catches:
- PermissionError-vs-OSError except-branch ordering (a29152a fix)
- .filename missing → message-string fallback (243c1ff fix)
- lockdown-mode detection feeding the diagnostic
"""

from __future__ import annotations

import argparse
import errno
from contextlib import nullcontext
from unittest.mock import Mock, patch

import pytest

from edid_wizard import cli, system
from tests.persist_lab import DISPLAY, PORT, display_variant


@pytest.fixture(autouse=True)
def isolated_display(monkeypatch):
    monkeypatch.setattr(system, "require_root", lambda operation: None)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: DISPLAY)
    monkeypatch.setattr(system, "_locked", lambda *a, **kw: pytest.fail("attempted a real display write"))


def _make_write_args(tmp_path, connector="card1-HDMI-A-1"):
    """argparse.Namespace mimicking `edid-wizard write ...` invocation."""
    edid_file = tmp_path / "edid.bin"
    edid_file.write_bytes(display_variant())
    return argparse.Namespace(
        connector=connector,
        input=str(edid_file),
        confirm=True,
        backup=False,
        no_trial=True,
        allow_single_display_unsupervised=True,
    )


class TestCmdWriteLockdownDiagnostic:
    """End-to-end cmd_write tests: lockdown EPERM → diagnostic in log."""

    def test_permission_error_with_debugfs_filename_triggers_diagnostic(
        self, tmp_path, caplog
    ):
        """PermissionError with .filename set surfaces the diagnostic.
        Specifically targets the bug where PermissionError was caught
        before the OSError branch that held the diagnostic (a29152a)."""
        args = _make_write_args(tmp_path)
        err = PermissionError(
            errno.EPERM,
            "Operation not permitted",
            "/sys/kernel/debug/dri/1/HDMI-A-1/edid_override",
        )
        from edid_wizard import cli as cli_mod

        with patch.object(system, "write_edid_to_drm", side_effect=err), patch(
            "edid_wizard._lockdown.detect_lockdown_mode", return_value="integrity"
        ), caplog.at_level("ERROR", logger="edid_wizard.cli"):
            rc = cli_mod.cmd_write(args)

        assert rc == 77
        log_text = " ".join(r.getMessage() for r in caplog.records)
        assert "Kernel lockdown is active" in log_text
        assert "integrity" in log_text
        assert "persist" in log_text  # the persist hint
        assert args.connector in log_text
        assert "--method firmware --dry-run" in log_text
        assert "--confirm" not in log_text
        assert "Disable Secure Boot" not in log_text

    def test_oserror_eperm_on_debugfs_triggers_diagnostic(self, tmp_path, caplog):
        """OSError (non-PermissionError) with EPERM also surfaces diagnostic."""
        args = _make_write_args(tmp_path)
        err = OSError(
            errno.EPERM,
            "Operation not permitted",
            "/sys/kernel/debug/dri/0/HDMI-A-1/edid_override",
        )
        from edid_wizard import cli as cli_mod

        with patch.object(system, "write_edid_to_drm", side_effect=err), patch(
            "edid_wizard._lockdown.detect_lockdown_mode", return_value="integrity"
        ), caplog.at_level("ERROR", logger="edid_wizard.cli"):
            rc = cli_mod.cmd_write(args)

        assert rc == 77
        log_text = " ".join(r.getMessage() for r in caplog.records)
        assert "Kernel lockdown is active" in log_text

    def test_eperm_with_debugfs_in_message_only_triggers_diagnostic(
        self, tmp_path, caplog
    ):
        """Wrapped OSError without .filename: detector falls back to str(err).
        Targets the bug where .filename-missing errors skipped the
        diagnostic path (243c1ff)."""
        args = _make_write_args(tmp_path)
        err = OSError(
            errno.EPERM, "Operation not permitted: /sys/kernel/debug/dri/1/foo"
        )
        assert err.filename is None  # precondition we're testing
        from edid_wizard import cli as cli_mod

        with patch.object(system, "write_edid_to_drm", side_effect=err), patch(
            "edid_wizard._lockdown.detect_lockdown_mode", return_value="integrity"
        ), caplog.at_level("ERROR", logger="edid_wizard.cli"):
            rc = cli_mod.cmd_write(args)

        assert rc == 77
        log_text = " ".join(r.getMessage() for r in caplog.records)
        assert "Kernel lockdown is active" in log_text

    def test_permission_error_without_lockdown_falls_through_to_sudo_msg(
        self, tmp_path, caplog
    ):
        """When lockdown is NOT active, EPERM falls through to the legacy
        T4.D sudo-hint message (not the lockdown diagnostic)."""
        args = _make_write_args(tmp_path)
        err = PermissionError("Cannot open: requires root privileges")
        from edid_wizard import cli as cli_mod

        with patch.object(system, "write_edid_to_drm", side_effect=err), patch(
            "edid_wizard._lockdown.detect_lockdown_mode", return_value=None
        ), caplog.at_level("ERROR", logger="edid_wizard.cli"):
            rc = cli_mod.cmd_write(args)

        assert rc == 77
        log_text = " ".join(r.getMessage() for r in caplog.records)
        assert "requires root privileges" in log_text
        assert "Kernel lockdown" not in log_text

    def test_eperm_non_debugfs_path_does_not_trigger_diagnostic(
        self, tmp_path, caplog
    ):
        """EPERM on a non-debugfs path is not attributed to lockdown."""
        args = _make_write_args(tmp_path)
        err = PermissionError(errno.EPERM, "denied", "/etc/passwd")
        from edid_wizard import cli as cli_mod

        with patch.object(system, "write_edid_to_drm", side_effect=err), patch(
            "edid_wizard._lockdown.detect_lockdown_mode", return_value="integrity"
        ), caplog.at_level("ERROR", logger="edid_wizard.cli"):
            rc = cli_mod.cmd_write(args)

        assert rc == 77
        log_text = " ".join(r.getMessage() for r in caplog.records)
        assert "Kernel lockdown" not in log_text


class TestLockdownDetectorUnit:
    """Unit tests for edid_wizard._lockdown helpers."""

    def test_detect_mode_parses_integrity(self, tmp_path):
        from edid_wizard import _lockdown

        fake = tmp_path / "lockdown"
        fake.write_text("none [integrity] confidentiality\n")
        with patch.object(_lockdown, "_LOCKDOWN_PATH", str(fake)):
            assert _lockdown.detect_lockdown_mode() == "integrity"

    def test_detect_mode_parses_confidentiality(self, tmp_path):
        from edid_wizard import _lockdown

        fake = tmp_path / "lockdown"
        fake.write_text("none integrity [confidentiality]\n")
        with patch.object(_lockdown, "_LOCKDOWN_PATH", str(fake)):
            assert _lockdown.detect_lockdown_mode() == "confidentiality"

    def test_detect_mode_returns_none_when_none_active(self, tmp_path):
        from edid_wizard import _lockdown

        fake = tmp_path / "lockdown"
        fake.write_text("[none] integrity confidentiality\n")
        with patch.object(_lockdown, "_LOCKDOWN_PATH", str(fake)):
            assert _lockdown.detect_lockdown_mode() is None

    def test_detect_mode_returns_none_when_file_missing(self, tmp_path):
        from edid_wizard import _lockdown

        with patch.object(
            _lockdown, "_LOCKDOWN_PATH", str(tmp_path / "does-not-exist")
        ):
            assert _lockdown.detect_lockdown_mode() is None

    def test_is_lockdown_perm_err_with_filename_attr(self):
        from edid_wizard import _lockdown

        err = OSError(errno.EPERM, "denied", "/sys/kernel/debug/dri/0/x")
        with patch.object(
            _lockdown, "detect_lockdown_mode", return_value="integrity"
        ):
            assert _lockdown.is_lockdown_permission_error(err, None) is True

    def test_is_lockdown_perm_err_with_path_arg(self):
        from edid_wizard import _lockdown

        err = OSError(errno.EPERM, "denied")
        with patch.object(
            _lockdown, "detect_lockdown_mode", return_value="integrity"
        ):
            assert (
                _lockdown.is_lockdown_permission_error(
                    err, "/sys/kernel/debug/dri/0/x"
                )
                is True
            )

    def test_is_lockdown_perm_err_fallback_to_message_string(self):
        """No filename, no path arg, but message contains debugfs path."""
        from edid_wizard import _lockdown

        err = OSError(errno.EPERM, "denied: /sys/kernel/debug/dri/1/foo")
        assert err.filename is None
        with patch.object(
            _lockdown, "detect_lockdown_mode", return_value="integrity"
        ):
            assert _lockdown.is_lockdown_permission_error(err, None) is True

    def test_is_lockdown_perm_err_wrong_errno(self):
        from edid_wizard import _lockdown

        err = OSError(errno.EACCES, "denied", "/sys/kernel/debug/dri/0/x")
        with patch.object(
            _lockdown, "detect_lockdown_mode", return_value="integrity"
        ):
            assert _lockdown.is_lockdown_permission_error(err, None) is False

    def test_is_lockdown_perm_err_non_debugfs_path(self):
        from edid_wizard import _lockdown

        err = OSError(errno.EPERM, "denied", "/etc/passwd")
        with patch.object(
            _lockdown, "detect_lockdown_mode", return_value="integrity"
        ):
            assert _lockdown.is_lockdown_permission_error(err, None) is False

    def test_is_lockdown_perm_err_lockdown_off(self):
        from edid_wizard import _lockdown

        err = OSError(errno.EPERM, "denied", "/sys/kernel/debug/dri/0/x")
        with patch.object(_lockdown, "detect_lockdown_mode", return_value=None):
            assert _lockdown.is_lockdown_permission_error(err, None) is False


class TestProbeDebugfsWritable:
    """W9a capability probe used by auto_select_method."""

    def test_returns_false_when_lockdown_active(self, tmp_path):
        from edid_wizard import _lockdown

        # Even with the path present, lockdown active → not writable.
        target = tmp_path / "edid_override"
        target.write_bytes(b"")
        with patch.object(
            _lockdown, "detect_lockdown_mode", return_value="integrity"
        ):
            assert _lockdown.probe_debugfs_writable(str(target)) is False

    def test_returns_false_when_path_missing(self, tmp_path):
        from edid_wizard import _lockdown

        with patch.object(_lockdown, "detect_lockdown_mode", return_value=None):
            assert (
                _lockdown.probe_debugfs_writable(str(tmp_path / "missing"))
                is False
            )

    def test_returns_true_when_lockdown_off_and_path_exists(self, tmp_path):
        from edid_wizard import _lockdown

        target = tmp_path / "edid_override"
        target.write_bytes(b"")
        with patch.object(_lockdown, "detect_lockdown_mode", return_value=None):
            assert _lockdown.probe_debugfs_writable(str(target)) is True

    def test_lockdown_check_precedes_existence_check(self, tmp_path):
        """Lockdown active short-circuits before the path probe even runs."""
        from edid_wizard import _lockdown

        # Use a path we know exists; if lockdown wasn't checked first this
        # would return True.
        with patch.object(
            _lockdown, "detect_lockdown_mode", return_value="confidentiality"
        ):
            assert _lockdown.probe_debugfs_writable(str(tmp_path)) is False


# --------------------------------------------------------------------------
# W8.A — --grace + --confirm-word commit-confirm pattern
# --------------------------------------------------------------------------


class TestCmdWriteGraceCommitConfirm:
    @pytest.fixture()
    def endpoint(self, tmp_path, monkeypatch):
        """Use the real compensation and locking lifecycle with a simulated debugfs endpoint."""
        target = Mock()
        backup = tmp_path / "original display.bin"
        target.prepare.return_value = system.OverrideSnapshot(
            PORT, DISPLAY, None, backup, display_variant(), activate=True,
        )
        target.read.return_value = None
        target.current.return_value = DISPLAY
        monkeypatch.setattr(system, "_locked", lambda *a, **kw: nullcontext(target))
        monkeypatch.setattr("sys.stdin", Mock(isatty=lambda: True))
        return target

    @pytest.mark.parametrize(("flags", "seconds", "word"), [
        (["--grace", "5"], 5, "KEEP"),
        (["--confirm-word", "YES"], 15, "YES"),
        (["--grace", "7", "--confirm-word", "OK"], 7, "OK"),
    ])
    def test_grace_correct_word_keeps_write(self, tmp_path, capsys, endpoint, flags, seconds, word):
        args = _make_write_args(tmp_path, PORT)
        with patch.object(system, "await_confirmation", return_value=True) as prompt:
            assert cli.main(["write", PORT, args.input, "--confirm", *flags]) == 0
        prompt.assert_called_once_with(seconds, word)
        endpoint.prepare.assert_called_once_with(display_variant(), DISPLAY, None, True, None, None)
        endpoint.send.assert_called_once_with(display_variant())
        endpoint.restore.assert_not_called()
        assert "restore-override" in capsys.readouterr().out

    @pytest.mark.parametrize("reason", ["wrong word", "timeout", "EOF", "interrupt"])
    def test_trial_reverts_exact_snapshot(self, tmp_path, endpoint, reason, monkeypatch):
        args = _make_write_args(tmp_path, PORT)
        with patch.object(system, "await_confirmation", return_value=False) as prompt:
            if reason == "interrupt":
                prompt.side_effect = KeyboardInterrupt()
            assert cli.main(["write", PORT, args.input, "--confirm", "--grace", "5"]) != 0
        # A single display must be restored immediately, with no pending group replay.
        endpoint.restore.assert_called_once_with(
            endpoint.prepare.return_value, failed_write=None, rollback=True, require_active=True, restage=None,
        )

    def test_grace_restore_failure_surfaces_exact_backup(self, tmp_path, endpoint, capsys):
        args = _make_write_args(tmp_path, PORT)
        endpoint.restore.side_effect = OSError("restore failed")
        with patch.object(system, "await_confirmation", return_value=False):
            assert cli.main(["write", PORT, args.input, "--confirm", "--grace", "4"]) != 0
        error = capsys.readouterr().err
        assert str(endpoint.prepare.return_value.backup_path) in error
        assert "Recovery incomplete" in error and "restore failed" in error

    def test_no_grace_no_prompt(self, tmp_path, endpoint):
        args = _make_write_args(tmp_path, PORT)
        with patch.object(system, "await_confirmation") as prompt:
            assert cli.cmd_write(args) == 0
        prompt.assert_not_called()
        endpoint.send.assert_called_once_with(display_variant())
        endpoint.restore.assert_not_called()

    @pytest.mark.parametrize("flags", [
        ["--grace", "0"], ["--grace", "-1"], ["--grace", "2147483648"],
        ["--confirm-word", ""], ["--confirm-word", "  "], ["--confirm-word", "bad\nline"],
        ["--grace", "10", "--stage"], ["--confirm-word", "KEEP", "--stage"],
    ])
    def test_invalid_trial_configuration_never_touches_device(self, tmp_path, endpoint, flags):
        args = _make_write_args(tmp_path, PORT)
        assert cli.main(["write", PORT, args.input, "--confirm", *flags]) != 0
        endpoint.prepare.assert_not_called()

    def test_piped_input_cannot_preapprove_trial(self, tmp_path, endpoint, monkeypatch):
        import io

        monkeypatch.setattr("sys.stdin", io.StringIO("KEEP\n"))
        args = _make_write_args(tmp_path, PORT)
        assert cli.main(["write", PORT, args.input, "--confirm", "--grace", "5"]) != 0
        endpoint.prepare.assert_not_called()
