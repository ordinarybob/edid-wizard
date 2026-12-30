"""Exercise instructions and generated commands against temporary DRM and service trees."""

import errno
import io
import json
import os
import shlex
import sys
import uuid
from functools import partial
from pathlib import Path

import pytest

from edid_wizard import _lockdown, cli, persist, system
from edid_wizard._cli_common import EX_IOERR
from edid_wizard.cli import main
from edid_wizard.interchange import export_edid
from edid_wizard.layout import encode_cta, encode_displayid
from edid_wizard.persist import _state
from tests import test_cli_workflow, test_delivery_integrity
from tests.persist_lab import DISPLAY, PORT, display_variant
from tests.test_goal_integrity import _mixed
from tests.test_goals import _cta, _did, _document

server = test_cli_workflow.server
live = test_delivery_integrity.live
delivery = test_delivery_integrity.delivery


@pytest.mark.parametrize("uid, args", [(0, []), (0, ["--no-browser"]), (1000, ["--no-browser"])])
@pytest.mark.parametrize("interactive", [False, True])
def test_terminal_only_launch_never_starts_a_browser_or_logs_the_link(server, monkeypatch, uid, args, interactive):
    events, app = server
    terminal = io.StringIO()
    monkeypatch.setattr(terminal, "isatty", lambda: interactive)
    monkeypatch.setattr(sys, "stderr", terminal)
    monkeypatch.setattr(os, "geteuid", lambda: uid)
    assert main(["gui", "--port", "0", *args]) == (0 if interactive else EX_IOERR)
    token = app.config["EDID_WIZARD_AUTH_TOKEN"]
    if interactive:
        assert events == ["bind", "serve", "close", "settled"]
        assert terminal.getvalue().count("http://127.0.0.1:5051/#token=" + token) == 1
    else:
        assert events == ["bind", "close", "settled"]
        assert token not in terminal.getvalue() and "#token=" not in terminal.getvalue()


@pytest.mark.parametrize("kind", ["legacy", "forum", "nested", "mixed", "conflict"])
def test_summaries_describe_the_records_in_all_extensions(lg_g4, monkeypatch, capsys, kind):
    legacy = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 2d"))
    forum = encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 00"))
    sink = encode_cta(7, bytes.fromhex("79 00 00 01 78 80 60 00 28 90 80"))
    child = _did(encode_displayid(0x81, 0, sink))
    if kind == "legacy":
        source = _document(lg_g4, _cta(), _cta(legacy))
        expected = ("VSDB", "-", "-", "-")
    elif kind == "forum":
        source = _document(lg_g4, _cta(), _cta(legacy, forum))
        expected = ("VSDB + HF-VSDB", "-", "-", "No")
    elif kind == "nested":
        source = _document(lg_g4, _cta(legacy), child)
        expected = ("VSDB + HF-SCDB", "48 Gbit/s (12G4L)", "HDMI 40-144 Hz", "Yes")
    elif kind == "mixed":
        source = _mixed(lg_g4)
        expected = ("-", "-", "FreeSync 48-120 Hz, DisplayID 48-120 Hz, DP range 24-120 Hz", "-")
    else:
        source = _document(lg_g4, _cta(legacy, forum), child)
        expected = ("?", "?", "?", "?")
    monkeypatch.setattr(cli, "scan_all_edids", lambda **kwargs: ({PORT: source.raw}, {}))
    assert main(["status", "--json"]) == 0
    row, = json.loads(capsys.readouterr().out)["connectors"]
    assert row["Connector"] == PORT and row["Manufacturer"] == source.base.manufacturer_id
    assert tuple(row[name] for name in ("HDMI", "FRL", "VRR", "DSC")) == expected
    if kind == "conflict":
        assert "Conflicting HDMI Forum" in row["link_error"]
    else:
        assert "link_error" not in row
    assert main(["read-all"]) == 0
    summary = capsys.readouterr().out
    if kind == "conflict":
        assert "Conflicting HDMI Forum" in summary
    else:
        assert all(value in summary for value in expected if value != "-")
        if kind == "mixed":
            assert "DP range 24-120 Hz (base EDID)" in summary


def _bind_status(monkeypatch, roots):
    monkeypatch.setattr(persist, "get_persistence_status", partial(
        persist.get_persistence_status, state_dir=roots.state, firmware_dir=roots.firmware,
        edid_dir=roots.overrides, service_dir=roots.services, rules_dir=roots.rules,
    ))


def _advice(output, prefix):
    command = next(line.removeprefix(prefix) for line in output.splitlines() if line.startswith(prefix))
    words = shlex.split(command)
    assert words[:2] == ["sudo", _state.admin_cli()]
    return words[2:]  # Run the application directly with fake backends. Never invoke sudo.


def test_verification_after_reboot_in_another_directory(delivery, tmp_path, monkeypatch, capsys):
    _bind_status(monkeypatch, delivery.roots)
    directory = tmp_path / "Studio's $1 settings"
    directory.mkdir()
    source = directory / "display copy.dat"
    source.write_bytes(export_edid(display_variant(), "dat"))
    monkeypatch.chdir(directory)
    assert main(["persist", PORT, source.name, "--input-format", "dat", "--method", "systemd", "--confirm"]) == 0
    output = capsys.readouterr().out
    verify = _advice(output, "To verify: ")
    remove = _advice(output, "To remove: ")
    record = _state.read_installation(PORT)
    assert verify == ["verify", PORT, str(source), "--installation-id", record.installation_id, "--input-format", "dat"]
    assert remove == ["unpersist", PORT, "--installation-id", record.installation_id, "--confirm"]
    monkeypatch.chdir(tmp_path)
    (tmp_path / source.name).write_bytes(export_edid(DISPLAY, "dat"))
    assert main(verify) != 0
    delivery.boot = str(uuid.uuid4())
    assert persist.run_grace_revert(
        PORT, state_dir=delivery.roots.state, installation_id=record.installation_id,
    ) == "record-test-boot"
    assert delivery.apply(record)
    assert main(verify) == 0
    monkeypatch.setattr(persist, "installed_method", lambda connector: _state.read_installation(connector).method)
    monkeypatch.setattr(persist, "remove_systemd_override", partial(
        persist.remove_systemd_override, **delivery.options("systemd"),
    ))
    assert main(remove) == 0
    assert not delivery.roots.record(PORT).exists()


