"""Command-line review and reporting against isolated multi-display endpoints."""

import json
from functools import partial
from hashlib import sha256
from pathlib import Path

import pytest

from edid_wizard import system
from edid_wizard._cli_common import EX_DATAERR, EX_GENERIC, EX_OK, EX_USAGE
from edid_wizard.cli import main
from tests import test_direct_activation
from tests.test_direct_transactions import DP, HDMI

live = test_direct_activation.live
COMMAND = ("clear-override", HDMI, DP, "--rescan")


@pytest.fixture
def group(live, monkeypatch):
    device = live.device
    # Active on the first connector, staged on the second. Both use the same panel identity.
    device.node(HDMI).write_bytes(device.candidate)
    (device.drm / HDMI / "edid").write_bytes(device.candidate)
    device.node(DP).write_bytes(device.previous)
    for name in ("review_group_bypass", "bypass_group", "review_bypass", "bypass_override"):
        monkeypatch.setattr(system, name, partial(getattr(system, name), **device.options))
    return device


def _preview(capsys, command=COMMAND):
    assert main([*command, "--dry-run", "--json"]) == EX_OK
    plan = json.loads(capsys.readouterr().out)
    return plan, ["--review-sha256", plan["review_sha256"], "--confirm"]


def _forbid(*args, **kwargs):
    pytest.fail("A review or input refusal must not attempt this operation")


def test_group_bypass_requires_distinct_selected_connectors_and_approval_before_access(monkeypatch, capsys):
    for name in ("require_root", "review_group_bypass", "bypass_group", "override_status", "review_bypass"):
        monkeypatch.setattr(system, name, _forbid)
    for args in (
        ["clear-override", DP, HDMI, "--dry-run"],
        ["clear-override", DP, DP, "--rescan", "--dry-run"],
        ["clear-override", *(f"card0-DP-{n}" for n in range(1, 18)), "--rescan", "--dry-run"],
        [*COMMAND, "--confirm"],
        [*COMMAND, "--review-sha256", "a" * 64, "--dry-run"],
    ):
        assert main([*args, "--json"]) == EX_USAGE
        assert json.loads(capsys.readouterr().out)["error"]
    assert main([*COMMAND, "--json"]) == EX_USAGE
    assert "--dry-run" in json.loads(capsys.readouterr().out)["error"]


def test_group_bypass_previews_in_order_and_records_each_verified_backup(group, live, monkeypatch, capsys):
    with monkeypatch.context() as preview:
        preview.setattr(system, "require_root", _forbid)
        preview.setattr(system, "bypass_group", _forbid)
        plan, key = _preview(capsys)
        assert main([*COMMAND, "--dry-run"]) == EX_OK
        text = capsys.readouterr().out
    assert plan["dry_run"] and plan["mode_scan"] and plan["backup_dir"] == str(group.backup)
    assert text.index(HDMI) < text.index(DP) and key[1] in text and "No automatic replay" in text
    assert not group.backup.exists() and not group.commands and not live.notices
    expected = [(HDMI, group.candidate, group.candidate), (DP, group.original, group.previous)]
    for row, (name, original, slot) in zip(plan["displays"], expected, strict=True):
        assert row["connector"] == name and row["active"] is (name == HDMI)
        assert row["snapshot_ready"] and row["replay_supported"] and row["identity_available"]
        assert row["edid_sha256"] == sha256(original).hexdigest()
        assert row["override_sha256"] == sha256(slot).hexdigest()
        assert slot.hex() not in text + json.dumps(plan)
    assert main([*COMMAND, *key, "--json"]) == EX_OK
    result = json.loads(capsys.readouterr().out)
    assert not result["dry_run"] and result["recovery_verified"]
    for row, (name, original, slot) in zip(result["displays"], expected, strict=True):
        assert row["connector"] == name and row["cleared"] and row["recovery_verified"]
        assert row["edid_sha256"] == sha256(group.original).hexdigest()
        assert row["override_sha256"] is None and not group.node(name).read_bytes()
        saved = system.load_override_snapshot(row["backup_path"])
        assert saved.connector == name and saved.original == original and saved.previous == slot
    assert group.commands == [b"reset", b"reset"] and live.notices == [HDMI, DP]


