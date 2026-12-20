"""Stable command I/O and explicit persistence marker errors across Python versions."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from edid_wizard import cli
from edid_wizard._errors import ConfirmGateError, PersistError
from edid_wizard.parser import parse_edid
from edid_wizard.persist import grace, oneshot
from edid_wizard.persist._paths import Paths
from edid_wizard.persist._state import Installation, reject_conflicts
from tests import test_audit_lens_5

lab = test_audit_lens_5.lab

SOURCE = Path(__file__).resolve().parents[1] / "fixtures/lg-g4-oled.bin"
PORT = "card0-DP-1"
PLAN = json.dumps([{
    "type": "add_localized_table",
    "params": {"language": "JPN", "country": 392, "encoding": "UTF-16BE", "model": "表示器"},
}], ensure_ascii=False).encode("utf-8")


@pytest.mark.parametrize("encoding", ["ascii", "latin-1", "utf-8"])
def test_plan_stdin_and_file_agree_under_different_codecs(tmp_path, monkeypatch, capsys, encoding):
    filename = tmp_path / "plan.json"
    filename.write_bytes(PLAN)
    target = tmp_path / "test.bin"
    args = ["modify", str(SOURCE), "-o", str(target), "--json", "--plan"]
    assert cli.main([*args, str(filename), "--dry-run"]) == 0
    review = json.loads(capsys.readouterr().out)
    with io.TextIOWrapper(io.BytesIO(PLAN), encoding=encoding) as source:
        monkeypatch.setattr(sys, "stdin", source)
        assert cli.main([*args, "-", "--confirm"]) == 0
    raw = target.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == review["sha256"] == json.loads(capsys.readouterr().out)["sha256"]
    assert parse_edid(raw).extensions[-1].decoded.tables[0].model == "表示器"


def test_non_utf8_pipe_is_refused_even_with_a_permissive_console(tmp_path, monkeypatch, capsys):
    target = tmp_path / "test.bin"
    payload = PLAN.replace("表示器".encode(), b"\xe9")
    with io.TextIOWrapper(io.BytesIO(payload), encoding="latin-1") as source:
        monkeypatch.setattr(sys, "stdin", source)
        assert cli.main(["modify", str(SOURCE), "-o", str(target), "--json", "--plan", "-", "--confirm"]) != 0
    assert "utf-8" in json.loads(capsys.readouterr().out)["error"]
    assert not target.exists()


def test_ascii_stdout_cannot_turn_a_valid_edit_into_failure(tmp_path):
    target = tmp_path / "test.bin"
    process = subprocess.run(
        [sys.executable, "-B", "-m", "edid_wizard", "modify", str(SOURCE),
         "-o", str(target), "--plan", "-", "--confirm"],
        input=PLAN, capture_output=True, env=dict(os.environ, PYTHONIOENCODING="ascii:strict"),
        cwd=SOURCE.parents[1], check=False,
    )
    assert process.returncode == 0, process.stderr
    assert b"Written " in process.stdout
    assert parse_edid(target.read_bytes()).extensions[-1].decoded.tables[0].model == "表示器"


@pytest.fixture
def roots(tmp_path):
    names = ("state", "services", "firmware", "overrides", "rules", "rehearsal", "scripts")
    return Paths(**{n: str(tmp_path / n) for n in names})


def test_absent_markers_are_not_pending(roots):
    reject_conflicts(PORT, roots, None)
    assert not oneshot.is_oneshot_install_pending(PORT, state_dir=roots.state)


@pytest.mark.parametrize("denied", [False, True], ids=["nonregular", "inaccessible"])
@pytest.mark.parametrize("kind", ["trial", "claim", "grace", "rule", "owner"])
def test_state_evidence_errors_are_not_absence(roots, monkeypatch, kind, denied):
    marker = {
        "trial": roots.trial_files(PORT)[0], "claim": roots.trial_files(PORT)[-1],
        "grace": roots.grace_files(PORT)[0], "rule": roots.primary(PORT, "udev", oneshot=True)[1],
        "owner": roots.record(PORT),
    }[kind]
    if denied:
        stat = Path.lstat

        def denied_stat(path, *args, **kwargs):
            if path == marker:
                raise PermissionError(str(path))
            return stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "lstat", denied_stat)
        # Python 3.14 returns false on an inaccessible path. Older versions raised.
        exists = Path.exists
        monkeypatch.setattr(Path, "exists", lambda p: False if p == marker else exists(p))
    else:
        marker.mkdir(parents=True)
    if kind == "owner":
        monkeypatch.setattr("edid_wizard.persist.require_root", lambda *args: None)
        with pytest.raises(OSError):
            grace.run_grace_revert(PORT, state_dir=roots.state)
    else:
        with pytest.raises(OSError):
            reject_conflicts(PORT, roots, None)
        if kind in {"trial", "claim"}:
            with pytest.raises(OSError):
                oneshot.is_oneshot_install_pending(PORT, state_dir=roots.state)


@pytest.mark.parametrize("marker", ["applied", "installed"])
def test_nonregular_one_shot_evidence_is_rejected(roots, marker):
    record = Installation(PORT, "udev", roots, "", "", oneshot=True, boot="test-boot")
    _, installed, applied, _, _ = roots.trial_files(PORT)
    installed.parent.mkdir()
    for name, path in [("installed", installed), ("applied", applied)]:
        if name == marker:
            path.mkdir()
        else:
            path.write_bytes(oneshot.witness(record, "test-boot"))
    with pytest.raises(OSError):
        oneshot.witnessed(record, "test-boot")


@pytest.mark.parametrize("index", [0, 1])
def test_nonregular_grace_evidence_is_rejected(roots, index):
    record = Installation(PORT, "systemd", roots, "", "", grace=True, boot="install-boot")
    marker, installed, _, _ = roots.grace_files(PORT)
    marker.parent.mkdir()
    if index == 0:
        marker.mkdir()
        installed.write_bytes(b"install-boot\n")
    else:
        marker.write_bytes(grace._marker(record))
        installed.mkdir()
    with pytest.raises(ConfirmGateError):
        grace._verify_marker(record)


@pytest.mark.parametrize("index", [0, 1, 2])
def test_grace_files_without_a_record_are_never_reported_idle(lab, index):
    orphan = lab.roots.grace_files(PORT)[index]
    orphan.parent.mkdir(exist_ok=True)
    orphan.write_bytes(b"previous trial")
    with pytest.raises(PersistError, match="metadata is missing"):
        grace.run_grace_revert(PORT, state_dir=lab.roots.state)
    with pytest.raises(ValueError, match="grace install pending"):
        reject_conflicts(PORT, lab.roots, None)
    status = lab.status(PORT)
    assert not status["apply_verified"] and any("no matching grace" in issue for issue in status["issues"])
    assert orphan.read_bytes() == b"previous trial"


@pytest.mark.parametrize("index", [0, 1, 2, 3, 4])
def test_leftover_one_shot_evidence_cannot_give_clean_status(lab, index):
    orphan = lab.roots.trial_files(PORT)[index]
    orphan.parent.mkdir(exist_ok=True)
    orphan.write_bytes(b"previous trial")
    with pytest.raises(ValueError, match="oneshot install pending"):
        reject_conflicts(PORT, lab.roots, None)
    status = lab.status(PORT)
    assert not status["apply_verified"] and any("One-shot files" in issue for issue in status["issues"])
    assert orphan.read_bytes() == b"previous trial"
