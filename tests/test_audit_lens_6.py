"""Release regressions using private files, in-process HTTP and isolated service adapters."""

from __future__ import annotations

import io
import json
import logging
import os
import shlex
import stat
import subprocess
import sys
import uuid
import webbrowser
from contextlib import contextmanager
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call
from urllib.parse import parse_qs, urlsplit

import pytest

from edid_wizard import backup, cli, persist, system
from edid_wizard._errors import BootloaderInvocationError, InitramfsRegenerateError, PersistError
from edid_wizard._logging import apply_log_format, get_logger
from edid_wizard.parser import parse_edid
from edid_wizard.persist import _io, _state, grace
from edid_wizard.web import _http, app
from tests.persist_lab import DISPLAY, PORT, Lab, display_variant
from tests.web_helpers import authenticated_client, device_delivery, local_client


def _forbid(*args, **kwargs):
    pytest.fail("The isolated operation escaped its test adapter")


def test_displayid_porch_diff_and_postboot_check_compare_every_byte(tmp_path, monkeypatch, capsys):
    original = tmp_path / "original.bin"
    candidate = tmp_path / "candidate.bin"
    original.write_bytes(DISPLAY)
    data = bytearray(DISPLAY)
    data[400] += 1
    data[510] -= 1
    candidate.write_bytes(data)
    assert all(sum(data[i:i + 128]) % 256 == 0 for i in range(0, len(data), 128))
    assert parse_edid(DISPLAY).displayid.timings[0].h_front_porch == 48
    assert parse_edid(bytes(data)).displayid.timings[0].h_front_porch == 49
    assert cli.main(["diff", str(original), str(candidate), "--json"]) == 0
    diff = json.loads(capsys.readouterr().out)
    assert not diff["identical"] and diff["total_byte_changes"] == 2
    assert [int(change["offset"], 0) for change in diff["byte_changes"]] == [400, 510]

    status = dict(
        installation_id="2" * 32, apply_verified=True, issues=[], effective_hex=data.hex(), persisted_hex=data.hex(),
    )
    monkeypatch.setattr(persist, "get_persistence_status", lambda connector: status)
    args = ["verify", PORT, str(candidate), "--json", "--installation-id", status["installation_id"]]
    assert cli.main(args) == 0 and json.loads(capsys.readouterr().out)["ok"]
    for name, label in (("effective_hex", "Active"), ("persisted_hex", "Stored")):
        status[name] = DISPLAY.hex()
        assert cli.main(args) == 1
        rejected = json.loads(capsys.readouterr().out)
        assert not rejected["ok"] and rejected["issues"] == [f"{label} EDID does not match the expected file"]
        status[name] = data.hex()


@pytest.mark.parametrize("bind", [True, False])
def test_web_launcher_only_offers_a_private_fallback_after_binding(monkeypatch, bind):
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    terminal = Terminal()
    server = Mock(server_port=5077)
    web_app = app.create_app()
    monkeypatch.setattr(app, "create_app", lambda: web_app)
    make_server = Mock(return_value=server, side_effect=None if bind else SystemExit(1))
    monkeypatch.setattr("werkzeug.serving.make_server", make_server)
    navigate = Mock(return_value=False)
    monkeypatch.setattr(webbrowser, "open", navigate)
    monkeypatch.setattr(sys, "stderr", terminal)
    monkeypatch.delenv("EDID_WIZARD_NO_AUTH", raising=False)
    with pytest.raises(SystemExit) as outcome:
        app.main()
    assert outcome.value.code == (0 if bind else 74)
    make_server.assert_called_once()
    token = web_app.config["EDID_WIZARD_AUTH_TOKEN"]
    if not bind:
        navigate.assert_not_called()
        assert token not in terminal.getvalue()
        server.serve_forever.assert_not_called()
        return
    navigate.assert_called_once()
    (url,) = navigate.call_args.args
    assert urlsplit(url).port == 5077 and parse_qs(urlsplit(url).fragment) == {"token": [token]}
    assert terminal.getvalue().count(url) == 1
    server.serve_forever.assert_called_once()
    server.server_close.assert_called_once()


