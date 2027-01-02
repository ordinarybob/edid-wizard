"""Unit, security, protocol, and CLI tests for narrow Polkit (pkexec) elevation."""

from __future__ import annotations

import errno
import io
import json
import os
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from edid_wizard import _cli_linux, _polkit, _polkit_contract, _polkit_helper, cli, persist, system
from edid_wizard._errors import (
    BootloaderInvocationError,
    ConfirmGateError,
    InitramfsRegenerateError,
    PersistError,
)
from edid_wizard._polkit import (
    PolkitLiveTrialSession,
    install_polkit,
    invoke_persist_helper,
    is_polkit_available,
    polkit_status,
    render_helper_script,
    render_polkit_policy,
    uninstall_polkit,
)
from edid_wizard._polkit_contract import (
    ACTION_LIVE,
    ACTION_PERSIST,
    LIVE_HELPER_NAME,
    LIVE_OPERATIONS,
    MAX_HELPER_REQUEST_BYTES,
    PERSIST_HELPER_NAME,
    PERSIST_OPERATIONS,
    POLICY_FILENAME,
    PolkitCancelledError,
    PolkitHelperError,
    PolkitInstallResult,
)
from edid_wizard._signal_contract import SignalReading
from edid_wizard.persist._state import digest
from edid_wizard.persist.reset import ResetEntry, ResetReport
from tests.persist_lab import DISPLAY, PORT, display_variant


class _RecordingStdin(io.BytesIO):
    """BytesIO that keeps written bytes readable even after the session closes stdin."""

    def __init__(self) -> None:
        super().__init__()
        self.written = bytearray()

    def write(self, data: bytes | bytearray | memoryview) -> int:  # type: ignore[override]
        chunk = bytes(data)
        self.written.extend(chunk)
        return super().write(chunk)


class _FakePopen:
    """Minimal Popen double for PolkitLiveTrialSession protocol testing."""

    def __init__(self, stdout_lines: list[bytes], *, returncode: int = 0) -> None:
        self.stdin = _RecordingStdin()
        self.stdout = io.BytesIO(b"".join(stdout_lines))
        self.stderr = io.BytesIO(b"")
        self._returncode = returncode
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode if self.stdin.closed else None

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True


class _FakeOneshotPopen:
    """Minimal Popen double compatible with both Popen.communicate and subprocess.run."""

    def __init__(
        self,
        args: list[str],
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
        timeout_exc: bool = False,
        kill_eperm: bool = False,
    ) -> None:
        self.args = args
        self.stdin = None
        self.stdout = None
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self._timeout_exc = timeout_exc
        self._kill_eperm = kill_eperm
        self.received_input: bytes | None = None
        self.killed = False
        self.terminated = False

    def __enter__(self) -> _FakeOneshotPopen:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def communicate(self, input: bytes | None = None, timeout: float | None = None) -> tuple[bytes, bytes]:
        self.received_input = input
        if self._timeout_exc:
            raise subprocess.TimeoutExpired(self.args, timeout if timeout is not None else 1.0)
        return self._stdout, self._stderr

    def poll(self) -> int | None:
        return None if self._timeout_exc else self.returncode

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        if self._kill_eperm:
            raise PermissionError(errno.EPERM, "Operation not permitted")

    def kill(self) -> None:
        self.killed = True
        if self._kill_eperm:
            raise PermissionError(errno.EPERM, "Operation not permitted")


# ---------------------------------------------------------------------------
# Policy XML and helper wrapper rendering
# ---------------------------------------------------------------------------


def test_render_polkit_policy_xml_actions_defaults_and_escaping():
    live_path = "/opt/edid-wizard/libexec/edid-wizard-live-helper"
    persist_path = "/opt/edid-wizard/libexec/edid-wizard-persist-helper"
    xml_text = render_polkit_policy(live_path, persist_path)

    root = ET.fromstring(xml_text)
    assert root.tag == "policyconfig"
    actions = {el.attrib["id"]: el for el in root.findall("action")}
    assert set(actions) == {ACTION_LIVE, ACTION_PERSIST}

    live_el = actions[ACTION_LIVE]
    live_defaults = live_el.find("defaults")
    assert live_defaults is not None
    assert live_defaults.findtext("allow_any") == "no"
    assert live_defaults.findtext("allow_inactive") == "no"
    assert live_defaults.findtext("allow_active") == "auth_admin_keep"
    live_exec = [
        ann.text
        for ann in live_el.findall("annotate")
        if ann.attrib.get("key") == "org.freedesktop.policykit.exec.path"
    ]
    assert live_exec == [live_path]

    persist_el = actions[ACTION_PERSIST]
    persist_defaults = persist_el.find("defaults")
    assert persist_defaults is not None
    assert persist_defaults.findtext("allow_any") == "no"
    assert persist_defaults.findtext("allow_inactive") == "no"
    assert persist_defaults.findtext("allow_active") == "auth_admin"
    persist_exec = [
        ann.text
        for ann in persist_el.findall("annotate")
        if ann.attrib.get("key") == "org.freedesktop.policykit.exec.path"
    ]
    assert persist_exec == [persist_path]

    # Special XML characters in helper paths are properly escaped.
    special_live = "/opt/edid&wizard/live<1>"
    special_persist = "/opt/edid&wizard/persist<2>"
    escaped_xml = render_polkit_policy(special_live, special_persist)
    assert "&amp;" in escaped_xml and "&lt;" in escaped_xml
    parsed = ET.fromstring(escaped_xml)
    parsed_paths = {
        el.attrib["id"]: el.find("annotate").text  # type: ignore[union-attr]
        for el in parsed.findall("action")
    }
    assert parsed_paths == {ACTION_LIVE: special_live, ACTION_PERSIST: special_persist}

    # Invalid paths or colliding paths rejected.
    with pytest.raises(ValueError):
        render_polkit_policy("relative/live", persist_path)
    with pytest.raises(ValueError):
        render_polkit_policy(live_path, "/opt/bad\npath")
    with pytest.raises(ValueError):
        render_polkit_policy(live_path, live_path)


def test_render_helper_script_emits_isolated_scoped_exec_and_rejects_unsafe():
    live_script = render_helper_script("/opt/edid-wizard/bin/python3", "live")
    persist_script = render_helper_script("/opt/edid-wizard/bin/python3", "persist")

    assert live_script.startswith("#!/bin/sh\n")
    assert "exec /opt/edid-wizard/bin/python3 -I -m edid_wizard._polkit_helper live\n" in live_script
    assert "exec /opt/edid-wizard/bin/python3 -I -m edid_wizard._polkit_helper persist\n" in persist_script
    for script in (live_script, persist_script):
        assert "$@" not in script and "$*" not in script

    for bad_scope in ("admin", "", "all", "LIVE"):
        with pytest.raises(ValueError):
            render_helper_script("/usr/bin/python3", bad_scope)  # type: ignore[arg-type]

    for bad_path in ("python3", "/usr/bin/python 3", "/usr/bin/python;id", "/usr/bin/py$1", "/tmp/bad\n"):
        with pytest.raises(ValueError):
            render_helper_script(bad_path, "live")


# ---------------------------------------------------------------------------
# install_polkit and uninstall_polkit
# ---------------------------------------------------------------------------


def test_install_and_uninstall_polkit_lifecycle_modes_and_gates(tmp_path, monkeypatch):
    policy_dir = tmp_path / "polkit-actions"
    libexec_dir = tmp_path / "libexec"

    # Must pass dry_run XOR confirm.
    for kwargs in ({}, {"dry_run": True, "confirm": True}):
        with pytest.raises(ConfirmGateError):
            install_polkit(
                policy_dir=str(policy_dir),
                libexec_dir=str(libexec_dir),
                python_path="/usr/bin/python3",
                check_root_trust=False,
                **kwargs,
            )
        with pytest.raises(ConfirmGateError):
            uninstall_polkit(
                policy_dir=str(policy_dir),
                libexec_dir=str(libexec_dir),
                check_root_trust=False,
                **kwargs,
            )

    # Dry run writes nothing.
    preview = install_polkit(
        dry_run=True,
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        python_path="/usr/bin/python3",
        check_root_trust=False,
    )
    assert preview.action == "install" and preview.dry_run is True and preview.changed is True
    assert not policy_dir.exists() and not libexec_dir.exists()
    assert preview.to_dict()["policy_path"] == str(policy_dir / POLICY_FILENAME)

    # Non-root refusal on confirm=True writes nothing.
    def deny_root(action: str) -> None:
        raise PermissionError("root required")

    monkeypatch.setattr(system, "require_root", deny_root)
    with pytest.raises(PermissionError):
        install_polkit(
            confirm=True,
            policy_dir=str(policy_dir),
            libexec_dir=str(libexec_dir),
            python_path="/usr/bin/python3",
            check_root_trust=False,
        )
    assert not policy_dir.exists() and not libexec_dir.exists()

    # Confirm writes policy (0o644) and both helpers (0o755) atomically.
    monkeypatch.setattr(system, "require_root", lambda action: None)
    installed = install_polkit(
        confirm=True,
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        python_path="/usr/bin/python3",
        check_root_trust=False,
    )
    assert installed.action == "install" and installed.dry_run is False and installed.changed is True

    policy_file = policy_dir / POLICY_FILENAME
    live_file = libexec_dir / LIVE_HELPER_NAME
    persist_file = libexec_dir / PERSIST_HELPER_NAME
    assert policy_file.is_file() and live_file.is_file() and persist_file.is_file()
    assert stat.S_IMODE(policy_file.stat().st_mode) == 0o644
    assert stat.S_IMODE(live_file.stat().st_mode) == 0o755
    assert stat.S_IMODE(persist_file.stat().st_mode) == 0o755

    # Re-running install reports changed=False.
    second = install_polkit(
        dry_run=True,
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        python_path="/usr/bin/python3",
        check_root_trust=False,
    )
    assert second.changed is False

    # Unrelated file in policy_dir must survive uninstall.
    unrelated = policy_dir / "other.policy"
    unrelated.write_text("<policyconfig/>", encoding="utf-8")

    # Uninstall dry_run lists managed files without deleting them.
    un_preview = uninstall_polkit(
        dry_run=True,
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        check_root_trust=False,
    )
    assert un_preview.action == "uninstall" and un_preview.dry_run is True and un_preview.changed is True
    assert len(un_preview.paths) == 3
    assert policy_file.exists() and live_file.exists() and persist_file.exists()

    # Uninstall confirm removes managed files cleanly and leaves unrelated files intact.
    removed = uninstall_polkit(
        confirm=True,
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        check_root_trust=False,
    )
    assert removed.action == "uninstall" and removed.dry_run is False and removed.changed is True
    assert not policy_file.exists() and not live_file.exists() and not persist_file.exists()
    assert unrelated.exists()

    # Second uninstall is idempotent.
    again = uninstall_polkit(
        confirm=True,
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        check_root_trust=False,
    )
    assert again.changed is False and again.paths == ()


def test_install_and_uninstall_polkit_refuse_symlinks(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "require_root", lambda action: None)
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link_dir"
    link_dir.symlink_to(real_dir)
    normal_dir = tmp_path / "normal"
    normal_dir.mkdir()

    # Symlinked target directory refused.
    with pytest.raises(PersistError):
        install_polkit(
            dry_run=True,
            policy_dir=str(link_dir),
            libexec_dir=str(normal_dir),
            python_path="/usr/bin/python3",
            check_root_trust=False,
        )

    # Symlinked policy file refused on both install and uninstall.
    target = tmp_path / "decoy.xml"
    target.write_text("decoy", encoding="utf-8")
    (normal_dir / POLICY_FILENAME).symlink_to(target)
    with pytest.raises(PersistError):
        install_polkit(
            confirm=True,
            policy_dir=str(normal_dir),
            libexec_dir=str(real_dir),
            python_path="/usr/bin/python3",
            check_root_trust=False,
        )
    with pytest.raises(PersistError):
        uninstall_polkit(
            confirm=True,
            policy_dir=str(normal_dir),
            libexec_dir=str(real_dir),
            check_root_trust=False,
        )


