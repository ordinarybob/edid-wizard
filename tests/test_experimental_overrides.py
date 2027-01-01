"""Tests for opt-in experimental hardware-probing overrides and hard-block boundaries."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from edid_wizard import editor, validation
from edid_wizard._cli_args import build_parser
from edid_wizard._cli_files import cmd_modify, cmd_validate
from edid_wizard._errors import ValidationError
from edid_wizard._validation_contract import HARD_BLOCK_CODES, ValidationIssue, ValidationReport
from edid_wizard.modifier import (
    program_timing,
    set_display_range_limits,
    set_hdmi_forum_features,
    set_manufacturer_id,
    set_model_code,
)
from edid_wizard.parser import parse_edid
from edid_wizard.persist._paths import Paths
from edid_wizard.persist._state import Installation, _decode_installation

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "lg-g4-oled.bin"


def _lg_raw() -> bytes:
    return FIXTURE.read_bytes()


def _resign_base(raw: bytes) -> bytes:
    buf = bytearray(raw)
    buf[127] = (-sum(buf[:127])) & 0xFF
    return bytes(buf)


def _lower_frl_force_dsc(raw: bytes) -> bytes:
    edid = parse_edid(raw)
    return set_hdmi_forum_features(
        edid,
        max_frl_rate=3,
        dsc_1p2=True,
        dsc_frl_rate=3,
        dsc_10bpc=True,
        dsc_12bpc=True,
        dsc_native_420=True,
        dsc_max_slices=4,
        dsc_max_chunk_kb=8,
        scdc_present=True,
    ).raw


def _raise_range_overclock(raw: bytes) -> bytes:
    edid = parse_edid(raw)
    return set_display_range_limits(
        edid,
        max_v_rate_hz=200,
        max_h_rate_khz=255,
        max_pixel_clock_mhz=1400,
    ).raw


def _raise_frl_beyond_spec(raw: bytes) -> bytes:
    edid = parse_edid(raw)
    return set_hdmi_forum_features(edid, max_frl_rate=7, dsc_frl_rate=7).raw


def _push_165hz(raw: bytes) -> bytes:
    edid = parse_edid(raw)
    return program_timing(edid, 3840, 2160, 165.0, method="cvt-rb2", target="auto").raw


def _widen_vrr(raw: bytes) -> bytes:
    edid = parse_edid(raw)
    return set_hdmi_forum_features(edid, vrr_min_hz=20, vrr_max_hz=180).raw


def _upgrade_13_to_14(raw: bytes) -> bytes:
    buf = bytearray(raw)
    assert buf[18] == 1 and buf[19] == 3
    buf[19] = 4
    # In EDID 1.4, default range formula 0x00 requires continuous frequency (byte 24 bit 0).
    buf[24] |= 1
    return _resign_base(bytes(buf))


def test_validation_report_hard_vs_experimental_split() -> None:
    structural = ValidationIssue("bad_checksum", "structural_integrity", "export", "bad checksum")
    identity = ValidationIssue("display_identity_mismatch", "hardware_safety", "activation", "wrong model")
    safety = ValidationIssue("frl_rate_exceeds_original", "hardware_safety", "activation", "raised FRL")
    trial = ValidationIssue(
        "vrr_range_expanded", "trial_confirmable", "trial", "widened VRR", confirmable_for_trial=True,
    )

    assert "display_identity_mismatch" in HARD_BLOCK_CODES
    assert "edid_interface_type_mismatch" in HARD_BLOCK_CODES
    assert "edid_version_mismatch" in HARD_BLOCK_CODES
    assert "no_usable_video_modes" in HARD_BLOCK_CODES

    exp_only = ValidationReport("activation", (safety, trial))
    assert not exp_only.ok
    assert exp_only.ok_for_experimental
    assert exp_only.hard_blocking == ()
    assert exp_only.experimental_overrides == (safety, trial)
    payload = exp_only.to_dict()
    assert payload["ok_for_experimental"] is True
    assert payload["hard_blocking"] == []
    assert len(payload["experimental_overrides"]) == 2

    with_identity = ValidationReport("activation", (identity, safety))
    assert not with_identity.ok_for_experimental
    assert with_identity.hard_blocking == (identity,)
    assert with_identity.experimental_overrides == (safety,)

    with_struct = ValidationReport("export", (structural, safety))
    assert not with_struct.ok_for_experimental
    assert with_struct.hard_blocking == (structural,)


def test_experimental_unlocks_probing_edits_while_default_stays_strict() -> None:
    original = _lg_raw()
    for candidate in (
        _raise_range_overclock(original),
        _raise_frl_beyond_spec(original),
        _push_165hz(original),
        _widen_vrr(original),
    ):
        strict_export = validation.validate_export_report(original, candidate)
        strict_cand = validation.validate_candidate_report(original, candidate)
        assert not (strict_export.ok and strict_cand.ok)

        exp_export = validation.validate_export_report(original, candidate, allow_experimental=True)
        exp_cand = validation.validate_candidate_report(original, candidate, allow_experimental=True)
        assert exp_export.ok_for_experimental
        assert exp_cand.ok_for_experimental
        # Wrapper functions accept allow_experimental=True without raising.
        validation.validate_export(original, candidate, allow_experimental=True)
        validation.validate_candidate(original, candidate, allow_experimental=True)

        review = editor.review_document(original, candidate)
        assert review["can_activate"] is False
        assert review["can_experimental_activate"] is True
        assert review["requires_experimental_override"] is True
        assert review["hard_blocking_errors"] == []
        assert review["experimental_issues"]
        assert all(isinstance(item, dict) and item.get("message") for item in review["experimental_issues"])

        exp_review = editor.review_document(original, candidate, allow_experimental=True)
        assert exp_review["can_activate"] is True
        assert exp_review["requires_experimental_override"] is False


def test_lower_frl_force_dsc_and_edid_upgrade_allowed_experimentally() -> None:
    original = _lg_raw()
    forced_dsc = _lower_frl_force_dsc(original)
    validation.validate_export(original, forced_dsc, allow_experimental=True)
    validation.validate_candidate(original, forced_dsc, allow_experimental=True)

    upgraded = _upgrade_13_to_14(original)
    with pytest.raises(ValidationError):
        validation.validate_candidate(original, upgraded)
    # EDID 1.3 -> 1.4 emits trial-confirmable edid_revision_upgraded and is allowed experimentally.
    validation.validate_candidate(original, upgraded, allow_experimental=True)


def test_hard_blocks_still_fail_with_allow_experimental() -> None:
    original = _lg_raw()
    edid = parse_edid(original)

    wrong_mfg = set_manufacturer_id(edid, "SAM").raw
    with pytest.raises(ValidationError):
        validation.validate_candidate(original, wrong_mfg, allow_experimental=True)
    review_mfg = editor.review_document(original, wrong_mfg)
    assert review_mfg["can_experimental_activate"] is False
    assert review_mfg["hard_blocking_errors"]

    wrong_model = set_model_code(edid, 0x1234).raw
    with pytest.raises(ValidationError):
        validation.validate_candidate(original, wrong_model, allow_experimental=True)

    downgraded = bytearray(original)
    downgraded[19] = 2  # EDID 1.3 -> 1.2 triggers hard-stop edid_version_mismatch
    with pytest.raises(ValidationError):
        validation.validate_candidate(original, _resign_base(bytes(downgraded)), allow_experimental=True)

    flipped = bytearray(original)
    flipped[20] ^= 0x80  # digital <-> analog
    analog = _resign_base(bytes(flipped))
    with pytest.raises(ValidationError):
        validation.validate_candidate(original, analog, allow_experimental=True)

    bad_checksum = bytearray(original)
    bad_checksum[127] ^= 0xFF
    with pytest.raises(ValidationError):
        validation.validate_export(original, bytes(bad_checksum), allow_experimental=True)

    truncated = original[:127]
    with pytest.raises(ValidationError):
        validation.validate_export(original, truncated, allow_experimental=True)


def test_installation_experimental_roundtrip_and_matches_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from edid_wizard import system

    original = _lg_raw()
    candidate = _raise_frl_beyond_spec(original)
    digest = hashlib.sha256(candidate).hexdigest()
    orig_digest = hashlib.sha256(original).hexdigest()
    monkeypatch.setattr(
        system,
        "override_status",
        lambda _conn: SimpleNamespace(active=True, original=candidate),
    )
    roots = Paths(state=str(tmp_path / "state"))
    base_record = Installation(
        connector="card1-HDMI-A-1",
        method="systemd",
        roots=roots,
        sha256=digest,
        original_sha256=orig_digest,
        installation_id="ab" * 16,
        grace=True,
        boot="11111111-2222-3333-4444-555555555555",
        experimental=True,
    )
    base_record.artifacts = {str(base_record.primary[0]): digest}
    payload = asdict(base_record)
    record = _decode_installation(
        "card1-HDMI-A-1",
        base_record.record,
        json.dumps(payload).encode("utf-8"),
    )
    assert record.experimental is True
    assert record.matches_active(candidate, baseline=original) is True

    strict_record = Installation(
        connector=record.connector,
        method=record.method,
        roots=roots,
        sha256=record.sha256,
        original_sha256=record.original_sha256,
        installation_id=record.installation_id,
        grace=True,
        boot=record.boot,
        artifacts=dict(record.artifacts),
        experimental=False,
    )
    with pytest.raises(ValidationError):
        strict_record.matches_active(candidate, baseline=original)


def test_login_auto_signin_static_wiring() -> None:
    repo = Path(__file__).resolve().parent.parent
    html = (repo / "edid_wizard" / "web" / "templates" / "login.html").read_text(encoding="utf-8")
    init_js = (repo / "edid_wizard" / "web" / "static" / "login_init.js").read_text(encoding="utf-8")
    login_js = (repo / "edid_wizard" / "web" / "static" / "login.js").read_text(encoding="utf-8")
    login_css = (repo / "edid_wizard" / "web" / "static" / "login.css").read_text(encoding="utf-8")

    init_tag = '<script src="/static/login_init.js"></script>'
    assert init_tag in html
    assert "defer" not in init_tag
    assert 'id="auto-status"' in html and 'id="manual-login"' in html
    assert "auto-signin" in init_js
    assert 'document.documentElement.classList.remove("auto-signin")' in login_js
    assert "html.auto-signin #manual-login { display: none; }" in login_css


def test_cli_flags_and_validate_allow_experimental(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    parser = build_parser()
    for sub in ("modify", "validate", "write", "write-group", "persist-group", "persist"):
        assert "--allow-experimental" in parser.format_help() or any(
            "--allow-experimental" in action.option_strings
            for action in parser._subparsers._group_actions[0].choices[sub]._actions  # type: ignore[union-attr]
        )

    original = _lg_raw()
    candidate = _raise_frl_beyond_spec(original)
    orig_path = tmp_path / "orig.bin"
    cand_path = tmp_path / "cand.bin"
    orig_path.write_bytes(original)
    cand_path.write_bytes(candidate)

    strict_args = argparse.Namespace(
        command="validate", file=str(cand_path), original=str(orig_path),
        input_format="bin", json=True, allow_experimental=False,
    )
    assert cmd_validate(strict_args) == 1
    capsys.readouterr()

    exp_args = argparse.Namespace(
        command="validate", file=str(cand_path), original=str(orig_path),
        input_format="bin", json=True, allow_experimental=True,
    )
    assert cmd_validate(exp_args) == 0
    capsys.readouterr()

    out_path = tmp_path / "out.bin"
    mod_args = parser.parse_args([
        "modify", str(orig_path), "-o", str(out_path), "--frl-rate", "7", "--allow-experimental", "--confirm",
    ])
    assert cmd_modify(mod_args) == 0
    assert out_path.exists()
    capsys.readouterr()


def test_web_export_honors_allow_experimental() -> None:
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    original = _lg_raw()
    client = authenticated_client(create_app())

    inspected = client.post("/api/parse", json={"edid_hex": original.hex()}).get_json()
    mod = client.post("/api/modify", json={
        "edid_hex": original.hex(),
        "original_hex": original.hex(),
        "origin": inspected["origin"],
        "modifications": [{"type": "set_hdmi_forum_features", "params": {"max_frl_rate": 7, "dsc_frl_rate": 7}}],
    })
    assert mod.status_code == 200
    body = mod.get_json()
    assert body["review"]["can_activate"] is False
    assert body["review"]["can_experimental_activate"] is True
    assert body["review"]["requires_experimental_override"] is True

    payload = {
        "original_hex": original.hex(),
        "origin": inspected["origin"],
        "edid_hex": body["edid_hex"],
        "review_token": body["review_token"],
    }
    denied = client.post("/api/export", json={**payload, "format": "bin"})
    assert denied.status_code == 400

    allowed = client.post("/api/export", json={**payload, "format": "bin", "allow_experimental": True})
    assert allowed.status_code == 200
    assert allowed.data == bytes.fromhex(body["edid_hex"])