@pytest.mark.parametrize("flag, expected", [
    ("--debug", ["DEBUG", "INFO", "WARNING", "ERROR"]),
    ("--verbose", ["INFO", "WARNING", "ERROR"]),
    ("--quiet", ["ERROR"]),
    ("", ["WARNING", "ERROR"]),
])
def test_cli_controls_preexisting_and_late_module_logs(monkeypatch, capsys, flag, expected):
    package = logging.getLogger("edid_wizard")
    previous = package.level
    early = get_logger("edid_wizard.audit.early")

    def emit(_args):
        late = get_logger("edid_wizard.audit.late_" + flag.lstrip("-"))
        for log in early, late:
            for level in (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR):
                log.log(level, "sample")
        return 0

    monkeypatch.setattr(cli, "cmd_catalog", emit)
    try:
        with monkeypatch.context() as patch:
            patch.setenv("EDID_WIZARD_LOG_FORMAT", "JSON")
            args = [flag, "catalog"] if flag else ["catalog"]
            assert cli.main(args) == 0
            assert os.environ["EDID_WIZARD_LOG_FORMAT"] == "JSON"
            entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
            assert [entry["level"] for entry in entries] == expected * 2
            assert len({entry["logger"] for entry in entries}) == 2
            assert cli.main(["--log-format", "text", "catalog"]) == 0
            lines = capsys.readouterr().err.splitlines()
            assert len(lines) == 4 and all("[WARNING]" in line or "[ERROR]" in line for line in lines)
    finally:
        package.setLevel(previous)
        apply_log_format(None)


@pytest.mark.parametrize("exc, status, code", [
    (BootloaderInvocationError("private-message"), 500, "bootloader_error"),
    (InitramfsRegenerateError("private-message"), 500, "initramfs_error"),
    (subprocess.CalledProcessError(7, ["tool", "private-message"]), 500, "backend_failed"),
    (subprocess.TimeoutExpired(["tool", "private-message"], 30), 504, "backend_timeout"),
    (subprocess.SubprocessError("private-message"), 500, "backend_failed"),
    (OSError("private-message"), 500, "system_error"),
])
def test_backend_failure_is_reported_by_cli_and_http(tmp_path, monkeypatch, capsys, caplog, exc, status, code):
    client = authenticated_client(app.create_app())
    payload = device_delivery(client, monkeypatch, DISPLAY)
    source = tmp_path / "candidate.bin"
    source.write_bytes(DISPLAY)
    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(system, "require_root", lambda action: None)
    monkeypatch.setattr(persist, "preflight_install", lambda *_: ("firmware", None, None, False))
    monkeypatch.setattr(persist, "planned_paths", lambda *a, **kw: [])
    install = Mock(side_effect=exc)
    monkeypatch.setattr(persist, "install_firmware_edid", install)
    expected_cli = 74 if isinstance(exc, OSError) else 1
    assert cli.main(["persist", PORT, str(source), "--method", "firmware", "--confirm"]) == expected_cli
    message = capsys.readouterr().err
    assert "private-message" in message and "Traceback" not in message
    caplog.clear()
    response = client.post("/api/persist", json={**payload, "method": "firmware"})
    assert install.call_count == 2
    assert response.status_code == status and response.json["code"] == code and not response.json["success"]
    if isinstance(exc, subprocess.CalledProcessError):
        assert response.json["exit_code"] == 7
    assert "private-message" not in response.get_data(as_text=True) + capsys.readouterr().err
    (record,) = [entry for entry in caplog.records if entry.name == _http.logger.name]
    assert record.request_id == response.json["request_id"] == response.headers["X-Request-ID"]
    assert record.error_type == type(exc).__name__


def test_unreadable_input_stops_before_display_or_backend_access(monkeypatch, capsys):
    monkeypatch.setattr("edid_wizard._cli_persist.load_edid", Mock(side_effect=PermissionError("read denied")))
    monkeypatch.setattr(system, "read_edid_from_drm", _forbid)
    monkeypatch.setattr(persist, "preflight_install", _forbid)
    assert cli.main(["persist", PORT, "unreadable.bin", "--dry-run"]) == 77
    diagnostic = capsys.readouterr().err
    assert "read denied" in diagnostic and "Traceback" not in diagnostic