def test_uninstall_polkit_refuses_symlinked_policy_and_libexec_directories(tmp_path, monkeypatch):
    monkeypatch.setattr(system, "require_root", lambda action: None)
    real_policy = tmp_path / "real_policy"
    real_libexec = tmp_path / "real_libexec"
    install_polkit(
        confirm=True,
        policy_dir=str(real_policy),
        libexec_dir=str(real_libexec),
        python_path="/usr/bin/python3",
        check_root_trust=False,
    )
    link_policy = tmp_path / "link_policy"
    link_policy.symlink_to(real_policy)
    link_libexec = tmp_path / "link_libexec"
    link_libexec.symlink_to(real_libexec)

    for dry_run, confirm in ((True, False), (False, True)):
        with pytest.raises(PersistError):
            uninstall_polkit(
                dry_run=dry_run,
                confirm=confirm,
                policy_dir=str(link_policy),
                libexec_dir=str(real_libexec),
                check_root_trust=False,
            )
        with pytest.raises(PersistError):
            uninstall_polkit(
                dry_run=dry_run,
                confirm=confirm,
                policy_dir=str(real_policy),
                libexec_dir=str(link_libexec),
                check_root_trust=False,
            )

    # Real files behind symlinked directories must never be unlinked.
    assert (real_policy / POLICY_FILENAME).is_file()
    assert (real_libexec / LIVE_HELPER_NAME).is_file()
    assert (real_libexec / PERSIST_HELPER_NAME).is_file()


# ---------------------------------------------------------------------------
# polkit_status and is_polkit_available
# ---------------------------------------------------------------------------


def _setup_valid_polkit(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    monkeypatch.setattr(system, "require_root", lambda action: None)
    policy_dir = tmp_path / "actions"
    libexec_dir = tmp_path / "libexec"
    install_polkit(
        confirm=True,
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        python_path="/usr/bin/python3",
        check_root_trust=False,
    )
    fake_pkexec = tmp_path / "pkexec"
    fake_pkexec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_pkexec.chmod(0o755)
    return policy_dir, libexec_dir, fake_pkexec


def test_polkit_status_and_availability_checks(tmp_path, monkeypatch):
    policy_dir, libexec_dir, fake_pkexec = _setup_valid_polkit(tmp_path, monkeypatch)

    # Valid unprivileged setup -> ready.
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    status = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )
    assert status.available is True and status.reason == "ready"
    assert status.policy_installed is True and status.helpers_trusted is True
    assert status.to_dict()["available"] is True
    assert is_polkit_available(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )

    # Root trust check rejects files under tmp_path.
    untrusted = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=True,
    )
    assert untrusted.available is False and untrusted.helpers_trusted is False

    # Already root -> False.
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    as_root = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )
    assert as_root.available is False and as_root.reason == "already_root"
    assert not is_polkit_available(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )

    monkeypatch.setattr(os, "geteuid", lambda: 1000)

    # Missing pkexec -> False.
    no_pkexec = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(tmp_path / "missing-pkexec"),
        check_root_trust=False,
    )
    assert no_pkexec.available is False and no_pkexec.reason == "pkexec_missing"

    # Tampered policy (wrong exec path / XXE / broken XML) -> False.
    policy_file = policy_dir / POLICY_FILENAME
    original_xml = policy_file.read_text(encoding="utf-8")
    policy_file.write_text(original_xml.replace(LIVE_HELPER_NAME, "tampered-helper"), encoding="utf-8")
    tampered = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )
    assert tampered.available is False and tampered.reason == "policy_mismatch"

    # Symlinked policy -> False.
    decoy = tmp_path / "decoy.policy"
    decoy.write_text(original_xml, encoding="utf-8")
    policy_file.unlink()
    policy_file.symlink_to(decoy)
    sym_policy = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )
    assert sym_policy.available is False and sym_policy.reason == "policy_untrusted"

    # Missing policy -> False.
    policy_file.unlink()
    missing_policy = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )
    assert missing_policy.available is False and missing_policy.reason == "policy_missing"

    # Restore valid policy, then tamper helper permissions / replace with symlink / remove.
    policy_file.write_text(original_xml, encoding="utf-8")
    policy_file.chmod(0o644)
    live_file = libexec_dir / LIVE_HELPER_NAME
    live_file.chmod(0o775)
    writable_helper = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )
    assert writable_helper.available is False and writable_helper.reason == "helpers_untrusted"

    live_file.chmod(0o644)
    non_exec = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )
    assert non_exec.available is False and non_exec.reason == "helpers_not_executable"

    live_file.unlink()
    missing_helper = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )
    assert missing_helper.available is False and missing_helper.reason == "helpers_missing"


def test_check_policy_file_rejects_group_writable_tampered_defaults_and_allow_gui(tmp_path, monkeypatch):
    policy_dir, libexec_dir, _ = _setup_valid_polkit(tmp_path, monkeypatch)
    policy_file = policy_dir / POLICY_FILENAME
    live_helper = libexec_dir / LIVE_HELPER_NAME
    persist_helper = libexec_dir / PERSIST_HELPER_NAME
    valid_xml = policy_file.read_text(encoding="utf-8")

    assert _polkit._check_policy_file(policy_file, live_helper, persist_helper) == (True, "ok")

    # Group-writable policy (0o664) must be rejected as untrusted.
    policy_file.chmod(0o664)
    ok_mode, reason_mode = _polkit._check_policy_file(policy_file, live_helper, persist_helper)
    assert ok_mode is False and reason_mode == "policy_untrusted"
    policy_file.chmod(0o644)

    # Tampered <defaults> (allow_any=yes, allow_inactive=yes, wrong allow_active) must be rejected.
    for old_fragment, new_fragment in (
        ("<allow_any>no</allow_any>", "<allow_any>yes</allow_any>"),
        ("<allow_inactive>no</allow_inactive>", "<allow_inactive>yes</allow_inactive>"),
        ("<allow_active>auth_admin</allow_active>", "<allow_active>auth_admin_keep</allow_active>"),
        ("<allow_active>auth_admin_keep</allow_active>", "<allow_active>yes</allow_active>"),
    ):
        policy_file.write_text(valid_xml.replace(old_fragment, new_fragment, 1), encoding="utf-8")
        ok_def, reason_def = _polkit._check_policy_file(policy_file, live_helper, persist_helper)
        assert ok_def is False and reason_def == "policy_mismatch"

    # Unexpected allow_gui annotation must be rejected.
    injected = valid_xml.replace(
        "  </action>\n",
        '    <annotate key="org.freedesktop.policykit.exec.allow_gui">true</annotate>\n  </action>\n',
        1,
    )
    policy_file.write_text(injected, encoding="utf-8")
    ok_ann, reason_ann = _polkit._check_policy_file(policy_file, live_helper, persist_helper)
    assert ok_ann is False and reason_ann == "policy_mismatch"


# ---------------------------------------------------------------------------
# _polkit_helper.main hard scope isolation and input validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", sorted(PERSIST_OPERATIONS))
def test_live_helper_refuses_every_persist_operation(monkeypatch, op):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    req = json.dumps({"op": op, "payload": {}}) + "\n"
    out = io.StringIO()
    code = _polkit_helper.main(["live"], stdin_stream=io.StringIO(req), stdout_stream=out)
    assert code == 1
    resp = json.loads(out.getvalue().strip())
    assert resp["ok"] is False and resp["status_code"] == 403 and resp["code"] == "scope_violation"


@pytest.mark.parametrize("op", sorted(LIVE_OPERATIONS))
def test_persist_helper_refuses_every_live_operation(monkeypatch, op):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    req = json.dumps({"op": op, "payload": {}}) + "\n"
    out = io.StringIO()
    code = _polkit_helper.main(["persist"], stdin_stream=io.StringIO(req), stdout_stream=out)
    assert code == 1
    resp = json.loads(out.getvalue().strip())
    assert resp["ok"] is False and resp["status_code"] == 403 and resp["code"] == "scope_violation"


def test_helper_main_rejects_non_root_invalid_scope_oversized_and_malformed_json(monkeypatch):
    # Non-root refused.
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    out = io.StringIO()
    code = _polkit_helper.main(
        ["live"],
        stdin_stream=io.StringIO(json.dumps({"op": "signal_read", "payload": {"connector": PORT}}) + "\n"),
        stdout_stream=out,
    )
    assert code == 1
    resp = json.loads(out.getvalue().strip())
    assert resp["ok"] is False and resp["status_code"] == 403 and resp["code"] == "permission_denied"

    monkeypatch.setattr(os, "geteuid", lambda: 0)

    # Invalid scope arguments refused.
    for argv in ([], ["unknown"], ["live", "persist"]):
        out = io.StringIO()
        assert _polkit_helper.main(argv, stdin_stream=io.StringIO(""), stdout_stream=out) == 1
        err = json.loads(out.getvalue().strip())
        assert err["ok"] is False and err["status_code"] == 400 and err["code"] == "invalid_scope"

    # Oversized stdin refused cleanly.
    oversized = "a" * (MAX_HELPER_REQUEST_BYTES + 32) + "\n"
    out = io.StringIO()
    assert _polkit_helper.main(["live"], stdin_stream=io.StringIO(oversized), stdout_stream=out) == 1
    big = json.loads(out.getvalue().strip())
    assert big["ok"] is False and big["status_code"] == 413 and big["code"] == "payload_too_large"

    # Malformed JSON, duplicate keys, NaN, and empty stdin refused cleanly.
    for bad_input in ("{not-json\n", '{"op":"signal_read","op":"signal_read","payload":{}}\n', "", '{"op":NaN}\n'):
        out = io.StringIO()
        assert _polkit_helper.main(["live"], stdin_stream=io.StringIO(bad_input), stdout_stream=out) == 1
        err = json.loads(out.getvalue().strip())
        assert err["ok"] is False and err["status_code"] == 400 and err["code"] == "invalid_request"


# ---------------------------------------------------------------------------
# _polkit_helper.handle_live_session tests
# ---------------------------------------------------------------------------


def test_handle_live_session_signal_read(monkeypatch):
    reading = SignalReading(
        connector=PORT,
        connected=True,
        enabled=True,
        width=3840,
        height=2160,
        refresh_hz=120.0,
        bpc=10,
        pixel_format="RGB",
        sources=("sysfs", "debugfs"),
        debugfs_enriched=True,
        summary="3840×2160 @ 120.00 Hz · 10-bit RGB",
    )
    seen: list[tuple[str, bool | None, bool | None]] = []

    def fake_read(
        connector: str,
        *,
        allow_debugfs: bool | None = None,
        allow_compositor: bool = True,
    ) -> SignalReading:
        seen.append((connector, allow_debugfs, allow_compositor))
        return reading

    monkeypatch.setattr("edid_wizard._signal.read_live_signal", fake_read)
    out = io.StringIO()
    rc = _polkit_helper.handle_live_session(
        "signal_read",
        {"connector": PORT},
        stdin_stream=io.StringIO(""),
        stdout_stream=out,
    )
    assert rc == 0
    assert seen == [(PORT, True, False)]
    msg = json.loads(out.getvalue().strip())
    assert msg == {"ok": True, "event": "result", "data": reading.to_dict()}


