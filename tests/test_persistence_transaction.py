"""Regression controls for ownership, failure compensation, boot identity and current activation."""

from __future__ import annotations

import errno
import io
import json
import os
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard._errors import ConfirmGateError, InitramfsRegenerateError, PersistError
from edid_wizard.persist import _manage, _paths, _state
from edid_wizard.persist._io import advisory_lock, connector_lock
from edid_wizard.persist.apply import apply_installed

from .persist_lab import DISPLAY, PORT, Lab, display_variant


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    return Lab(tmp_path, monkeypatch)


METHODS = ["firmware", "systemd", "udev"]


@pytest.mark.parametrize("method", METHODS)
def test_changed_baseline_rejected_before_publication(lab, method):
    with pytest.raises(ValueError, match="changed since preview"):
        lab.install(method, expected_original=display_variant())
    assert not lab.roots.record(PORT).exists()
    assert not lab.roots.primary(PORT, method)[0].exists()
    assert not lab.loader.preflights and not lab.writes and not lab.services.run.called


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("change", ["property", "slot", "disconnected"])
def test_single_install_rechecks_display_after_publication(lab, monkeypatch, method, change):
    roots = lab.roots
    record = roots.record(PORT)
    fired = False

    def drift():
        nonlocal fired
        fired = True
        if change == "slot":
            lab.override = display_variant(3)
        elif change == "disconnected":
            lab.connected = False
        else:
            lab.active = display_variant(4)

    def dispatch(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if not fired and (
            (method == "systemd" and args[:2] == ["systemctl", "is-enabled"] and record.exists())
            or (method == "udev" and args == ["udevadm", "control", "--reload-rules"])
        ):
            drift()
        return result

    regenerate = lab.image.regenerate

    def rebuild():
        regenerate()
        drift()

    lab.services.run.side_effect = dispatch
    monkeypatch.setattr(lab.image, "regenerate", rebuild)
    # Omit expected_original to exercise the installed API's own preflight pin.
    with pytest.raises((ConfirmGateError, ValueError), match="changed|connected|override"):
        lab.install(method, display_variant())
    assert fired and not record.exists() and not roots.journal(PORT).exists()
    assert not any(path.exists() for path in roots.primary(PORT, method))
    assert not lab.services.enabled and not lab.writes and not lab.restores
    assert not lab.loader.args and not lab.loader.recovery and not lab.image.registered and not lab.image.images
    assert lab.override == (display_variant(3) if change == "slot" else None)
    assert lab.active == (display_variant(4) if change == "property" else DISPLAY)


@pytest.mark.parametrize("method", ["systemd", "udev"])
@pytest.mark.parametrize("prior_staged", [False, True])
def test_single_replacement_does_not_confuse_staged_and_saved_override(lab, monkeypatch, method, prior_staged):
    owner = lab.install(method, display_variant())
    roots = lab.roots
    before = {p: p.read_bytes() for p in [*owner.paths, owner.backup_path, roots.record(PORT)]}
    enabled = lab.services.enabled.copy()
    lab.override = display_variant() if prior_staged else None
    changed = None if prior_staged else display_variant()
    publish = _state.Installation.publish

    def stage(record, *args, **kwargs):
        publish(record, *args, **kwargs)
        lab.override = changed

    monkeypatch.setattr(_state.Installation, "publish", stage)
    with pytest.raises(ConfirmGateError, match="active override changed"):
        lab.install(method, display_variant(2), install_grace=True, expected_original=DISPLAY)
    assert lab.active == DISPLAY and lab.override == changed
    assert {p: p.read_bytes() for p in before} == before
    assert lab.services.enabled == enabled and not roots.journal(PORT).exists()
    assert not any(path.exists() for path in roots.grace_files(PORT))
    assert not lab.writes and not lab.restores


def test_firmware_install_rechecks_selector_without_debugfs(lab, monkeypatch):
    def unavailable(connector):
        raise FileNotFoundError("debugfs unavailable")

    regenerate = lab.image.regenerate

    def rebuild():
        regenerate()
        lab.connectors.append("card2-HDMI-A-1")

    monkeypatch.setattr(system, "override_status", unavailable)
    monkeypatch.setattr(lab.image, "regenerate", rebuild)
    with pytest.raises(ValueError, match="Ambiguous firmware selector"):
        lab.install("firmware", display_variant())
    assert not lab.loader.args and not lab.image.images and not lab.image.registered
    assert not lab.roots.record(PORT).exists() and not lab.roots.journal(PORT).exists()
    lab.connectors.remove("card2-HDMI-A-1")
    monkeypatch.setattr(lab.image, "regenerate", regenerate)
    assert lab.install("firmware", display_variant()).success


def test_replacement_stops_if_the_prior_writer_disappears_during_review(lab, monkeypatch):
    prior = lab.install("systemd", display_variant())
    writer = lab.roots.primary(PORT, "systemd")[1]
    files, enabled = _group_install_state(lab)
    observe = system.override_status

    def remove_writer(connector):
        status = observe(connector)
        writer.unlink()  # External removal after ownership was checked, before file capture.
        return status

    monkeypatch.setattr(system, "override_status", remove_writer)
    lab.services.run.reset_mock()
    with pytest.raises(ConfirmGateError, match="prior installation files changed"):
        lab.install("systemd", display_variant(2), expected_previous_installation_id=prior.installation_id)
    files.pop(writer)
    assert _group_install_state(lab) == (files, enabled)
    _assert_only_service_queries(lab)


@pytest.mark.parametrize("change", ["backup", "record", "payload"])
def test_replacement_rechecks_prior_owner_after_firmware_preflight(lab, monkeypatch, change):
    prior = lab.install("firmware", display_variant())
    owner = lab.roots.record(PORT)
    images = lab.image.images.copy()
    target = {"backup": prior.backup_path, "record": owner, "payload": prior.path}[change]

    def interfere(arg):
        if change == "backup":
            target.unlink()
        elif change == "record":
            target.write_text(json.dumps({**json.loads(target.read_bytes()), "installation_id": uuid.uuid4().hex}))
        else:
            target.write_bytes(display_variant(3))

    monkeypatch.setattr(lab.loader, "preflight", interfere)
    with pytest.raises(ConfirmGateError, match="changed"):
        lab.install("firmware", display_variant(2))
    assert lab.image.regenerate_calls == 1 and lab.image.images == images
    assert not lab.roots.journal(PORT).exists() and not lab.writes
    if change == "backup":
        assert not target.exists()
    elif change == "record":
        assert json.loads(target.read_bytes())["installation_id"] != prior.installation_id
    else:
        assert target.read_bytes() == display_variant(3)


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("grace", [False, True])
def test_lost_predecessor_backup_before_commit_retains_journal(lab, monkeypatch, method, grace):
    from edid_wizard._errors import PersistenceRollbackError

    prior = lab.install(method, display_variant())
    publish = _state.Installation.publish

    def lose_backup(record, *args, **kwargs):
        publish(record, *args, **kwargs)
        prior.backup_path.unlink()

    monkeypatch.setattr(_state.Installation, "publish", lose_backup)
    with pytest.raises(PersistenceRollbackError, match="Rollback incomplete"):
        lab.install(method, display_variant(2), install_grace=grace)
    assert not prior.backup_path.exists() and prior.path.read_bytes() == display_variant()
    journal = json.loads(lab.roots.journal(PORT).read_bytes())
    assert str(prior.backup_path) not in journal["files"]
    assert str(prior.backup_path) in journal["failure"]
    assert lab.status()["transaction_pending"] and not lab.writes


@pytest.mark.parametrize("method", METHODS)
def test_original_and_replaced_files_are_backed_up_independently(lab, method):
    first = lab.install(method, display_variant())
    before = {str(path): path.read_bytes() for path in first.paths}
    lab.active = display_variant()
    if method != "firmware":
        lab.override = lab.active
    second = lab.install(method, display_variant(2), expected_original=lab.active)
    assert first.installation_id != second.installation_id
    assert first.backup_path != second.backup_path
    for result in (first, second):
        assert bytes.fromhex(json.loads(result.backup_path.read_bytes())["original"]) == DISPLAY
    snapshot = json.loads(second.backup_path.read_bytes())["files"]
    assert {path: bytes.fromhex(snapshot[path]["data"]) for path in before} == before
    assert lab.remove(method, expected_installation_id=second.installation_id)
    assert first.backup_path.exists() and second.backup_path.exists()


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("other", METHODS)
def test_removal_and_change_are_bound_to_owner(lab, method, other):
    first = lab.install(method)
    before = lab.roots.record(PORT).read_bytes()
    if method != other:
        assert not lab.remove(other)
        with pytest.raises(ValueError):
            lab.install(other, display_variant())
    else:
        with pytest.raises(ConfirmGateError):
            lab.remove(method, expected_installation_id="0" * 32)
    assert first.path.read_bytes() == DISPLAY
    assert lab.roots.record(PORT).read_bytes() == before


@pytest.mark.parametrize("method", METHODS)
def test_failed_replacement_restores_every_file_and_backend(lab, method):
    first = lab.install(method, display_variant())
    before = {p: p.read_bytes() for p in [*first.paths, lab.roots.record(PORT)]}
    enabled = lab.services.enabled.copy()
    if method == "firmware":
        lab.image.fail = OSError("partial regeneration")
    elif method == "systemd":
        lab.services.failures[("systemctl", "enable", first.paths[1].name)] = 1
    else:
        lab.services.failures[("udevadm", "control", "--reload-rules")] = 1
    with pytest.raises((PersistError, OSError)):
        lab.install(method, display_variant(2))
    assert {p: p.read_bytes() for p in before} == before
    assert lab.services.enabled == enabled
    if method == "firmware":
        assert lab.image.images == {str(first.path): display_variant()}
        assert lab.loader.has_kernel_arg(persist.get_firmware_kernel_param(PORT))
    assert not lab.roots.journal(PORT).exists()


@pytest.mark.parametrize("method", METHODS)
def test_refusal_and_stale_recovery_cannot_displace_new_generation(lab, method):
    first = lab.install(method, install_grace=True)
    with pytest.raises(ValueError, match="pending"):
        lab.install(method, display_variant())
    assert first.path.read_bytes() == DISPLAY
    assert lab.remove(method)
    assert all(not p.exists() for p in lab.roots.grace_files(PORT))
    assert not lab.services.enabled
    second = lab.install(method, display_variant(), install_grace=True)
    with pytest.raises(ConfirmGateError, match="changed"):
        lab.reboot(first)
    assert second.path.read_bytes() == display_variant()
    assert not lab.roots.grace_files(PORT)[2].exists()


@pytest.mark.parametrize("method", METHODS)
def test_grace_reverts_replacement_to_previous_installation(lab, method):
    first = lab.install(method)
    before = {p: p.read_bytes() for p in [*first.paths, lab.roots.record(PORT)]}
    second = lab.install(method, display_variant(), install_grace=True)
    assert lab.reboot(second) == "record-test-boot"
    assert lab.reboot(second) == "reverted"
    assert {p: p.read_bytes() for p in before} == before
    assert all(not p.exists() for p in lab.roots.grace_files(PORT))
    if method == "firmware":
        assert lab.image.images == {str(first.path): DISPLAY}


@pytest.mark.parametrize("method", METHODS)
def test_grace_cannot_be_kept_without_trial_and_observed_edid(lab, method):
    result = lab.install(method, display_variant(), install_grace=True)
    args = dict(confirm=True, state_dir=lab.roots.state, expected_installation_id=result.installation_id)
    with pytest.raises(ConfirmGateError, match="trial"):
        persist.confirm_grace(PORT, **args)
    lab.reboot(result)
    with pytest.raises(ConfirmGateError, match="exact"):
        persist.confirm_grace(PORT, **args)
    assert lab.roots.grace_files(PORT)[0].exists()
    lab.active = display_variant()
    if method != "firmware":
        lab.override = lab.active
    assert persist.confirm_grace(PORT, **args)
    assert all(not p.exists() for p in lab.roots.grace_files(PORT))
    assert lab.reboot(result) == "not-installed"
    assert lab.install(method).path == result.path


@pytest.mark.parametrize("method", METHODS)
def test_failed_grace_enable_undoes_methods_and_generated_outputs(lab, method):
    unit = lab.roots.grace_files(PORT)[-1]
    lab.services.failures[("systemctl", "enable", unit.name)] = 1
    with pytest.raises(PersistError, match="enable"):
        lab.install(method, install_grace=True)
    assert not lab.loader.recovery and not lab.loader.args and not lab.image.images and not lab.image.registered
    assert not lab.services.enabled
    assert all(not p.exists() for p in [*lab.roots.primary(PORT, method), *lab.roots.grace_files(PORT)])
    assert not lab.roots.record(PORT).exists()


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("operation", ["remove", "recover"])
def test_first_trial_retains_services_if_boot_witness_is_lost_during_query(lab, method, operation):
    from edid_wizard._errors import PersistenceRollbackError

    trial = lab.install(method, install_grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    owner = _state.read_installation(PORT, lab.roots.state)
    witness = lab.roots.grace_files(PORT)[2]
    saved = {path: path.read_bytes() for path in [*owner.files, trial.backup_path]}
    enabled = lab.services.enabled.copy()
    builds = lab.image.regenerate_calls
    lab.services.run.reset_mock()

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args[:2] == ["systemctl", "is-enabled"] and witness.exists():
            witness.unlink()
        return result

    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Rollback incomplete"):
        if operation == "recover":
            lab.reboot(trial)
        else:
            lab.remove(method, expected_installation_id=trial.installation_id)
    _assert_only_service_queries(lab)
    assert not witness.exists() and lab.services.enabled == enabled
    assert all(path.read_bytes() == data for path, data in saved.items() if path != witness)
    assert lab.image.regenerate_calls == builds and not lab.loader.remove_calls
    journal = json.loads(lab.roots.journal(PORT).read_bytes())
    assert journal["files"][str(witness)]["data"] == saved[witness].hex()


@pytest.mark.parametrize("method", METHODS)
def test_failed_grace_removal_is_retryable(lab, method):
    result = lab.install(method, install_grace=True)
    lab.reboot(result)
    unit = lab.roots.grace_files(PORT)[-1]
    lab.services.failures[("systemctl", "disable", unit.name)] = 1
    with pytest.raises(PersistError):
        lab.reboot(result)
    assert all(path.exists() for path in lab.roots.grace_files(PORT))
    assert unit.name in lab.services.enabled and result.path.exists()
    assert lab.reboot(result) == "reverted"
    assert not result.path.exists() and not lab.services.enabled


@pytest.mark.parametrize("collision", ["card1-DP-1", "card0-DP-10"])
def test_firmware_rejects_alias_on_same_or_other_card(lab, collision):
    lab.connectors.append(collision)
    with pytest.raises(ValueError, match="Ambiguous"):
        lab.install("firmware", connector="card0-DP-1")
    assert not lab.loader.preflights and not lab.image.registered


def test_firmware_preserves_shared_recovery_and_uses_original_backend_names(lab):
    first = lab.install("firmware")
    other = lab.install("firmware", connector="card1-DP-2")
    assert not lab.remove("firmware", connector="card0-DP-1")
    assert lab.remove("firmware")
    assert lab.resolutions[-1] == {"bootloader_name": "Loader", "initramfs_name": "Image"}
    assert not first.path.exists() and other.path.exists()
    assert lab.loader.recovery
    assert lab.image.images == {str(other.path): DISPLAY}
    assert lab.remove("firmware", connector="card1-DP-2")
    assert not lab.loader.recovery and not lab.image.images


@pytest.mark.parametrize("verified", [False, None])
def test_firmware_cannot_claim_unverified_image(lab, monkeypatch, verified):
    monkeypatch.setattr(lab.image, "verify_firmware_file", lambda path: verified)
    with pytest.raises(InitramfsRegenerateError):
        lab.install("firmware")
    assert not lab.loader.args and not lab.loader.recovery and not lab.image.images
    assert not lab.roots.primary(PORT, "firmware")[0].exists()


def test_status_separates_current_next_and_missing_evidence(lab, monkeypatch):
    result = lab.install("firmware")
    arg = persist.get_firmware_kernel_param(PORT)
    monkeypatch.setattr("edid_wizard.persist.status.open", lambda *a, **kw: io.StringIO(arg), raising=False)
    assert lab.status()["apply_verified"]
    lab.loader.args.clear()
    status = lab.status()
    assert status["firmware_kernel_arg_current_boot"] is True
    assert status["firmware_kernel_arg_next_boot"] is False
    assert not status["firmware_install_effective"]
    result.path.unlink()
    assert lab.status()["persisted_hex"] is None


@pytest.mark.parametrize("service", ["writer", "recovery"])
@pytest.mark.parametrize("change", ["disabled", "unreadable"])
def test_status_rechecks_writer_and_trial_recovery_after_the_active_display_read(lab, monkeypatch, service, change):
    trial = service == "recovery"
    owner = lab.install("systemd", display_variant(), install_grace=trial)
    if trial:
        assert lab.reboot(owner) == "record-test-boot"
    assert apply_installed(PORT, owner.installation_id, state_dir=lab.roots.state)
    before = lab.status(include_pre_install=True)
    assert before["apply_verified"] and before["systemd_service_enabled"]
    if not trial:
        assert before["pre_install_hex"] == DISPLAY.hex()
    unit = lab.roots.grace_files(PORT)[-1] if trial else owner.paths[1]
    assert unit.name in lab.services.enabled
    observe = system.override_status

    def interrupt(port):
        current = observe(port)
        monkeypatch.setattr(system, "override_status", observe)
        if change == "disabled":
            lab.services.enabled.remove(unit.name)
        else:
            lab.services.failures[("systemctl", "is-enabled", unit.name)] = PermissionError("unit query denied")
        return current

    monkeypatch.setattr(system, "override_status", interrupt)
    lab.services.run.reset_mock()
    lab.writes.clear()
    result = lab.status(include_pre_install=True)
    assert result["effective_hex"] == result["persisted_hex"] == display_variant().hex()
    assert result["state_label"] == "mismatch_needs_investigation" and result["activation"] == "incomplete"
    assert not result["apply_verified"] and result["pending_confirmation"] is trial
    assert result["pre_install_sha256"] is None and "pre_install_hex" not in result
    assert result["systemd_service"] and result["systemd_service_enabled"] is trial
    if change == "disabled":
        issue = "Trial recovery is not enabled" if trial else "Systemd service is not enabled"
    else:
        issue = "Cannot verify trial recovery" if trial else "Cannot check systemd activation"
    assert any(issue in message for message in result["issues"])
    assert not lab.services.failures and (unit.name in lab.services.enabled) == (change == "unreadable")
    _assert_only_service_queries(lab)


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_ordinary_live_writer_revalidates_identity_and_reads_back(lab, method):
    result = lab.install(method, display_variant())
    lab.active = display_variant(2)
    with pytest.raises(ConfirmGateError, match="connected display"):
        apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    assert not lab.writes
    lab.active = DISPLAY
    assert apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    assert lab.writes == [(PORT, display_variant())]
    status = lab.status()
    assert status["state_label"] == "active_matches_persisted"
    assert status["apply_verified"]
    assert status["persisted_hex_source"] == "override_file"
    assert status["installed_method"] == method
    assert apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    assert len(lab.writes) == 1


@pytest.mark.parametrize("oneshot", [False, True])
@pytest.mark.parametrize("systemd", [False, True])
def test_udev_card_hotplug_excludes_drm_property_updates(oneshot, systemd):
    rule = _manage.render_rule(PORT, oneshot=oneshot, systemd=systemd)
    lines = [line for line in rule.splitlines() if 'KERNEL=="card0"' in line]
    assert len(lines) == 3
    # A content-protection notification has HOTPLUG=1 and the correct CONNECTOR too.
    assert all('ENV{HOTPLUG}=="1"' in line and 'ENV{PROPERTY}==""' in line for line in lines)
    assert any('ENV{CONNECTOR}==""' in line for line in lines)
    sysfs, atomic = [line for line in lines if 'PROGRAM==' in line]
    assert all('ENV{CONNECTOR}=="[1-9]*"' in line and 'ENV{CONNECTOR}!="*[!0-9]*"' in line
               for line in (sysfs, atomic))
    assert f'TEST=="/sys/class/drm/{PORT}/connector_id"' in sysfs and f"$attr{{{PORT}/connector_id}}" in sysfs
    assert f'TEST!="/sys/class/drm/{PORT}/connector_id"' in atomic
    assert "/bin/grep -Fxq 'connector[$env{CONNECTOR}]: HDMI-A-1' /sys/kernel/debug/dri/0/state" in atomic
    assert sysfs.split("RUN+=")[1] == atomic.split("RUN+=")[1]
    assert f'ACTION=="add|change", KERNEL=="{PORT}", RUN+=' in rule


def test_udev_rollback_rechecks_the_prior_backup_after_reloading_rules(lab):
    from edid_wizard._errors import PersistenceRollbackError

    prior = lab.install("udev", display_variant())
    owner = lab.roots.record(PORT)
    saved = {path: path.read_bytes() for path in [owner, *prior.paths]}
    reloads = 0

    def interfere(args, **kwargs):
        nonlocal reloads
        if args == ["udevadm", "control", "--reload-rules"]:
            reloads += 1
            if reloads == 1:
                return subprocess.CompletedProcess(args, 1, "", "failed to reload replacement")
            prior.backup_path.unlink()
        return lab.services.dispatch(args, **kwargs)

    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Rollback incomplete"):
        lab.install("udev", display_variant(2))
    assert reloads == 2 and not prior.backup_path.exists()
    assert all(path.read_bytes() == data for path, data in saved.items())
    journal = json.loads(lab.roots.journal(PORT).read_bytes())
    assert str(prior.backup_path) in journal["failure"] and str(prior.backup_path) not in journal["files"]
    assert "reload_id" not in journal and lab.status()["transaction_pending"]
    assert not lab.writes and not lab.restores


def test_udev_rule_upgrade_preserves_prior_owner_until_successful_reload(lab, monkeypatch):
    render = _manage.render_rule

    def legacy_rule(*args, **kwargs):
        lines = render(*args, **kwargs).splitlines(keepends=True)
        old = "".join(line for line in lines if "/bin/grep" not in line)
        return old.replace('ENV{PROPERTY}=="", ', "")

    candidate = display_variant()
    with monkeypatch.context() as previous:
        previous.setattr(_manage, "render_rule", legacy_rule)
        first = lab.install("udev", candidate)
    rule = first.paths[1]
    original = rule.read_bytes()
    assert b"ENV{PROPERTY}" not in original
    owner = lab.roots.record(PORT)
    saved = owner.read_bytes()
    options = dict(expected_previous_installation_id=first.installation_id, expected_original=DISPLAY)
    lab.services.failures[("udevadm", "control", "--reload-rules")] = 1
    with pytest.raises(PersistError, match="udevadm control --reload-rules"):
        lab.install("udev", candidate, **options)
    assert owner.read_bytes() == saved and rule.read_bytes() == original
    assert not lab.roots.journal(PORT).exists()

    second = lab.install("udev", candidate, **options)
    assert second.installation_id != first.installation_id
    assert rule.read_bytes().count(b'ENV{PROPERTY}==""') == 3
    assert b"/bin/grep" not in original and b"/bin/grep" in rule.read_bytes()
    files = json.loads(second.backup_path.read_bytes())["files"]
    assert bytes.fromhex(files[str(rule)]["data"]) == original
    assert not lab.writes
    assert lab.remove("udev", expected_installation_id=second.installation_id)


def test_systemd_free_udev_uses_direct_helper_for_both_event_shapes(lab, monkeypatch):
    monkeypatch.setattr(_paths, "uses_systemd_udev", lambda: False)
    result = lab.install("udev")
    rule = result.paths[1].read_text()
    assert f"{lab.roots.scripts}/{result.paths[2].name}" in rule and "systemctl" not in rule
    assert 'KERNEL=="card0-HDMI-A-1"' in rule and 'KERNEL=="card0"' in rule
    assert 'ENV{HOTPLUG}=="1"' in rule and "$attr{card0-HDMI-A-1/connector_id}" in rule
    assert "card0*" not in rule and "*HDMI-A-1" not in rule
    assert result.installation_id in result.paths[2].read_text()
    assert lab.remove("udev")
    assert all(c.args[0][0] != "systemctl" for c in lab.services.run.call_args_list)


@pytest.mark.parametrize("case", ["systemd", "foreign", "later-boot", "missing-witness"])
def test_detached_port_requires_current_udev_owner_before_reset(lab, monkeypatch, case):
    def forbidden(*args, **kwargs):
        pytest.fail("No matching udev installation can release this override")

    monkeypatch.setattr(system, "_release_disconnected_override", forbidden)
    oneshot = case in {"later-boot", "missing-witness"}
    method = "systemd" if case == "systemd" else "udev"
    candidate = display_variant()
    options = {"oneshot": True} if oneshot else {}
    result = lab.install(method, candidate, **options)
    lab.connected = False
    lab.override = display_variant(2) if case == "foreign" else candidate
    if case == "later-boot":
        lab.boot = str(uuid.uuid4())
    elif case == "missing-witness":
        lab.roots.trial_files(PORT)[2].unlink()
    if oneshot:
        assert not apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    else:
        with pytest.raises(ConfirmGateError, match="not connected"):
            apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    assert lab.override == (display_variant(2) if case == "foreign" else candidate)


@pytest.mark.parametrize("case", ["superseded", "removed", "unbound-backup", "archive-changed", "different-slot"])
def test_delayed_udev_disconnect_rechecks_replacement_owner_and_evidence(lab, monkeypatch, case):
    def forbidden(*args, **kwargs):
        pytest.fail("A delayed event cannot clear an unverified installation")

    monkeypatch.setattr(system, "_release_disconnected_override", forbidden)
    first = lab.install("udev", display_variant())
    assert apply_installed(PORT, first.installation_id, state_dir=lab.roots.state)
    current = lab.install(
        "udev", display_variant(2), expected_original=lab.active,
        expected_previous_installation_id=first.installation_id,
    )
    lab.connected = False
    record = lab.roots.record(PORT)
    expected = current.installation_id
    error = "not connected"
    if case == "superseded":
        expected = first.installation_id
        error = "installation changed"
    elif case == "removed":
        assert lab.remove("udev", expected_installation_id=expected)
        error = "current installation"
    elif case == "unbound-backup":
        legacy = json.loads(record.read_bytes())
        del legacy["artifacts"][str(current.backup_path)]
        record.write_text(json.dumps(legacy))
    elif case == "archive-changed":
        current.backup_path.write_bytes(current.backup_path.read_bytes() + b"\n")
        error = "backup changed"
    elif case == "different-slot":
        lab.override = display_variant(3)
    before = lab.override
    with pytest.raises(PersistError, match=error):
        apply_installed(PORT, expected, state_dir=lab.roots.state)
    assert lab.override == before and lab.writes == [(PORT, display_variant())]
    assert not lab.roots.journal(PORT).exists()


def test_oneshot_cannot_be_kept_on_successful_write_without_visible_activation(lab):
    lab.activate = False
    with pytest.raises(PersistError, match="DRM activation"):
        lab.install("udev", display_variant(), oneshot=True)
    assert len(lab.writes) == len(lab.restores) == 1
    assert all(not p.exists() for p in lab.roots.trial_files(PORT))
    assert all(not p.exists() for p in lab.roots.primary(PORT, "udev", oneshot=True))
    assert not lab.roots.record(PORT).exists()
    with pytest.raises(ConfirmGateError, match="missing installation"):
        persist.confirm_oneshot(PORT, state_dir=lab.roots.state, confirm=True)
    assert not lab.status()["apply_verified"]


@pytest.mark.parametrize("retain_applied", [True, False])
def test_applied_oneshot_refuses_replayed_pending_after_live_reset(lab, retain_applied):
    result = lab.install("udev", display_variant(), oneshot=True)
    pending, installed, applied, permanent, claim = lab.roots.trial_files(PORT)
    # The installed witness has exactly the right boot, owner and payload.
    # It cannot re-arm a trial consumed earlier on this same boot.
    pending.write_bytes(installed.read_bytes())
    if not retain_applied:
        applied.unlink()
    lab.active, lab.override = DISPLAY, None
    with pytest.raises(ConfirmGateError):
        apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    assert lab.writes == [(PORT, display_variant())] and not lab.restores
    assert lab.active == DISPLAY and lab.override is None
    assert pending.read_bytes() == installed.read_bytes() and applied.exists() is retain_applied
    assert not claim.exists() and not permanent.exists() and not lab.roots.journal(PORT).exists()


def test_oneshot_write_failure_cannot_leave_abandoned_claim_or_rule(lab, monkeypatch):
    def fail(*args, **kwargs):
        raise PermissionError("debugfs refused")
    monkeypatch.setattr(system, "write_edid_to_drm", fail)
    with pytest.raises(PermissionError):
        lab.install("udev", display_variant(), oneshot=True)
    assert all(not p.exists() for p in lab.roots.trial_files(PORT))
    assert all(not p.exists() for p in lab.roots.primary(PORT, "udev", oneshot=True))
    assert not lab.roots.record(PORT).exists()


def test_oneshot_failed_witness_reverses_the_exact_live_write(lab, monkeypatch):
    real = persist._atomic_write_bytes
    applied = lab.roots.trial_files(PORT)[2]

    def fail(path, data, **kwargs):
        if path == applied:
            raise OSError("injected witness failure")
        real(path, data, **kwargs)

    monkeypatch.setattr(persist, "_atomic_write_bytes", fail)
    with pytest.raises(OSError, match="injected witness"):
        lab.install("udev", display_variant(), oneshot=True)
    assert len(lab.restores) == 1 and lab.active == DISPLAY
    assert all(not p.exists() for p in lab.roots.trial_files(PORT))
    assert not lab.roots.record(PORT).exists()


def test_incomplete_compensation_retains_recovery_record_and_blocks_reentry(lab):
    unit = lab.roots.primary(PORT, "systemd")[1]
    lab.services.failures[("systemctl", "enable", unit.name)] = 3
    lab.services.failures[("systemctl", "disable", unit.name)] = 7
    with pytest.raises(PersistError, match="Recovery record"):
        lab.install("systemd")
    record = json.loads(lab.roots.journal(PORT).read_bytes())
    assert record["services"] == {unit.name: False} and record["files"][str(unit)] is None
    assert lab.status()["issues"]
    with pytest.raises(PersistError, match="Incomplete"):
        lab.install("udev")


def test_all_writers_share_connector_lock_and_contenders_do_not_unlink_it(lab):
    path = persist._install_lock_path(PORT, state_dir=lab.roots.state)
    with connector_lock(PORT, lab.roots):
        inode = path.stat().st_ino
        for function in (
            lambda: lab.install("systemd"), lambda: lab.remove("udev"),
            lambda: persist.confirm_oneshot(PORT, state_dir=lab.roots.state, confirm=True),
            lambda: persist.confirm_grace(PORT, state_dir=lab.roots.state, confirm=True),
            lambda: apply_installed(PORT, "stale", state_dir=lab.roots.state),
        ):
            with pytest.raises(ValueError, match="concurrent"):
                function()
            assert path.stat().st_ino == inode
    with advisory_lock(path):
        assert path.stat().st_ino == inode


def _pair():
    return [
        system.DisplayEdit(PORT, DISPLAY, display_variant(1)),
        system.DisplayEdit("card1-DP-2", DISPLAY, display_variant(2)),
    ]


def _assert_group_absent(lab, edits):
    roots = lab.roots
    for edit in edits:
        port = edit.connector
        files = [
            roots.record(port), roots.journal(port), roots.journal("group"),
            *roots.primary(port, "systemd"), *roots.grace_files(port),
        ]
        assert not any(path.exists() for path in files)
    assert not list((Path(roots.state) / "backups").glob("*.json"))
    assert not lab.services.enabled and not lab.writes


def test_group_installs_independent_grace_trials_in_review_order(lab):
    edits, roots = _pair()[::-1], lab.roots
    review = persist.preflight_group(edits, roots=roots)
    assert review == persist.preflight_group(edits, roots=roots)
    assert review != persist.preflight_group(edits[::-1], roots=roots)
    _assert_group_absent(lab, edits)
    results = persist.install_group(edits, confirm=True, roots=roots)
    assert len({r.installation_id for r in results}) == 2
    assert not lab.writes and not roots.journal("group").exists()
    lab.boot = str(uuid.uuid4())
    for edit, result in zip(edits, results, strict=True):
        port = edit.connector
        payload, unit = roots.primary(port, "systemd")
        assert result.success and result.path == payload
        assert payload.read_bytes() == edit.candidate
        assert {unit.name, roots.grace_files(port)[-1].name} <= lab.services.enabled
        record = _state.read_installation(port, roots.state)
        assert record.grace and record.baseline() == edit.original
        archive = record.recovery_data()
        assert set(archive["files"]) == {str(p) for p in [*record.files, record.backup]}
        assert archive["services"] == {unit.name: False, roots.grace_files(port)[-1].name: False}
        assert not roots.journal(port).exists()
        assert persist.run_grace_revert(
            port, state_dir=roots.state, installation_id=result.installation_id,
        ) == "record-test-boot"
        # The lab models a single connected display at a time.
        lab.active, lab.override = edit.original, None
        assert apply_installed(port, result.installation_id, state_dir=roots.state)
    assert lab.writes == [(edit.connector, edit.candidate) for edit in edits]


def _install_group_predecessors(lab, edits):
    owners = {}
    for index, edit in enumerate(edits, start=3):
        result = _manage.install(
            edit.connector, display_variant(index), "systemd", lab.roots,
            confirm=True, grace=False, expected_original=DISPLAY,
        )
        owners[edit.connector] = result.installation_id
    return owners


def _group_install_state(lab):
    # Include every backup, including a new archive leaked by a failed replacement.
    roots = lab.roots
    files = {
        path: (path.stat().st_mode, path.read_bytes())
        for folder in (roots.state, roots.overrides, roots.services, roots.rules, roots.scripts)
        for path in Path(folder).rglob("*")
        if path.is_file() and not path.name.startswith(".install-")
    }
    return files, lab.services.enabled.copy()


@pytest.mark.parametrize("mixed", [False, True], ids=["two-replacements", "one-new"])
def test_group_replacement_recovers_each_predecessor_on_a_later_boot(lab, monkeypatch, mixed):
    roots, edits = lab.roots, _pair()
    owners = _install_group_predecessors(lab, edits[:1] if mixed else edits)
    before = _group_install_state(lab)
    # An active installation masks the physical baseline. Each connector reports its own prior EDID.
    current = {name: roots.primary(name, "systemd")[0].read_bytes() for name in owners}
    edits = [system.DisplayEdit(e.connector, current.get(e.connector, DISPLAY), e.candidate) for e in edits]
    monkeypatch.setattr(persist, "read_edid_from_drm", lambda name: current.get(name, DISPLAY))
    monkeypatch.setattr(
        system, "override_status",
        lambda name: system.OverrideStatus(True, current.get(name, DISPLAY), current.get(name)),
    )
    review = persist.preflight_group(edits, previous_ids=owners, roots=roots)
    assert review == persist.preflight_group(edits, previous_ids=owners, roots=roots)
    assert review != persist.preflight_group(edits[::-1], previous_ids=owners, roots=roots)
    results = persist.install_group(edits, previous_ids=owners, review_sha256=review, confirm=True, roots=roots)
    assert len(results) == len(edits) and not roots.journal("group").exists()
    trials = {}
    archives = {}
    for edit, result in zip(edits, results, strict=True):
        name = edit.connector
        record = _state.read_installation(name, roots.state)
        assert record.grace and record.baseline() == DISPLAY and record.primary[0].read_bytes() == edit.candidate
        assert record.installation_id == result.installation_id and record.installation_id not in owners.values()
        trials[name] = record.installation_id
        archive = record.recovery_data()
        archives[record.backup] = (record.backup.stat().st_mode, record.backup.read_bytes())
        assert archive["services"] == {
            record.primary[1].name: name in owners, roots.grace_files(name)[-1].name: False,
        }
        for path in [*record.primary, record.record]:
            saved = archive["files"][str(path)]
            if name in owners:
                assert bytes.fromhex(saved["data"]) == before[0][path][1]
            else:
                assert saved is None
        assert all(str(roots.record(peer.connector)) not in archive["files"] for peer in edits if peer != edit)
    assert len(set(trials.values())) == len(edits)
    assert not lab.writes and not lab.restores

    current.clear()
    for outcome in ("record-test-boot", "reverted"):
        lab.boot = str(uuid.uuid4())
        for name, identifier in reversed(trials.items()):
            assert persist.run_grace_revert(name, state_dir=roots.state, installation_id=identifier) == outcome
    assert _group_install_state(lab) == ({**before[0], **archives}, before[1])
    for name, identifier in owners.items():
        assert _state.read_installation(name, roots.state).installation_id == identifier
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("mixed", [False, True], ids=["two-replacements", "one-new"])
def test_group_replacement_rolls_back_every_generation_if_last_grace_enable_fails(lab, mixed):
    roots, edits = lab.roots, _pair()
    owners = _install_group_predecessors(lab, edits[:1] if mixed else edits)
    review = persist.preflight_group(edits, previous_ids=owners, roots=roots)
    before = _group_install_state(lab)
    recovery = roots.grace_files(edits[-1].connector)[-1]
    lab.services.failures["systemctl", "enable", recovery.name] = 1
    with pytest.raises(PersistError, match="injected failure"):
        persist.install_group(edits, previous_ids=owners, review_sha256=review, confirm=True, roots=roots)
    assert _group_install_state(lab) == before
    fresh = persist.preflight_group(edits, previous_ids=owners, roots=roots)
    assert len(persist.install_group(edits, previous_ids=owners, review_sha256=fresh, confirm=True, roots=roots)) == 2
    assert not lab.writes and not lab.restores


def _replace_identical(path):
    # Create the other file before unlinking the original so the inode cannot be reused.
    original = path.stat()
    other = path.with_name(path.name + ".new")
    other.write_bytes(path.read_bytes())
    other.chmod(original.st_mode & 0o777)
    assert not os.path.samestat(original, other.stat())
    other.replace(path)
    return path.stat()


def _assert_only_service_queries(lab):
    for call in lab.services.run.call_args_list:
        args = call.args[0]
        if args == ["ps", "-eo", "comm", "--no-headers"]:
            continue  # Status identifies the desktop when the environment does not.
        assert args[:2] in (["systemctl", "--version"], ["systemctl", "is-enabled"])
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("mode", [0o644, 0o775])
def test_inoperable_udev_helper_cannot_be_verified_or_confirmed_but_can_be_removed(lab, mode):
    _, trial = _replacement_trial(lab, "udev")
    assert lab.reboot(trial) == "record-test-boot"
    assert apply_installed(PORT, trial.installation_id, state_dir=lab.roots.state)
    assert lab.status()["apply_verified"]
    helper = trial.paths[2]
    helper.chmod(mode)
    status = lab.status()
    assert status["pending_confirmation"] and not status["apply_verified"]
    assert any("helper permissions" in issue for issue in status["issues"])
    with pytest.raises(ConfirmGateError, match="helper permissions"):
        persist.confirm_grace(
            PORT, confirm=True, state_dir=lab.roots.state, expected_installation_id=trial.installation_id,
        )
    assert lab.remove("udev", expected_installation_id=trial.installation_id)
    assert not helper.exists() and trial.backup_path.exists()


@pytest.mark.parametrize("mode", [0o644, 0o700])
def test_udev_recovery_preserves_external_permission_changes_until_reconciled(lab, mode):
    previous, trial = _replacement_trial(lab, "udev")
    assert lab.reboot(trial) == "record-test-boot"
    record = _state.read_installation(PORT, lab.roots.state)
    helper = record.primary[2]
    saved = record.recovery_data()["files"][str(helper)]
    assert saved["mode"] == 0o755 and helper.stat().st_mode & 0o777 == saved["mode"]
    helper.chmod(mode)
    before = {path: (path.stat(), path.read_bytes()) for path in [*record.files, record.backup]}
    lab.services.run.reset_mock()
    with pytest.raises(PersistError, match="permissions changed"):
        lab.reboot(trial)
    _assert_only_service_queries(lab)
    for path, (info, data) in before.items():
        assert os.path.samestat(path.stat(), info) and path.read_bytes() == data
    assert helper.stat().st_mode & 0o777 == mode
    helper.chmod(saved["mode"])
    assert lab.reboot(trial) == "reverted"
    assert _state.read_installation(PORT, lab.roots.state).installation_id == previous
    assert helper.read_bytes() == bytes.fromhex(saved["data"]) and helper.stat().st_mode & 0o777 == saved["mode"]


def test_missing_udev_helper_recovers_with_safely_restricted_saved_mode(lab):
    first = lab.install("udev", display_variant(3))
    helper = first.paths[2]
    helper.chmod(0o700)
    trial = lab.install("udev", display_variant(), install_grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    helper.unlink()
    assert lab.reboot(trial) == "reverted"
    assert _state.read_installation(PORT, lab.roots.state).installation_id == first.installation_id
    assert helper.stat().st_mode & 0o777 == 0o700
    assert apply_installed(PORT, first.installation_id, state_dir=lab.roots.state)


def _replacement_trial(lab, method):
    if method == "group":
        edits = _pair()
        owners = _install_group_predecessors(lab, edits[:1])
        review = persist.preflight_group(edits, previous_ids=owners, roots=lab.roots)
        trial, _ = persist.install_group(
            edits, previous_ids=owners, review_sha256=review, confirm=True, roots=lab.roots,
        )
        return owners[PORT], trial
    first = lab.install(method, display_variant(3))
    return first.installation_id, lab.install(method, display_variant(), install_grace=True)


def _assert_unrecoverable_trial_is_blocked(lab, method, trial):
    roots = lab.roots
    assert lab.reboot(trial) == "record-test-boot"
    record = _state.read_installation(PORT, roots.state)
    files = {p: (p.stat(), p.read_bytes()) for p in [*record.files, record.backup]}
    saved = _group_install_state(lab)
    builds = lab.image.regenerate_calls
    lab.services.run.reset_mock()
    if method != "firmware":
        with pytest.raises(PersistError, match="(?i)prior installation backup"):
            apply_installed(PORT, trial.installation_id, state_dir=roots.state)
        lab.override = display_variant()
    # Even a matching active EDID cannot prove recovery is available.
    lab.active = display_variant()
    status = lab.status()
    assert status["installation_id"] == trial.installation_id and status["pending_confirmation"]
    assert status["backup_verified"] is False and not status["apply_verified"]
    assert any("prior installation backup" in issue.lower() for issue in status["issues"])
    with pytest.raises(PersistError, match="(?i)prior installation backup"):
        persist.confirm_grace(PORT, confirm=True, state_dir=roots.state, expected_installation_id=trial.installation_id)

    lab.active, lab.override = DISPLAY, None
    with pytest.raises(PersistError, match="(?i)prior installation backup"):
        lab.reboot(trial)
    _assert_only_service_queries(lab)
    assert lab.image.regenerate_calls == builds and _group_install_state(lab) == saved
    # Re-publishing the predecessor and then undoing it would also change inodes.
    for path, (info, data) in files.items():
        assert os.path.samestat(info, path.stat()) and path.read_bytes() == data


@pytest.mark.parametrize(("method", "damage"), [
    ("systemd", "missing owner"),
    ("systemd", "owner mode"),
    ("systemd", "missing service"),
    ("systemd", "invalid service"),
    ("systemd", "unit"),
    ("group", "payload"),
    ("udev", "rule"),
    ("udev", "helper"),
    ("udev", "helper mode"),
    ("udev", "unit"),
    ("firmware", "payload"),
    ("firmware", "payload mode"),
    ("firmware", "bootloader"),
    ("firmware", "initramfs"),
])
def test_legacy_trial_checks_every_saved_file_before_activation(lab, method, damage):
    previous, trial = _replacement_trial(lab, method)
    roots = lab.roots
    record = _state.read_installation(PORT, roots.state)
    # Legacy records bind the original EDID but do not pin the complete rollback archive.
    owner = json.loads(record.record.read_bytes())
    del owner["artifacts"][str(record.backup)]
    record.record.write_text(json.dumps(owner))
    intact = record.backup.read_bytes()
    archive = json.loads(intact)
    files = archive["files"]
    paths = record.primary
    if damage == "missing owner":
        files[str(record.record)] = None
    elif damage == "owner mode":
        files[str(record.record)]["mode"] = True
    elif damage == "missing service":
        del archive["services"][paths[1].name]
    elif damage == "invalid service":
        archive["services"][paths[1].name] = "enabled"
    elif damage in ("bootloader", "initramfs"):
        saved_owner = files[str(record.record)]
        prior = json.loads(bytes.fromhex(saved_owner["data"]))
        prior[damage] = "DifferentAdapter"
        saved_owner["data"] = json.dumps(prior).encode().hex()
    elif damage == "payload mode":
        files[str(paths[0])]["mode"] = 0o1666
    elif damage == "helper mode":
        files[str(paths[2])]["mode"] = 0o644
    else:
        path = paths[{"unit": -1, "rule": 1, "helper": 2, "payload": 0}[damage]]
        # A different, otherwise valid EDID must not count as evidence of the saved owner.
        files[str(path)]["data"] = (display_variant(2) if damage == "payload" else b"changed").hex()
    record.backup.write_text(json.dumps(archive))
    _assert_unrecoverable_trial_is_blocked(lab, method, trial)

    record.backup.write_bytes(intact)
    assert lab.status()["backup_verified"] is True
    assert persist.run_grace_revert(PORT, state_dir=roots.state, installation_id=trial.installation_id) == "reverted"
    restored = _state.read_installation(PORT, roots.state)
    assert restored.installation_id == previous and restored.primary[0].read_bytes() == display_variant(3)
    restored.check_files()


@pytest.mark.parametrize("method", ["group", *METHODS])
@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_pending_replacement_requires_the_prior_backup_before_apply_or_recovery(lab, method, damage):
    roots = lab.roots
    previous, trial = _replacement_trial(lab, method)
    backup = roots.backup(PORT, previous)
    original, mode = backup.read_bytes(), backup.stat().st_mode & 0o777
    if damage == "missing":
        backup.unlink()
    else:
        # The stored baseline still matches. The complete archive no longer does.
        backup.write_bytes(original + b" ")
    _assert_unrecoverable_trial_is_blocked(lab, method, trial)

    backup.write_bytes(original)
    backup.chmod(mode)
    assert lab.status()["backup_verified"] is True
    assert persist.run_grace_revert(PORT, state_dir=roots.state, installation_id=trial.installation_id) == "reverted"
    restored = _state.read_installation(PORT, roots.state)
    assert restored.installation_id == previous and restored.baseline() == DISPLAY
    assert restored.primary[0].read_bytes() == display_variant(3)
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("lost", ["trial", "prior"])
def test_grace_recovery_does_not_commit_if_an_archive_disappears(lab, method, lost):
    from edid_wizard._errors import PersistenceRollbackError

    prior, trial = _replacement_trial(lab, method)
    assert lab.reboot(trial) == "record-test-boot"
    roots = lab.roots
    path = trial.backup_path if lost == "trial" else roots.backup(PORT, prior)
    images = lab.image.images.copy()
    unit = roots.grace_files(PORT)[-1]

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "disable", unit.name]:
            path.unlink()
        return result

    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Rollback incomplete"):
        lab.reboot(trial)
    journal = json.loads(roots.journal(PORT).read_bytes())
    assert str(path) in journal["failure"] and str(path) not in journal["files"]
    assert not path.exists() and unit.name not in lab.services.enabled
    assert _state.read_installation(PORT, roots.state).installation_id == trial.installation_id
    assert trial.path.read_bytes() == display_variant() and lab.image.images == images
    assert not lab.writes and not lab.restores


def test_confirmed_group_replacement_and_its_successor_do_not_depend_on_older_archives(lab):
    roots = lab.roots
    previous, kept = _replacement_trial(lab, "group")
    assert lab.reboot(kept) == "record-test-boot"
    assert apply_installed(PORT, kept.installation_id, state_dir=roots.state)
    assert persist.confirm_grace(
        PORT, confirm=True, state_dir=roots.state, expected_installation_id=kept.installation_id,
    )
    roots.backup(PORT, previous).unlink()
    status = lab.status()
    assert status["backup_verified"] is True and status["apply_verified"] and not status["pending_confirmation"]
    # A later trial needs its own archive and the one for the confirmed owner only.
    next_trial = _manage.install(
        PORT, display_variant(5), "systemd", roots, confirm=True, grace=True, expected_original=lab.active,
        expected_previous_installation_id=kept.installation_id,
    )
    assert lab.reboot(next_trial) == "record-test-boot"
    assert lab.status()["backup_verified"] is True
    assert apply_installed(PORT, next_trial.installation_id, state_dir=roots.state)
    assert lab.reboot(next_trial) == "reverted"
    assert lab.status()["installation_id"] == kept.installation_id and lab.status()["backup_verified"] is True
    assert lab.writes == [(PORT, display_variant()), (PORT, display_variant(5))] and not lab.restores


@pytest.mark.parametrize("change", ["missing-review", "digest", "owner", "disabled", "backup", "inode", "order"])
def test_group_replacement_refuses_a_missing_or_stale_review_before_writing(lab, change):
    roots, edits = lab.roots, _pair()
    owners = _install_group_predecessors(lab, edits[:1])
    review = persist.preflight_group(edits, previous_ids=owners, roots=roots)
    writer = roots.primary(PORT, "systemd")[1]
    if change == "owner":
        successor = _install_group_predecessors(lab, edits[:1])
        assert successor[PORT] != owners[PORT]
    elif change == "disabled":
        lab.services.enabled.remove(writer.name)
    elif change == "backup":
        backup = roots.backup(PORT, owners[PORT])
        backup.write_bytes(backup.read_bytes() + b" ")
    elif change == "inode":
        replacement = _replace_identical(writer)
        assert persist.preflight_group(edits, previous_ids=owners, roots=roots) != review
    elif change == "order":
        edits.reverse()
    elif change == "digest":
        review = ("1" if review[0] == "0" else "0") + review[1:]
    before = _group_install_state(lab)
    lab.services.run.reset_mock()
    options = {} if change == "missing-review" else {"review_sha256": review}
    with pytest.raises(PersistError):
        persist.install_group(edits, previous_ids=owners, confirm=True, roots=roots, **options)
    _assert_only_service_queries(lab)
    assert _group_install_state(lab) == before
    if change == "inode":
        assert os.path.samestat(replacement, writer.stat())


@pytest.mark.parametrize("change", ["omitted", "extra", "fresh-connector", "stale", "pending", "udev"])
def test_group_replacement_preflight_requires_matching_confirmed_systemd_owners(lab, change):
    edits = _pair()
    item = _manage.install(
        PORT, display_variant(3), "udev" if change == "udev" else "systemd", lab.roots,
        confirm=True, grace=change == "pending", expected_original=DISPLAY,
    )
    owners = {PORT: item.installation_id}
    if change == "omitted":
        owners.clear()
    elif change == "extra":
        owners["card0-DP-1"] = uuid.uuid4().hex
    elif change == "fresh-connector":
        owners[edits[1].connector] = uuid.uuid4().hex
    elif change == "stale":
        owners[PORT] = uuid.uuid4().hex
    before = _group_install_state(lab)
    lab.services.run.reset_mock()
    with pytest.raises((ValueError, PersistError)):
        persist.preflight_group(edits, previous_ids=owners, roots=lab.roots)
    _assert_only_service_queries(lab)
    assert _group_install_state(lab) == before


def test_group_replacement_preview_requires_readable_prior_override(lab, monkeypatch):
    edits = _pair()
    owners = _install_group_predecessors(lab, edits[:1])
    options = dict(previous_ids=owners, roots=lab.roots)
    before = _group_install_state(lab)
    lab.services.run.reset_mock()

    def restricted(connector):
        # The saved owner and debugfs directory entry are visible, but the slot cannot be read.
        assert connector == PORT
        raise PermissionError("Cannot read edid_override")

    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    with monkeypatch.context() as denied:
        denied.setattr(system, "override_status", restricted)
        with pytest.raises(PermissionError, match=f"Cannot review the prior override on {PORT}"):
            persist.preflight_group(edits, **options)
    # A verified empty slot is distinct from an unreadable slot.
    assert lab.override is None and persist.preflight_group(edits, **options)
    assert _group_install_state(lab) == before
    _assert_only_service_queries(lab)


@pytest.mark.parametrize("change", ["staged-override", "disabled-writer"])
def test_group_rechecks_prior_slot_and_later_writer_during_replacement(lab, monkeypatch, change):
    from edid_wizard._errors import PersistenceRollbackError

    roots, edits = lab.roots, _pair()
    owners = _install_group_predecessors(lab, edits)
    staged = {}
    monkeypatch.setattr(system, "override_status", lambda port: system.OverrideStatus(True, DISPLAY, staged.get(port)))
    options = dict(previous_ids=owners, roots=roots)
    review = persist.preflight_group(edits, **options)
    before, enabled = _group_install_state(lab)
    earlier = roots.primary(PORT, "systemd")[0].read_bytes()
    later = roots.primary(edits[1].connector, "systemd")[1]
    trigger = roots.grace_files(PORT if change == "disabled-writer" else edits[1].connector)[-1]

    def drift(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "enable", trigger.name]:
            if change == "staged-override":
                staged[PORT] = earlier  # Same displayed EDID, different debugfs state.
            else:
                lab.services.enabled.remove(later.name)
        return result

    lab.services.run.reset_mock()
    lab.services.run.side_effect = drift
    if change == "staged-override":
        with pytest.raises(ConfirmGateError, match="active override changed"):
            persist.install_group(edits, confirm=True, review_sha256=review, **options)
        assert _group_install_state(lab) == (before, enabled)
        assert staged == {PORT: earlier}
    else:
        with pytest.raises(PersistenceRollbackError, match="prior systemd writer"):
            persist.install_group(edits, confirm=True, review_sha256=review, **options)
        after, current = _group_install_state(lab)
        journal = json.loads(after.pop(roots.journal("group"))[1])
        assert f"Activation mismatch for {later.name}" in journal["failure"]
        assert after == before and current == enabled - {later.name}
        assert all(c.args[0] != ["systemctl", "enable", later.name] for c in lab.services.run.call_args_list)
        assert all(lab.status(edit.connector)["transaction_pending"] for edit in edits)
    assert not lab.writes and not lab.restores


def test_group_second_grace_failure_unwinds_both(lab):
    edits, roots = _pair(), lab.roots
    fail = ("systemctl", "enable", roots.grace_files(edits[1].connector)[-1].name)
    lab.services.failures[fail] = 1
    with pytest.raises(PersistError, match="injected failure"):
        persist.install_group(edits, confirm=True, roots=roots)
    calls = [tuple(call.args[0]) for call in lab.services.run.call_args_list]
    unit = roots.primary(PORT, "systemd")[1].name
    assert calls.index(("systemctl", "enable", unit)) < calls.index(fail)
    assert calls.index(fail) < calls.index(("systemctl", "disable", unit))
    _assert_group_absent(lab, edits)


@pytest.mark.parametrize("enable_fails", [False, True], ids=["enabled", "enable-error"])
@pytest.mark.parametrize("drift", ["late-unit", "replaced-unit", "mode", "witness"])
def test_group_install_preserves_foreign_changes_and_blocks_retry(lab, drift, enable_fails):
    from edid_wizard._errors import PersistenceRollbackError

    edits, roots = _pair(), lab.roots
    first, second = (edit.connector for edit in edits)
    writer = roots.primary(first, "systemd")[1]
    peer = roots.primary(second, "systemd")[1]
    target, trigger = writer, writer
    if drift == "late-unit":
        # This destination was unused at review and has never been published by the transaction.
        target = peer
    elif drift == "mode":
        trigger = peer
    elif drift == "witness":
        # A test-boot witness must remain absent until the recovery service runs.
        target, trigger = roots.grace_files(first)[2], roots.grace_files(second)[-1]

    changed = None

    def interfere(args, **kwargs):
        nonlocal changed
        result = lab.services.dispatch(args, **kwargs)
        if changed is None and args == ["systemctl", "enable", trigger.name]:
            if drift in {"late-unit", "witness"}:
                assert not target.exists()
                data = str(uuid.uuid4()).encode() if drift == "witness" else b"# unrelated unit\n"
                target.write_bytes(data)
            elif drift == "mode":
                target.chmod((target.stat().st_mode & 0o777) ^ 0o040)
            else:
                target.write_bytes(target.read_bytes() + b"# changed during enable\n")
            changed = (target.read_bytes(), target.stat().st_mode)
            if enable_fails:
                # A service command can fail after changing its registration.
                return subprocess.CompletedProcess(args, 1, "", "enable failed after registration")
        return result

    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Recovery record"):
        persist.install_group(edits, confirm=True, roots=roots)
    assert changed is not None and (target.read_bytes(), target.stat().st_mode) == changed
    if drift == "late-unit":
        for call in lab.services.run.call_args_list:
            assert call.args[0] not in (["systemctl", "enable", peer.name], ["systemctl", "disable", peer.name])
    journal = roots.journal("group")
    saved = journal.read_bytes()
    assert json.loads(saved)["files"][str(target)] is None
    assert all(lab.status(edit.connector)["transaction_pending"] for edit in edits)
    with pytest.raises(PersistError, match="Incomplete group"):
        persist.install_group(edits, confirm=True, roots=roots)
    assert journal.read_bytes() == saved and (target.read_bytes(), target.stat().st_mode) == changed
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("enable_fails", [False, True], ids=["enabled", "enable-error"])
def test_first_systemd_install_preserves_a_changed_writer(lab, enable_fails):
    from edid_wizard._errors import PersistenceRollbackError

    roots = lab.roots
    unit = roots.primary(PORT, "systemd")[1]
    changed = b"# changed during first install"

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "enable", unit.name]:
            unit.write_bytes(changed)
            if enable_fails:
                return subprocess.CompletedProcess(args, 1, "", "enable failed after registration")
        return result

    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Recovery record"):
        lab.install("systemd", display_variant())
    assert unit.read_bytes() == changed
    assert json.loads(roots.journal(PORT).read_bytes())["files"][str(unit)] is None
    assert lab.status()["transaction_pending"]
    with pytest.raises(PersistError, match="Incomplete persistence transaction"):
        lab.install("systemd", display_variant())
    assert unit.read_bytes() == changed and not lab.writes and not lab.restores


def test_single_grace_install_rechecks_writer_after_enabling_recovery(lab):
    roots = lab.roots
    payload, writer = roots.primary(PORT, "systemd")
    recovery = roots.grace_files(PORT)[-1]
    lost_writer = False

    def lose_writer(args, **kwargs):
        nonlocal lost_writer
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "enable", recovery.name]:
            lab.services.enabled.remove(writer.name)
            lost_writer = True
        return result

    lab.services.run.side_effect = lose_writer
    with pytest.raises(PersistError):
        lab.install("systemd", display_variant(), install_grace=True)
    assert lost_writer and not lab.services.enabled
    files = [payload, writer, roots.record(PORT), roots.journal(PORT), *roots.grace_files(PORT)]
    assert not any(path.exists() for path in files)
    assert not list((Path(roots.state) / "backups").glob("*.json"))
    assert not lab.writes and not lab.restores


