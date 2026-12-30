"""Public CLI behavior using synthetic EDIDs, temporary files and simulated devices."""

import json
import os
import sys
from functools import partial
from hashlib import sha256
from unittest.mock import Mock

import pytest

from edid_wizard import _cli_persist, cli, persist, system

A = "card0-DP-1"
B = "card1-HDMI-A-1"


def block(payload):
    frame = payload.ljust(127, b"\0")
    assert len(frame) == 127
    return frame + bytes([-sum(frame) % 256])


def document(model=1, records=b"", tail=b""):
    base = bytearray(127)
    base[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00 04 43")
    base[10] = model
    base[16:21] = bytes([1, 33, 1, 4, 128])
    base[23] = 120
    base[35] = 32  # 640x480 at 60 Hz.
    base[38:54] = b"\x01\x01" * 8
    base[54:126] = (b"\0\0\0\x10" + bytes(14)) * 4
    if not records:
        return block(base)
    base[126] = 1
    return block(base) + block(bytes([2, 3, len(records) + 4, 0]) + records + tail)


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    drm = tmp_path / "drm"
    drm.mkdir()
    monkeypatch.setattr(cli, "list_drm_connectors", partial(system.list_drm_connectors, drm_base=str(drm)))
    monkeypatch.setattr(cli, "read_all_edids", lambda **kw: system.read_all_edids(drm_base=str(drm)))
    monkeypatch.setattr(system, "read_edid_from_drm", partial(system.read_edid_from_drm, drm_base=str(drm)))

    def attach(name, raw, state="connected"):
        port = drm / name
        port.mkdir()
        (port / "status").write_text(state + "\n", encoding="ascii")
        (port / "edid").write_bytes(raw)
        return port

    return attach


def test_all_connectors_listed_but_hex_only_for_readable_connected_outputs(monitor, capsys):
    monitor(B, document(2))
    monitor(A, document())
    monitor("card0-DP-2", document(3), "disconnected")
    monitor("card0-DP-3", b"")
    monitor("card0-DP-4", document(4)[:-1])
    assert cli.main(["list"]) == 0
    assert capsys.readouterr().out.splitlines() == [A, "card0-DP-2", "card0-DP-3", "card0-DP-4", B]
    assert cli.main(["read-all", "--format", "hex"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"--- {A} (128 bytes) ---", document().hex(), f"--- {B} (128 bytes) ---", document(2).hex(),
    ]


def test_status_excludes_stale_bytes_but_override_status_still_explains_empty_property(
    monitor, tmp_path, capsys, monkeypatch,
):
    port = monitor(A, b"")
    monitor(B, document(2), "disconnected")
    slot = tmp_path / "debug" / "0" / "DP-1" / "edid_override"
    slot.parent.mkdir(parents=True)
    slot.write_bytes(document())
    status = partial(system.override_status, drm_base=str(port.parent), debug_base=str(tmp_path / "debug"))
    monkeypatch.setattr(system, "override_status", status)
    assert cli.main(["status"]) == 0
    assert "No connectors with EDID data" in capsys.readouterr().out
    assert cli.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"connectors": []}
    assert cli.main(["override-status", A, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["connected"] and not result["active"] and result["edid_sha256"] is None
    assert result["override_sha256"] == sha256(document()).hexdigest() and "empty EDID" in result["activation_issue"]
    assert slot.read_bytes() == document() and (port / "edid").read_bytes() == b""


def test_inspect_preserves_hdr_codes_product_name_unknown_vic_and_detailed_timing(tmp_path, capsys):
    # 64 corresponds to 200 cd/m2. Zero is unspecified, not a physical black level.
    records = bytes.fromhex(
        "e8 21 56 34 12 00 41 42 43 43 01 7f ff e6 06 05 01 40 20 00 e5 07 03 01 00 01 e4 07 02 03 00"
    )
    timing = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 00 00 00 00 00 1e")
    raw = document(records=records, tail=timing)
    path = tmp_path / "inspection.bin"
    path.write_bytes(raw)
    assert cli.main(["inspect", str(path)]) == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "CTA IEEE ID: 12-34-56" in text and "Product name: ABC (CTA)" in text
    assert "VIC 127: 5120x2160@100 Hz" in text and "VIC 255: unknown" in text
    assert "code 64 (200 cd/m\xb2)" in text and "code 0 (unspecified)" in text
    assert "HDR Dynamic types: 1, 3" in text
    assert "CTA detailed timings:" in text and "1280x720" in text
    assert path.read_bytes() == raw


def test_text_catalog_matches_json_operation_names_and_timing_methods(capsys):
    assert cli.main(["catalog", "--json"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert cli.main(["catalog"]) == 0
    lines = capsys.readouterr().out.splitlines()
    split = lines.index("Timing methods")
    assert [row.strip() for row in lines[1:split] if row] == sorted(catalog["operations"])
    assert {row.strip() for row in lines[split + 1:] if row.startswith("  ")} == {
        f"{name}  {label}" for name, label in catalog["timing_methods"].items()
    }


def test_unavailable_plan_stream_never_creates_output_or_backup(tmp_path, monkeypatch, capsys):
    source, target, backups = tmp_path / "original.bin", tmp_path / "output.bin", tmp_path / "copies"
    source.write_bytes(document())
    monkeypatch.setattr(sys, "stdin", None)
    assert cli.main(["modify", str(source), "--plan", "-", "-o", str(target), "--backup",
                     "--backup-dir", str(backups), "--confirm", "--json"]) == 64
    assert "Missing edit plan" in json.loads(capsys.readouterr().out)["error"]
    assert source.read_bytes() == document() and not target.exists() and not backups.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX link permissions")
def test_human_backup_message_names_the_exact_original_and_refuses_a_symlink_destination(tmp_path, capsys):
    source, output = tmp_path / "user screen.bin", tmp_path / "edited.bin"
    backups = tmp_path / "user copies"
    source.write_bytes(document())
    args = ["modify", str(source), "--gamma", "2.3", "--backup", "--backup-dir", str(backups), "--confirm"]
    assert cli.main([*args, "-o", str(output)]) == 0
    saved, = backups.iterdir()
    assert f"Backup saved to {saved}" in capsys.readouterr().out
    expected = bytearray(document()[:-1])
    expected[23] = 130
    assert output.read_bytes() == block(expected)
    alias = tmp_path / "another destination"
    alias.symlink_to(output)
    assert cli.main(["restore", str(saved), "-o", str(alias), "--confirm"]) != 0
    assert alias.is_symlink() and output.read_bytes() == block(expected)
    assert source.read_bytes() == saved.read_bytes() == document()


@pytest.mark.skipif(os.name != "posix", reason="POSIX link permissions")
def test_dangling_second_destination_refuses_entire_capture_even_before_first_write(tmp_path, monitor):
    monitor(A, document())
    monitor(B, document(2))
    later = tmp_path / f"{B}.bin"
    other = tmp_path / "planned-document.bin"
    later.symlink_to(other)
    assert cli.main(["read-all", "--format", "binary", "-o", str(tmp_path)]) != 0
    assert later.is_symlink() and not other.exists() and not (tmp_path / f"{A}.bin").exists()


def test_group_dry_run_refuses_swapped_original_on_second_display(tmp_path, monitor, caplog):
    monitor(A, document())
    monitor(B, document(2))
    file = tmp_path / "from-first-display.bin"
    file.write_bytes(document())
    assert cli.main(["write-group", "--display", A, str(file), str(file),
                     "--display", B, str(file), str(file), "--dry-run"]) == 65
    assert B in caplog.text and "differs from the supplied original" in caplog.text
    assert file.read_bytes() == document()


def test_staged_restore_does_not_claim_verified_picture(tmp_path, monkeypatch, capsys):
    saved = tmp_path / "saved.bin"
    saved.write_bytes(document())
    snapshot = system.OverrideSnapshot(A, document(), None, saved, document(2))
    restore = Mock()
    monkeypatch.setattr(system, "require_root", lambda op: None)
    monkeypatch.setattr(system, "load_override_snapshot", lambda path: snapshot)
    monkeypatch.setattr(system, "restore_override", restore)
    assert cli.main(["restore-override", str(saved), "--confirm"]) == 0
    restore.assert_called_once_with(snapshot, confirm=True, activate=False)
    text = capsys.readouterr().out
    assert "reconnect" in text and "Linux reports the previous EDID" not in text
    assert saved.read_bytes() == document()


def test_unavailable_installation_inventory_keeps_connector_warning_without_disclosing_paths(
    monkeypatch, capsys, caplog,
):
    monkeypatch.setattr(system, "list_drm_connectors", lambda: [A])
    monkeypatch.setattr(persist, "list_installations", Mock(side_effect=PermissionError("private detail")))
    monkeypatch.setattr(persist, "get_persistence_status", lambda name: {
        "issues": ["Cannot verify the stored override"], "state_label": "access_limited",
        "effective_hex": document().hex(), "persisted_hex": None, "loaded_hex": None,
    })
    monkeypatch.setattr(persist, "preflight_install", Mock(side_effect=AssertionError("No method recommendation")))
    assert cli.main(["persist-status", "--json"]) == 1
    output = capsys.readouterr().out
    result = json.loads(output)
    entry, = result["connectors"]
    assert entry["connector"] == A and entry["effective_sha256"] == sha256(document()).hexdigest()
    assert entry["recommended_method"] is None and "administrator" in entry["recommendation_error"]
    assert "Cannot list saved installations" in result["discovery_error"]
    assert cli.main(["persist-status"]) == 1
    text = capsys.readouterr().out
    assert "Warning: Cannot verify the stored override" in text and result["discovery_error"] in caplog.text
    assert document().hex() not in output + text + caplog.text and "private detail" not in output + text + caplog.text


@pytest.mark.parametrize("token", ["not-an-id", "b" * 64])
def test_reload_dry_run_requires_the_current_recovery_id(monkeypatch, token, caplog):
    monkeypatch.setattr(persist, "service_reload_id", lambda name: "a" * 64)
    retry = Mock(side_effect=AssertionError("Preview must not reload"))
    monkeypatch.setattr(persist, "retry_service_reload", retry)
    assert cli.main(["retry-service-reload", A, "--recovery-id", token, "--dry-run"]) == 64
    assert "service reload" in caplog.text
    retry.assert_not_called()


def test_single_removal_dry_run_refuses_replaced_owner(monkeypatch, caplog):
    monkeypatch.setattr(persist, "installed_method", lambda name: "systemd")
    monkeypatch.setattr(persist, "get_persistence_status", lambda name: {"installation_id": "b" * 32})
    remove = Mock(side_effect=AssertionError("Preview must not remove"))
    monkeypatch.setattr(persist, "remove_systemd_override", remove)
    assert cli.main(["unpersist", A, "--installation-id", "a" * 32, "--dry-run"]) == 64
    assert "Installation changed" in caplog.text
    remove.assert_not_called()


def test_unverified_removal_never_reports_success(monkeypatch, capsys, caplog):
    monkeypatch.setattr(system, "require_root", lambda op: None)
    monkeypatch.setattr(persist, "installed_method", lambda name: "systemd")
    remove = Mock(return_value=False)
    monkeypatch.setattr(persist, "remove_systemd_override", remove)
    assert cli.main(["unpersist", A, "--installation-id", "a" * 32, "--confirm"]) == 1
    remove.assert_called_once_with(A, confirm=True, expected_installation_id="a" * 32)
    assert "Removal was not verified" in caplog.text and "Removed" not in capsys.readouterr().out


def test_changed_active_owner_invalidates_replacement_preview(tmp_path, monitor, monkeypatch, capsys, caplog):
    monitor(A, document())
    source = tmp_path / "candidate.bin"
    source.write_bytes(document())
    monkeypatch.setattr(_cli_persist, "validate_delivery", lambda *args: "a" * 32)
    monkeypatch.setattr(persist, "preflight_install", lambda *args: ("systemd", None, None, False))
    monkeypatch.setattr(persist, "preflight_candidate", lambda *args, **kw: "b" * 32)
    assert cli.main(["persist", A, str(source), "--method", "systemd", "--dry-run"]) == 1
    assert "active installation changed" in caplog.text
    assert "--previous-installation-id" not in capsys.readouterr().out and source.read_bytes() == document()


def test_one_shot_and_rehearsal_never_imply_next_boot_delivery_under_dry_run(
    tmp_path, monitor, monkeypatch, capsys, caplog,
):
    monitor(A, document())
    source = tmp_path / "candidate.bin"
    source.write_bytes(document())
    monkeypatch.setattr(_cli_persist, "validate_delivery", lambda *args: None)
    monkeypatch.setattr(persist, "preflight_install", lambda *args: ("udev", None, None, False))
    monkeypatch.setattr(persist, "preflight_candidate", lambda *args, **kw: None)
    monkeypatch.setattr(persist, "planned_paths", lambda *args, **kw: [tmp_path / "preview.rules"])
    args = ["persist", A, str(source), "--method", "udev", "--dry-run"]
    assert cli.main([*args, "--oneshot"]) == 0
    text = capsys.readouterr().out
    assert "verified readback" in text and "on this boot" in text
    assert "With --confirm, persist starts a udev trial" in text
    assert "separate confirm command on this boot keeps the rule for later boots" in text
    assert not (tmp_path / "preview.rules").exists()
    monkeypatch.setattr("edid_wizard.persist._paths.uses_systemd_udev", lambda: True)
    assert cli.main(["persist", A, "--method", "udev", "--dry-run", "--grace", "--rehearse"]) == 0
    rehearsal = capsys.readouterr().out
    assert "Recovery rehearsal (udev)" in rehearsal
    assert "No files will be written." in rehearsal
    assert "without installing EDID bytes" in rehearsal
    assert not (tmp_path / "preview.rules").exists()


def test_reprobe_single_and_group_forward_grace_to_trial_timeout(monitor, tmp_path, monkeypatch, capsys):
    import io
    from contextlib import contextmanager
    from pathlib import Path

    raw = document()
    staged = document(2)
    monitor(A, raw)
    monitor(B, raw)
    monkeypatch.setattr(system, "require_root", lambda op: None)
    fake_stdin = io.StringIO()
    monkeypatch.setattr(fake_stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", fake_stdin)
    monkeypatch.setattr(system, "await_confirmation", lambda seconds, word: True)

    def make_review(name):
        status = system.OverrideStatus(True, raw, staged)
        return system.ReprobeReview(name, (1, 1), (2, 2), status)

    monkeypatch.setattr(system, "review_reprobe", make_review)
    seen: list[tuple[str, float | None]] = []

    @contextmanager
    def fake_write_trial(connector, data, *, trial_timeout=90.0, **kw):
        seen.append(("single", trial_timeout))
        snap = system.OverrideSnapshot(connector, raw, staged, Path("/mock/s.bin"), staged, activate=True)
        yield snap, lambda: None

    @contextmanager
    def fake_reprobe_group(reviews, *, trial_timeout=90.0, **kw):
        seen.append(("group", trial_timeout))
        snaps = [
            system.OverrideSnapshot(r.connector, raw, staged, Path("/mock/g.bin"), staged, activate=True)
            for r in reviews
        ]
        yield tuple(r.current for r in reviews), snaps, lambda: None

    monkeypatch.setattr(system, "write_trial", fake_write_trial)
    monkeypatch.setattr(system, "reprobe_group", fake_reprobe_group)
    witnesses: list[tuple[str, bytes, bytes]] = []
    monkeypatch.setattr(
        persist,
        "record_live_trial_witness",
        lambda conn, orig, cand: witnesses.append((conn, orig, cand)) or True,
    )

    backup_dir = str(tmp_path / "backups")
    assert cli.main(["reprobe", A, "--grace", "120", "--backup-dir", backup_dir, "--dry-run", "--json"]) == 0
    single_review = json.loads(capsys.readouterr().out)["review_sha256"]
    assert cli.main([
        "reprobe", A, "--grace", "120", "--backup-dir", backup_dir,
        "--review-sha256", single_review, "--confirm", "--json",
    ]) == 0
    capsys.readouterr()

    assert cli.main(["reprobe", A, B, "--grace", "120", "--backup-dir", backup_dir, "--dry-run", "--json"]) == 0
    group_review = json.loads(capsys.readouterr().out)["review_sha256"]
    assert cli.main([
        "reprobe", A, B, "--grace", "120", "--backup-dir", backup_dir,
        "--review-sha256", group_review, "--confirm", "--json",
    ]) == 0
    assert seen == [("single", 120.0), ("group", 120.0)]
    assert witnesses == [(A, raw, staged), (A, raw, staged), (B, raw, staged)]

    # Cancelled reprobe trials must not record live-trial witnesses.
    witnesses.clear()
    monkeypatch.setattr(system, "await_confirmation", lambda seconds, word: False)
    assert cli.main([
        "reprobe", A, "--grace", "120", "--backup-dir", backup_dir,
        "--review-sha256", single_review, "--confirm", "--json",
    ]) == 1
    assert cli.main([
        "reprobe", A, B, "--grace", "120", "--backup-dir", backup_dir,
        "--review-sha256", group_review, "--confirm", "--json",
    ]) == 1
    assert witnesses == []


def test_cli_read_and_write_format_empty_edid_errors(tmp_path, monkeypatch, caplog):
    candidate = tmp_path / "cand.bin"
    candidate.write_bytes(document())
    monkeypatch.setattr(
        system,
        "read_edid_from_drm",
        lambda c, **kw: (_ for _ in ()).throw(system._EmptyEdid(f"EDID file is empty for connector: {c}")),
    )
    monkeypatch.setattr(system, "connector_connected", lambda c: True)
    monkeypatch.setattr(
        system,
        "inspect_connector_driver",
        lambda c: system.ConnectorDriverInfo(c, "amdgpu", None, False),
    )

    caplog.clear()
    assert cli.main(["read", A, "-o", str(tmp_path / "out.bin"), "--confirm"]) == 65
    assert f"Linux reports {A} as connected (driver: amdgpu)" in caplog.text
    assert "EDID file is empty" not in caplog.text

    caplog.clear()
    assert cli.main(["write", A, str(candidate), "--dry-run"]) == 65
    assert f"Linux reports {A} as connected (driver: amdgpu)" in caplog.text
    assert "EDID file is empty" not in caplog.text

    caplog.clear()
    assert cli.main([
        "write-group", "--display", A, str(candidate), str(candidate),
        "--display", B, str(candidate), str(candidate), "--dry-run",
    ]) == 65
    assert f"Linux reports {A} as connected (driver: amdgpu)" in caplog.text
    assert "EDID file is empty" not in caplog.text


def test_cmd_gui_notifies_desktop_without_tty_and_hides_launch_token(monkeypatch):
    import argparse
    import io
    import subprocess
    from types import SimpleNamespace

    non_tty = io.StringIO()
    monkeypatch.setattr(non_tty, "isatty", lambda: False)
    monkeypatch.setattr(sys, "stderr", non_tty)

    sent: list[list[str]] = []
    monkeypatch.setattr(cli, "find_executable", lambda name: f"/usr/bin/{name}" if name == "zenity" else None)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: sent.append(cmd) or SimpleNamespace(returncode=0),
    )

    secret_token = "t" * 32
    monkeypatch.setattr(
        "werkzeug.serving.make_server",
        lambda *a, **kw: SimpleNamespace(
            server_port=5056, serve_forever=lambda: None, server_close=lambda: None,
        ),
    )
    monkeypatch.setattr("webbrowser.open", lambda url: False)

    with pytest.raises(OSError, match="interactive terminal"):
        cli.cmd_gui.__wrapped__(
            argparse.Namespace(port=0, no_browser=False, auth_token=secret_token, insecure_no_auth=False),
        )
    assert len(sent) == 1 and sent[0][0] == "/usr/bin/zenity"
    assert secret_token not in " ".join(sent[0])