@pytest.mark.parametrize("outcome", ["keep", "undo", "eof", "timeout"])
def test_handle_live_session_write_trial_outcomes(tmp_path, monkeypatch, outcome):
    candidate = display_variant(130)
    backup_path = tmp_path / "trial-backup.bin"
    snapshot = system.OverrideSnapshot(
        connector=PORT,
        original=DISPLAY,
        previous=None,
        backup_path=backup_path,
        applied=candidate,
        activate=True,
    )
    before_sig = SignalReading(
        connector=PORT,
        connected=True,
        enabled=True,
        width=3840,
        height=2160,
        refresh_hz=144.0,
        bpc=10,
        pixel_format="RGB",
        sources=("sysfs", "debugfs"),
        debugfs_enriched=True,
        summary="3840×2160 @ 144.00 Hz · 10-bit RGB",
    )
    after_sig = SignalReading(
        connector=PORT,
        connected=True,
        enabled=True,
        width=3840,
        height=2160,
        refresh_hz=60.0,
        bpc=8,
        pixel_format="YCbCr 4:2:0",
        sources=("sysfs", "debugfs"),
        debugfs_enriched=True,
        summary="3840×2160 @ 60.00 Hz · 8-bit YCbCr 4:2:0",
    )
    signal_iter = iter([before_sig, after_sig])
    monkeypatch.setattr(_polkit_helper, "_read_live_signal", lambda connector: next(signal_iter))

    kept_calls: list[bool] = []
    exited: list[bool] = []
    witnesses: list[tuple[str, bytes, bytes]] = []

    @contextmanager
    def fake_write_trial(
        connector: str,
        data: bytes,
        *,
        confirm: bool,
        activate: bool,
        expected_original: bytes,
        expected_override: bytes | None = None,
        trial_timeout: float | None = None,
    ):
        assert connector == PORT and data == candidate and confirm is True and activate is True
        assert expected_original == DISPLAY
        try:
            yield snapshot, lambda: kept_calls.append(True)
        finally:
            exited.append(True)

    monkeypatch.setattr(system, "write_trial", fake_write_trial)
    monkeypatch.setattr(
        persist,
        "record_live_trial_witness",
        lambda conn, orig, cand: witnesses.append((conn, orig, cand)),
    )

    payload = {
        "edits": [
            {
                "connector": PORT,
                "original_hex": DISPLAY.hex(),
                "candidate_hex": candidate.hex(),
                "expected_override_hex": "",
            }
        ],
        "timeout_seconds": 15,
    }
    out = io.StringIO()

    if outcome == "timeout":
        r_fd, w_fd = os.pipe()
        monkeypatch.setattr(_polkit_helper.select, "select", lambda r, w, x, t: ([], [], []))
        try:
            with os.fdopen(r_fd, "r", encoding="utf-8") as r_stream:
                rc = _polkit_helper.handle_live_session(
                    "write_trial",
                    payload,
                    stdin_stream=r_stream,
                    stdout_stream=out,
                )
        finally:
            os.close(w_fd)
    else:
        stdin_text = {
            "keep": '{"command":"keep"}\n',
            "undo": '{"command":"undo"}\n',
            "eof": "",
        }[outcome]
        rc = _polkit_helper.handle_live_session(
            "write_trial",
            payload,
            stdin_stream=io.StringIO(stdin_text),
            stdout_stream=out,
        )

    assert rc == 0
    assert exited == [True]
    lines = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2

    pending, finished = lines
    assert pending["ok"] is True and pending["event"] == "pending"
    assert len(pending["data"]["snapshots"]) == 1
    assert pending["data"]["snapshots"][0]["backup_path"] == str(backup_path)
    sig_entry = pending["data"]["signals"][PORT]
    assert sig_entry["before"]["refresh_hz"] == 144.0
    assert sig_entry["after"]["refresh_hz"] == 60.0
    assert sig_entry["diff"]["changed"] is True
    assert len(sig_entry["diff"]["downgrades"]) == 3

    assert finished["ok"] is True and finished["event"] == "finished"
    if outcome == "keep":
        assert finished["data"] == {"state": "kept"}
        assert kept_calls == [True]
        assert witnesses == [(PORT, DISPLAY, candidate)]
    else:
        assert finished["data"] == {"state": "reverted"}
        assert kept_calls == []
        assert witnesses == []


# ---------------------------------------------------------------------------
# RPC client error mapping (invoke_persist_helper & PolkitLiveTrialSession)
# ---------------------------------------------------------------------------


def test_invoke_persist_helper_success_and_error_mapping(monkeypatch):
    captured: list[tuple[list[str], bytes | None]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeOneshotPopen:
        body = json.dumps({"ok": True, "event": "result", "data": {"success": True, "action": "confirmed"}}) + "\n"
        proc = _FakeOneshotPopen(cmd, stdout=body.encode("utf-8"), returncode=0)
        orig_comm = proc.communicate

        def record_comm(input: bytes | None = None, timeout: float | None = None) -> tuple[bytes, bytes]:
            captured.append((cmd, input))
            return orig_comm(input=input, timeout=timeout)

        proc.communicate = record_comm  # type: ignore[method-assign]
        return proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    result = invoke_persist_helper(
        "confirm",
        {"connector": PORT, "installation_id": "a" * 32},
        helper_path="/opt/edid-wizard/libexec/edid-wizard-persist-helper",
        pkexec_path="/usr/bin/pkexec",
    )
    assert result == {"success": True, "action": "confirmed"}
    assert captured[0][0] == ["/usr/bin/pkexec", "/opt/edid-wizard/libexec/edid-wizard-persist-helper"]
    assert captured[0][1] is not None
    assert json.loads(captured[0][1].decode("utf-8")) == {
        "op": "confirm",
        "payload": {"connector": PORT, "installation_id": "a" * 32},
    }

    # Exit 126 -> PolkitCancelledError; exit 127 -> PolkitHelperError(polkit_auth_failed).
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda cmd, **kw: _FakeOneshotPopen(cmd, stdout=b"", returncode=126),
    )
    with pytest.raises(PolkitCancelledError):
        invoke_persist_helper("confirm", {"connector": PORT}, helper_path="/h", pkexec_path="/p")

    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda cmd, **kw: _FakeOneshotPopen(
            cmd,
            stdout=b"",
            stderr=b"Error executing command: no authentication agent\n",
            returncode=127,
        ),
    )
    with pytest.raises(PolkitHelperError) as auth_fail:
        invoke_persist_helper("confirm", {"connector": PORT}, helper_path="/h", pkexec_path="/p")
    assert auth_fail.value.status_code == 500
    assert auth_fail.value.code == "polkit_auth_failed"
    assert "no authentication agent" in str(auth_fail.value)
    assert "sudo" in str(auth_fail.value)
    assert auth_fail.value.payload == {
        "exit_code": 127,
        "stderr": "Error executing command: no authentication agent",
    }

    # Structured ok=False -> PolkitHelperError with status_code and code.
    err_body = (
        json.dumps({
            "ok": False,
            "event": "error",
            "status_code": 409,
            "code": "confirmation_refused",
            "error": "Installation changed.",
            "data": {"detail": "stale"},
        })
        + "\n"
    ).encode("utf-8")
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda cmd, **kw: _FakeOneshotPopen(cmd, stdout=err_body, returncode=1),
    )
    with pytest.raises(PolkitHelperError) as exc_info:
        invoke_persist_helper("confirm", {"connector": PORT}, helper_path="/h", pkexec_path="/p")
    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "confirmation_refused"
    assert exc_info.value.payload == {"detail": "stale"}

    # TimeoutExpired even when proc.kill() raises EPERM on setuid pkexec -> 504 polkit_timeout.
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda cmd, **kw: _FakeOneshotPopen(cmd, timeout_exc=True, kill_eperm=True),
    )
    with pytest.raises(PolkitHelperError) as timeout_info:
        invoke_persist_helper("confirm", {"connector": PORT}, helper_path="/h", pkexec_path="/p", timeout=1.0)
    assert timeout_info.value.status_code == 504
    assert timeout_info.value.code == "polkit_timeout"
    assert "authentication prompt may still be open" in str(timeout_info.value)
    assert timeout_info.value.payload.get("auth_prompt_may_be_open") is True

    # Disallowed operation rejected locally before spawning.
    with pytest.raises(ValueError):
        invoke_persist_helper("write_trial", {}, helper_path="/h", pkexec_path="/p")


def test_polkit_live_trial_session_lifecycle_and_errors(monkeypatch):
    pending_data = {"snapshots": [{"connector": PORT, "backup_path": "/b.bin"}], "signals": {}}
    edit = {"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": DISPLAY.hex()}

    # Happy path keep
    proc = _FakePopen([
        (json.dumps({"ok": True, "event": "pending", "data": pending_data}) + "\n").encode("utf-8"),
        (json.dumps({"ok": True, "event": "finished", "data": {"state": "kept"}}) + "\n").encode("utf-8"),
    ])
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc)
    with PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess:
        started = sess.start(
            [edit],
            15,
            session_uid=1000,
            session_env={"WAYLAND_DISPLAY": "wayland-0"},
        )
        assert started == pending_data
        finished = sess.decide("keep")
        assert finished == {"state": "kept"}
    stdin_lines = [json.loads(line) for line in proc.stdin.written.decode("utf-8").splitlines() if line.strip()]
    assert stdin_lines[0]["op"] == "write_trial"
    assert stdin_lines[0]["payload"]["session_uid"] == 1000
    assert stdin_lines[0]["payload"]["session_env"] == {"WAYLAND_DISPLAY": "wayland-0"}
    assert stdin_lines[1] == {"command": "keep"}

    # Cancelled authentication (exit 126) -> PolkitCancelledError; exit 127 -> polkit_auth_failed
    cancelled_proc = _FakePopen([], returncode=126)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, p=cancelled_proc, **kw: p)
    with (
        pytest.raises(PolkitCancelledError),
        PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess,
    ):
        sess.start([edit], 15)

    auth_err_proc = _FakePopen([], returncode=127)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, p=auth_err_proc, **kw: p)
    with (
        pytest.raises(PolkitHelperError) as auth_err,
        PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess,
    ):
        sess.start([edit], 15)
    assert auth_err.value.status_code == 500 and auth_err.value.code == "polkit_auth_failed"

    # Structured error on start -> PolkitHelperError with status_code and code
    err_proc = _FakePopen(
        [
            (
                json.dumps({
                    "ok": False,
                    "event": "error",
                    "status_code": 403,
                    "code": "kernel_lockdown",
                    "error": "Kernel lockdown active.",
                    "data": {},
                })
                + "\n"
            ).encode("utf-8"),
        ],
        returncode=1,
    )
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: err_proc)
    with (
        pytest.raises(PolkitHelperError) as err_info,
        PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess,
    ):
        sess.start([edit], 15)
    assert err_info.value.status_code == 403 and err_info.value.code == "kernel_lockdown"


# ---------------------------------------------------------------------------
# CLI `install-polkit` and `uninstall-polkit`
# ---------------------------------------------------------------------------


def test_cli_install_and_uninstall_polkit_text_and_json(tmp_path, monkeypatch, capsys):
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_install(*, confirm: bool = False, dry_run: bool = False, **kwargs: Any) -> PolkitInstallResult:
        calls.append(("install", {"confirm": confirm, "dry_run": dry_run, **kwargs}))
        policy = str(tmp_path / POLICY_FILENAME)
        live = str(tmp_path / LIVE_HELPER_NAME)
        pers = str(tmp_path / PERSIST_HELPER_NAME)
        return PolkitInstallResult(
            action="install",
            dry_run=dry_run,
            policy_path=policy,
            live_helper_path=live,
            persist_helper_path=pers,
            python_path="/usr/bin/python3",
            changed=True,
            paths=(live, pers, policy),
        )

    def fake_uninstall(*, confirm: bool = False, dry_run: bool = False, **kwargs: Any) -> PolkitInstallResult:
        calls.append(("uninstall", {"confirm": confirm, "dry_run": dry_run, **kwargs}))
        policy = str(tmp_path / POLICY_FILENAME)
        live = str(tmp_path / LIVE_HELPER_NAME)
        pers = str(tmp_path / PERSIST_HELPER_NAME)
        return PolkitInstallResult(
            action="uninstall",
            dry_run=dry_run,
            policy_path=policy,
            live_helper_path=live,
            persist_helper_path=pers,
            python_path=None,
            changed=True,
            paths=(policy, live, pers),
        )

    monkeypatch.setattr(system, "require_root", lambda action: None)
    monkeypatch.setattr(_polkit, "install_polkit", fake_install)
    monkeypatch.setattr(_polkit, "uninstall_polkit", fake_uninstall)
    for mod in (cli, _cli_linux):
        if hasattr(mod, "install_polkit"):
            monkeypatch.setattr(mod, "install_polkit", fake_install)
        if hasattr(mod, "uninstall_polkit"):
            monkeypatch.setattr(mod, "uninstall_polkit", fake_uninstall)

    # install-polkit text & JSON
    assert cli.main(["install-polkit", "--dry-run"]) == 0
    assert POLICY_FILENAME in capsys.readouterr().out
    assert cli.main(["install-polkit", "--dry-run", "--json"]) == 0
    inst_dry = json.loads(capsys.readouterr().out)
    assert inst_dry["action"] == "install" and inst_dry["dry_run"] is True

    assert cli.main(["install-polkit", "--confirm"]) == 0
    assert POLICY_FILENAME in capsys.readouterr().out
    assert cli.main(["install-polkit", "--confirm", "--json"]) == 0
    inst_run = json.loads(capsys.readouterr().out)
    assert inst_run["action"] == "install" and inst_run["dry_run"] is False

    # uninstall-polkit text & JSON
    assert cli.main(["uninstall-polkit", "--dry-run"]) == 0
    assert POLICY_FILENAME in capsys.readouterr().out
    assert cli.main(["uninstall-polkit", "--dry-run", "--json"]) == 0
    un_dry = json.loads(capsys.readouterr().out)
    assert un_dry["action"] == "uninstall" and un_dry["dry_run"] is True

    assert cli.main(["uninstall-polkit", "--confirm"]) == 0
    assert POLICY_FILENAME in capsys.readouterr().out
    assert cli.main(["uninstall-polkit", "--confirm", "--json"]) == 0
    un_run = json.loads(capsys.readouterr().out)
    assert un_run["action"] == "uninstall" and un_run["dry_run"] is False

    assert [name for name, _ in calls] == [
        "install", "install", "install", "install",
        "uninstall", "uninstall", "uninstall", "uninstall",
    ]
    assert calls[0][1]["dry_run"] is True and calls[2][1]["confirm"] is True
    assert calls[4][1]["dry_run"] is True and calls[6][1]["confirm"] is True

    # Missing or conflicting flags rejected.
    assert cli.main(["install-polkit"]) != 0
    assert cli.main(["install-polkit", "--dry-run", "--confirm"]) != 0
    assert cli.main(["uninstall-polkit"]) != 0
    assert cli.main(["uninstall-polkit", "--dry-run", "--confirm"]) != 0