def test_failed_systemd_replacement_never_reenables_a_changed_unit(lab):
    from edid_wizard._errors import PersistenceRollbackError

    first = lab.install("systemd", display_variant())
    unit = first.paths[1]
    original, backup = unit.read_bytes(), first.backup_path.read_bytes()
    changed = b"# another writer replaced this service"
    enable = ["systemctl", "enable", unit.name]
    assert unit.name in lab.services.enabled

    def interfere(args, **kwargs):
        if args == enable and unit.name in lab.services.enabled:
            lab.services.enabled.remove(unit.name)
            unit.write_bytes(changed)
            return subprocess.CompletedProcess(args, 1, "", "unit changed during replacement")
        return lab.services.dispatch(args, **kwargs)

    lab.services.run.reset_mock()
    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Recovery record"):
        lab.install("systemd", display_variant(2))
    assert [call.args[0] for call in lab.services.run.call_args_list].count(enable) == 1
    assert unit.name not in lab.services.enabled and unit.read_bytes() == changed
    journal = json.loads(lab.roots.journal(PORT).read_bytes())
    assert journal["services"][unit.name] is True
    assert bytes.fromhex(journal["files"][str(unit)]["data"]) == original
    assert first.backup_path.read_bytes() == backup and lab.status()["transaction_pending"]
    assert not lab.writes and not lab.restores


