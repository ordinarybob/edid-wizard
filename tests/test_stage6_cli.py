"""Deterministic unit, CLI, and Flask contract tests for Stage 6."""

from __future__ import annotations

import argparse
import errno
import io
import json
import logging
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from edid_wizard import _cli_common, _cli_linux, _cli_persist, cli, persist, system
from edid_wizard._cli_args import build_parser
from edid_wizard._cli_common import EX_DATAERR, EX_GENERIC, EX_IOERR, EX_NOPERM, EX_OK, EX_USAGE, UsageError
from edid_wizard._errors import ConfirmGateError, LockdownActiveError, PersistError
from edid_wizard.format import format_frl_summary, format_mode_line, format_model_code
from edid_wizard.modifier import add_displayid_timing, add_extension
from edid_wizard.parser import parse_edid
from edid_wizard.persist._paths import Paths
from edid_wizard.persist._state import Installation, _decode_installation
from tests.persist_lab import DISPLAY, PORT


def _write_edid(path: Path, data: bytes = DISPLAY) -> str:
    path.write_bytes(data)
    return str(path)


def _sample_installation(roots: Paths) -> Installation:
    return Installation(
        connector=PORT,
        method="systemd",
        roots=roots,
        sha256="a" * 64,
        original_sha256="b" * 64,
        installation_id="1" * 32,
        grace=False,
        oneshot=False,
        installed_at="2026-12-30T00:00:00Z",
        display_name="LG OLED",
        summary="120 Hz cap",
    )


# ---------------------------------------------------------------------------
# F1.3, F1.21: formatting helpers, DisplayID interlaced wording, ASCII stream
# ---------------------------------------------------------------------------


def test_format_helpers_and_ascii_transliteration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert format_model_code(0x82CD) == "0x82CD (33485)"
    assert format_frl_summary(0) == "-"
    assert "48 Gbit/s" in format_frl_summary(6)
    assert "reserved" in format_frl_summary(99)
    assert format_mode_line(3840, 2160, False, 120.0) == "3840x2160 @ 120.00 Hz"
    assert "field rate" in format_mode_line(1920, 1080, True, 60.0)
    assert "30.00 frames/s" in format_mode_line(1920, 1080, True, 60.0)

    # DisplayID interlaced timing wording in cmd_inspect.
    base_only = bytearray(DISPLAY[:128])
    base_only[126] = 0
    base_only[127] = -sum(base_only[:127]) & 255
    doc = add_extension(parse_edid(bytes(base_only)), "displayid-1")
    doc = add_displayid_timing(
        doc,
        pixel_clock_khz=74250,
        h_active=1920,
        h_blank=280,
        h_front_porch=88,
        h_sync_width=44,
        v_active=1080,
        v_blank=45,
        v_front_porch=4,
        v_sync_width=5,
        interlaced=True,
    )
    src = _write_edid(tmp_path / "interlaced.bin", doc.raw)
    assert cli.main(["inspect", src]) == EX_OK
    out = capsys.readouterr().out
    assert "field rate" in out

    # encoding=None guard and transliteration of Unicode multiplication/dot.
    buf = io.StringIO()
    wrapper = cli._TransliteratingStream(buf)
    wrapper.write("3840\u00d72160 \u00b7 120 Hz\n")
    rendered = buf.getvalue()
    assert rendered == "3840x2160 | 120 Hz\n" or ("3840x2160" in rendered and "\u00d7" not in rendered)
    assert "\u00b7" not in rendered