# ---------------------------------------------------------------------------
# Step 4b adversarial regression tests
# ---------------------------------------------------------------------------


def test_helper_rejects_untrusted_backup_paths_without_leaking_size(tmp_path, monkeypatch):
    backup_root = tmp_path / "backups"
    backup_root.mkdir()
    backup_root.chmod(0o755)
    monkeypatch.setattr(system, "_DEFAULT_BACKUP_DIR", str(backup_root))

    outside_file = tmp_path / "forged.bin"
    outside_file.write_bytes(b"secret-payload-of-known-length-1234567890")
    outside_meta = tmp_path / "forged.override.json"
    outside_meta.write_text('{"connector": "card0-HDMI-A-1"}\n', encoding="utf-8")

    sym_backup = backup_root / "symlinked.bin"
    sym_backup.symlink_to(outside_file)

    reg_with_sym_sidecar = backup_root / "regular.bin"
    reg_with_sym_sidecar.write_bytes(DISPLAY)
    reg_with_sym_sidecar.chmod(0o644)
    (backup_root / "regular.override.json").symlink_to(outside_meta)

    def forbidden_load(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("load_override_snapshot must not read untrusted backup paths")

    monkeypatch.setattr(system, "load_override_snapshot", forbidden_load)

    bad_paths = (
        "/etc/shadow",
        str(outside_file),
        str(backup_root / ".." / "forged.bin"),
        str(sym_backup),
        str(reg_with_sym_sidecar),
    )
    for op in ("restore_override", "bypass_override"):
        for bad_path in bad_paths:
            out = io.StringIO()
            rc = _polkit_helper.handle_live_session(
                op,
                {"connector": PORT, "backup_path": bad_path, "metadata_sha256": "a" * 64},
                stdin_stream=io.StringIO(""),
                stdout_stream=out,
            )
            assert rc == 1
            resp = json.loads(out.getvalue().strip())
            assert resp["ok"] is False
            assert resp["error"] == "Invalid or unreadable trial backup."
            assert "bytes" not in resp["error"].lower()
            assert "41" not in resp["error"]


def test_polkit_live_trial_session_large_payload_no_deadlock_and_devnull_stderr(tmp_path, monkeypatch):
    # Verify subprocess.Popen receives stderr=subprocess.DEVNULL.
    captured_kwargs: dict[str, Any] = {}
    pending_data = {"snapshots": [{"connector": PORT, "backup_path": "/b.bin"}], "signals": {}}
    edit = {"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": DISPLAY.hex()}

    def spy_popen(cmd: list[str], **kwargs: Any) -> _FakePopen:
        captured_kwargs.update(kwargs)
        return _FakePopen([
            (json.dumps({"ok": True, "event": "pending", "data": pending_data}) + "\n").encode("utf-8"),
            (json.dumps({"ok": True, "event": "finished", "data": {"state": "reverted"}}) + "\n").encode("utf-8"),
        ])

    monkeypatch.setattr(subprocess, "Popen", spy_popen)
    with PolkitLiveTrialSession(helper_path="/h", pkexec_path="/p") as sess:
        assert sess.start([edit], 15) == pending_data
        assert sess.decide("undo") == {"state": "reverted"}
    assert captured_kwargs.get("stderr") is subprocess.DEVNULL

    # Real subprocess test: >80 KiB stdin payload (>64 KiB Linux pipe buffer) plus noisy stderr.
    monkeypatch.undo()
    helper_script = tmp_path / "echo_large_helper.py"
    helper_script.write_text(
        "import json, sys\n"
        "sys.stderr.write('x' * 100000)\n"
        "sys.stderr.flush()\n"
        "raw = sys.stdin.readline()\n"
        "req = json.loads(raw)\n"
        "sys.stdout.write(json.dumps({'ok': True, 'event': 'pending', 'data': {\n"
        "    'received_bytes': len(raw.encode('utf-8')),\n"
        "    'edit_count': len(req['payload']['edits']),\n"
        "}}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "cmd = json.loads(sys.stdin.readline())\n"
        "state = 'kept' if cmd.get('command') == 'keep' else 'reverted'\n"
        "sys.stdout.write(json.dumps({'ok': True, 'event': 'finished', 'data': {'state': state}}) + '\\n')\n"
        "sys.stdout.flush()\n",
        encoding="utf-8",
    )
    large_edid_hex = (DISPLAY * 8).hex()  # 4096 bytes -> 8192 hex chars per field
    large_edits = [
        {
            "connector": f"card0-DP-{idx}",
            "original_hex": large_edid_hex,
            "candidate_hex": large_edid_hex,
        }
        for idx in range(1, 7)
    ]
    with PolkitLiveTrialSession(
        pkexec_path=sys.executable,
        helper_path=str(helper_script),
        start_timeout=15.0,
        decide_timeout=15.0,
    ) as sess:
        started = sess.start(large_edits, 15)
        assert started["received_bytes"] > 80_000
        assert started["edit_count"] == 6
        finished = sess.decide("undo")
        assert finished == {"state": "reverted"}


def test_handle_live_session_write_trial_validates_candidate_before_write(monkeypatch):
    candidate = display_variant(130)
    validated: list[tuple[str, bytes, bytes]] = []

    def reject_stress(connector: str, original: bytes, cand: bytes) -> None:
        validated.append((connector, original, cand))
        raise ValueError("Vertical blanking below 150 us safety floor")

    def forbidden_write(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("write_trial must not be entered when validate_connector_candidate fails")

    monkeypatch.setattr(system, "validate_connector_candidate", reject_stress)
    monkeypatch.setattr(system, "write_trial", forbidden_write)

    payload = {
        "edits": [
            {
                "connector": PORT,
                "original_hex": DISPLAY.hex(),
                "candidate_hex": candidate.hex(),
            }
        ],
        "timeout_seconds": 15,
    }
    out = io.StringIO()
    rc = _polkit_helper.handle_live_session(
        "write_trial",
        payload,
        stdin_stream=io.StringIO(""),
        stdout_stream=out,
    )
    assert rc == 1
    assert validated == [(PORT, DISPLAY, candidate)]
    resp = json.loads(out.getvalue().strip())
    assert resp["ok"] is False and resp["status_code"] == 400 and resp["code"] == "invalid_request"
    assert "150 us" in resp["error"]


def test_helper_main_isolates_stdout_protocol_from_stray_prints(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    reading = SignalReading(
        connector=PORT,
        connected=True,
        enabled=True,
        width=1920,
        height=1080,
        refresh_hz=60.0,
        sources=("sysfs",),
        summary="1920×1080 @ 60.00 Hz",
    )

    def noisy_read(connector: str) -> SignalReading:
        print("STRAY NON-JSON STDOUT NOISE")
        return reading

    monkeypatch.setattr(_polkit_helper, "_read_live_signal", noisy_read)
    req = json.dumps({"op": "signal_read", "payload": {"connector": PORT}}) + "\n"

    # Explicit protocol stream stays isolated from sys.stdout prints.
    proto_out = io.StringIO()
    rc = _polkit_helper.main(["live"], stdin_stream=io.StringIO(req), stdout_stream=proto_out)
    assert rc == 0
    raw = proto_out.getvalue().strip()
    assert "STRAY NON-JSON STDOUT NOISE" not in raw
    parsed = json.loads(raw)
    assert parsed == {"ok": True, "event": "result", "data": reading.to_dict()}

    # Default stdout_stream=None isolates fd 1 protocol JSON from both Python print() and raw fd-1 writes.
    program = (
        "import os, sys\n"
        "from edid_wizard import _polkit_helper\n"
        "from edid_wizard._signal_contract import SignalReading\n"
        "os.geteuid = lambda: 0\n"
        "def noisy(connector):\n"
        "    print('STRAY PYTHON STDOUT', flush=True)\n"
        "    os.write(1, b'STRAY RAW FD1 NOISE\\n')\n"
        "    return SignalReading(connector=connector, connected=True, enabled=True, summary='OK')\n"
        "_polkit_helper._read_live_signal = noisy\n"
        "raise SystemExit(_polkit_helper.main(['live']))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-B", "-c", program],
        input=req,
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "STRAY PYTHON STDOUT" not in completed.stdout
    assert "STRAY RAW FD1 NOISE" not in completed.stdout
    sub_resp = json.loads(completed.stdout.strip())
    assert sub_resp["ok"] is True and sub_resp["event"] == "result" and sub_resp["data"]["connector"] == PORT


def test_handle_live_session_readonly_review_and_preflight_ops(tmp_path, monkeypatch):
    readonly_ops = ("review_recovery", "preflight_persist", "preflight_group")
    assert set(readonly_ops) <= LIVE_OPERATIONS

    # Persist scope must still reject all three read-only live ops with 403 scope_violation.
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    for op in readonly_ops:
        out = io.StringIO()
        rc = _polkit_helper.main(
            ["persist"],
            stdin_stream=io.StringIO(json.dumps({"op": op, "payload": {}}) + "\n"),
            stdout_stream=out,
        )
        assert rc == 1
        err = json.loads(out.getvalue().strip())
        assert err["ok"] is False and err["status_code"] == 403 and err["code"] == "scope_violation"

    candidate = display_variant(130)

    # 1. review_recovery under live scope
    backup_root = tmp_path / "backups"
    backup_root.mkdir()
    backup_root.chmod(0o755)
    monkeypatch.setattr(system, "_DEFAULT_BACKUP_DIR", str(backup_root))

    bin_path = backup_root / "trial.bin"
    bin_path.write_bytes(DISPLAY)
    bin_path.chmod(0o644)
    sidecar = bin_path.with_suffix(".override.json")
    sidecar.write_text("{}\n", encoding="utf-8")
    sidecar.chmod(0o644)

    snapshot = system.OverrideSnapshot(
        connector=PORT,
        original=DISPLAY,
        previous=None,
        backup_path=bin_path,
        applied=candidate,
        activate=True,
    )
    monkeypatch.setattr(system, "load_override_snapshot", lambda path: snapshot)
    monkeypatch.setattr(
        system,
        "review_restore_override",
        lambda saved: system.OverrideStatus(True, DISPLAY, candidate),
    )

    out_rev = io.StringIO()
    rc_rev = _polkit_helper.handle_live_session(
        "review_recovery",
        {
            "connector": PORT,
            "action": "restore",
            "backup_path": str(bin_path),
            "metadata_sha256": snapshot.metadata_sha256,
            "expected_candidate_sha256": digest(candidate),
        },
        stdin_stream=io.StringIO(""),
        stdout_stream=out_rev,
    )
    assert rc_rev == 0
    rev_msg = json.loads(out_rev.getvalue().strip())
    assert rev_msg["ok"] is True and rev_msg["event"] == "result"
    assert rev_msg["data"]["plan"]["action"] == "restore"
    assert rev_msg["data"]["plan"]["backup_path"] == str(bin_path)

    # 2. preflight_persist under live scope
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: DISPLAY)
    monkeypatch.setattr(persist, "preflight_install", lambda conn, method: ("systemd", None, None, False))
    monkeypatch.setattr(persist, "preflight_candidate", lambda *a, **kw: None)
    monkeypatch.setattr(persist, "planned_paths", lambda *a, **kw: [Path("/etc/systemd/system/edid.service")])

    out_pre = io.StringIO()
    rc_pre = _polkit_helper.handle_live_session(
        "preflight_persist",
        {
            "connector": PORT,
            "original_hex": DISPLAY.hex(),
            "candidate_hex": candidate.hex(),
            "method": "systemd",
            "grace": True,
        },
        stdin_stream=io.StringIO(""),
        stdout_stream=out_pre,
    )
    assert rc_pre == 0
    pre_msg = json.loads(out_pre.getvalue().strip())
    assert pre_msg["ok"] is True and pre_msg["event"] == "result"
    assert pre_msg["data"]["dry_run"] is True and pre_msg["data"]["method"] == "systemd"
    assert len(pre_msg["data"]["review_sha256"]) == 64

    # 3. preflight_group under live scope
    monkeypatch.setattr(persist, "preflight_group", lambda edits, **kw: "e" * 64)
    out_grp = io.StringIO()
    rc_grp = _polkit_helper.handle_live_session(
        "preflight_group",
        {
            "edits": [
                {"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": candidate.hex()},
                {"connector": "card0-DP-1", "original_hex": DISPLAY.hex(), "candidate_hex": candidate.hex()},
            ],
        },
        stdin_stream=io.StringIO(""),
        stdout_stream=out_grp,
    )
    assert rc_grp == 0
    grp_msg = json.loads(out_grp.getvalue().strip())
    assert grp_msg["ok"] is True and grp_msg["event"] == "result"
    assert grp_msg["data"]["plan_sha256"] == "e" * 64
    assert len(grp_msg["data"]["displays"]) == 2


def test_invoke_live_recovery_and_signal_helpers(monkeypatch):
    captured: list[tuple[list[str], bytes | None]] = []

    def make_popen(response_data: dict[str, Any]):
        def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeOneshotPopen:
            body = json.dumps({"ok": True, "event": "result", "data": response_data}) + "\n"
            proc = _FakeOneshotPopen(cmd, stdout=body.encode("utf-8"), returncode=0)
            orig_comm = proc.communicate

            def record_comm(input: bytes | None = None, timeout: float | None = None) -> tuple[bytes, bytes]:
                captured.append((cmd, input))
                return orig_comm(input=input, timeout=timeout)

            proc.communicate = record_comm  # type: ignore[method-assign]
            return proc

        return fake_popen

    monkeypatch.setattr(
        subprocess,
        "Popen",
        make_popen({"connector": PORT, "action": "restore", "recovery_verified": True}),
    )
    res = _polkit.invoke_live_recovery_helper(
        "restore_override",
        {
            "connector": PORT,
            "backup_path": "/var/lib/edid-wizard/backups/b.bin",
            "metadata_sha256": "a" * 64,
        },
        helper_path="/opt/edid-wizard/libexec/edid-wizard-live-helper",
        pkexec_path="/usr/bin/pkexec",
    )
    assert res == {"connector": PORT, "action": "restore", "recovery_verified": True}
    assert captured[-1][0] == ["/usr/bin/pkexec", "/opt/edid-wizard/libexec/edid-wizard-live-helper"]
    assert captured[-1][1] is not None
    assert json.loads(captured[-1][1].decode("utf-8"))["op"] == "restore_override"

    with pytest.raises(ValueError):
        _polkit.invoke_live_recovery_helper("persist", {}, helper_path="/h", pkexec_path="/p")

    sig_payload = SignalReading(
        connector=PORT,
        connected=True,
        enabled=True,
        width=3840,
        height=2160,
        refresh_hz=120.0,
        debugfs_enriched=True,
        sources=("sysfs", "debugfs"),
        summary="3840×2160 @ 120.00 Hz",
    ).to_dict()
    monkeypatch.setattr(subprocess, "Popen", make_popen(sig_payload))
    sig_res = _polkit.invoke_signal_helper(PORT, helper_path="/h", pkexec_path="/p")
    assert sig_res == sig_payload
    assert captured[-1][1] is not None
    assert json.loads(captured[-1][1].decode("utf-8")) == {"op": "signal_read", "payload": {"connector": PORT}}

    with pytest.raises(ValueError):
        _polkit.invoke_signal_helper("../bad", helper_path="/h", pkexec_path="/p")


def test_handle_persist_request_single_and_group(monkeypatch):
    candidate = display_variant(130)
    old_id = "11" * 16
    new_id = "22" * 16
    other_id = "33" * 16
    rem_id = "44" * 16

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: DISPLAY)
    monkeypatch.setattr(_polkit_helper, "validate_delivery", lambda conn, orig, cand: None)
    monkeypatch.setattr(persist._paths, "uses_systemd_udev", lambda: True)
    monkeypatch.setattr(persist, "planned_paths", lambda *a, **kw: [Path("/etc/systemd/system/edid.service")])

    # 1. systemd persist (also covers main(["persist"]) happy path, _persist_single, _serialize_install_result)
    systemd_calls: list[dict[str, Any]] = []

    def fake_install_systemd(connector: str, data: bytes, **kwargs: Any) -> persist.InstallResult:
        systemd_calls.append({"connector": connector, "data": data, **kwargs})
        return persist.InstallResult(
            True,
            Path("/etc/systemd/system/edid.service"),
            "configured",
            method="systemd",
            installation_id=new_id,
            activation="enabled",
            backup_path=Path("/var/lib/edid-wizard/backup.bin"),
            paths=[Path("/etc/systemd/system/edid.service")],
        )

    monkeypatch.setattr(persist, "preflight_install", lambda conn, method: ("systemd", None, None, False))
    monkeypatch.setattr(persist, "install_systemd_override", fake_install_systemd)

    out = io.StringIO()
    req = json.dumps({
        "op": "persist",
        "payload": {
            "connector": PORT,
            "original_hex": DISPLAY.hex(),
            "candidate_hex": candidate.hex(),
            "method": "systemd",
            "grace": True,
            "previous_installation_id": old_id,
        },
    }) + "\n"
    assert _polkit_helper.main(["persist"], stdin_stream=io.StringIO(req), stdout_stream=out) == 0
    msg = json.loads(out.getvalue().strip())
    assert msg["ok"] is True and msg["event"] == "result"
    assert msg["data"]["method"] == "systemd"
    assert msg["data"]["installation_id"] == new_id
    assert msg["data"]["pending_confirmation"] is True
    assert systemd_calls[0]["expected_previous_installation_id"] == old_id

    # 2. udev oneshot persist
    udev_calls: list[dict[str, Any]] = []

    def fake_install_udev(connector: str, data: bytes, **kwargs: Any) -> persist.InstallResult:
        udev_calls.append({"connector": connector, **kwargs})
        return persist.InstallResult(
            True,
            Path("/etc/udev/rules.d/99-edid.rules"),
            "configured",
            method="udev",
            installation_id=new_id,
            activation="applied",
            apply_verified=True,
            backup_path=Path("/var/lib/edid-wizard/udev.bin"),
            paths=[Path("/etc/udev/rules.d/99-edid.rules")],
        )

    monkeypatch.setattr(persist, "preflight_install", lambda conn, method: ("udev", None, None, False))
    monkeypatch.setattr(persist, "install_udev_override", fake_install_udev)
    udev_res = _polkit_helper.handle_persist_request(
        "persist",
        {
            "connector": PORT,
            "original_hex": DISPLAY.hex(),
            "candidate_hex": candidate.hex(),
            "method": "udev",
            "oneshot": True,
        },
    )
    assert udev_res["method"] == "udev" and udev_res["oneshot"] is True and udev_res["apply_verified"] is True
    assert udev_calls[0]["oneshot"] is True

    # 3. firmware persist with matching review_sha256
    loader = object()
    image = type("FakeImage", (), {"target_image_releases": lambda self: ()})()
    monkeypatch.setattr(persist, "preflight_install", lambda conn, method: ("firmware", loader, image, True))
    expected_plan = persist.installation_review(
        PORT,
        DISPLAY,
        candidate,
        previous=None,
        method="firmware",
        grace=True,
        oneshot=False,
        loader=loader,
        image=image,
        recovery=True,
    )
    fw_calls: list[dict[str, Any]] = []

    def fake_install_fw(connector: str, data: bytes, **kwargs: Any) -> persist.InstallResult:
        fw_calls.append({"connector": connector, **kwargs})
        return persist.InstallResult(
            True,
            Path("/lib/firmware/edid/edid.bin"),
            "configured",
            method="firmware",
            installation_id=new_id,
            activation="image_verified",
            backup_path=Path("/var/lib/edid-wizard/fw.bin"),
            paths=[Path("/lib/firmware/edid/edid.bin")],
        )

    monkeypatch.setattr(persist, "install_firmware_edid", fake_install_fw)
    fw_res = _polkit_helper.handle_persist_request(
        "persist",
        {
            "connector": PORT,
            "original_hex": DISPLAY.hex(),
            "candidate_hex": candidate.hex(),
            "method": "firmware",
            "grace": True,
            "review_sha256": expected_plan.sha256,
        },
    )
    assert fw_res["method"] == "firmware" and fw_res["review_sha256"] == expected_plan.sha256
    assert fw_calls[0]["review_sha256"] == expected_plan.sha256

    # 4. persist_group with replacements and removals (covers _persist_group & _removal_entries)
    group_calls: list[dict[str, Any]] = []

    def fake_install_group(edits: list[system.DisplayEdit], **kwargs: Any) -> list[persist.InstallResult]:
        group_calls.append({"edits": edits, **kwargs})
        return [
            persist.InstallResult(
                True,
                Path(f"/etc/systemd/system/{edit.connector}.service"),
                "configured",
                method="systemd",
                installation_id=ident,
                activation="enabled",
                backup_path=Path(f"/var/lib/edid-wizard/{edit.connector}.bin"),
                paths=[Path(f"/etc/systemd/system/{edit.connector}.service")],
            )
            for edit, ident in zip(edits, (new_id, other_id), strict=True)
        ]

    monkeypatch.setattr(persist, "install_group", fake_install_group)
    grp_res = _polkit_helper.handle_persist_request(
        "persist_group",
        {
            "edits": [
                {"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": candidate.hex()},
                {"connector": "card0-DP-1", "original_hex": DISPLAY.hex(), "candidate_hex": candidate.hex()},
            ],
            "previous_ids": {PORT: old_id},
            "removals": [{"connector": "card0-DP-2", "installation_id": rem_id}],
            "review_sha256": "b" * 64,
        },
    )
    assert len(grp_res["displays"]) == 2
    assert grp_res["displays"][0]["installation_id"] == new_id
    assert grp_res["removals"] == [{"connector": "card0-DP-2", "installation_id": rem_id}]
    assert group_calls[0]["previous_ids"] == {PORT: old_id}
    assert group_calls[0]["removals"] == [("card0-DP-2", rem_id)]

    # Scope violation directly on handle_persist_request
    with pytest.raises(_polkit_helper._HelperStatusError) as scope_err:
        _polkit_helper.handle_persist_request("write_trial", {})
    assert scope_err.value.status_code == 403 and scope_err.value.code == "scope_violation"


def test_handle_persist_request_unpersist_confirm_and_retry_reload(monkeypatch):
    id1 = "aa" * 16
    id2 = "bb" * 16

    # 1. unpersist single across systemd, udev, firmware
    for method, remover_name in (
        ("systemd", "remove_systemd_override"),
        ("udev", "remove_udev_override"),
        ("firmware", "remove_firmware_edid"),
    ):
        removed: list[tuple[str, bool, str | None]] = []
        monkeypatch.setattr(
            persist,
            "get_persistence_status",
            lambda conn, m=method: {"installed_method": m, "installation_id": id1},
        )
        monkeypatch.setattr(
            persist,
            remover_name,
            lambda conn, *, confirm, expected_installation_id=None, r=removed: (
                r.append((conn, confirm, expected_installation_id)) or True
            ),
        )
        res = _polkit_helper.handle_persist_request(
            "unpersist",
            {"connector": PORT, "installation_id": id1, "method": method},
        )
        assert res == {
            "success": True,
            "connector": PORT,
            "method": method,
            "installation_id": id1,
            "action": "removed",
        }
        assert removed == [(PORT, True, id1)]

    # Invalid installation_id rejected via _installation_id
    with pytest.raises(ValueError, match="installation_id"):
        _polkit_helper.handle_persist_request("unpersist", {"connector": PORT, "installation_id": "not-hex"})

    # 2. unpersist_group (exercises both dict and [connector, id] entry shapes in _removal_entries)
    group_removed: list[tuple[list[tuple[str, str]], bool, str]] = []
    monkeypatch.setattr(
        persist,
        "remove_group",
        lambda items, *, confirm, review_sha256: group_removed.append((list(items), confirm, review_sha256)),
    )
    ug_res = _polkit_helper.handle_persist_request(
        "unpersist_group",
        {
            "installations": [{"connector": PORT, "installation_id": id1}, ["card0-DP-1", id2]],
            "review_sha256": "c" * 64,
        },
    )
    assert ug_res["success"] is True and len(ug_res["installations"]) == 2
    assert group_removed == [([(PORT, id1), ("card0-DP-1", id2)], True, "c" * 64)]

    # 3. confirm (both grace and oneshot)
    grace_calls: list[tuple[str, bool, str | None]] = []
    monkeypatch.setattr(
        persist,
        "get_persistence_status",
        lambda conn: {
            "installed_method": "systemd",
            "installation_id": id1,
            "pending_confirmation": True,
            "udev_oneshot": False,
        },
    )
    monkeypatch.setattr(
        persist,
        "confirm_grace",
        lambda conn, *, confirm, expected_installation_id=None: (
            grace_calls.append((conn, confirm, expected_installation_id)) or True
        ),
    )
    c_grace = _polkit_helper.handle_persist_request("confirm", {"connector": PORT, "installation_id": id1})
    assert c_grace["action"] == "confirmed" and c_grace["method"] == "systemd"
    assert grace_calls == [(PORT, True, id1)]

    oneshot_calls: list[tuple[str, bool, str | None]] = []
    monkeypatch.setattr(
        persist,
        "get_persistence_status",
        lambda conn: {
            "installed_method": "udev",
            "installation_id": id2,
            "pending_confirmation": True,
            "udev_oneshot": True,
        },
    )
    monkeypatch.setattr(
        persist,
        "confirm_oneshot",
        lambda conn, *, confirm, expected_installation_id=None: (
            oneshot_calls.append((conn, confirm, expected_installation_id)) or True
        ),
    )
    c_once = _polkit_helper.handle_persist_request(
        "confirm",
        {"connector": PORT, "installation_id": id2, "oneshot": True},
    )
    assert c_once["action"] == "confirmed" and c_once["method"] == "udev"
    assert oneshot_calls == [(PORT, True, id2)]

    # 4. retry_service_reload
    reload_calls: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(
        persist,
        "retry_service_reload",
        lambda conn, *, expected_recovery_id, confirm: reload_calls.append((conn, expected_recovery_id, confirm)),
    )
    rr_res = _polkit_helper.handle_persist_request(
        "retry_service_reload",
        {"connector": PORT, "recovery_id": "d" * 64},
    )
    assert rr_res == {"success": True, "connector": PORT, "action": "service_reloaded"}
    assert reload_calls == [(PORT, "d" * 64, True)]


def test_polkit_status_setuid_and_non_usr_prefix_hint(tmp_path, monkeypatch):
    policy_dir, libexec_dir, fake_pkexec = _setup_valid_polkit(tmp_path, monkeypatch)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)

    orig_stat = Path.stat

    def non_setuid_stat(self: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        res = orig_stat(self, *args, **kwargs)
        if self == fake_pkexec:
            return os.stat_result((
                stat.S_IFREG | 0o755,
                res.st_ino,
                res.st_dev,
                res.st_nlink,
                0,
                0,
                res.st_size,
                res.st_atime,
                res.st_mtime,
                res.st_ctime,
            ))
        return res

    monkeypatch.setattr(Path, "stat", non_setuid_stat)
    no_suid = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=str(libexec_dir),
        pkexec_path=str(fake_pkexec),
        check_root_trust=True,
    )
    assert no_suid.available is False and no_suid.reason == "pkexec_not_setuid"
    assert no_suid.pkexec_path is None

    # Restore stat and verify non-/usr prefix hint when system helpers exist.
    monkeypatch.setattr(Path, "stat", orig_stat)
    venv_libexec = tmp_path / "venv" / "libexec"
    monkeypatch.setattr(_polkit, "default_libexec_dir", lambda python_path=None: venv_libexec)
    monkeypatch.setattr(_polkit, "_SYSTEM_LIBEXEC_DIR", libexec_dir)
    hinted = polkit_status(
        policy_dir=str(policy_dir),
        libexec_dir=None,
        pkexec_path=str(fake_pkexec),
        check_root_trust=False,
    )
    assert hinted.available is False and hinted.reason == "helpers_in_system_prefix"