def test_listing_omits_a_removal_completed_during_discovery(lab, monkeypatch):
    owner = lab.install("systemd", display_variant())
    peer = "card1-DP-2"
    lab.install("systemd", display_variant(2), connector=peer)
    journal = lab.roots.journal(PORT)
    unlink, lstat = Path.unlink, Path.lstat
    listings = []

    def scan_at_commit(path, *args, **kwargs):
        if path != journal:
            return unlink(path, *args, **kwargs)

        # The reader sees the journal name, then the writer finishes the
        # removal before the reader can check the file. Use the real unlink.
        def finish_before_stat(entry):
            if entry == journal:
                unlink(path, *args, **kwargs)
            return lstat(entry)

        with monkeypatch.context() as scan:
            scan.setattr(Path, "lstat", finish_before_stat)
            listings.append(persist.list_installations(state_dir=lab.roots.state))

    monkeypatch.setattr(Path, "unlink", scan_at_commit)
    assert lab.remove("systemd", expected_installation_id=owner.installation_id)
    assert listings == [[peer]]
    assert not journal.exists() and owner.backup_path.is_file()


def test_disabled_systemd_removal_recovers_from_transient_reload_failure(lab):
    first = lab.install("systemd", display_variant())
    unit = first.paths[1]
    lab.services.enabled.remove(unit.name)
    before = {p: p.read_bytes() for p in [*first.paths, first.backup_path, lab.roots.record(PORT)]}
    lab.services.failures["systemctl", "daemon-reload"] = 1
    with pytest.raises(PersistError, match="daemon-reload"):
        lab.remove("systemd", expected_installation_id=first.installation_id)
    assert {p: p.read_bytes() for p in before} == before
    assert unit.name not in lab.services.enabled and not lab.roots.journal(PORT).exists()
    assert lab.remove("systemd", expected_installation_id=first.installation_id)
    assert first.backup_path.read_bytes() == before[first.backup_path] and not unit.exists()