@pytest.mark.parametrize("change", ["order", "subset", "backup", "slot", "property", "endpoint", "status"])
def test_group_bypass_binds_order_backup_readbacks_and_both_endpoints(group, live, capsys, change):
    _, key = _preview(capsys)
    command = list(COMMAND)
    if change == "order":
        command[1:3] = [DP, HDMI]
    elif change == "subset":
        command.remove(HDMI)
    elif change == "backup":
        command += ["--backup-dir", str(group.backup / "other")]
    elif change == "slot":
        group.node().write_bytes(group.candidate)
    elif change == "property":
        live.active.write_bytes(group.previous)
    else:
        path = live.status if change == "status" else group.node()
        original = path.rename(path.with_name("earlier"))
        path.write_bytes(original.read_bytes())
    assert main([*command, *key, "--json"]) == EX_USAGE
    assert "Repeat the dry run" in json.loads(capsys.readouterr().out)["error"]
    assert not group.backup.exists() and not group.commands and not live.notices


@pytest.mark.parametrize("when", ["before_confirmation", "before_lock"])
def test_single_clear_rejects_replaced_override_with_identical_bytes(group, live, capsys, monkeypatch, when):
    command = ["clear-override", DP]
    for name in ("override_status", "reset_override"):
        monkeypatch.setattr(system, name, partial(getattr(system, name), **group.options))
    _, key = _preview(capsys, command)

    def replace_node():
        path = group.node()
        old = path.rename(path.with_name("prior-override"))
        path.write_bytes(old.read_bytes())

    if when == "before_confirmation":
        replace_node()
        expected = EX_USAGE
    else:
        reset = system.reset_override

        def changed(connector, **options):
            replace_node()
            return reset(connector, **options)

        monkeypatch.setattr(system, "reset_override", changed)
        expected = EX_DATAERR
    assert main([*command, *key, "--json"]) == expected
    error = json.loads(capsys.readouterr().out)["error"]
    assert ("Repeat the dry run" if when == "before_confirmation" else "override endpoint changed") in error
    assert group.node().read_bytes() == group.previous
    assert not group.backup.exists() and not group.commands and not live.notices


def test_single_bypass_rejects_a_replaced_scan_endpoint(group, live, capsys):
    command = ["clear-override", DP, "--rescan"]
    _, key = _preview(capsys, command)
    old = live.status.rename(live.status.with_name("prior-status"))
    live.status.write_bytes(old.read_bytes())
    assert main([*command, *key]) == EX_USAGE
    assert not group.backup.exists() and not group.commands and not live.notices


@pytest.mark.parametrize("as_json", [False, True])
def test_group_bypass_reports_unverified_and_verified_displays_separately(group, live, capsys, as_json):
    _, key = _preview(capsys)
    live.actions.append("ignore")  # HDMI still reports the bypassed override after the scan.
    assert main([*COMMAND, *key, *(["--json"] if as_json else [])]) == EX_GENERIC
    text = capsys.readouterr().out
    if as_json:
        result = json.loads(text)
        assert not result["recovery_verified"]
        failed, ok = result["displays"]
        assert failed["connector"] == HDMI and failed["cleared"] and not failed["recovery_verified"]
        assert failed["code"] == "recovery_unverified" and failed["error"]
        assert ok["connector"] == DP and ok["cleared"] and ok["recovery_verified"]
        assert ok["override_sha256"] is None and "error" not in ok
        assert all(Path(row["backup_path"]).is_file() for row in (failed, ok))
    else:
        assert f"{HDMI} backup" in text and f"{DP} backup" in text and "Recovery unverified" in text
    assert group.commands == [b"reset", b"reset"] and live.notices == [HDMI, DP]
    assert not any(group.node(port).read_bytes() for port in (HDMI, DP))


def test_group_bypass_marks_unreadable_identity_and_preserves_offline_evidence(group, live, capsys):
    live.active.write_bytes(b"")
    plan, key = _preview(capsys)
    first, second = plan["displays"]
    assert first["snapshot_ready"] and first["identity_available"]
    assert not second["identity_available"] and not second["snapshot_ready"] and not second["replay_supported"]
    assert main([*COMMAND, "--dry-run"]) == EX_OK
    assert "Recovery will remain unverified" in capsys.readouterr().out
    assert main([*COMMAND, *key, "--json"]) == EX_GENERIC
    first, second = json.loads(capsys.readouterr().out)["displays"]
    assert first["recovery_verified"] and not second["recovery_verified"]
    backup = json.loads(Path(second["backup_path"]).read_bytes())
    assert backup["offline_only"] and backup["connector"] == DP and backup["override_hex"] == group.previous.hex()
    assert group.commands == [b"reset", b"reset"] and live.notices == [HDMI, DP]