def test_invoke_new_live_inspection_and_preflight_helpers(monkeypatch):
    captured: list[tuple[str, dict[str, Any]]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeOneshotPopen:
        body = json.dumps({"ok": True, "event": "result", "data": {"ok_marker": True}}) + "\n"
        proc = _FakeOneshotPopen(cmd, stdout=body.encode("utf-8"), returncode=0)

        def record_comm(input: bytes | None = None, timeout: float | None = None) -> tuple[bytes, bytes]:
            assert input is not None
            parsed = json.loads(input.decode("utf-8"))
            captured.append((parsed["op"], parsed["payload"]))
            return body.encode("utf-8"), b""

        proc.communicate = record_comm  # type: ignore[method-assign]
        return proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    inst_id = "ab" * 16
    sha = "cd" * 32
    kwargs = {"helper_path": "/h", "pkexec_path": "/p"}

    assert _polkit.invoke_persist_status_helper(PORT, loaded_hex=DISPLAY.hex(), include_pre_install=True, **kwargs) == {
        "ok_marker": True
    }
    assert _polkit.invoke_list_installations_helper(**kwargs) == {"ok_marker": True}
    assert _polkit.invoke_installation_original_helper(PORT, inst_id, sha, **kwargs) == {"ok_marker": True}
    assert _polkit.invoke_override_status_helper(PORT, sha256=sha, **kwargs) == {"ok_marker": True}
    assert _polkit.invoke_validate_delivery_helper(PORT, DISPLAY.hex(), DISPLAY.hex(), **kwargs) == {
        "ok_marker": True
    }
    assert _polkit.invoke_preflight_removal_helper(
        [{"connector": PORT, "installation_id": inst_id}, {"connector": "card0-DP-1", "installation_id": "ef" * 16}],
        **kwargs,
    ) == {"ok_marker": True}

    assert captured == [
        (
            "persist_status",
            {"connector": PORT, "include_pre_install": True, "loaded_hex": DISPLAY.hex()},
        ),
        ("list_installations", {}),
        ("installation_original", {"connector": PORT, "installation_id": inst_id, "sha256": sha}),
        ("override_status", {"connector": PORT, "sha256": sha}),
        ("validate_delivery", {"connector": PORT, "active_hex": DISPLAY.hex(), "candidate_hex": DISPLAY.hex()}),
        (
            "preflight_removal",
            {
                "removals": [
                    {"connector": PORT, "installation_id": inst_id},
                    {"connector": "card0-DP-1", "installation_id": "ef" * 16},
                ]
            },
        ),
    ]

    with pytest.raises(ValueError):
        _polkit.invoke_installation_original_helper(PORT, "bad", sha, **kwargs)
    with pytest.raises(ValueError):
        _polkit.invoke_override_status_helper(PORT, sha256="bad", **kwargs)
    with pytest.raises(ValueError):
        _polkit.invoke_persist_status_helper("../bad", **kwargs)


def test_handle_live_session_new_inspection_and_preflight_ops(monkeypatch):
    candidate = display_variant(130)
    inst_id = "12" * 16
    other_id = "34" * 16
    pre_sha = digest(DISPLAY)
    cand_sha = digest(candidate)

    # 1. persist_status
    status_calls: list[tuple[str, str | None, bool]] = []

    def fake_status(
        connector: str,
        *,
        loaded_hex: str | None = None,
        include_pre_install: bool = False,
    ) -> dict[str, Any]:
        status_calls.append((connector, loaded_hex, include_pre_install))
        return {
            "installation_id": inst_id,
            "pre_install_sha256": pre_sha,
            "pre_install_hex": DISPLAY.hex() if include_pre_install else None,
            "state_label": "active_matches_persisted",
        }

    monkeypatch.setattr(persist, "get_persistence_status", fake_status)
    out = io.StringIO()
    assert (
        _polkit_helper.handle_live_session(
            "persist_status",
            {"connector": PORT, "loaded_hex": candidate.hex(), "include_pre_install": True},
            stdin_stream=io.StringIO(""),
            stdout_stream=out,
        )
        == 0
    )
    msg = json.loads(out.getvalue().strip())
    assert msg["ok"] is True and msg["data"]["connector"] == PORT
    assert msg["data"]["installation_id"] == inst_id
    assert status_calls == [(PORT, candidate.hex(), True)]

    # 2. list_installations
    monkeypatch.setattr(persist, "list_installations", lambda: [PORT, "card0-DP-1"])
    out = io.StringIO()
    assert (
        _polkit_helper.handle_live_session(
            "list_installations",
            {},
            stdin_stream=io.StringIO(""),
            stdout_stream=out,
        )
        == 0
    )
    assert json.loads(out.getvalue().strip())["data"] == {"connectors": [PORT, "card0-DP-1"]}

    # 3. installation_original (success + 409 mismatch)
    out = io.StringIO()
    assert (
        _polkit_helper.handle_live_session(
            "installation_original",
            {"connector": PORT, "installation_id": inst_id, "sha256": pre_sha},
            stdin_stream=io.StringIO(""),
            stdout_stream=out,
        )
        == 0
    )
    assert json.loads(out.getvalue().strip())["data"] == {
        "connector": PORT,
        "installation_id": inst_id,
        "sha256": pre_sha,
        "edid_hex": DISPLAY.hex(),
    }

    out = io.StringIO()
    assert (
        _polkit_helper.handle_live_session(
            "installation_original",
            {"connector": PORT, "installation_id": inst_id, "sha256": "0" * 64},
            stdin_stream=io.StringIO(""),
            stdout_stream=out,
        )
        == 1
    )
    err = json.loads(out.getvalue().strip())
    assert err["status_code"] == 409 and err["code"] == "confirmation_refused"

    # 4. override_status (summary + verified override_hex + 409 mismatch)
    monkeypatch.setattr(
        system,
        "override_status",
        lambda conn, allow_empty=False: system.OverrideStatus(True, DISPLAY, candidate),
    )
    out = io.StringIO()
    assert (
        _polkit_helper.handle_live_session(
            "override_status",
            {"connector": PORT, "sha256": cand_sha},
            stdin_stream=io.StringIO(""),
            stdout_stream=out,
        )
        == 0
    )
    ov_data = json.loads(out.getvalue().strip())["data"]
    assert ov_data["override_sha256"] == cand_sha and ov_data["override_hex"] == candidate.hex()

    out = io.StringIO()
    assert (
        _polkit_helper.handle_live_session(
            "override_status",
            {"connector": PORT, "sha256": "f" * 64},
            stdin_stream=io.StringIO(""),
            stdout_stream=out,
        )
        == 1
    )
    assert json.loads(out.getvalue().strip())["status_code"] == 409

    # 5. validate_delivery
    monkeypatch.setattr(_polkit_helper, "validate_delivery", lambda conn, act, cand: inst_id)
    out = io.StringIO()
    assert (
        _polkit_helper.handle_live_session(
            "validate_delivery",
            {"connector": PORT, "active_hex": DISPLAY.hex(), "candidate_hex": candidate.hex()},
            stdin_stream=io.StringIO(""),
            stdout_stream=out,
        )
        == 0
    )
    assert json.loads(out.getvalue().strip())["data"] == {"replacement_id": inst_id}

    # 6. preflight_removal
    monkeypatch.setattr(persist, "preflight_removal", lambda items: "9" * 64)
    out = io.StringIO()
    assert (
        _polkit_helper.handle_live_session(
            "preflight_removal",
            {
                "removals": [
                    {"connector": PORT, "installation_id": inst_id},
                    {"connector": "card0-DP-1", "installation_id": other_id},
                ]
            },
            stdin_stream=io.StringIO(""),
            stdout_stream=out,
        )
        == 0
    )
    assert json.loads(out.getvalue().strip())["data"] == {
        "review_sha256": "9" * 64,
        "removals": [
            {"connector": PORT, "installation_id": inst_id},
            {"connector": "card0-DP-1", "installation_id": other_id},
        ],
    }


def test_helper_failure_details_and_install_failed_preserve_actionable_text(monkeypatch):
    _, code, msg, _ = _polkit_helper._failure_details(BootloaderInvocationError("grub-mkconfig exited 1"))
    assert code == "bootloader_error" and "grub-mkconfig exited 1" in msg

    _, code, msg, _ = _polkit_helper._failure_details(InitramfsRegenerateError("dracut permission denied"))
    assert code == "initramfs_error" and "dracut permission denied" in msg

    _, code, msg, _ = _polkit_helper._failure_details(OSError(errno.ENOSPC, "No space left on device"))
    assert code == "system_error" and "No space left on device" in msg

    candidate = display_variant(130)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda conn: DISPLAY)
    monkeypatch.setattr(_polkit_helper, "validate_delivery", lambda conn, orig, cand: None)
    monkeypatch.setattr(persist, "preflight_install", lambda conn, method: ("systemd", None, None, False))
    monkeypatch.setattr(persist, "planned_paths", lambda *a, **kw: [Path("/etc/systemd/system/edid.service")])
    monkeypatch.setattr(
        persist,
        "install_systemd_override",
        lambda *a, **kw: persist.InstallResult(
            False,
            Path("/etc/systemd/system/edid.service"),
            "configured",
            errors=["systemctl enable failed: access denied"],
        ),
    )
    with pytest.raises(_polkit_helper._HelperStatusError) as exc_info:
        _polkit_helper.handle_persist_request(
            "persist",
            {
                "connector": PORT,
                "original_hex": DISPLAY.hex(),
                "candidate_hex": candidate.hex(),
                "method": "systemd",
                "grace": True,
            },
        )
    assert exc_info.value.code == "install_failed"
    assert "systemctl enable failed" in str(exc_info.value)