@pytest.mark.parametrize("disable_fails", [False, True])
def test_systemd_removal_preserves_a_writer_changed_during_disable(lab, disable_fails):
    from edid_wizard._errors import PersistenceRollbackError

    first = lab.install("systemd", display_variant())
    unit = first.paths[1]
    original = unit.read_bytes()
    changed = original + b"\n# another writer took this name\n"

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "disable", unit.name]:
            unit.write_bytes(changed)
            if disable_fails:
                return subprocess.CompletedProcess(args, 1, "", "unit changed during disable")
        return result

    lab.services.run.reset_mock()
    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Recovery record"):
        lab.remove("systemd", expected_installation_id=first.installation_id)
    assert unit.read_bytes() == changed and unit.name not in lab.services.enabled
    assert all(call.args[0] != ["systemctl", "enable", unit.name] for call in lab.services.run.call_args_list)
    journal = json.loads(lab.roots.journal(PORT).read_bytes())
    assert bytes.fromhex(journal["files"][str(unit)]["data"]) == original
    assert first.backup_path.exists() and not lab.writes and not lab.restores


def test_failed_replacement_preserves_an_owner_it_never_published(lab):
    from edid_wizard._errors import PersistenceRollbackError

    first = lab.install("systemd", display_variant())
    owner = lab.roots.record(PORT)
    original = owner.read_bytes()
    changed = json.dumps({**json.loads(original), "installation_id": uuid.uuid4().hex}).encode()
    # Reload fails before the new owner is written. A later rollback reload succeeds.
    lab.services.failures["systemctl", "daemon-reload"] = 1

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "daemon-reload"] and result.returncode:
            assert owner.read_bytes() == original
            owner.write_bytes(changed)
        return result

    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Recovery record"):
        lab.install("systemd", display_variant(2))
    assert owner.read_bytes() == changed
    journal = json.loads(lab.roots.journal(PORT).read_bytes())
    assert bytes.fromhex(journal["files"][str(owner)]["data"]) == original
    assert first.backup_path.exists() and not lab.writes and not lab.restores