def test_main_handles_stdout_encoding_none(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    class _NoneEncodingStream(io.TextIOWrapper):
        @property
        def encoding(self) -> str:  # type: ignore[override]
            return None  # type: ignore[return-value]

    monkeypatch.setattr(cli, "_run_cli", lambda argv: EX_OK)
    assert cli.main(["list"]) == EX_OK
    raw_buf = io.BytesIO()
    stream = _NoneEncodingStream(raw_buf, encoding="utf-8")
    monkeypatch.setattr("sys.stdout", stream)
    monkeypatch.setattr("sys.__stdout__", stream)
    assert cli.main(None) == EX_OK
    capsys.readouterr()


# ---------------------------------------------------------------------------
# F1.5: --json support & rejection matrix
# ---------------------------------------------------------------------------


def test_json_support_and_rejection_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(_cli_linux, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(_cli_common, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda _conn, raw=False: DISPLAY)

    out_bin = tmp_path / "single.bin"
    assert cli.main(["read", PORT, "-o", str(out_bin), "--json"]) == EX_OK
    read_payload = json.loads(capsys.readouterr().out)
    assert read_payload["connector"] == PORT or read_payload.get("written") is True

    monkeypatch.setattr(cli, "scan_all_edids", lambda drm_base="/sys/class/drm/": ({PORT: DISPLAY}, {}))
    assert cli.main(["read-all", "--json"]) == EX_OK
    all_payload = json.loads(capsys.readouterr().out)
    assert PORT in json.dumps(all_payload)

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    assert cli.main(["backups", "--backup-dir", str(backup_dir), "--json"]) == EX_OK
    backups_payload = json.loads(capsys.readouterr().out)
    assert backups_payload["backups"] == []
    assert cli.main(["list-backups", "--backup-dir", str(backup_dir), "--json"]) == EX_OK
    assert json.loads(capsys.readouterr().out)["backups"] == []

    src = _write_edid(tmp_path / "sample.bin")
    assert cli.main(["inspect", src, "--format", "text", "--json"]) == EX_USAGE
    assert capsys.readouterr().out

    assert cli.main(["gui", "--json"]) == EX_USAGE
    assert capsys.readouterr().out

    assert cli.main(["_trial-watchdog", str(tmp_path / "missing.json"), "--json"]) == EX_USAGE
    assert capsys.readouterr().out


# ---------------------------------------------------------------------------
# F1.6, E3.18, E3.19: Installation metadata, backward decode & TTY gate
# ---------------------------------------------------------------------------


def test_installation_human_metadata_and_backward_compatible_decode(tmp_path: Path) -> None:
    roots = Paths(state=str(tmp_path / "state"))
    record = _sample_installation(roots)
    record.artifacts[str(record.primary[0])] = record.sha256
    encoded = json.dumps(asdict(record)).encode("utf-8")
    decoded = _decode_installation(PORT, record.record, encoded)
    assert decoded.installed_at == "2026-12-30T00:00:00Z"
    assert decoded.display_name == "LG OLED"
    assert decoded.summary == "120 Hz cap"

    legacy = asdict(record)
    for key in ("installed_at", "display_name", "summary"):
        legacy.pop(key)
    decoded_legacy = _decode_installation(PORT, record.record, json.dumps(legacy).encode("utf-8"))
    assert decoded_legacy.installed_at == ""
    assert decoded_legacy.display_name == ""
    assert decoded_legacy.summary == ""


def test_review_request_non_tty_fails_closed_and_interactive_helper_accepts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = argparse.Namespace(dry_run=False, confirm=True, review_sha256=None, json=False)
    monkeypatch.setattr("sys.stdin", io.StringIO("CONFIRM\n"))
    with pytest.raises(UsageError, match="review-sha256"):
        _cli_common.review_request(args, required=True)

    # Interactive confirmation helper accepts exact word only.
    monkeypatch.setattr("sys.stdin", io.StringIO("CONFIRM\n"))
    assert _cli_common.confirm_interactive(["Summary line"], prompt_word="CONFIRM", action_label="apply") is True
    monkeypatch.setattr("sys.stdin", io.StringIO("nope\n"))
    assert _cli_common.confirm_interactive(["Summary line"], prompt_word="CONFIRM", action_label="apply") is False


# ---------------------------------------------------------------------------
# F1.7, F1.10: scan_all_edids warning discipline & cmd_status format
# ---------------------------------------------------------------------------


def test_read_all_edids_ignores_disconnected_and_writeback_warnings(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        system,
        "list_drm_connectors",
        lambda drm_base="/sys/class/drm/": ["card1-Writeback-1", "card1-DP-1", PORT],
    )
    monkeypatch.setattr(
        system,
        "connector_connected",
        lambda name, drm_base="/sys/class/drm/": name == PORT,
    )
    monkeypatch.setattr(
        system,
        "read_edid_from_drm",
        lambda name, drm_base="/sys/class/drm/": DISPLAY if name == PORT else b"",
    )
    with caplog.at_level(logging.WARNING, logger="edid_wizard"):
        found = system.read_all_edids()
    assert found == {PORT: DISPLAY}
    assert not caplog.records


def test_cmd_status_shows_name_hex_model_and_snake_case_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "scan_all_edids", lambda drm_base="/sys/class/drm/": ({PORT: DISPLAY}, {}))
    assert cli.main(["status"]) == EX_OK
    text = capsys.readouterr().out
    assert "Name" in text
    assert "0x82CD" in text

    assert cli.main(["status", "--json"]) == EX_OK
    payload = json.loads(capsys.readouterr().out)
    row = payload["connectors"][0]
    for key in ("connector", "display_name", "manufacturer", "model_code", "model_hex", "hdmi", "frl", "vrr", "dsc"):
        assert key in row
    assert row["model_hex"].startswith("0x")


# ---------------------------------------------------------------------------
# F1.8, F1.16: sysexits exit codes, missing action mode, clean stderr / json
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (UsageError("bad usage"), EX_USAGE),
        (PermissionError("denied"), EX_NOPERM),
        (LockdownActiveError("locked"), EX_NOPERM),
        (OSError(errno.EIO, "io failure"), EX_IOERR),
        (ValueError("bad data"), EX_DATAERR),
        (ConfirmGateError("stale"), EX_GENERIC),
        (PersistError("persist fail"), EX_GENERIC),
    ],
)
def test_exit_codes_and_clean_error_output(
    exc: Exception,
    expected: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    @_cli_common.command
    def failing(_args: Any) -> int:
        raise exc

    text_args = argparse.Namespace(json=False, debug=False, verbose=False, log_format=None)
    assert failing(text_args) == expected
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("edid-wizard: ")

    json_args = argparse.Namespace(json=True, debug=False, verbose=False, log_format=None)
    assert failing(json_args) == expected
    json_cap = capsys.readouterr()
    assert json_cap.err == ""
    assert "error" in json.loads(json_cap.out)


def test_missing_dry_run_or_confirm_exits_usage(tmp_path: Path) -> None:
    src = _write_edid(tmp_path / "src.bin")
    dst = tmp_path / "dst.bin"
    assert cli.main(["modify", src, "--gamma", "2.3", "-o", str(dst)]) == EX_USAGE
    assert not dst.exists()


# ---------------------------------------------------------------------------
# F1.9, F1.18, F1.19, D1.5, D1.12, D1.25: modify flags, convert, repair
# ---------------------------------------------------------------------------


def test_modify_flags_fapa_help_kv_safety_and_new_subcommands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = build_parser()
    modify_help = ""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            modify_help = action.choices["modify"].format_help()
            top_help = parser.format_help()
            break
    else:
        pytest.fail("Missing subparsers action")

    assert "Fixed Audio Port Allocation" not in modify_help
    assert "_trial-watchdog" not in top_help
    assert "_live-udev-guard" not in top_help
    assert "_grace-deadline" not in top_help

    # Positional file after KV flag must not be swallowed.
    src = _write_edid(tmp_path / "kv.bin")
    dst = tmp_path / "kv-out.bin"
    parsed = parser.parse_args(["modify", "--hdr-eotf", "pq=on", src, "-o", str(dst), "--dry-run"])
    assert parsed.file == src
    assert parsed.hdr_eotf == ["pq=on"]

    # Case-insensitive on/off, codec names, speaker-layout, trailing global flags.
    assert cli.main(["modify", src, "--allm", "ON", "-o", str(dst), "--dry-run", "-q"]) == EX_OK
    capsys.readouterr()

    base_cta = bytearray(DISPLAY[:128])
    base_cta[126] = 1
    base_cta[127] = -sum(base_cta[:127]) & 255
    cta = bytearray(128)
    cta[:4] = b"\x02\x03\x04\x00"
    cta[127] = -sum(cta[:127]) & 255
    clean_src = _write_edid(tmp_path / "clean.bin", bytes(base_cta + cta))
    audio_dst = tmp_path / "audio.bin"
    assert cli.main(
        [
            "modify", clean_src, "--add-audio", "lpcm", "2", "48", "--bit-depths", "16",
            "--speaker", "ls_rs=on", "-o", str(audio_dst), "--draft", "--dry-run", "--verbose",
        ]
    ) == EX_OK
    capsys.readouterr()

    layout_dst = tmp_path / "layout.bin"
    assert cli.main(
        ["modify", clean_src, "--speaker-layout", "5.1", "-o", str(layout_dst), "--draft", "--dry-run"]
    ) == EX_OK
    capsys.readouterr()

    # Goal flags + --target auto + --method auto.
    for extra in (
        ["--cap-refresh", "120"],
        ["--vrr-goal", "48", "120"],
        ["--limit-color-depth", "8", "--remove-dolby-vision"],
        ["--add-resolution", "1920x1080@60", "--target", "auto", "--method", "auto"],
    ):
        assert cli.main(["modify", src, *extra, "-o", str(tmp_path / "goal.bin"), "--dry-run"]) == EX_OK
        capsys.readouterr()

    # convert & repair subcommands.
    conv_out = tmp_path / "converted.hex"
    assert cli.main(["convert", src, "-o", str(conv_out), "--output-format", "hex", "--confirm"]) == EX_OK
    assert conv_out.is_file()
    capsys.readouterr()

    broken = bytearray(DISPLAY)
    broken[-1] ^= 1
    broken_src = _write_edid(tmp_path / "broken.bin", bytes(broken))
    repaired_out = tmp_path / "repaired.bin"
    assert cli.main(["repair", broken_src, "--repair-checksums", "-o", str(repaired_out), "--dry-run"]) == EX_OK
    capsys.readouterr()


# ---------------------------------------------------------------------------
# F1.11–F1.23, E3.12: read, read-all resilience, rehearse, lockdown, udev
# ---------------------------------------------------------------------------


def test_read_without_confirm_and_resilient_read_all(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(_cli_linux, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(_cli_common, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda _conn, raw=False: DISPLAY)
    target = tmp_path / "captured.bin"
    assert cli.main(["read", PORT, "-o", str(target)]) == EX_OK
    assert target.read_bytes() == DISPLAY
    # Still refuses overwriting an existing file.
    assert cli.main(["read", PORT, "-o", str(target)]) == EX_IOERR
    capsys.readouterr()

    bad = bytes(128)
    monkeypatch.setattr(
        cli,
        "scan_all_edids",
        lambda drm_base="/sys/class/drm/": ({"card0-DP-1": bad, PORT: DISPLAY}, {}),
    )
    out_dir = tmp_path / "all-edids"
    code = cli.main(["read-all", "--format", "binary", "-o", str(out_dir)])
    assert code == EX_DATAERR
    assert (out_dir / f"{PORT}.bin").read_bytes() == DISPLAY
    assert not (out_dir / "card0-DP-1.bin").exists()
    capsys.readouterr()


def test_rehearse_confirm_word_lockdown_and_non_systemd_udev(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["rehearse-recovery", PORT, "--dry-run"]) == EX_OK
    capsys.readouterr()

    assert cli.main(["persist", PORT, "--rehearse", "--dry-run"]) == EX_OK
    capsys.readouterr()

    # --confirm-word KEEP keeps the default 15s grace window on dry-run.
    src = _write_edid(tmp_path / "write.bin")
    monkeypatch.setattr(_cli_linux, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(_cli_persist, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(_cli_common, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(system, "override_status", lambda _conn: SimpleNamespace(
        override=None, connected=True, original=DISPLAY, active=False, activation_issue=None,
    ))
    assert cli.main(["write", PORT, src, "--confirm-word", "KEEP", "--dry-run"]) == EX_OK
    assert "15" in capsys.readouterr().out

    # Lockdown EPERM includes firmware fallback command.
    monkeypatch.setattr(
        persist,
        "preflight_install",
        lambda _conn, _method: (_ for _ in ()).throw(
            LockdownActiveError("Kernel lockdown active")
        ),
    )
    monkeypatch.setattr(_cli_common, "detect_lockdown_mode", lambda: "confidentiality")
    monkeypatch.setattr("edid_wizard._lockdown.detect_lockdown_mode", lambda: "confidentiality")
    monkeypatch.setattr(_cli_common, "_safe_host_environment", lambda: None)
    err_code = cli.main(["persist", PORT, src, "--dry-run"])
    assert err_code == EX_NOPERM
    assert "--method firmware" in capsys.readouterr().err

    # Unflagged non-systemd udev is refused with EX_USAGE.
    monkeypatch.setattr(persist, "preflight_install", lambda _conn, _method: ("udev", None, None, False))
    monkeypatch.setattr("edid_wizard.persist._paths.uses_systemd_udev", lambda: False)
    monkeypatch.setattr(_cli_persist, "validate_delivery", lambda *_a: None)
    assert cli.main(["persist", PORT, src, "--method", "udev", "--dry-run"]) == EX_USAGE
    capsys.readouterr()


def test_stage6_challenger_regressions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    src = _write_edid(tmp_path / "cand.bin")

    # P1 #3: missing edid_file and file + --rehearse both exit EX_USAGE (not TypeError).
    assert cli.main(["persist", PORT, "--dry-run"]) == EX_USAGE
    assert capsys.readouterr().err
    assert cli.main(["persist", PORT, src, "--rehearse", "--dry-run"]) == EX_USAGE
    assert capsys.readouterr().err

    # P2 #5: positional file containing '=' after a KV flag must not be swallowed.
    eq_src = _write_edid(tmp_path / "my=display.bin")
    eq_dst = tmp_path / "my=out.bin"
    parser = build_parser()
    parsed_eq = parser.parse_args(["modify", "--hdr-eotf", "pq=on", eq_src, "-o", str(eq_dst), "--dry-run"])
    assert parsed_eq.file == eq_src
    assert parsed_eq.hdr_eotf == ["pq=on"]

    # P2 #6: retry-service-reload parser allows omitting --recovery-id (TTY fallback reachable).
    parsed_reload = parser.parse_args(["retry-service-reload", PORT, "--dry-run"])
    assert parsed_reload.connector == PORT
    assert parsed_reload.recovery_id is None

    # P2 #7: repair rejects non-bin --output-format at argparse.
    with pytest.raises(SystemExit) as exc:
        parser.parse_args([
            "repair", src, "--repair-checksums", "-o", str(tmp_path / "bad.hex"),
            "--output-format", "hex", "--dry-run",
        ])
    assert exc.value.code == 2
    capsys.readouterr()

    # P2 #8: persist --method udev --grace --confirm fails cleanly at preflight on non-systemd.
    monkeypatch.setattr(_cli_linux, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(_cli_persist, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(_cli_common, "read_drm_edid", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda _conn, raw=False: DISPLAY)
    monkeypatch.setattr(system, "require_root", lambda *_a, **_kw: None)
    monkeypatch.setattr(_cli_persist, "_read_owner_id", lambda _c: "")
    monkeypatch.setattr(persist, "preflight_install", lambda _conn, _method: ("udev", None, None, False))
    monkeypatch.setattr("edid_wizard.persist._paths.uses_systemd_udev", lambda: False)
    monkeypatch.setattr(_cli_persist, "validate_delivery", lambda *_a: None)
    monkeypatch.setattr(
        persist,
        "install_udev_override",
        lambda *_a, **_kw: pytest.fail("non-systemd udev --grace must fail before install"),
    )
    assert cli.main(["persist", PORT, src, "--method", "udev", "--grace", "--confirm"]) == EX_USAGE
    assert "systemd" in capsys.readouterr().err.lower()

    # P2 #9: read-all --format hex reports connected read errors on stderr.
    monkeypatch.setattr(
        cli,
        "scan_all_edids",
        lambda drm_base="/sys/class/drm/": ({PORT: DISPLAY}, {"card0-DP-2": "read failed"}),
    )
    assert cli.main(["read-all", "--format", "hex"]) == EX_DATAERR
    hex_cap = capsys.readouterr()
    assert PORT in hex_cap.out
    assert "card0-DP-2" in hex_cap.err and "read failed" in hex_cap.err


# ---------------------------------------------------------------------------
# A2.28: POST-only /api/persist-status & explicit /api/import/<mode> routes
# ---------------------------------------------------------------------------


def test_web_persist_status_rejects_get_and_explicit_import_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, device_delivery

    app = create_app()
    client = authenticated_client(app)

    assert client.get("/api/persist-status", query_string={"connector": PORT}).status_code in (400, 405)

    registered = {rule.rule for rule in app.url_map.iter_rules()}
    for mode in (
        "complete",
        "defaults",
        "copy-extensions",
        "replace-extensions",
        "inf-extension",
        "cru-file-copy",
        "cru-extension-copy",
        "cru-indexed-copy",
    ):
        assert f"/api/import/{mode}" in registered

    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", lambda _c: DISPLAY)
    packet = device_delivery(client, monkeypatch, DISPLAY)
    account = json.dumps({"original_hex": packet["original_hex"], "origin": packet["origin"]}).encode("utf-8")
    partial = DISPLAY[:128] + bytes(128) + DISPLAY[256:]
    resp_defaults = client.post(
        "/api/import/defaults",
        data={
            "file": (io.BytesIO(partial), "defaults.bin"),
            "defaults": (io.BytesIO(account), "account.json", "application/json"),
        },
        content_type="multipart/form-data",
    )
    assert resp_defaults.status_code == 200
    resp_complete = client.post(
        "/api/import/complete",
        data={
            "file": (io.BytesIO(DISPLAY), "complete.bin"),
            "complete": (io.BytesIO(account), "account.json", "application/json"),
        },
        content_type="multipart/form-data",
    )
    assert resp_complete.status_code == 200