def test_helper_restore_and_bypass_inline_hash_checks(tmp_path, monkeypatch):
    candidate = display_variant(130)
    backup_root = tmp_path / "backups"
    backup_root.mkdir()
    backup_root.chmod(0o755)
    monkeypatch.setattr(system, "_DEFAULT_BACKUP_DIR", str(backup_root))

    bin_path = backup_root / "trial.bin"
    bin_path.write_bytes(DISPLAY)
    bin_path.chmod(0o644)
    sidecar = bin_path.with_suffix(".override.json")
    sidecar.write_text("{}\n", encoding="utf-8")
    sidecar.chmod(0o644)

    snapshot = system.OverrideSnapshot(
        connector=PORT,
        original=DISPLAY,
        previous=None,
        backup_path=bin_path,
        applied=candidate,
        endpoint=(10, 20),
        activate=True,
    )
    current = system.OverrideStatus(True, DISPLAY, candidate, endpoint=snapshot.endpoint)
    monkeypatch.setattr(system, "load_override_snapshot", lambda path: snapshot)
    monkeypatch.setattr(system, "review_restore_override", lambda saved, activate=False: current)
    monkeypatch.setattr(system, "restore_override", lambda *a, **kw: None)
    monkeypatch.setattr(
        system,
        "review_bypass",
        lambda conn: system.BypassReview(PORT, snapshot.endpoint, current, True, None, (1, 2)),
    )
    monkeypatch.setattr(system, "bypass_override", lambda *a, **kw: (current, bin_path))

    res = _polkit_helper._handle_restore_override({
        "connector": PORT,
        "backup_path": str(bin_path),
        "metadata_sha256": snapshot.metadata_sha256,
        "expected_candidate_sha256": digest(candidate),
        "expected_original_sha256": digest(DISPLAY),
        "expected_override_sha256": digest(candidate),
    })
    assert res["recovery_verified"] is True

    with pytest.raises(_polkit_helper._HelperStatusError) as mismatch:
        _polkit_helper._handle_restore_override({
            "connector": PORT,
            "backup_path": str(bin_path),
            "metadata_sha256": snapshot.metadata_sha256,
            "expected_override_sha256": "0" * 64,
        })
    assert mismatch.value.status_code == 409 and mismatch.value.code == "confirmation_refused"

    b_res = _polkit_helper._handle_bypass_override({
        "connector": PORT,
        "backup_path": str(bin_path),
        "metadata_sha256": snapshot.metadata_sha256,
        "expected_candidate_sha256": digest(candidate),
        "expected_original_sha256": digest(DISPLAY),
        "expected_override_sha256": digest(candidate),
    })
    assert b_res["recovery_verified"] is True