def test_group_install_does_not_claim_an_identical_file_when_link_loses_the_race(lab, monkeypatch):
    from edid_wizard._errors import PersistenceRollbackError

    roots, edits = lab.roots, _pair()
    target = roots.primary(edits[1].connector, "systemd")[0]
    link = os.link
    foreign = None

    def collide(source, destination, *args, **kwargs):
        nonlocal foreign
        if Path(destination) == target and foreign is None:
            # The competing file has exactly the expected bytes and permissions, but a different inode.
            with target.open("xb") as stream:
                stream.write(Path(source).read_bytes())
            target.chmod(Path(source).stat().st_mode & 0o777)
            foreign = target.stat()
        return link(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "link", collide)
    with pytest.raises(PersistenceRollbackError, match="Recovery record"):
        persist.install_group(edits, confirm=True, roots=roots)
    assert foreign is not None and os.path.samestat(foreign, target.stat())
    assert target.read_bytes() == edits[1].candidate and target.stat().st_mode == foreign.st_mode
    assert json.loads(roots.journal("group").read_bytes())["files"][str(target)] is None
    assert not lab.services.enabled and not lab.writes and not lab.restores


@pytest.mark.parametrize("operation", ["install", "remove"])
def test_group_commit_sync_failure_rearms_journal_before_compensation(lab, monkeypatch, operation):
    from edid_wizard.persist import _io

    roots, edits = lab.roots, _pair()
    if operation == "remove":
        selected = _removal_pair(lab)
        review = persist.preflight_removal(selected, roots=roots)
        before = _removal_state(lab, selected)
    journal = roots.journal("group")
    sync, restore = _io.sync_directory, _io.Snapshot.restore
    interrupted = False
    observed = []

    def fail_commit_sync(directory):
        nonlocal interrupted
        if not interrupted and directory == journal.parent and not journal.exists():
            interrupted = True
            raise OSError("group commit sync failed after unlink")
        sync(directory)

    def observe_service(args, **kwargs):
        if interrupted and not observed and args[:2] == ["systemctl", "disable"]:
            observed.append(_io.pending_group(roots))
        return lab.services.dispatch(args, **kwargs)

    def observe_restore(snapshot, path, **kwargs):
        if interrupted and not observed:
            observed.append(_io.pending_group(roots))
        return restore(snapshot, path, **kwargs)

    monkeypatch.setattr(_io, "sync_directory", fail_commit_sync)
    monkeypatch.setattr(_io.Snapshot, "restore", observe_restore)
    lab.services.run.side_effect = observe_service
    with pytest.raises((OSError, PersistError), match="group commit sync failed"):
        if operation == "remove":
            persist.remove_group(selected, confirm=True, review_sha256=review, roots=roots)
        else:
            persist.install_group(edits, confirm=True, roots=roots)
    assert observed == [tuple(sorted(edit.connector for edit in edits))]
    if operation == "remove":
        assert _removal_state(lab, selected) == before
    else:
        _assert_group_absent(lab, edits)


@pytest.mark.parametrize("group", [False, True], ids=["single", "group"])
@pytest.mark.parametrize("target_kind", ["owned-unit", "journal"])
@pytest.mark.parametrize("command_fails", [False, True], ids=["commit", "rollback"])
def test_identical_replacement_during_service_change_is_never_owned(lab, group, target_kind, command_fails):
    roots = lab.roots
    unit = roots.primary(PORT, "systemd")[1]
    journal = roots.journal("group" if group else PORT)
    removing = target_kind == "owned-unit"
    target = unit if removing else journal
    trigger = ["systemctl", "disable" if removing else "enable", unit.name]
    if removing:
        if group:
            selected = _removal_pair(lab)
            review = persist.preflight_removal(selected, roots=roots)
        else:
            item = lab.install("systemd", display_variant())
    replacement = None

    def replace_during_service(args, **kwargs):
        nonlocal replacement
        result = lab.services.dispatch(args, **kwargs)
        if args == trigger and replacement is None:
            data = target.read_bytes()
            replacement = _replace_identical(target), data
            if command_fails:
                return subprocess.CompletedProcess(args, 1, "", "service changed before error")
        return result

    lab.services.run.reset_mock()
    lab.services.run.side_effect = replace_during_service
    with pytest.raises(PersistError):
        if removing and group:
            persist.remove_group(selected, confirm=True, review_sha256=review, roots=roots)
        elif removing:
            lab.remove("systemd", expected_installation_id=item.installation_id)
        elif group:
            persist.install_group(_pair(), confirm=True, roots=roots)
        else:
            lab.install("systemd", display_variant())
    assert replacement is not None
    info, expected = replacement
    assert os.path.samestat(info, target.stat()) and target.read_bytes() == expected
    assert target.stat().st_mode == info.st_mode and journal.is_file()
    if removing:
        assert unit.name not in lab.services.enabled
        assert all(c.args[0] != ["systemctl", "enable", unit.name] for c in lab.services.run.call_args_list)
    ports = [edit.connector for edit in _pair()] if group else [PORT]
    assert all(lab.status(port)["transaction_pending"] for port in ports)
    assert not lab.writes and not lab.restores


def test_first_install_does_not_disable_an_existing_registration(lab):
    unit = lab.roots.primary(PORT, "systemd")[1]
    lab.services.enabled.add(unit.name)
    with pytest.raises(PersistError, match="existing registration"):
        lab.install("systemd")
    assert lab.services.enabled == {unit.name}
    assert not unit.exists() and not lab.roots.record(PORT).exists()
    assert not any(c.args[0][1] == "disable" for c in lab.services.run.call_args_list)


def test_group_guards_the_journal_until_directory_sync(lab, monkeypatch):
    from edid_wizard.persist import _io

    roots = lab.roots
    remove = _io.remove_file
    seen = []
    other = [
        system.DisplayEdit("card2-DP-3", DISPLAY, display_variant(3)),
        system.DisplayEdit("card2-DP-4", DISPLAY, display_variant(4)),
    ]

    def remove_then_interrupt(path):
        remove(path)
        if path == roots.journal("group") and not seen:
            seen.append(path)
            with pytest.raises(ValueError, match="concurrent"):
                persist.install_group(other, confirm=True, roots=roots)
            raise OSError("directory sync failed")

    monkeypatch.setattr(_io, "remove_file", remove_then_interrupt)
    with pytest.raises(OSError, match="directory sync failed"):
        persist.install_group(_pair(), confirm=True, roots=roots)
    _assert_group_absent(lab, _pair() + other)


def test_group_rechecks_earlier_services_before_commit(lab):
    roots = lab.roots
    unit = roots.grace_files(PORT)[-1]

    def lose_first_recovery(*args, **kwargs):
        result = lab.services.dispatch(*args, **kwargs)
        if len(lab.services.enabled) == 4:
            lab.services.enabled.remove(unit.name)
        return result

    lab.services.run.side_effect = lose_first_recovery
    with pytest.raises(ConfirmGateError, match="no longer enabled"):
        persist.install_group(_pair(), confirm=True, roots=roots)
    _assert_group_absent(lab, _pair())


def test_group_retains_journal_if_disable_lies(lab):
    edits, roots = _pair(), lab.roots
    unit = roots.primary(PORT, "systemd")[1]
    lab.services.failures["systemctl", "enable", roots.grace_files(edits[1].connector)[-1].name] = 1

    def skip_disable(args, **kwargs):
        if args == ["systemctl", "disable", unit.name]:
            return subprocess.CompletedProcess(args, 0, "", "")
        return lab.services.dispatch(args, **kwargs)

    lab.services.run.side_effect = skip_disable
    with pytest.raises(PersistError, match="remains enabled"):
        persist.install_group(edits, confirm=True, roots=roots)
    assert lab.services.enabled == {unit.name}
    assert roots.journal("group").exists()
    for edit in edits:
        with pytest.raises(PersistError, match="Incomplete group"), connector_lock(
            edit.connector, roots, allow_pending=True,
        ):
            pytest.fail("Trial must remain blocked")


def test_bad_group_journal_cannot_hide_an_interrupted_port(lab):
    roots = lab.roots
    journal = roots.journal("group")
    journal.parent.mkdir(parents=True, exist_ok=True)
    for value in (
        {},
        {"connector": "group", "method": "systemd-group", "members": [PORT, "card1-DP-2"],
         "files": {str(roots.record(PORT)): None}},
    ):
        journal.write_text(json.dumps(value))
        with pytest.raises(PersistError, match="Unreadable group"):
            persist.install_group(_pair(), confirm=True, roots=roots)
    assert not lab.writes and not lab.services.enabled


def test_group_commit_failure_unwinds_all_services(lab, monkeypatch):
    from edid_wizard.persist import _io

    edits = _pair()
    remove = _io.remove_file
    seen = []

    def fail_once(path):
        if path == lab.roots.journal("group") and not seen:
            seen.append(set(lab.services.enabled))
            raise OSError("commit interrupted")
        remove(path)

    monkeypatch.setattr(_io, "remove_file", fail_once)
    with pytest.raises(OSError, match="commit interrupted"):
        persist.install_group(edits, confirm=True, roots=lab.roots)
    assert len(seen[0]) == 4
    _assert_group_absent(lab, edits)


def test_group_incomplete_recovery_blocks_only_members(lab):
    edits, roots = _pair(), lab.roots
    unit = roots.primary(PORT, "systemd")[1]
    lab.services.failures["systemctl", "enable", roots.grace_files(edits[1].connector)[-1].name] = 1
    lab.services.failures["systemctl", "disable", unit.name] = 1
    with pytest.raises(PersistError, match="Recovery record"):
        persist.install_group(edits, confirm=True, roots=roots)
    journal = json.loads(roots.journal("group").read_bytes())
    names = sorted(e.connector for e in edits)
    assert journal["members"] == names == persist.list_installations(state_dir=roots.state)
    assert all(value is None for value in journal["files"].values())
    member = lab.status()
    other = lab.status("card1-DP-3")
    assert any("Group installation" in issue for issue in member["issues"])
    assert member["transaction_pending"] and not other["transaction_pending"]
    assert member["group_recovery_path"] == other["group_recovery_path"] == str(roots.journal("group"))
    for edit in edits:
        with pytest.raises(PersistError, match="Incomplete group"):
            apply_installed(edit.connector, "stale", state_dir=roots.state)
        with pytest.raises(PersistError, match="Incomplete group"):
            persist.preflight_candidate(
                edit.connector, edit.candidate, "systemd", expected_original=edit.original, grace=True, roots=roots,
            )
    with connector_lock("card1-DP-3", roots):
        assert not lab.writes


def test_group_checks_all_originals_before_writing_and_before_commit(lab, monkeypatch):
    edits = _pair()
    persist.preflight_group(edits, roots=lab.roots)
    current = {PORT: DISPLAY, edits[1].connector: display_variant(3)}
    monkeypatch.setattr(persist, "read_edid_from_drm", current.__getitem__)
    monkeypatch.setattr(system, "override_status", lambda p: system.OverrideStatus(True, current[p], None))
    with pytest.raises(ValueError, match="changed since preview"):
        persist.install_group(edits, confirm=True, roots=lab.roots)
    assert not any(c.args[0][:2] == ["systemctl", "enable"] for c in lab.services.run.call_args_list)
    _assert_group_absent(lab, edits)
    current[edits[1].connector] = DISPLAY

    def change_on_last_write(*args, **kwargs):
        result = lab.services.dispatch(*args, **kwargs)
        if len(lab.services.enabled) == 4:
            current[PORT] = display_variant(3)
        return result

    lab.services.run.side_effect = change_on_last_write
    with pytest.raises(ValueError, match="changed since preview"):
        persist.install_group(edits, confirm=True, roots=lab.roots)
    _assert_group_absent(lab, edits)


def test_group_refuses_shared_ports_prior_installations_and_missing_approval(lab):
    edits = _pair()
    with pytest.raises(ValueError, match="confirm"):
        persist.install_group(edits, roots=lab.roots)
    for selection in ([], edits[:1], edits * 2, [edits[0], system.DisplayEdit("card1-DP-2", None, DISPLAY)]):
        with pytest.raises(ValueError):
            persist.install_group(selection, confirm=True, roots=lab.roots)
    with connector_lock(edits[1].connector, lab.roots), pytest.raises(ValueError, match="concurrent"):
        persist.install_group(edits, confirm=True, roots=lab.roots)
    _assert_group_absent(lab, edits)
    prior = lab.install("systemd")
    with pytest.raises(ConfirmGateError, match="prior installation changed"):
        persist.install_group(edits, confirm=True, roots=lab.roots)
    assert _state.read_installation(PORT, lab.roots.state).installation_id == prior.installation_id
    assert not lab.roots.record(edits[1].connector).exists()


def test_cross_connector_firmware_writers_share_a_lock(lab):
    with advisory_lock(Path(lab.roots.state) / ".firmware-lock"):
        with pytest.raises(ValueError, match="concurrent"):
            lab.install("firmware")
        with pytest.raises(ValueError, match="concurrent"):
            lab.install("firmware", connector="card1-DP-2")
    assert not lab.loader.preflights


@pytest.mark.parametrize("action", ["preview", "install", "replace", "remove", "recover"])
def test_interrupted_first_firmware_install_blocks_shared_rebuild(lab, monkeypatch, action):
    roots = lab.roots
    peer = "card1-DP-2"
    if action in {"replace", "remove", "recover"}:
        owner = lab.install("firmware", install_grace=action == "recover")
        if action == "recover":
            assert lab.reboot(owner) == "record-test-boot"

    # Leave a first install between registration and regeneration. Its EDID
    # has no owner record and no member in the old image to compare against.
    record = _state.Installation(peer, "firmware", roots, _state.digest(DISPLAY), _state.digest(DISPLAY), grace=True)
    payload = record.primary[0]
    tx = _manage.Transaction(roots, peer, [*record.files, record.backup], "firmware")
    journal = roots.journal(peer)
    raw = json.dumps(tx.serialize()).encode()
    tx.save(record.backup, original=DISPLAY)
    tx.publish(payload, DISPLAY)
    lab.loader.add_kernel_arg(persist.get_firmware_kernel_param(peer))
    lab.image.register_firmware_file(str(payload))
    lab.loader.install_recovery_entry("drm.edid_firmware=")
    assert not record.record.exists() and str(payload) not in lab.image.images
    before = lab.loader.args.copy(), lab.image.registered.copy(), lab.image.images.copy(), lab.image.regenerate_calls
    enabled = lab.services.enabled.copy()

    @contextmanager
    def acquired(path, *, wait=False):
        assert path == Path(roots.state) / ".firmware-lock"
        with advisory_lock(path, wait=wait):
            journal.write_bytes(raw)  # The peer was interrupted just before this writer got the lock.
            yield

    monkeypatch.setattr(_manage, "advisory_lock", acquired)
    with pytest.raises(PersistError, match=f"Incomplete firmware transaction for {peer}"):
        if action == "preview":
            journal.write_bytes(raw)
            persist.preflight_candidate(PORT, DISPLAY, "firmware", expected_original=DISPLAY, roots=roots)
        elif action == "remove":
            lab.remove("firmware", expected_installation_id=owner.installation_id)
        elif action == "recover":
            lab.reboot(owner)
        else:
            lab.install("firmware", display_variant())
    assert (lab.loader.args, lab.image.registered, lab.image.images, lab.image.regenerate_calls) == before
    assert lab.services.enabled == enabled and not lab.loader.remove_calls
    assert journal.read_bytes() == raw and payload.read_bytes() == DISPLAY
    assert not roots.journal(PORT).exists() and not record.record.exists()
    if action in {"replace", "remove", "recover"}:
        assert _state.read_installation(PORT, roots.state).installation_id == owner.installation_id


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_local_peer_journal_does_not_block_firmware(lab, method):
    peer = "card1-DP-2"
    journal = lab.roots.journal(peer)
    journal.parent.mkdir(parents=True, exist_ok=True)
    tx = _manage.Transaction(lab.roots, peer, lab.roots.primary(peer, method), method)
    raw = json.dumps(tx.serialize()).encode()
    journal.write_bytes(raw)
    installed = lab.install("firmware")
    assert lab.remove("firmware", expected_installation_id=installed.installation_id)
    assert journal.read_bytes() == raw


@pytest.mark.parametrize("content", [b"{", b'{"connector":"card0-DP-1","method":"udev"}', b"[]"])
def test_uncertain_peer_journal_cannot_authorize_a_rebuild(lab, content):
    journal = lab.roots.journal("card1-DP-2")
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_bytes(content)
    with pytest.raises(PersistError, match="firmware transaction"):
        lab.install("firmware")
    assert not lab.loader.preflights and not lab.image.regenerate_calls and journal.read_bytes() == content


