"""Report rejected installation checks through the CLI and authenticated HTTP service."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from edid_wizard import system
from edid_wizard.cli import main
from edid_wizard.persist import cascade
from tests import test_audit_lens_5, test_cli_persist
from tests.persist_lab import DISPLAY, PORT, display_variant
from tests.test_cli_review import approval

lab = test_cli_persist.lab
discover = test_audit_lens_5.discover


def _web_plan(lab, monkeypatch, method, **options):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.test_group_delivery import _review
    from tests.web_helpers import authenticated_client

    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", system.read_edid_from_drm)
    client = authenticated_client(create_app())
    payload = {**_review(client, PORT, lab.file.read_bytes()), "method": method, **options}
    plan = client.post("/api/persist", json={**payload, "dry_run": True})
    assert plan.status_code == 200 and plan.json["previous_installation_id"] is None
    return client, {**payload, "confirm": True, "review_sha256": plan.json["review_sha256"]}


def _web_failure(client, command, *, rollback_failed=False):
    response = client.post("/api/persist", json=command)
    code = "rollback_failed" if rollback_failed else "persistence_error"
    assert response.status_code == 500 and response.json["code"] == code
    assert response.json.get("rollback_failed", False) is rollback_failed
    assert response.json["success"] is False and response.json["request_id"]
    assert not response.json.get("installation_id") and not response.json.get("pending_confirmation")
    # A failed transaction has already used its consent. It cannot be replayed.
    assert client.post("/api/persist", json=command).status_code == 409
    return response.json["error"]


@pytest.mark.parametrize("interface", ["cli", "web"])
@pytest.mark.parametrize("stage", ["enable", "commit", "rollback"])
def test_lost_service_registration_reports_verification_and_recovery(lab, monkeypatch, capsys, interface, stage):
    roots = lab.roots
    primary = roots.primary(PORT, "systemd")
    recovery = roots.grace_files(PORT)
    unit = primary[1].name if stage == "enable" else recovery[-1].name
    record = roots.record(PORT)
    journal = roots.journal(PORT)
    incomplete = stage == "rollback"
    if incomplete:
        # The writer survived the failed attempt to undo both registrations.
        lab.services.failures[("systemctl", "disable", primary[1].name)] = 1

    def manager(args, **kwargs):
        # The enable command succeeded, but another manager disabled the service
        # before the first readback or after the new owner record was published.
        if (args == ["systemctl", "is-enabled", unit] and unit in lab.services.enabled
                and (stage == "enable" or record.exists())):
            lab.services.enabled.remove(unit)
        return lab.services.dispatch(args, **kwargs)

    lab.services.run.side_effect = manager
    if interface == "cli":
        args = ["persist", PORT, str(lab.file), "--method", "systemd", "--grace"]
        pin = approval(args, capsys)
        assert main([*args, *pin]) == 1
        output = capsys.readouterr()
        assert not output.out
        error = output.err
        assert ("Recovery incomplete" in error) is incomplete
    else:
        client, command = _web_plan(lab, monkeypatch, "systemd", grace=True)
        error = _web_failure(client, command, rollback_failed=incomplete)
    reason = "Cannot verify that" if stage == "enable" else "Activation changed before commit"
    assert reason in error and unit in error
    if incomplete:
        assert "Rollback incomplete" in error and str(journal) in error
        detail = json.loads(journal.read_bytes())["failure"]
        assert reason in detail and f"{primary[1].name} remains enabled" in detail
        assert lab.services.enabled == {primary[1].name}
    else:
        assert not lab.services.enabled and not journal.exists()
    assert not lab.writes
    assert not any(path.exists() for path in [*primary, *recovery, record])
    assert not list((Path(roots.state) / "backups").glob("*.json"))


def test_web_one_shot_rejects_unverified_display_and_restores_prior_state(lab, monkeypatch):
    client, command = _web_plan(lab, monkeypatch, "udev", oneshot=True)
    lab.activate = False  # The override slot accepts the write but DRM keeps reporting the original.
    error = _web_failure(client, command)
    assert "DRM activation did not verify" in error
    assert lab.writes == [(PORT, display_variant())] and len(lab.restores) == 1
    assert lab.override is None and lab.active == DISPLAY
    roots = lab.roots
    files = [*roots.primary(PORT, "udev", oneshot=True), *roots.trial_files(PORT)]
    assert not any(path.exists() for path in [*files, roots.record(PORT), roots.journal(PORT)])


def test_web_missing_builder_rejects_firmware_before_consuming_review(discover, monkeypatch):
    client, command = _web_plan(discover, monkeypatch, "firmware")
    entry = discover.regular.read_bytes()
    with monkeypatch.context() as missing:
        missing.setattr(cascade, "_INITRAMFS_BACKEND_CASCADE", ())
        response = client.post("/api/persist", json=command)
    assert response.status_code == 409 and response.json["code"] == "unsupported_backend"
    assert response.json["success"] is False and "No supported initramfs manager" in response.json["error"]
    assert discover.regular.read_bytes() == entry and not discover.image.registered
    assert not discover.image.regenerate_calls and not discover.roots.record(PORT).exists()
    # The original review still identifies the unchanged plan once the builder is available.
    preview = {k: v for k, v in command.items() if k not in ("confirm", "review_sha256")}
    restored = client.post("/api/persist", json={**preview, "dry_run": True})
    assert restored.status_code == 200 and restored.json["review_sha256"] == command["review_sha256"]