def test_helper_trial_session_context_and_clear_quarantine_validation(tmp_path, monkeypatch):
    candidate = display_variant(130)
    snapshot = system.OverrideSnapshot(
        connector=PORT,
        original=DISPLAY,
        previous=None,
        backup_path=tmp_path / "b.bin",
        applied=candidate,
        activate=True,
    )
    captured: list[dict[str, Any]] = []

    @contextmanager
    def fake_write_trial(
        connector: str,
        data: bytes,
        *,
        confirm: bool,
        activate: bool,
        expected_original: bytes,
        expected_override: bytes | None = None,
        trial_timeout: float | None = None,
        session_context: dict[str, Any] | None = None,
        clear_quarantine: bool = False,
    ):
        captured.append({
            "trial_timeout": trial_timeout,
            "session_context": session_context,
            "clear_quarantine": clear_quarantine,
        })
        yield snapshot, lambda: None

    monkeypatch.setattr(system, "write_trial", fake_write_trial)
    monkeypatch.setattr(_polkit_helper, "_read_live_signal", lambda conn: None)

    out = io.StringIO()
    rc = _polkit_helper.handle_live_session(
        "write_trial",
        {
            "edits": [
                {
                    "connector": PORT,
                    "original_hex": DISPLAY.hex(),
                    "candidate_hex": candidate.hex(),
                }
            ],
            "timeout_seconds": 15,
            "session_uid": 1000,
            "session_env": {
                "WAYLAND_DISPLAY": "wayland-1",
                "XDG_RUNTIME_DIR": "/run/user/1000",
                "LD_PRELOAD": "/evil.so",
                "PATH": "/tmp",
            },
            "clear_quarantine": True,
        },
        stdin_stream=io.StringIO('{"command":"undo"}\n'),
        stdout_stream=out,
    )
    assert rc == 0
    assert captured == [{
        "trial_timeout": 15.0,
        "session_context": {
            "session_uid": 1000,
            "session_env": {
                "WAYLAND_DISPLAY": "wayland-1",
                "XDG_RUNTIME_DIR": "/run/user/1000",
            },
        },
        "clear_quarantine": True,
    }]

    for bad_uid in (True, 0, -1, "1000"):
        with pytest.raises(ValueError, match="session_uid"):
            _polkit_helper._parse_trial_options({"session_uid": bad_uid})

    with pytest.raises(ValueError, match="session_env"):
        _polkit_helper._parse_trial_options({"session_env": {"DISPLAY": ":0\x00bad"}})


# ---------------------------------------------------------------------------
# Stage 2 Lane 2B — reasons, reset-all RPC, exit 127, deadline & replay
# ---------------------------------------------------------------------------


def test_describe_polkit_reason_covers_all_reasons():
    reasons = (
        "ready",
        "pkexec_missing",
        "pkexec_not_setuid",
        "policy_missing",
        "policy_unreadable",
        "policy_mismatch",
        "policy_untrusted",
        "helpers_missing",
        "helpers_unreadable",
        "helpers_untrusted",
        "helpers_not_executable",
        "helpers_in_system_prefix",
        "already_root",
        "unsupported_platform",
        "invalid_paths",
        "unknown_future_reason",
    )
    for reason in reasons:
        text = _polkit.describe_polkit_reason(reason)
        assert isinstance(text, str) and len(text) > 15
        assert "/usr/" not in text and "/opt/" not in text and "/home/" not in text
    assert "pkexec" in _polkit.describe_polkit_reason("pkexec_missing").lower()
    assert "setuid" in _polkit.describe_polkit_reason("pkexec_not_setuid").lower()
    assert "install-polkit --dry-run" in _polkit.describe_polkit_reason("policy_missing")
    assert "install-polkit --dry-run" in _polkit.describe_polkit_reason("helpers_missing")
    assert "not needed" in _polkit.describe_polkit_reason("already_root").lower()


def test_invoke_and_handle_preflight_reset_all_and_reset_all(monkeypatch):
    digest_hex = "ab" * 32
    entry = ResetEntry(
        connector=PORT,
        outcome="reviewed",
        method="systemd",
        installation_id="11" * 16,
        mode="ordinary",
        backups=("/var/lib/edid-wizard/backups/a.bin",),
    )
    preview_report = ResetReport(installations=(entry,), review_sha256=digest_hex)
    removed_entry = ResetEntry(
        connector=PORT,
        outcome="removed",
        method="systemd",
        installation_id="11" * 16,
        mode="ordinary",
        backups=("/var/lib/edid-wizard/backups/a.bin",),
    )
    removed_report = ResetReport(installations=(removed_entry,), review_sha256=digest_hex)

    monkeypatch.setattr(persist, "preflight_reset_all", lambda: preview_report)
    reset_calls: list[tuple[bool, str]] = []

    def fake_reset_all(*, confirm: bool = False, review_sha256: str) -> ResetReport:
        reset_calls.append((confirm, review_sha256))
        return removed_report

    monkeypatch.setattr(persist, "reset_all", fake_reset_all)

    # Helper handlers reject extra fields (no arbitrary paths from stdin) and unconfirmed reset.
    with pytest.raises(ValueError, match="Unexpected field"):
        _polkit_helper._handle_preflight_reset_all({"roots": "/tmp/evil"})
    out_extra = io.StringIO()
    assert _polkit_helper.handle_live_session(
        "preflight_reset_all",
        {"roots": "/tmp/evil"},
        stdin_stream=io.StringIO(""),
        stdout_stream=out_extra,
    ) == 1
    assert json.loads(out_extra.getvalue().strip())["code"] == "invalid_request"

    out_pre = io.StringIO()
    assert _polkit_helper.handle_live_session(
        "preflight_reset_all",
        {},
        stdin_stream=io.StringIO(""),
        stdout_stream=out_pre,
    ) == 0
    pre_data = json.loads(out_pre.getvalue().strip())["data"]
    assert pre_data["ok"] is True and pre_data["dry_run"] is True and pre_data["removed"] == 0
    assert pre_data["review_sha256"] == digest_hex
    assert pre_data["installations"][0]["connector"] == PORT

    with pytest.raises(ConfirmGateError):
        _polkit_helper.handle_persist_request("reset_all", {"confirm": False, "review_sha256": digest_hex})
    with pytest.raises(ValueError, match="Unexpected field"):
        _polkit_helper.handle_persist_request(
            "reset_all",
            {"confirm": True, "review_sha256": digest_hex, "roots": "/tmp/evil"},
        )
    res = _polkit_helper.handle_persist_request("reset_all", {"confirm": True, "review_sha256": digest_hex})
    assert res["ok"] is True and res["dry_run"] is False and res["removed"] == 1
    assert res["installations"][0]["outcome"] == "removed"
    assert reset_calls == [(True, digest_hex)]

    # RPC client wrappers validate digest and send exact allowlisted payloads.
    captured: list[tuple[str, dict[str, Any]]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeOneshotPopen:
        proc = _FakeOneshotPopen(cmd, stdout=b"", returncode=0)

        def record_comm(input: bytes | None = None, timeout: float | None = None) -> tuple[bytes, bytes]:
            assert input is not None
            parsed = json.loads(input.decode("utf-8"))
            captured.append((parsed["op"], parsed["payload"]))
            body = json.dumps({"ok": True, "event": "result", "data": {"ok": True}}) + "\n"
            return body.encode("utf-8"), b""

        proc.communicate = record_comm  # type: ignore[method-assign]
        return proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    assert _polkit.invoke_preflight_reset_all_helper(helper_path="/h", pkexec_path="/p") == {"ok": True}
    assert _polkit.invoke_reset_all_helper(digest_hex, helper_path="/h", pkexec_path="/p") == {"ok": True}
    assert captured == [
        ("preflight_reset_all", {}),
        ("reset_all", {"review_sha256": digest_hex, "confirm": True}),
    ]
    with pytest.raises(ValueError, match="review_sha256"):
        _polkit.invoke_reset_all_helper("short", helper_path="/h", pkexec_path="/p")


def test_polkit_exit_127_helper_health_secret_redaction_and_after_pending(tmp_path, monkeypatch):
    missing_helper = str(tmp_path / "missing-helper")
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda cmd, **kw: _FakeOneshotPopen(
            cmd,
            stdout=b"",
            stderr=b"auth failed password=supersecret token:abc123",
            returncode=127,
        ),
    )
    with pytest.raises(PolkitHelperError) as exc_info:
        invoke_persist_helper("confirm", {"connector": PORT}, helper_path=missing_helper, pkexec_path="/p")
    err_msg = str(exc_info.value)
    assert exc_info.value.code == "polkit_auth_failed"
    assert "supersecret" not in err_msg and "abc123" not in err_msg
    assert "[redacted]" in err_msg
    assert "missing" in err_msg.lower()
    assert "supersecret" not in exc_info.value.payload["stderr"]

    # After pending, exit 126 or 127 during decide() must never claim "No changes were made."
    edit = {"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": DISPLAY.hex()}
    pending_line = (
        json.dumps({"ok": True, "event": "pending", "data": {"snapshots": [], "signals": {}}}) + "\n"
    ).encode("utf-8")
    finished_line = (
        json.dumps({"ok": True, "event": "finished", "data": {"state": "reverted"}}) + "\n"
    ).encode("utf-8")
    for code in (126, 127):
        proc = _FakePopen([pending_line, finished_line], returncode=code)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, p=proc, **kw: p)
        with (
            pytest.raises(PolkitHelperError) as after_err,
            PolkitLiveTrialSession(helper_path=missing_helper, pkexec_path="/p") as sess,
        ):
            sess.start([edit], 15)
            sess.decide("undo")
        assert after_err.value.code == "polkit_helper_failed"
        assert "No changes were made" not in str(after_err.value)
        assert "override-status" in str(after_err.value)