def test_blocked_write_suggests_same_file_and_format_for_firmware_preview(delivery, tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "room's display $1.dat"
    source.write_bytes(export_edid(display_variant(), "dat"))

    def blocked(*args, **kwargs):
        raise PermissionError(errno.EPERM, "blocked", "/sys/kernel/debug/dri/0/HDMI-A-1/edid_override")

    monkeypatch.setattr(system, "write_edid_to_drm", blocked)
    monkeypatch.setattr(_lockdown, "detect_lockdown_mode", lambda: "integrity")
    assert main([
        "write", PORT, source.name, "--input-format", "dat",
        "--no-trial", "--allow-single-display-unsupervised", "--confirm",
    ]) != 0
    advice = _advice("\n".join(item.getMessage() for item in caplog.records), "  ")
    assert advice == [
        "persist", PORT, str(source), "--input-format", "dat", "--method", "firmware", "--dry-run",
    ]
    monkeypatch.chdir(tmp_path.parent)
    assert main(advice) == 0
    assert not delivery.roots.record(PORT).exists() and not delivery.device.commands


def test_permission_denied_on_private_state_does_not_hide_visible_display(delivery, monkeypatch, capsys):
    _bind_status(monkeypatch, delivery.roots)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    original = Path.lstat

    def denied(path, *args, **kwargs):
        if path.parent == Path(delivery.roots.state):
            raise PermissionError(errno.EACCES, "private state", str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", denied)
    assert main(["persist-status", PORT, "--json"]) == 0
    item, = json.loads(capsys.readouterr().out)["connectors"]
    assert item["effective_sha256"] and not item["installation_id"]
    assert not item["apply_verified"] and not item["service_reload_id"]
    assert any("administrator" in note for note in item["issues"])
    assert item["state_label"] == "access_limited"
    assert not any("unmanaged" in note.lower() for note in item["issues"])


def test_diagnostic_read_preserves_damaged_bytes_without_authorizing_them(delivery, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    damaged = DISPLAY[:-1] + bytes([DISPLAY[-1] ^ 1])
    delivery.edid_path.write_bytes(damaged)
    path = tmp_path / "display-capture.bin"
    args = ["read", PORT, "-o", str(path)]
    assert main([*args, "--confirm"]) != 0
    assert main([*args, "--raw", "--output-format", "hex", "--confirm"]) != 0
    assert not path.exists()
    capsys.readouterr()
    assert main([*args, "--raw"]) == 0
    assert "inspection" in capsys.readouterr().out
    assert path.read_bytes() == damaged
    assert main(["inspect", str(path), "--json"]) == 0
    assert main(["validate", str(path), "--connector", PORT]) != 0
    delivery.edid_path.write_bytes(DISPLAY)
    assert main([*args, "--raw", "--confirm"]) != 0
    assert main(["write", PORT, str(path), "--dry-run"]) != 0
    assert path.read_bytes() == damaged and not delivery.device.commands


@pytest.mark.parametrize("size", [0, 127, 128 * 257])
def test_diagnostic_read_keeps_the_kernel_read_bounds(delivery, tmp_path, size):
    delivery.edid_path.write_bytes(bytes(size))
    path = tmp_path / "capture.bin"
    assert main(["read", PORT, "--raw", "-o", str(path), "--confirm"]) != 0
    assert not path.exists()


@pytest.mark.parametrize("status", [b"disconnected\n", b"unknown\n"])
def test_cached_edid_only_available_as_diagnostic_capture(delivery, tmp_path, capsys, status):
    delivery.status_path.write_bytes(status)
    assert PORT not in system.read_all_edids(drm_base=str(delivery.device.drm))
    path = tmp_path / "cached.bin"
    read = ["read", PORT, "-o", str(path), "--confirm"]
    assert main(read) != 0 and not path.exists()
    assert main([*read, "--raw"]) == 0 and path.read_bytes() == DISPLAY
    capsys.readouterr()
    assert main(["validate", str(path), "--connector", PORT, "--json"]) != 0
    report = json.loads(capsys.readouterr().out)
    assert not report["ok"] and "not connected" in report["issues"][0]
    assert main(["write", PORT, str(path), "--dry-run"]) != 0
    assert not delivery.device.commands


def test_browser_cannot_bind_a_cached_edid_to_a_disconnected_port(delivery, monkeypatch):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    delivery.status_path.write_bytes(b"disconnected\n")
    monkeypatch.setattr("edid_wizard.web.app.list_drm_connectors", lambda: [PORT])
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", system.read_edid_from_drm)
    client = authenticated_client(create_app())
    status = client.get("/api/status").get_json()
    assert status["connected_displays"] == [] and PORT in status["read_errors"]
    response = client.post("/api/read/" + PORT)
    assert response.status_code == 400 and "not connected" in response.get_json()["error"]
    assert not delivery.device.commands