def test_parallel_firmware_recoveries_both_finish_on_the_same_boot(lab, monkeypatch):
    import fcntl

    other = "card1-DP-2"
    installs = {c: lab.install("firmware", connector=c, install_grace=True) for c in (PORT, other)}

    def recover(connector):
        return persist.run_grace_revert(
            connector, state_dir=lab.roots.state, installation_id=installs[connector].installation_id,
        )

    lab.boot = str(uuid.uuid4())
    for connector in installs:
        assert recover(connector) == "record-test-boot"
    shared = (Path(lab.roots.state) / ".firmware-lock").stat()
    flock = fcntl.flock
    regenerate = lab.image.regenerate
    rebuilding = threading.Event()
    queued = threading.Event()

    def observe(fd, flags):
        if rebuilding.is_set() and os.path.samestat(os.fstat(fd), shared):
            queued.set()
            assert flags == fcntl.LOCK_EX
        return flock(fd, flags)

    def rebuild():
        if not rebuilding.is_set():
            rebuilding.set()
            assert queued.wait(20)
        regenerate()

    monkeypatch.setattr(fcntl, "flock", observe)
    monkeypatch.setattr(lab.image, "regenerate", rebuild)
    lab.boot = str(uuid.uuid4())
    with ThreadPoolExecutor(max_workers=1) as workers:
        first = workers.submit(recover, PORT)
        assert rebuilding.wait(20)
        assert recover(other) == "reverted"
        assert first.result(timeout=20) == "reverted"
    assert not lab.loader.args and not lab.loader.recovery and not lab.image.images and not lab.image.registered
    assert not lab.services.enabled
    for connector, install in installs.items():
        assert not install.path.exists() and not lab.roots.record(connector).exists()
        assert not any(p.exists() for p in lab.roots.grace_files(connector))


def test_firmware_removal_cannot_adopt_a_new_generation_during_discovery(lab, monkeypatch):
    record = lab.roots.record(PORT)
    first = lab.install("firmware")
    approved = record.read_bytes()
    second = lab.install("firmware")
    replacement = record.read_bytes()
    assert first.installation_id != second.installation_id and first.path == second.path
    record.write_bytes(approved)
    builds = lab.image.regenerate_calls

    def discover(**kwargs):
        record.write_bytes(replacement)
        return lab.resolve(**kwargs)

    monkeypatch.setattr(persist, "firmware_backends", discover)
    with pytest.raises(ConfirmGateError, match="changed"):
        lab.remove("firmware", expected_installation_id=first.installation_id)
    assert record.read_bytes() == replacement and second.path.read_bytes() == DISPLAY
    assert lab.image.regenerate_calls == builds and not lab.loader.remove_calls
    assert lab.loader.has_kernel_arg(persist.get_firmware_kernel_param(PORT))
    assert not lab.roots.journal(PORT).exists()


@pytest.mark.parametrize("stage", ["lock", "discovery"])
@pytest.mark.parametrize("changed", ["owner", "marker", "trial", "payload"])
def test_firmware_recovery_rechecks_ownership_after_waiting(lab, monkeypatch, changed, stage):
    install = lab.install("firmware", install_grace=True)
    assert lab.reboot(install) == "record-test-boot"
    marker, _, trial, _ = lab.roots.grace_files(PORT)
    owner = lab.roots.record(PORT)
    original = lab.image.regenerate_calls

    def change():
        if changed == "owner":
            data = json.loads(owner.read_bytes())
            data["installation_id"] = uuid.uuid4().hex
            owner.write_text(json.dumps(data))
        elif changed == "marker":
            marker.write_bytes(b"{}")
        elif changed == "trial":
            trial.write_text(str(uuid.uuid4()))
        else:
            install.path.write_bytes(display_variant())

    @contextmanager
    def interfere(path, *, wait=False):
        assert path == Path(lab.roots.state) / ".firmware-lock" and wait
        with advisory_lock(path, wait=wait):
            change()
            yield

    def discover(**kwargs):
        change()
        return lab.resolve(**kwargs)

    if stage == "lock":
        monkeypatch.setattr(_manage, "advisory_lock", interfere)
    else:
        monkeypatch.setattr(persist, "firmware_backends", discover)
    with pytest.raises(ConfirmGateError):
        lab.reboot(install)
    assert lab.image.regenerate_calls == original and not lab.loader.remove_calls
    assert lab.image.images == {str(install.path): DISPLAY}
    assert not lab.roots.journal(PORT).exists()
    assert all(p.exists() for p in [owner, install.path, *lab.roots.grace_files(PORT)])


def test_interpreter_must_import_the_correct_recovery_command(lab, monkeypatch):
    monkeypatch.setattr(_state.sys, "executable", "/usr/bin/python3")
    monkeypatch.setattr(Path, "stat", lambda self: type("Info", (), {"st_uid": 0, "st_mode": 0o755}))
    monkeypatch.setattr(Path, "resolve", lambda self: self)
    monkeypatch.setattr(_state, "__file__", "/usr/lib/python3/site-packages/edid_wizard/persist/_state.py")
    monkeypatch.setattr(persist, "_run", lambda *a, **kw: subprocess.CompletedProcess([], 1, "", "missing"))
    with pytest.raises(PersistError, match="cannot load"):
        _state.boot_python()


@pytest.mark.parametrize("method", ["firmware", "systemd"])
def test_grace_refuses_matching_bytes_if_the_writer_no_longer_verifies(lab, monkeypatch, method):
    result = lab.install(method, install_grace=True)
    lab.reboot(result)
    if method == "firmware":
        monkeypatch.setattr("edid_wizard.persist.status.open", lambda *a, **kw: io.StringIO("ro"), raising=False)
    else:
        lab.services.enabled.clear()
    with pytest.raises(ConfirmGateError):
        persist.confirm_grace(PORT, state_dir=lab.roots.state, confirm=True)
    assert lab.roots.grace_files(PORT)[0].exists()


def test_malformed_trial_cannot_drive_removal(lab):
    result = lab.install("systemd", install_grace=True)
    lab.reboot(result)
    lab.roots.grace_files(PORT)[2].write_text("unreadable")
    with pytest.raises(ConfirmGateError, match="trial boot"):
        lab.reboot(result)
    assert result.path.exists() and lab.roots.record(PORT).exists()


def test_changed_recovery_unit_cannot_be_silently_deleted(lab):
    lab.install("systemd", install_grace=True)
    unit = lab.roots.grace_files(PORT)[-1]
    unit.write_text("unrelated replacement")
    with pytest.raises(ConfirmGateError, match="changed"):
        lab.remove("systemd")
    assert unit.read_text() == "unrelated replacement"


def test_underlying_validator_rejects_device_identity_changes(lab):
    data = bytearray(DISPLAY)
    data[8] ^= 1
    data[127] = (-sum(data[:127])) & 255
    with pytest.raises(ValueError):
        lab.install("systemd", bytes(data))
    assert not lab.services.run.called and not lab.roots.record(PORT).exists()


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_parallel_rule_blocks_confirmation_without_retiring_recovery(lab, method):
    roots = lab.roots
    oneshot = method == "udev"
    trial = _manage.install(
        PORT, display_variant(), method, roots, confirm=True, expected_original=DISPLAY,
        grace=not oneshot, oneshot=oneshot,
    )
    if not oneshot:
        assert lab.reboot(trial) == "record-test-boot"
        assert apply_installed(PORT, trial.installation_id, state_dir=roots.state)
    confirm = persist.confirm_oneshot if oneshot else persist.confirm_grace
    args = dict(state_dir=roots.state, confirm=True, expected_installation_id=trial.installation_id)
    assert lab.status()["apply_verified"]

    # An ordinary hotplug rule competes with either the service or the one-shot rule.
    rule = roots.primary(PORT, "udev")[1]
    rule.parent.mkdir(parents=True, exist_ok=True)
    assert not rule.exists()
    rule.write_text(_manage.render_rule(PORT, oneshot=False), encoding="ascii")
    status = lab.status()
    assert status["effective_hex"] == status["persisted_hex"] == display_variant().hex()
    assert status["pending_confirmation"] and not status["apply_verified"]

    def recovery():
        markers = roots.trial_files(PORT) if oneshot else roots.grace_files(PORT)
        files = [rule, roots.record(PORT), trial.backup_path, *trial.paths, *markers]
        return {path: path.read_bytes() if path.exists() else None for path in files}

    saved, enabled = recovery(), lab.services.enabled.copy()
    with pytest.raises(ConfirmGateError):
        confirm(PORT, **args)
    assert recovery() == saved and lab.services.enabled == enabled
    assert not roots.journal(PORT).exists()
    if not oneshot:
        # Repeated invocation may not silently acknowledge the stale writer.
        with pytest.raises(ConfirmGateError):
            apply_installed(PORT, trial.installation_id, state_dir=roots.state)
        assert recovery() == saved and lab.services.enabled == enabled
    rule.unlink()
    assert confirm(PORT, **args)
    status = lab.status()
    assert status["installation_id"] == trial.installation_id and status["activation"] == "confirmed"
    assert status["apply_verified"] and not status["pending_confirmation"]
    assert lab.writes == [(PORT, display_variant())] and not lab.restores


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_trial_requires_enabled_recovery_for_write_and_confirmation(lab, method):
    item = lab.install(method, display_variant(), install_grace=True)
    assert lab.reboot(item) == "record-test-boot"
    files = lab.roots.grace_files(PORT)
    enabled = lab.services.enabled
    enabled.remove(files[-1].name)
    evidence = {p: p.read_bytes() for p in [*files, lab.roots.record(PORT)]}
    with pytest.raises(ConfirmGateError, match="recovery"):
        apply_installed(PORT, item.installation_id, state_dir=lab.roots.state)
    assert not lab.writes
    enabled.add(files[-1].name)
    assert apply_installed(PORT, item.installation_id, state_dir=lab.roots.state)
    enabled.remove(files[-1].name)
    assert not lab.status()["apply_verified"]
    args = dict(confirm=True, state_dir=lab.roots.state, expected_installation_id=item.installation_id)
    with pytest.raises(ConfirmGateError, match="recovery"):
        persist.confirm_grace(PORT, **args)
    assert {p: p.read_bytes() for p in evidence} == evidence
    enabled.add(files[-1].name)
    assert lab.status()["apply_verified"]
    assert persist.confirm_grace(PORT, **args)


def test_confirmation_keeps_recovery_if_disabling_grace_also_disables_the_writer(lab):
    roots = lab.roots
    item = lab.install("systemd", display_variant(), install_grace=True)
    assert lab.reboot(item) == "record-test-boot"
    assert apply_installed(PORT, item.installation_id, state_dir=roots.state)
    writer = roots.primary(PORT, "systemd")[1]
    grace = roots.grace_files(PORT)
    recovery = grace[-1]
    before = {p: p.read_bytes() for p in [*grace, roots.record(PORT), item.backup_path, writer, item.path]}
    args = dict(confirm=True, state_dir=roots.state, expected_installation_id=item.installation_id)

    def drop_writer(command, **kwargs):
        result = lab.services.dispatch(command, **kwargs)
        if command == ["systemctl", "disable", recovery.name]:
            lab.services.enabled.remove(writer.name)
        return result

    lab.services.run.side_effect = drop_writer
    with pytest.raises(PersistError):
        persist.confirm_grace(PORT, **args)
    assert {p: p.read_bytes() for p in before} == before
    assert recovery.name in lab.services.enabled and writer.name not in lab.services.enabled
    assert not roots.journal(PORT).exists() and lab.status()["pending_confirmation"]

    # Restoring the writer makes the same trial eligible without a second live write.
    lab.services.run.side_effect = lab.services.dispatch
    lab.services.enabled.add(writer.name)
    assert persist.confirm_grace(PORT, **args)
    assert recovery.name not in lab.services.enabled and writer.name in lab.services.enabled
    assert lab.writes == [(PORT, display_variant())] and not lab.restores


def test_conflicting_rule_during_publication_rolls_back_only_owned_files(lab, monkeypatch):
    roots = lab.roots
    rule = roots.primary(PORT, "udev")[1]
    publish = _state.Installation.publish

    def publish_then_conflict(self, *args, **kwargs):
        publish(self, *args, **kwargs)
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.write_bytes(b"independent rule")

    monkeypatch.setattr(_state.Installation, "publish", publish_then_conflict)
    with pytest.raises(ConfirmGateError, match="existing override"):
        _manage.install(PORT, display_variant(), "systemd", roots, confirm=True, grace=False, expected_original=DISPLAY)
    assert rule.read_bytes() == b"independent rule"
    assert not any(p.exists() for p in roots.primary(PORT, "systemd"))
    assert not roots.record(PORT).exists() and not roots.journal(PORT).exists()
    assert not lab.services.enabled and not lab.writes


@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("after_read", [False, True], ids=["before-read", "after-read"])
def test_competing_rule_during_last_service_check_rolls_back_every_install(lab, group, after_read, monkeypatch):
    from edid_wizard.persist import _io

    roots = lab.roots
    edits = _pair() if group else _pair()[:1]
    last = edits[-1].connector
    unit = roots.grace_files(last)[-1] if group else roots.primary(last, "systemd")[1]
    rule = roots.primary(PORT, "udev")[1]
    service_enabled = _io.service_enabled
    read = system.override_status
    observed = False

    def mark_read(connector):
        nonlocal observed
        status = read(connector)
        if connector == last and roots.record(last).exists():
            observed = True
        return status

    def interfere(name, **kwargs):
        enabled = service_enabled(name, **kwargs)
        # Exercise both activation checks around the final display observations.
        if (
            enabled and name == unit.name and observed == after_read
            and roots.record(last).exists() and not rule.exists()
        ):
            assert roots.journal("group" if group else last).is_file()
            assert all(roots.record(edit.connector).is_file() for edit in edits)
            rule.parent.mkdir(parents=True, exist_ok=True)
            rule.write_bytes(b"independent rule")
        return enabled

    monkeypatch.setattr(system, "override_status", mark_read)
    monkeypatch.setattr(_io, "service_enabled", interfere)
    with pytest.raises(ConfirmGateError, match="existing override"):
        if group:
            persist.install_group(edits, confirm=True, roots=roots)
        else:
            # Use the same isolated rules directory as the competing writer.
            edit, = edits
            _manage.install(
                edit.connector, edit.candidate, "systemd", roots, confirm=True, grace=False,
                expected_original=edit.original,
            )
    assert rule.read_bytes() == b"independent rule"
    _assert_group_absent(lab, edits)


@pytest.mark.parametrize("group", [False, True], ids=["single", "group"])
@pytest.mark.parametrize("recovery", [False, True], ids=["writer", "grace"])
def test_final_display_read_rechecks_activation_and_restores_prior_installation(lab, monkeypatch, group, recovery):
    roots = lab.roots
    edits = _pair() if group else _pair()[:1]
    first, last = edits[0].connector, edits[-1].connector
    owners = _install_group_predecessors(lab, edits[:1])
    options = dict(roots=roots, previous_ids=owners)
    review = persist.preflight_group(edits, **options) if group else None
    before = _group_install_state(lab)
    grace = roots.grace_files(first)[-1]
    unit = grace if recovery else roots.primary(first, "systemd")[1]
    read = system.override_status

    def disable_during_read(connector):
        status = read(connector)
        if connector == last and grace.exists() and roots.record(last).exists():
            assert _state.read_installation(first, roots.state).installation_id != owners[first]
            assert unit.is_file() and roots.journal("group" if group else first).is_file()
            lab.services.enabled.remove(unit.name)
        return status

    monkeypatch.setattr(system, "override_status", disable_during_read)
    with pytest.raises(PersistError, match="Activation changed before commit") as exc:
        if group:
            persist.install_group(edits, confirm=True, review_sha256=review, **options)
        else:
            _manage.install(
                first, edits[0].candidate, "systemd", roots, confirm=True, grace=True,
                expected_original=DISPLAY, expected_previous_installation_id=owners[first],
            )
    assert unit.name in str(exc.value)
    assert _group_install_state(lab) == before
    assert _state.read_installation(first, roots.state).installation_id == owners[first]
    assert not lab.writes and not lab.restores