def test_helper_pending_deadline_metadata_and_baseline_replay_warning(tmp_path, monkeypatch):
    candidate = display_variant(130)
    snapshot = system.OverrideSnapshot(
        connector=PORT,
        original=DISPLAY,
        previous=None,
        backup_path=tmp_path / "replay.bin",
        applied=candidate,
        activate=True,
    )

    @contextmanager
    def fake_write_trial(
        connector: str,
        data: bytes,
        *,
        confirm: bool,
        activate: bool,
        expected_original: bytes,
        expected_override: bytes | None = None,
        trial_timeout: float | None = None,
    ):
        try:
            yield snapshot, lambda: None
        finally:
            object.__setattr__(snapshot, "emergency_baseline_replayed", True)

    monkeypatch.setattr(system, "write_trial", fake_write_trial)
    monkeypatch.setattr(_polkit_helper, "_read_live_signal", lambda _conn: None)

    out = io.StringIO()
    rc = _polkit_helper.handle_live_session(
        "write_trial",
        {
            "edits": [{"connector": PORT, "original_hex": DISPLAY.hex(), "candidate_hex": candidate.hex()}],
            "timeout_seconds": 15,
        },
        stdin_stream=io.StringIO('{"command":"undo"}\n'),
        stdout_stream=out,
    )
    assert rc == 0
    pending, finished = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    pdata = pending["data"]
    assert pdata["timeout_seconds"] == 15
    assert pdata["decision_grace_seconds"] == 1.5
    assert pdata["deadline_monotonic"] == pytest.approx(pdata["emitted_monotonic"] + 15.0)
    assert finished["data"]["state"] == "reverted"
    assert finished["data"]["emergency_baseline_replayed"] == [PORT]
    assert "clear-override" in finished["data"]["warning"]
    assert _polkit_helper._decision_grace_seconds(1) == pytest.approx(0.2)


# ---------------------------------------------------------------------------
# Audit regressions — D1.8, A1.4, A2.1, A2.15
# ---------------------------------------------------------------------------


def test_authoritative_invoker_uid_rejects_root_non_ascii_and_malformed_pkexec(monkeypatch):
    monkeypatch.delenv("PKEXEC_UID", raising=False)
    monkeypatch.delenv("SUDO_UID", raising=False)
    assert _polkit_helper._authoritative_invoker_uid() is None

    # PKEXEC_UID=0, non-ASCII digits, or empty/whitespace/malformed values must never fall back to SUDO_UID.
    monkeypatch.setenv("SUDO_UID", "1001")
    for bad_pkexec in ("0", "١٠٠٠", "", " ", "abc", "-1", " 1000"):
        monkeypatch.setenv("PKEXEC_UID", bad_pkexec)
        assert _polkit_helper._authoritative_invoker_uid() is None

    # Absent PKEXEC_UID with valid SUDO_UID resolves SUDO_UID; invalid SUDO_UID returns None.
    monkeypatch.delenv("PKEXEC_UID", raising=False)
    assert _polkit_helper._authoritative_invoker_uid() == 1001
    for bad_sudo in ("0", "١٠٠٠", "", " ", "abc"):
        monkeypatch.setenv("SUDO_UID", bad_sudo)
        assert _polkit_helper._authoritative_invoker_uid() is None

    # Valid PKEXEC_UID resolves directly and takes precedence over SUDO_UID.
    monkeypatch.setenv("SUDO_UID", "1001")
    monkeypatch.setenv("PKEXEC_UID", "1000")
    assert _polkit_helper._authoritative_invoker_uid() == 1000


def test_parse_trial_options_fails_closed_on_blocked_pkexec_uid(monkeypatch):
    payload = {
        "session_uid": 1001,
        "session_env": {"DISPLAY": ":0", "XAUTHORITY": "/run/user/1001/gdm/Xauthority"},
        "clear_quarantine": True,
    }
    for sudo_val in (None, "1001"):
        if sudo_val is None:
            monkeypatch.delenv("SUDO_UID", raising=False)
        else:
            monkeypatch.setenv("SUDO_UID", sudo_val)
        for bad_pkexec in ("0", "abc", "", " ", "١٠٠٠"):
            monkeypatch.setenv("PKEXEC_UID", bad_pkexec)
            ctx, clear_q = _polkit_helper._parse_trial_options(payload)
            assert ctx is None
            assert clear_q is True

    # Valid PKEXEC_UID pins session_uid and rejects mismatched payload session_uid.
    monkeypatch.setenv("PKEXEC_UID", "1001")
    monkeypatch.setenv("SUDO_UID", "1000")
    with pytest.raises(ValueError, match="session_uid"):
        _polkit_helper._parse_trial_options({"session_uid": 1000})
    ctx_ok, clear_ok = _polkit_helper._parse_trial_options({"session_uid": 1001})
    assert ctx_ok == {"session_uid": 1001}
    assert clear_ok is False


def test_parse_trial_options_preserves_valid_xauthority_and_rejects_unsafe(monkeypatch):
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.setenv("PKEXEC_UID", "1000")

    ctx, clear_q = _polkit_helper._parse_trial_options({
        "session_env": {
            "DISPLAY": ":0",
            "XAUTHORITY": "/run/user/1000/gdm/Xauthority",
        },
    })
    assert clear_q is False
    assert ctx == {
        "session_uid": 1000,
        "session_env": {
            "DISPLAY": ":0",
            "XAUTHORITY": "/run/user/1000/gdm/Xauthority",
        },
    }

    for bad_xauth in (
        "run/user/1000/gdm/Xauthority",
        "./Xauthority",
        "/run/user/1000/../root/Xauthority",
        "/../Xauthority",
        "/run/user/1000/gdm/Xauthority\n",
    ):
        filtered_ctx, _ = _polkit_helper._parse_trial_options({
            "session_env": {"DISPLAY": ":0", "XAUTHORITY": bad_xauth},
        })
        assert filtered_ctx is not None
        assert filtered_ctx["session_env"] == {"DISPLAY": ":0"}

    with pytest.raises(ValueError, match="session_env"):
        _polkit_helper._parse_trial_options({
            "session_env": {"XAUTHORITY": "/run/user/1000/gdm/Xauthority\x00"},
        })


def test_validate_record_mode_switch_command_accepts_valid_and_rejects_unsafe():
    base_prev = {"width": 3840, "height": 2160, "refresh_hz": 120.0}

    # Accepts minimal valid record across all supported compositors.
    for comp in ("kde", "sway", "hyprland", "x11", "gnome"):
        validated = _polkit_contract.validate_record_mode_switch_command({
            "command": "record_mode_switch",
            "connector": PORT,
            "mode_switch": {
                "compositor": comp,
                "previous_mode": base_prev,
            },
        })
        assert validated == {
            "command": "record_mode_switch",
            "connector": PORT,
            "mode_switch": {
                "connector": PORT,
                "compositor": comp,
                "previous_mode": base_prev,
                "gdctl_vrr": False,
            },
        }

    # Accepts full valid record with optional output token, GNOME, and Hyprland fields.
    full = _polkit_contract.validate_record_mode_switch_command({
        "command": "record_mode_switch",
        "connector": PORT,
        "mode_switch": {
            "connector": PORT,
            "compositor": "hyprland",
            "compositor_output": "HDMI-1",
            "previous_mode": {"width": 2560, "height": 1440, "refresh_hz": 144},
            "gdctl_scale": "1.5",
            "gdctl_vrr": True,
            "hyprland_pos": "1920x0",
            "hyprland_scale": "1.25",
            "hyprland_transform": 0,
            "hyprland_vrr": False,
            "hyprland_bitdepth": 10,
            "hyprland_color_management": "srgb",
            "hyprland_current_format": "XRGB2101010",
            "hyprland_mirror_of": "DP-1",
        },
    })
    assert full["connector"] == PORT
    assert full["mode_switch"]["compositor_output"] == "HDMI-1"
    assert full["mode_switch"]["previous_mode"]["refresh_hz"] == 144.0
    assert full["mode_switch"]["hyprland_bitdepth"] == 10

    # Rejects unknown keys in the envelope, mode_switch record, and previous_mode.
    with pytest.raises(ValueError, match="Unexpected record_mode_switch"):
        _polkit_contract.validate_record_mode_switch_command({
            "command": "record_mode_switch",
            "connector": PORT,
            "mode_switch": {"compositor": "kde", "previous_mode": base_prev},
            "extra_key": True,
        })
    with pytest.raises(ValueError, match="Unexpected mode switch record"):
        _polkit_contract.validate_record_mode_switch_command({
            "command": "record_mode_switch",
            "connector": PORT,
            "mode_switch": {
                "compositor": "kde",
                "previous_mode": base_prev,
                "unknown_field": "nope",
            },
        })
    with pytest.raises(ValueError, match="Unexpected previous_mode"):
        _polkit_contract.validate_record_mode_switch_command({
            "command": "record_mode_switch",
            "connector": PORT,
            "mode_switch": {
                "compositor": "kde",
                "previous_mode": {**base_prev, "interlaced": False},
            },
        })

    # Rejects invalid compositors.
    for bad_comp in ("wayland", "unknown", "", "KDE", "kde\n", 123):
        with pytest.raises(ValueError, match="Unsupported mode switch compositor"):
            _polkit_contract.validate_record_mode_switch_command({
                "command": "record_mode_switch",
                "connector": PORT,
                "mode_switch": {"compositor": bad_comp, "previous_mode": base_prev},
            })

    # Rejects unsafe output tokens.
    for bad_token in (
        "../HDMI-1",
        "HDMI..1",
        "HDMI-1;id",
        "HDMI 1",
        "-HDMI-1",
        "HDMI-1\n",
        "",
        "a" * 65,
    ):
        with pytest.raises(ValueError, match="compositor_output"):
            _polkit_contract.validate_record_mode_switch_command({
                "command": "record_mode_switch",
                "connector": PORT,
                "mode_switch": {
                    "compositor": "x11",
                    "compositor_output": bad_token,
                    "previous_mode": base_prev,
                },
            })

    # Rejects wrong command and mismatched inner/outer connector.
    with pytest.raises(ValueError, match="record_mode_switch"):
        _polkit_contract.validate_record_mode_switch_command({
            "command": "keep",
            "connector": PORT,
            "mode_switch": {"compositor": "kde", "previous_mode": base_prev},
        })
    with pytest.raises(ValueError, match="connector mismatch"):
        _polkit_contract.validate_record_mode_switch_command({
            "command": "record_mode_switch",
            "connector": PORT,
            "mode_switch": {
                "connector": "card0-DP-1",
                "compositor": "kde",
                "previous_mode": base_prev,
            },
        })