def test_early_responses_have_distinct_ids_and_measured_durations(monkeypatch, caplog):
    client = local_client(app.create_app())
    ticks = count(step=1_250_000)
    monkeypatch.setattr(_http, "time", SimpleNamespace(monotonic_ns=lambda: next(ticks)))
    caplog.set_level(logging.INFO, logger=_http.logger.name)
    responses = [
        client.get("/api/catalog"),
        client.get("/?token=private-query"),
        client.get("/", headers={"Host": "other.invalid"}),
        client.post("/api/login", json={"token": "private-body"}),
        client.get("/"),
    ]
    assert [r.status_code for r in responses] == [401, 400, 403, 403, 200]
    records = [record for record in caplog.records if record.name == _http.logger.name]
    assert len({r.request_id for r in records}) == len(responses)
    for response, record in zip(responses, records, strict=True):
        assert record.request_id and record.request_id == response.headers["X-Request-ID"]
        assert record.duration_ms == 1.25 and record.status == response.status_code
        if response.status_code >= 400:
            assert response.json["request_id"] == record.request_id
    assert "private-query" not in caplog.text and "private-body" not in caplog.text


@pytest.mark.parametrize("failure", ["fdopen", "write", None])
def test_backup_closes_the_staging_descriptor_once(tmp_path, monkeypatch, failure):
    original_open, original_close = os.fdopen, os.close
    opened, closed = [], []

    @contextmanager
    def stream(fd, *args, **kwargs):
        opened.append(fd)
        assert kwargs["closefd"] is False
        if failure == "fdopen":
            raise OSError("fdopen")
        with original_open(fd, *args, **kwargs) as handle:
            wrapped = Mock(wraps=handle)
            if failure == "write":
                wrapped.write.side_effect = OSError("write")
            yield wrapped

    def close(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            closed.append(fd)
        original_close(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fdopen", stream)
        patch.setattr(os, "close", close)
        if failure:
            with pytest.raises(OSError, match=failure):
                backup.create_backup(DISPLAY, PORT, str(tmp_path))
            assert not list(tmp_path.iterdir())
        else:
            path = backup.create_backup(DISPLAY, PORT, str(tmp_path))
            assert path.read_bytes() == DISPLAY
    assert len(opened) == 1 and opened == closed


def test_package_runner_intercepts_services_desktop_and_boot_id(monkeypatch):
    boot = str(uuid.uuid4())
    mocked = Mock(side_effect=[
        subprocess.CompletedProcess([], 0, "", ""),
        subprocess.CompletedProcess([], 0, "enabled\n", ""),
        subprocess.CompletedProcess([], 0, "plasmashell\n", ""),
    ])
    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(persist, "_run", mocked)
    monkeypatch.setattr(grace, "_current_boot_id", _forbid)
    monkeypatch.setattr(persist, "_current_boot_id", lambda: boot)
    monkeypatch.delenv("XDG_CURRENT_DESKTOP", raising=False)
    monkeypatch.delenv("DESKTOP_SESSION", raising=False)
    assert _state.boot_id() == boot
    _io.command("systemctl", "enable", "example.service")
    assert _io.service_enabled("example.service", strict=True)
    assert persist.detect_desktop_environment() == "KDE"
    assert [call.args[0] for call in mocked.call_args_list] == [
        ["systemctl", "enable", "example.service"],
        ["systemctl", "is-enabled", "example.service"],
        ["ps", "-eo", "comm", "--no-headers"],
    ]


@pytest.mark.parametrize("code, state", [
    (0, "not-found\n"), (0, "loaded\n"), (0, "masked\n"), (0, ""), (0, "not-found\nloaded\n"), (1, "not-found\n"),
])
def test_retired_unit_requires_successful_unambiguous_load_state(monkeypatch, code, state):
    name = "removed.service"
    monkeypatch.setattr(_io, "_SUBPROCESS_TIMEOUT", 2.5)
    runner = Mock(side_effect=[
        subprocess.CompletedProcess([], 1, "", "localized diagnostic"),
        subprocess.CompletedProcess([], code, state, ""),
    ])
    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(persist, "_run", runner)
    if (code, state) == (0, "not-found\n"):
        assert _io.service_enabled(name, strict=True, retired=True) is False
    else:
        with pytest.raises(PersistError):
            _io.service_enabled(name, strict=True, retired=True)
    assert runner.call_args_list == [
        call(["systemctl", "is-enabled", name], text=True, timeout=2.5),
        call(["systemctl", "show", "--property=LoadState", "--value", name], text=True, timeout=2.5),
    ]


@pytest.mark.parametrize("retired, code, state", [
    (False, 1, ""), (True, 0, ""), (True, 2, ""), (True, 1, "masked\n"),
])
def test_activation_uncertainty_does_not_trigger_a_generic_fallback(monkeypatch, retired, code, state):
    name = "example.service"
    runner = Mock(return_value=subprocess.CompletedProcess([], code, state, ""))
    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(persist, "_run", runner)
    with pytest.raises(PersistError):
        _io.service_enabled(name, strict=True, retired=retired)
    runner.assert_called_once_with(["systemctl", "is-enabled", name], text=True, timeout=_io._SUBPROCESS_TIMEOUT)


def test_retired_service_timeout_is_not_absence(monkeypatch):
    runner = Mock(side_effect=[
        subprocess.CompletedProcess([], 1, "", ""),
        subprocess.TimeoutExpired(["systemctl", "show"], _io._SUBPROCESS_TIMEOUT),
    ])
    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(persist, "_run", runner)
    with pytest.raises(subprocess.TimeoutExpired):
        _io.service_enabled("removed.service", strict=True, retired=True)
    assert runner.call_count == 2


@pytest.mark.parametrize("method, directory", [
    ("firmware", "firmware"), ("systemd", "edid"), ("udev", "rules"), ("rehearsal", "rehearsal-marker"),
])
def test_generated_recovery_command_reverts_only_its_own_files(tmp_path, monkeypatch, capsys, method, directory):
    """Exercise the emitted arguments and both new boot IDs under Linux advisory locks."""
    lab = Lab(tmp_path, monkeypatch)
    monkeypatch.setattr(persist, "_run", lab.services.run)
    monkeypatch.setattr(subprocess, "run", _forbid)
    monkeypatch.setattr(grace, "_current_boot_id", _forbid)
    rehearsal = method == "rehearsal"
    installed = lab.rehearse() if rehearsal else lab.install(method, display_variant(), install_grace=True)
    marker, _, trial, unit = lab.roots.grace_files(PORT)
    lines = unit.read_text().splitlines()
    (command,) = [shlex.split(line.removeprefix("ExecStart=")) for line in lines if line.startswith("ExecStart=")]
    assert command[:4] == ["/usr/bin/python3", "-I", "-m", "edid_wizard"]
    args = command[4:]
    assert args[:2] == ["grace-revert", PORT] and f"--installation-id={installed.installation_id}" in args
    assert unit.name in lab.services.enabled and "TimeoutStartSec=1200" in lines
    selected = {"firmware": "firmware", "edid": "overrides", "rules": "rules", "rehearsal-marker": "rehearsal"}
    expected = f"--{directory}-dir={getattr(lab.roots, selected[directory])}"
    assert expected in args
    if method == "udev":
        assert f"--edid-dir={lab.roots.overrides}" in args
    decoy = tmp_path / "other"
    decoy.mkdir()
    sentinel = decoy / (installed.paths[1].name if method == "udev" else installed.path.name)
    sentinel.write_bytes(b"untouched")

    lab.boot = str(uuid.uuid4())
    assert cli.main(args) == 0 and "record-test-boot" in capsys.readouterr().out
    assert trial.read_text().strip() == lab.boot
    lab.boot = str(uuid.uuid4())
    wrong = [f"--{directory}-dir={decoy}" if arg == expected else arg for arg in args]
    assert cli.main(wrong) == 1 and "directory differs" in capsys.readouterr().err
    assert marker.exists() and installed.path.exists() and unit.name in lab.services.enabled
    assert cli.main(args) == 0 and "reverted" in capsys.readouterr().out
    assert not installed.path.exists() and not any(p.exists() for p in installed.paths)
    assert not any(p.exists() for p in lab.roots.grace_files(PORT))
    assert not lab.services.enabled and not lab.loader.args and not lab.image.registered and not lab.image.images
    assert sentinel.read_bytes() == b"untouched" and list(decoy.iterdir()) == [sentinel]
    if rehearsal:
        (log,) = Path(lab.roots.rehearsal).glob("rehearsal-reverted-*.log")
        assert "outcome=would-reverted" in log.read_text()