def test_last_group_display_read_cannot_hide_an_earlier_competing_writer(lab, monkeypatch):
    roots, edits = lab.roots, _pair()[::-1]
    first, last = (edit.connector for edit in edits)
    owners = _install_group_predecessors(lab, edits[-1:])
    options = dict(roots=roots, previous_ids=owners)
    review = persist.preflight_group(edits, **options)
    before, enabled = _group_install_state(lab)
    rule = roots.primary(first, "udev")[1]
    read = system.override_status

    def interfere(connector):
        observed = read(connector)
        if connector == last and roots.record(first).exists() and not rule.exists():
            assert _state.read_installation(last, roots.state).installation_id != owners[last]
            rule.parent.mkdir(parents=True, exist_ok=True)
            rule.write_bytes(b"independent rule")
        return observed

    monkeypatch.setattr(system, "override_status", interfere)
    with pytest.raises(ConfirmGateError, match="existing override"):
        persist.install_group(edits, confirm=True, review_sha256=review, **options)
    after, current = _group_install_state(lab)
    assert after.pop(rule)[1] == b"independent rule"
    assert after == before and current == enabled
    assert _state.read_installation(last, roots.state).installation_id == owners[last]
    assert not lab.writes and not lab.restores


def test_same_payload_directory_does_not_invent_a_firmware_writer(lab):
    from dataclasses import replace

    roots = replace(lab.roots, overrides=lab.roots.firmware)
    item = _manage.install(
        PORT, display_variant(), "systemd", roots, confirm=True, grace=False, expected_original=DISPLAY,
    )
    assert apply_installed(PORT, item.installation_id, state_dir=roots.state)
    status = lab.status()
    assert status["apply_verified"] and not status["issues"]
    assert status["persisted_hex_source"] == "override_file"
    assert status["edid_override_path"] == str(item.path)
    assert not status["firmware_edid"] and status["firmware_edid_path"] is None


def _removal_pair(lab):
    edits = _pair()
    results = persist.install_group(edits, confirm=True, roots=lab.roots)
    return [(e.connector, r.installation_id) for e, r in zip(edits, results, strict=True)]


def _removal_state(lab, selection):
    roots = lab.roots
    files = [roots.journal("group")]
    for port, identifier in selection:
        files.extend([
            roots.record(port), roots.journal(port), roots.backup(port, identifier),
            *roots.primary(port, "systemd"), *roots.grace_files(port),
        ])
    return {p: (p.stat().st_mode, p.read_bytes()) for p in files if p.exists()}, lab.services.enabled.copy()


@pytest.mark.parametrize("operation", ["single", "group", "mixed"])
def test_removal_rollback_refuses_to_reenable_an_owner_that_lost_its_backup(lab, monkeypatch, operation):
    from edid_wizard._errors import PersistenceRollbackError

    roots = lab.roots
    if operation == "mixed":
        edits, owners, removals = _mixed_request(lab, monkeypatch)
        options = dict(previous_ids=owners, removals=removals, roots=roots)
        review = persist.preflight_group(edits, **options)
    else:
        removals = _removal_pair(lab)
        if operation == "group":
            review = persist.preflight_removal(removals, roots=roots)
    port, identifier = removals[0]
    path = roots.backup(port, identifier)
    writer = roots.primary(port, "systemd")[1]
    enabled = lab.services.enabled.copy()

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "disable", writer.name]:
            path.unlink()
            return subprocess.CompletedProcess(args, 1, "", "injected failure during disable")
        return result

    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Rollback incomplete"):
        if operation == "single":
            lab.remove("systemd", connector=port)
        elif operation == "group":
            persist.remove_group(removals, confirm=True, review_sha256=review, roots=roots)
        else:
            persist.install_group(edits, confirm=True, review_sha256=review, **options)
    journal = json.loads(roots.journal(port if operation == "single" else "group").read_bytes())
    assert str(path) in journal["failure"] and str(path) not in journal["files"]
    assert not path.exists() and writer.is_file()
    assert lab.services.enabled == enabled - {writer.name}
    assert _state.read_installation(port, roots.state).installation_id == identifier
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("group", [False, True])
def test_removal_stops_if_verified_predecessor_backup_disappears_before_capture(lab, monkeypatch, group):
    roots = lab.roots
    prior, trial = _replacement_trial(lab, "systemd")
    path = roots.backup(PORT, prior)
    owners = [(PORT, trial.installation_id)]
    if group:
        peer = lab.install("systemd", display_variant(4), connector="card1-DP-2")
        owners.append(("card1-DP-2", peer.installation_id))
    review = persist.preflight_removal(owners, roots=roots) if group else None
    before = _removal_state(lab, owners)
    generation = _state.Installation.recovery_generation

    def interfere(record):
        backup, previous = generation(record)
        if record.installation_id == trial.installation_id:
            assert previous.installation_id == prior
            path.unlink()
        return backup, previous

    def remove():
        if review is not None:
            persist.remove_group(owners, confirm=True, review_sha256=review, roots=roots)
        else:
            assert lab.remove("systemd", expected_installation_id=trial.installation_id)

    monkeypatch.setattr(_state.Installation, "recovery_generation", interfere)
    lab.services.run.reset_mock()
    with pytest.raises(ConfirmGateError, match="Required installation backup changed"):
        remove()
    assert not path.exists() and _removal_state(lab, owners) == before
    _assert_only_service_queries(lab)

    # A fresh explicit cleanup remains possible with the archive already missing.
    monkeypatch.setattr(_state.Installation, "recovery_generation", generation)
    remove()
    assert all(not roots.record(port).exists() for port, _ in owners)


def test_group_removal_preserves_both_owners_on_backup_io_error(lab, monkeypatch):
    selected = _removal_pair(lab)
    roots = lab.roots
    review = persist.preflight_removal(selected, roots=roots)
    before = _group_install_state(lab)
    archive = roots.backup(*selected[1])
    open_file = os.open

    def fail_archive_read(path, *args, **kwargs):
        if Path(path) == archive:
            raise OSError(errno.EIO, "Backup read failed", str(archive))
        return open_file(path, *args, **kwargs)

    lab.services.run.reset_mock()
    with monkeypatch.context() as fault:
        fault.setattr(os, "open", fail_archive_read)
        with pytest.raises(OSError) as failure:
            persist.remove_group(selected, confirm=True, review_sha256=review, roots=roots)
    assert failure.value.errno == errno.EIO and failure.value.filename == str(archive)
    assert _group_install_state(lab) == before
    _assert_only_service_queries(lab)


@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("damage", ["missing", "corrupt", "link"])
def test_explicit_removal_can_retire_an_already_damaged_owner(lab, group, damage):
    removals = _removal_pair(lab)
    roots = lab.roots
    path, peer = (roots.backup(*item) for item in removals)
    original = peer.read_bytes()
    path.unlink()
    if damage == "link":
        path.symlink_to(peer)
    elif damage == "corrupt":
        path.write_bytes(b"invalid")
    if group:
        review = persist.preflight_removal(removals, roots=roots)
        persist.remove_group(removals, confirm=True, review_sha256=review, roots=roots)
    else:
        assert lab.remove("systemd")
    assert not roots.record(PORT).exists() and peer.read_bytes() == original
    assert path.is_symlink() == (damage == "link")
    if damage == "corrupt":
        assert path.read_bytes() == b"invalid"
    elif damage == "missing":
        assert not path.exists()
    assert not lab.writes and not lab.restores


def test_group_removal_keeps_unselected_owner_backups_and_live_bytes(lab, monkeypatch):
    selected, roots = _removal_pair(lab), lab.roots
    other = "card0-DP-1"
    kept = lab.install("systemd", display_variant(3), connector=other)
    kept_files = [*kept.paths, kept.backup_path, roots.record(other)]
    kept_bytes = {p: p.read_bytes() for p in kept_files}
    # Confirm only the first installation. Its companion is still pending and now unplugged.
    lab.boot = str(uuid.uuid4())
    assert persist.run_grace_revert(
        PORT, state_dir=roots.state, installation_id=selected[0][1],
    ) == "record-test-boot"
    lab.active = lab.override = display_variant(1)
    assert persist.confirm_grace(PORT, confirm=True, state_dir=roots.state, expected_installation_id=selected[0][1])
    lab.connectors.remove(selected[1][0])
    monkeypatch.setattr(system, "connector_connected", lab.connectors.__contains__)
    before = _removal_state(lab, selected)
    review = persist.preflight_removal(selected, roots=roots)
    assert review == persist.preflight_removal(selected, roots=roots)
    assert review != persist.preflight_removal(selected[::-1], roots=roots)
    assert _removal_state(lab, selected) == before
    backups = {roots.backup(*member) for member in selected}
    persist.remove_group(selected, confirm=True, review_sha256=review, roots=roots)
    assert _removal_state(lab, selected) == ({p: before[0][p] for p in backups}, {kept.paths[1].name})
    assert persist.list_installations(state_dir=roots.state) == [other]
    assert {p: p.read_bytes() for p in kept_files} == kept_bytes
    assert lab.active == lab.override == display_variant(1)
    assert not lab.writes and not lab.restores


def test_group_removal_rejects_bad_selection_missing_confirmation_and_busy_owner(lab):
    selected, roots = _removal_pair(lab), lab.roots
    before = _removal_state(lab, selected)
    review = persist.preflight_removal(selected, roots=roots)
    lab.services.run.reset_mock()
    too_many = [(f"card0-DP-{i}", "a" * 32) for i in range(1, 18)]
    for wrong in ([], selected[:1], selected * 2, too_many, [(PORT,), selected[1]], [(PORT, "A" * 32), selected[1]]):
        with pytest.raises(ValueError):
            persist.preflight_removal(wrong, roots=roots)
    with pytest.raises(ValueError, match="distinct installation IDs"):
        persist.preflight_removal([selected[0], (selected[1][0], selected[0][1])], roots=roots)
    with pytest.raises(ValueError, match="confirm"):
        persist.remove_group(selected, review_sha256=review, roots=roots)
    with connector_lock(selected[1][0], roots), pytest.raises(ValueError, match="concurrent"):
        persist.remove_group(selected, confirm=True, review_sha256=review, roots=roots)
    assert all(c.args[0][:2] == ["systemctl", "is-enabled"] for c in lab.services.run.call_args_list)
    assert _removal_state(lab, selected) == before


def test_group_removal_rejects_a_different_method(lab):
    systemd = lab.install("systemd")
    other = "card1-DP-2"
    udev = lab.install("udev", connector=other)
    selected = [(PORT, systemd.installation_id), (other, udev.installation_id)]
    lab.services.run.reset_mock()
    with pytest.raises(ConfirmGateError, match="systemd"):
        persist.preflight_removal(selected, roots=lab.roots)
    assert all(c.args[0][:2] == ["systemctl", "is-enabled"] for c in lab.services.run.call_args_list)
    assert systemd.path.read_bytes() == udev.path.read_bytes() == DISPLAY


@pytest.mark.parametrize("change", ["generation", "trial", "mode", "inode", "service", "order", "digest"])
def test_group_removal_requires_the_exact_reviewed_state(lab, change):
    selected, roots = _removal_pair(lab), lab.roots
    review = persist.preflight_removal(selected, roots=roots)
    port, identifier = selected[1]
    if change == "generation":
        assert lab.remove("systemd", connector=port, expected_installation_id=identifier)
        replacement = lab.install("systemd", display_variant(2), connector=port)
        assert replacement.installation_id != identifier
    elif change == "trial":
        lab.boot = str(uuid.uuid4())
        assert persist.run_grace_revert(port, state_dir=roots.state, installation_id=identifier) == "record-test-boot"
        assert persist.preflight_removal(selected, roots=roots) != review
    elif change == "inode":
        writer = roots.primary(port, "systemd")[1]
        replacement_info = _replace_identical(writer)
        assert persist.preflight_removal(selected, roots=roots) != review
    elif change == "mode":
        payload = roots.primary(port, "systemd")[0]
        payload.chmod(payload.stat().st_mode ^ 0o040)
    elif change == "service":
        lab.services.enabled.remove(roots.primary(port, "systemd")[1].name)
    elif change == "order":
        selected.reverse()
    else:
        review = ("1" if review[0] == "0" else "0") + review[1:]
    before = _removal_state(lab, selected)
    lab.services.run.reset_mock()
    with pytest.raises(ConfirmGateError):
        persist.remove_group(selected, confirm=True, review_sha256=review, roots=roots)
    assert all(c.args[0][:2] == ["systemctl", "is-enabled"] for c in lab.services.run.call_args_list)
    assert _removal_state(lab, selected) == before
    if change == "inode":
        assert os.path.samestat(replacement_info, writer.stat())
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("failure", ["second", "commit"])
def test_failed_group_removal_restores_units_trials_owners_and_backups(lab, monkeypatch, failure):
    from edid_wizard.persist import _io

    selected, roots = _removal_pair(lab), lab.roots
    lab.boot = str(uuid.uuid4())
    for port, identifier in selected:
        assert persist.run_grace_revert(port, state_dir=roots.state, installation_id=identifier) == "record-test-boot"
    review = persist.preflight_removal(selected, roots=roots)
    before = _removal_state(lab, selected)
    identities = {path: path.stat() for path in before[0]}
    lab.services.run.reset_mock()
    if failure == "second":
        unit = roots.primary(selected[1][0], "systemd")[1]
        lab.services.failures["systemctl", "disable", unit.name] = 1
    else:
        remove = _io.remove_file

        def interrupt_sync(path):
            remove(path)
            if path == roots.journal("group") and not lab.services.enabled:
                raise OSError("injected failure during journal sync")

        monkeypatch.setattr(_io, "remove_file", interrupt_sync)
    with pytest.raises((OSError, PersistError), match="injected failure"):
        persist.remove_group(selected, confirm=True, review_sha256=review, roots=roots)
    calls = [c.args[0] for c in lab.services.run.call_args_list]
    first_unit = roots.primary(PORT, "systemd")[1].name
    assert calls.index(["systemctl", "disable", first_unit]) < calls.index(["systemctl", "enable", first_unit])
    assert _removal_state(lab, selected) == before
    # A rollback can recreate files with the same content but a different identity.
    recreated = any(not os.path.samestat(info, path.stat()) for path, info in identities.items())
    assert (persist.preflight_removal(selected, roots=roots) != review) == recreated
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("drift", ["owner", "unit", "mode", "witness", "retired"])
def test_group_removal_does_not_clobber_drift_or_reenable_a_conflicted_owner(lab, drift):
    from edid_wizard._errors import PersistenceRollbackError

    selected, roots = _removal_pair(lab), lab.roots
    other = "card0-DP-1"
    kept = lab.install("systemd", display_variant(3), connector=other)
    review = persist.preflight_removal(selected, roots=roots)
    owner, peer = (selected[1], selected[0]) if drift in {"owner", "retired"} else selected
    intact = [peer, (other, kept.installation_id)]
    before, enabled = _removal_state(lab, intact)
    backup = roots.backup(*owner)
    backup_bytes = backup.read_bytes()
    port = owner[0]
    payload, unit = roots.primary(port, "systemd")
    trigger = ["systemctl", "disable", roots.primary(selected[1][0], "systemd")[1].name]
    if drift == "owner":
        target = roots.record(port)
        changed = json.dumps({**json.loads(target.read_bytes()), "installation_id": uuid.uuid4().hex}).encode()
    elif drift == "unit":
        target, changed = unit, unit.read_bytes() + b"\n# changed during disable\n"
    elif drift == "mode":
        target, changed = unit, unit.read_bytes()
    elif drift == "witness":
        target, changed = roots.grace_files(port)[2], str(uuid.uuid4()).encode()
        assert not target.exists()
    else:
        # A new file can appear at a retired path before the service manager returns.
        target, changed = payload, display_variant(4)
        trigger = ["systemctl", "daemon-reload"]
    reviewed = target.read_bytes() if target.exists() else None
    changed_mode = (target.stat().st_mode & 0o777) ^ 0o040 if drift == "mode" else 0o600
    injected = False

    def interfere(args, **kwargs):
        nonlocal injected
        result = lab.services.dispatch(args, **kwargs)
        if not injected and args == trigger:
            injected = True
            if drift == "retired":
                assert not target.exists()
            if drift != "mode":
                target.write_bytes(changed)
            target.chmod(changed_mode)
            if drift in {"owner", "retired"}:
                return subprocess.CompletedProcess(args, 1, "", "injected failure after external edit")
        return result

    lab.services.run.reset_mock()
    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Recovery record"):
        persist.remove_group(selected, confirm=True, review_sha256=review, roots=roots)
    assert injected and target.read_bytes() == changed and target.stat().st_mode & 0o777 == changed_mode
    journal = json.loads(roots.journal("group").read_bytes())
    assert journal["members"] == sorted(name for name, _ in selected)
    original = journal["files"][str(target)]
    assert (bytes.fromhex(original["data"]) if original is not None else None) == reviewed
    conflicted = {unit.name, roots.grace_files(port)[-1].name}
    for call in lab.services.run.call_args_list:
        args = call.args[0]
        assert args[:2] != ["systemctl", "enable"] or args[2] not in conflicted
    assert lab.services.enabled - conflicted == enabled - conflicted
    after, _ = _removal_state(lab, intact)
    after.pop(roots.journal("group"))
    assert after == before and backup.read_bytes() == backup_bytes
    for name, identifier in selected:
        status = lab.status(name)
        assert status["activation"] == "incomplete"
        assert any(str(roots.journal("group")) in issue for issue in status["issues"])
        with pytest.raises(PersistError, match="Incomplete group"):
            apply_installed(name, identifier, state_dir=roots.state)
    with connector_lock(other, roots):
        assert not lab.writes and not lab.restores


def _mixed_request(lab, monkeypatch):
    edits = _pair()
    owners = _install_group_predecessors(lab, edits[:1])
    port = "card0-DP-1"
    pending = lab.install("systemd", display_variant(4), connector=port, install_grace=True)
    lab.boot = str(uuid.uuid4())
    assert persist.run_grace_revert(
        port, state_dir=lab.roots.state, installation_id=pending.installation_id,
    ) == "record-test-boot"
    lab.connectors.remove(port)

    def read(name):
        assert name in lab.connectors, "Removal must work without reading the unplugged display"
        return DISPLAY

    monkeypatch.setattr(system, "connector_connected", lab.connectors.__contains__)
    monkeypatch.setattr(persist, "read_edid_from_drm", read)
    monkeypatch.setattr(system, "override_status", lambda name: system.OverrideStatus(True, read(name), None))
    return edits, owners, [(port, pending.installation_id)]


def _debian_services(lab, edits, retired, *, failure=None):
    """A missing unit yields no is-enabled stdout. Only the manager can verify its LoadState."""
    roots = lab.roots
    events = []
    show = ["systemctl", "show", "--property=LoadState", "--value"]

    def dispatch(args, **kwargs):
        if (args == ["systemctl", "daemon-reload"] and not roots.record(retired).exists()
                and roots.journal("group").exists() and "reload" not in events):
            journal = json.loads(roots.journal("group").read_bytes())
            assert journal["members"] == sorted([retired, *(e.connector for e in edits)])
            for edit in edits:
                assert roots.primary(edit.connector, "systemd")[0].read_bytes() == edit.candidate
            events.append("reload")
            if failure == "reload":
                return subprocess.CompletedProcess(args, 1, "", "injected reload failure")
        if args[:2] == ["systemctl", "is-enabled"] and not (Path(roots.services) / args[2]).exists():
            return subprocess.CompletedProcess(args, 1, "", "unit unavailable")
        if args[:4] == show:
            name = args[4]
            assert not (Path(roots.services) / name).exists()
            events.append(name)
            if failure == "uncertain" and name == roots.primary(retired, "systemd")[1].name:
                return subprocess.CompletedProcess(args, 0, "loaded\n", "")
            return subprocess.CompletedProcess(args, 0, "not-found\n", "")
        return lab.services.dispatch(args, **kwargs)

    lab.services.run.side_effect = dispatch
    return events


@pytest.mark.parametrize("disabled", [False, True])
def test_mixed_group_recovers_only_edits_and_keeps_the_retired_backup(lab, monkeypatch, disabled):
    edits, owners, removals = _mixed_request(lab, monkeypatch)
    roots = lab.roots
    port, identifier = removals[0]
    retired = _state.read_installation(port, roots.state)
    assert retired.grace and retired.installation_id == identifier
    units = {retired.primary[1].name, roots.grace_files(port)[-1].name}
    if disabled:
        lab.services.enabled.remove(retired.primary[1].name)
    events = _debian_services(lab, edits, port)
    before, enabled = _group_install_state(lab)
    options = dict(previous_ids=owners, removals=removals, roots=roots)
    review = persist.preflight_group(edits, **options)
    assert review == persist.preflight_group(edits, **options)
    assert _group_install_state(lab) == (before, enabled)
    results = persist.install_group(edits, confirm=True, review_sha256=review, **options)
    assert events[0] == "reload" and set(events[1:]) == units
    assert not units & lab.services.enabled and not roots.journal("group").exists()
    assert not any(path.exists() for path in retired.files)
    assert retired.backup.read_bytes() == before[retired.backup][1]
    remaining = {p: value for p, value in before.items() if p not in retired.files}
    for edit, result in zip(edits, results, strict=True):
        trial = _state.read_installation(edit.connector, roots.state)
        assert trial.grace and trial.installation_id == result.installation_id
        assert trial.primary[0] == result.path and result.path.read_bytes() == edit.candidate
        assert trial.baseline() == DISPLAY
        archive = trial.recovery_data()
        assert set(archive["files"]) == {str(p) for p in [*trial.files, trial.backup]}
        assert set(archive["services"]) == {trial.primary[1].name, roots.grace_files(edit.connector)[-1].name}
        remaining[trial.backup] = (trial.backup.stat().st_mode, trial.backup.read_bytes())
    for outcome in ("record-test-boot", "reverted"):
        lab.boot = str(uuid.uuid4())
        for edit, result in zip(edits, results, strict=True):
            assert persist.run_grace_revert(
                edit.connector, state_dir=roots.state, installation_id=result.installation_id,
            ) == outcome
    assert _group_install_state(lab) == (remaining, enabled - units)
    assert _state.read_installation(PORT, roots.state).installation_id == owners[PORT]
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("mixed", [False, True], ids=["remove-only", "with-trials"])
def test_removal_rechecks_an_initially_disabled_writer_after_reload(lab, monkeypatch, mixed):
    from edid_wizard._errors import PersistenceRollbackError

    roots = lab.roots
    if mixed:
        edits, owners, removals = _mixed_request(lab, monkeypatch)
    else:
        edits, owners, removals = [], {}, _removal_pair(lab)
    port, _ = removals[0]
    writer = roots.primary(port, "systemd")[1]
    lab.services.enabled.remove(writer.name)
    options = dict(previous_ids=owners, removals=removals, roots=roots)
    review = (persist.preflight_group(edits, **options) if mixed
              else persist.preflight_removal(removals, roots=roots))
    before, enabled = _group_install_state(lab)

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "daemon-reload"] and not writer.exists():
            lab.services.enabled.add(writer.name)
        return result

    lab.services.run.reset_mock()
    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Activation changed before commit"):
        if mixed:
            persist.install_group(edits, confirm=True, review_sha256=review, **options)
        else:
            persist.remove_group(removals, confirm=True, review_sha256=review, roots=roots)
    after, current = _group_install_state(lab)
    journal = json.loads(after.pop(roots.journal("group"))[1])
    assert journal["services"][writer.name] is False and f"Activation mismatch for {writer.name}" in journal["failure"]
    assert after == before and current == enabled | {writer.name}
    assert all(c.args[0] != ["systemctl", "disable", writer.name] for c in lab.services.run.call_args_list)
    for name in [e.connector for e in edits] + [name for name, _ in removals]:
        assert lab.status(name)["transaction_pending"]
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("arrival", ["review", "commit"])
def test_group_removal_preserves_new_trial_evidence_through_final_service_check(lab, monkeypatch, mixed, arrival):
    roots = lab.roots
    if mixed:
        edits, owners, removals = _mixed_request(lab, monkeypatch)
        options = dict(previous_ids=owners, removals=removals, roots=roots)
    else:
        removals = _removal_pair(lab)
    name = removals[0][0]
    unit = roots.primary(name, "systemd")[1]
    extra = roots.trial_files(name)[0]

    def review():
        if mixed:
            return persist.preflight_group(edits, **options)
        return persist.preflight_removal(removals, roots=roots)

    before, enabled = _group_install_state(lab)
    if arrival == "commit":
        approved = review()

    def intervene(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", unit.name] and unit.exists() == (arrival == "review"):
            extra.write_bytes(b"new trial")
            lab.services.run.side_effect = lab.services.dispatch
        return result

    lab.services.run.reset_mock()
    lab.services.run.side_effect = intervene
    with pytest.raises(ConfirmGateError, match="Unreviewed writer or recovery evidence") as failure:
        if arrival == "review":
            review()
        elif mixed:
            persist.install_group(edits, confirm=True, review_sha256=approved, **options)
        else:
            persist.remove_group(removals, confirm=True, review_sha256=approved, roots=roots)
    assert str(extra) in str(failure.value)
    after, current = _group_install_state(lab)
    assert after.pop(extra)[1] == b"new trial"
    assert (after, current) == (before, enabled)
    if arrival == "review":
        _assert_only_service_queries(lab)
    assert not roots.journal("group").exists() and not lab.writes and not lab.restores


def test_mixed_group_rechecks_retired_service_after_live_reads(lab, monkeypatch):
    edits, owners, removals = _mixed_request(lab, monkeypatch)
    roots = lab.roots
    retiring = roots.primary(removals[0][0], "systemd")[1]
    options = dict(previous_ids=owners, removals=removals, roots=roots)
    review = persist.preflight_group(edits, **options)
    before = _group_install_state(lab)
    read = system.override_status

    def reactivate_during_read(connector):
        status = read(connector)
        if connector == edits[-1].connector and not retiring.exists():
            assert roots.journal("group").is_file() and retiring.name not in lab.services.enabled
            lab.services.enabled.add(retiring.name)
        return status

    monkeypatch.setattr(system, "override_status", reactivate_during_read)
    with pytest.raises(PersistError, match="Activation changed before commit") as exc:
        persist.install_group(edits, confirm=True, review_sha256=review, **options)
    assert retiring.name in str(exc.value)
    assert _group_install_state(lab) == before
    assert not lab.writes and not lab.restores


def test_compensation_checks_fresh_registrations_after_restoring_the_last_peer(lab, monkeypatch):
    from edid_wizard._errors import PersistenceRollbackError

    edits, owners, removals = _mixed_request(lab, monkeypatch)
    roots = lab.roots
    retiring = roots.primary(removals[0][0], "systemd")[1]
    fresh = roots.primary(edits[1].connector, "systemd")[1]
    options = dict(previous_ids=owners, removals=removals, roots=roots)
    review = persist.preflight_group(edits, **options)
    before, enabled = _group_install_state(lab)

    def interfere(args, **kwargs):
        if args == ["systemctl", "daemon-reload"] and not retiring.exists():
            return subprocess.CompletedProcess(args, 1, "", "failed after retirement")
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "enable", retiring.name]:
            assert not fresh.exists() and fresh.name not in lab.services.enabled
            lab.services.enabled.add(fresh.name)
        return result

    lab.services.run.reset_mock()
    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Activation mismatch"):
        persist.install_group(edits, confirm=True, review_sha256=review, **options)
    after, current = _group_install_state(lab)
    journal = json.loads(after.pop(roots.journal("group"))[1])
    assert journal["services"][fresh.name] is False and f"Activation mismatch for {fresh.name}" in journal["failure"]
    assert after == before and current == enabled | {fresh.name}
    commands = [c.args[0] for c in lab.services.run.call_args_list]
    assert commands.count(["systemctl", "disable", fresh.name]) == 1
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("failure", ["reload", "uncertain"])
def test_mixed_group_compensates_every_owner_after_retirement(lab, monkeypatch, failure):
    edits, owners, removals = _mixed_request(lab, monkeypatch)
    roots = lab.roots
    port, identifier = removals[0]
    events = _debian_services(lab, edits, port, failure=failure)
    options = dict(previous_ids=owners, removals=removals, roots=roots)
    review = persist.preflight_group(edits, **options)
    before = _group_install_state(lab)
    with pytest.raises(PersistError):
        persist.install_group(edits, confirm=True, review_sha256=review, **options)
    assert events[0] == "reload"
    assert roots.primary(edits[1].connector, "systemd")[1].name in events
    if failure == "uncertain":
        assert roots.primary(port, "systemd")[1].name in events
    assert _group_install_state(lab) == before
    assert not roots.journal("group").exists() and not lab.writes and not lab.restores
    assert persist.run_grace_revert(port, state_dir=roots.state, installation_id=identifier) == "skip-test-boot"


@pytest.mark.parametrize("change", ["candidate", "order", "owner", "unit", "trial", "service", "omit-removal"])
def test_mixed_group_review_covers_both_sides_before_any_change(lab, monkeypatch, change):
    edits, owners, removals = _mixed_request(lab, monkeypatch)
    roots = lab.roots
    review = persist.preflight_group(edits, previous_ids=owners, removals=removals, roots=roots)
    port, _ = removals[0]
    writer = roots.primary(port, "systemd")[1]
    if change == "candidate":
        edits[1] = system.DisplayEdit(edits[1].connector, DISPLAY, display_variant(7))
    elif change == "order":
        edits.reverse()
    elif change == "owner":
        removals[0] = (port, uuid.uuid4().hex)
    elif change == "unit":
        _replace_identical(writer)
    elif change == "trial":
        roots.grace_files(port)[2].write_text(str(uuid.uuid4()) + "\n")
    elif change == "service":
        lab.services.enabled.remove(writer.name)
    else:
        removals.clear()
    before = _group_install_state(lab)
    lab.services.run.reset_mock()
    with pytest.raises(ConfirmGateError):
        persist.install_group(
            edits, previous_ids=owners, removals=removals, confirm=True, review_sha256=review, roots=roots,
        )
    _assert_only_service_queries(lab)
    assert _group_install_state(lab) == before


def test_one_new_trial_and_one_removal_require_a_shared_review_and_both_locks(lab):
    roots = lab.roots
    removals = _removal_pair(lab)
    fresh = "card0-DP-1"
    edits = [system.DisplayEdit(fresh, DISPLAY, display_variant(3))]
    review = persist.preflight_group(edits, removals=removals[:1], roots=roots)
    ordered = persist.preflight_group(edits, removals=removals, roots=roots)
    assert ordered != review and ordered != persist.preflight_group(edits, removals=removals[::-1], roots=roots)
    before = _group_install_state(lab)
    lab.services.run.reset_mock()
    with pytest.raises(ConfirmGateError):
        persist.install_group(edits, removals=removals[:1], confirm=True, roots=roots)
    with pytest.raises(ValueError, match="confirm"):
        persist.install_group(edits, removals=removals[:1], review_sha256=review, roots=roots)
    for name in (fresh, removals[0][0]):
        with connector_lock(name, roots), pytest.raises(ValueError, match="concurrent"):
            persist.install_group(edits, removals=removals[:1], confirm=True, review_sha256=review, roots=roots)
    _assert_only_service_queries(lab)
    assert _group_install_state(lab) == before
    (trial,) = persist.install_group(edits, removals=removals[:1], confirm=True, review_sha256=review, roots=roots)
    assert trial.path.read_bytes() == edits[0].candidate
    assert not roots.record(removals[0][0]).exists()
    assert _state.read_installation(removals[1][0], roots.state).installation_id == removals[1][1]
    assert not lab.writes and not lab.restores


def test_mixed_group_limits_apply_to_the_combined_connectors_and_owner_ids(lab):
    roots = lab.roots
    removals = _removal_pair(lab)
    names = [f"card2-DP-{i}" for i in range(1, 16)]
    lab.connectors.extend(names)
    edits = [system.DisplayEdit(name, DISPLAY, display_variant(3)) for name in names]
    before = _group_install_state(lab)
    lab.services.run.reset_mock()
    assert persist.preflight_group(edits[:-1], removals=removals, roots=roots)
    with pytest.raises(ValueError):
        persist.preflight_group(edits, removals=removals, roots=roots)
    with pytest.raises(ValueError):
        persist.preflight_group([], removals=removals, roots=roots)
    with pytest.raises(ValueError):
        persist.preflight_group(_pair()[:1], removals=removals[:1], roots=roots)
    with pytest.raises(ValueError):
        persist.preflight_group(edits[:1], previous_ids={names[0]: removals[0][1]}, removals=removals, roots=roots)
    _assert_only_service_queries(lab)
    assert _group_install_state(lab) == before
