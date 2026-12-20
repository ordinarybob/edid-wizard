"""Live DRM confirmation on temporary sysfs/debugfs endpoints with independent properties."""

import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from edid_wizard import system
from edid_wizard.backup import list_backups
from edid_wizard.modifier import add_extension
from tests.test_direct_transactions import DP, HDMI, Device, _change


@pytest.fixture
def live(tmp_path, monkeypatch, lg_g4_raw):
    device = Device(tmp_path, lg_g4_raw)
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(system, "_DEFAULT_BACKUP_DIR", str(device.backup))
    monkeypatch.setattr(system, "_REPROBE_TIMEOUT", 0)
    if os.name != "posix":
        monkeypatch.setattr(system, "_lock", lambda fd: None)
    monkeypatch.setattr(system, "_write_once", device.program)

    for name in (DP, HDMI):
        device.node(name).with_name("force").write_bytes(b"unspecified\n")
    notices = []
    actions = []
    write = os.write

    def detect(fd, data):
        if data != b"detect\n":
            return write(fd, data)
        name = next(
            item for item in (DP, HDMI) if os.path.samestat(os.fstat(fd), (device.drm / item / "status").stat())
        )
        notices.append(name)
        action = actions.pop(0) if actions else "adopt"
        if action == "denied":
            raise PermissionError("kernel does not allow status writes")
        if action == "short":
            return 3
        if action != "ignore":
            (device.drm / name / "edid").write_bytes(device.node(name).read_bytes() or device.original)
        if action == "interrupt":
            raise KeyboardInterrupt
        return len(data)

    monkeypatch.setattr(os, "write", detect)
    return SimpleNamespace(
        device=device,
        active=device.drm / DP / "edid",
        status=device.drm / DP / "status",
        force=device.node().with_name("force"),
        notices=notices,
        actions=actions,
    )


@pytest.mark.parametrize("prior", ["none", "active", "staged", "candidate-staged"])
def test_active_write_and_durable_undo_restore_both_properties(live, prior):
    device = live.device
    staged = {
        "none": b"",
        "active": device.previous,
        "staged": device.previous,
        "candidate-staged": device.candidate,
    }[prior]
    device.node().write_bytes(staged)
    initial = device.previous if prior == "active" else device.original
    live.active.write_bytes(initial)
    snapshot = device.apply(activate=True, expected_original=initial)
    assert snapshot.activate and snapshot.original == initial
    assert snapshot.previous == (staged or None)
    assert live.active.read_bytes() == device.candidate
    assert system.override_status(DP, **device.options).active
    recovered = system.load_override_snapshot(snapshot.backup_path)
    assert recovered == snapshot
    assert live.notices == [DP]
    system.restore_override(recovered, confirm=True, **device.options)
    assert live.active.read_bytes() == initial
    assert device.node().read_bytes() == staged
    assert live.notices == [DP, DP]
    commands = device.commands.copy()
    system.restore_override(recovered, confirm=True, **device.options)
    assert device.commands == commands
    assert live.notices == [DP] * (3 if prior == "active" else 2)
    assert live.force.read_bytes() == b"unspecified\n"
    assert live.status.read_bytes() == b"connected\n"


@pytest.mark.parametrize("force", [None, b"", b"on\n", b"digital\n", b"off\n", b"unspecified\njunk", b" unspecified\n"])
def test_unknown_or_forced_state_blocks_before_mutation(live, force):
    device = live.device
    if force is None:
        live.force.unlink()
    else:
        live.force.write_bytes(force)
    with pytest.raises((ValueError, OSError), match="forced"):
        device.apply(activate=True)
    assert not live.notices and not device.commands
    assert not device.backup.exists()
    assert live.active.read_bytes() == device.original
    assert not device.node().read_bytes()
    assert not live.force.exists() if force is None else live.force.read_bytes() == force


def test_forcing_changed_after_write_prevents_reprobe(live, monkeypatch):
    device = live.device

    def change_force(fd, data):
        device.program(fd, data)
        live.force.write_bytes(b"on\n")

    monkeypatch.setattr(system, "_write_once", change_force)
    with pytest.raises(ValueError, match="forced"):
        device.apply(activate=True)
    assert live.force.read_bytes() == b"on\n"
    assert not live.notices and device.commands == [device.candidate, b"reset"]
    assert live.active.read_bytes() == device.original


@pytest.fixture
def immediate(live, monkeypatch):
    """The older DRM path publishes the property before the driver detects modes."""
    device = live.device

    def echo(fd, data):
        device.program(fd, data)
        live.active.write_bytes(device.node().read_bytes() or device.original)

    monkeypatch.setattr(system, "_write_once", echo)
    return live


@pytest.mark.parametrize("change", ["force", "slot"])
def test_active_replacement_rechecks_force_then_ownership_after_backup(immediate, monkeypatch, change):
    device = immediate.device
    device.node().write_bytes(device.previous)
    immediate.active.write_bytes(device.previous)
    read = system._read_file

    def drift(path, limit):
        data = read(path, limit)
        if change == "force" and path.name.endswith(".override.json"):
            immediate.force.write_bytes(b"on\n")
        if change == "slot" and path == immediate.force and device.backup.exists():
            device.node().write_bytes(device.original)
        return data

    monkeypatch.setattr(system, "_read_file", drift)
    with pytest.raises(ValueError, match="forced" if change == "force" else "changed during preparation"):
        device.apply(activate=True)
    assert immediate.active.read_bytes() == device.previous
    assert device.node().read_bytes() == (device.previous if change == "force" else device.original)
    assert not device.commands and not immediate.notices


def test_force_change_after_baseline_scan_blocks_replacement_and_unsafe_replay(live, monkeypatch):
    device = live.device
    device.node().write_bytes(device.previous)
    live.active.write_bytes(device.previous)
    detect = system._Endpoint.detect

    def force_after_scan(target, expected):
        detect(target, expected)
        if expected is None:
            live.force.write_bytes(b"on\n")

    monkeypatch.setattr(system._Endpoint, "detect", force_after_scan)
    with pytest.raises(system.OverrideRollbackError, match="forced") as caught:
        device.apply(activate=True, expected_override=device.previous, expected_baseline=device.original)
    assert device.commands == [b"reset"] and live.notices == [DP]
    assert live.active.read_bytes() == device.original and not device.node().read_bytes()
    saved, = caught.value.snapshots
    assert system.load_override_snapshot(saved.backup_path) == saved and str(saved.backup_path) in str(caught.value)


@pytest.mark.parametrize("prior", [False, True], ids=["native", "active-override"])
def test_immediate_echo_still_probes_each_changed_live_payload_once(immediate, prior):
    device = immediate.device
    initial = device.previous if prior else device.original
    if prior:
        device.node().write_bytes(initial)
        immediate.active.write_bytes(initial)
    with system.write_trial(
        DP, device.candidate, confirm=True, activate=True, **device.options,
    ) as (snapshot, _):
        assert immediate.notices == [DP] and device.commands == [device.candidate]
        assert immediate.active.read_bytes() == device.node().read_bytes() == device.candidate
    assert immediate.active.read_bytes() == initial
    assert device.node().read_bytes() == (initial if prior else b"")
    notices = [DP, DP] if prior else [DP]
    commands = [device.candidate, initial if prior else b"reset"]
    assert immediate.notices == notices and device.commands == commands

    # A manual active replay must scan again. A matching native reset needs no action.
    saved = system.load_override_snapshot(snapshot.backup_path)
    system.restore_override(saved, confirm=True, activate=True, **device.options)
    assert immediate.notices == notices + ([DP] if prior else [])
    assert device.commands == commands


def test_every_live_request_scans_without_resending_equal_bytes(immediate):
    device = immediate.device
    for scans in (1, 2):
        system.write_edid_to_drm(DP, device.original, confirm=True, activate=True, **device.options)
        assert device.commands == [device.original] and immediate.notices == [DP] * scans
        assert immediate.active.read_bytes() == device.node().read_bytes() == device.original


def test_matching_native_bytes_still_need_a_safe_first_send(immediate):
    device = immediate.device
    immediate.force.write_bytes(b"on\n")
    with pytest.raises(ValueError, match="forced"):
        system.write_edid_to_drm(DP, device.original, confirm=True, activate=True, **device.options)
    assert not device.commands and not immediate.notices and not device.node().read_bytes()


def test_staging_an_immediate_echo_still_needs_a_live_scan(immediate):
    device = immediate.device
    snapshot = device.apply(activate=False)
    assert not snapshot.activate and not immediate.notices
    assert immediate.active.read_bytes() == device.node().read_bytes() == device.candidate
    assert device.commands == [device.candidate]

    immediate.force.write_bytes(b"on\n")
    with pytest.raises(ValueError, match="forced"):
        device.apply(activate=True)
    assert not immediate.notices and device.commands == [device.candidate]

    immediate.force.write_bytes(b"unspecified\n")
    assert device.apply(activate=True).activate
    assert immediate.notices == [DP] and device.commands == [device.candidate]


@pytest.fixture
def prior_active(immediate):
    device = immediate.device
    device.node().write_bytes(device.previous)
    immediate.active.write_bytes(device.previous)
    snapshot = device.apply(activate=True)
    assert immediate.notices == [DP] and device.commands == [device.candidate]
    return system.load_override_snapshot(snapshot.backup_path)


@pytest.mark.parametrize("phase", ["review", "restore"])
def test_restore_refuses_property_adoption_during_previous_override_validation(live, monkeypatch, phase):
    device = live.device
    device.node().write_bytes(device.previous)
    saved = device.apply()
    options = dict(device.options, activate=True)
    reviewed = system.review_restore_override(saved, **options) if phase == "restore" else None
    validate = system.validate_candidate

    def adopt(original, candidate):
        validate(original, candidate)
        if candidate == device.previous:
            # An independent scan publishes the staged override without changing the slot.
            live.active.write_bytes(device.candidate)

    with monkeypatch.context() as patch:
        patch.setattr(system, "validate_candidate", adopt)
        if reviewed is None:
            with pytest.raises(ValueError, match="DRM property changed while reviewing"):
                system.review_restore_override(saved, **options)
        else:
            with pytest.raises(ValueError, match="reviewed DRM property changed"):
                system.restore_override(saved, confirm=True, reviewed=reviewed, **options)
    assert device.commands == [device.candidate] and not live.notices
    assert live.active.read_bytes() == device.node().read_bytes() == device.candidate

    recovered = system.load_override_snapshot(saved.backup_path)
    assert recovered == saved
    fresh = system.review_restore_override(recovered, **options)
    system.restore_override(recovered, confirm=True, reviewed=fresh, **options)
    assert device.commands == [device.candidate, b"reset", device.previous] and live.notices == [DP]
    assert live.active.read_bytes() == device.original and device.node().read_bytes() == device.previous


def test_reviewed_restore_refuses_a_valid_replacement_backup(immediate, prior_active, tmp_path):
    device = immediate.device
    # Review an exported copy, keeping the original recovery pair available for retry.
    path = tmp_path / prior_active.backup_path.name
    record = path.with_suffix(".override.json")
    path.write_bytes(prior_active.backup_path.read_bytes())
    record.write_bytes(prior_active.backup_path.with_suffix(".override.json").read_bytes())
    saved = system.load_override_snapshot(path)
    reviewed = system.review_restore_override(saved, **device.options)

    # A different, internally consistent generation would clear the slot instead of replaying the old override.
    replacement = replace(saved, original=device.original, previous=None)
    path.write_bytes(replacement.original)
    record.write_bytes(system._metadata(replacement))
    assert system.load_override_snapshot(path) == replacement
    with pytest.raises(ValueError, match="reviewed override backup changed"):
        system.restore_override(saved, confirm=True, reviewed=reviewed, **device.options)
    assert system.load_override_snapshot(path) == replacement
    assert device.commands == [device.candidate] and immediate.notices == [DP]
    assert immediate.active.read_bytes() == device.node().read_bytes() == device.candidate

    recovered = system.load_override_snapshot(prior_active.backup_path)
    assert recovered == prior_active
    fresh = system.review_restore_override(recovered, **device.options)
    system.restore_override(recovered, confirm=True, reviewed=fresh, **device.options)
    assert device.commands == [device.candidate, device.previous] and immediate.notices == [DP, DP]
    assert immediate.active.read_bytes() == device.node().read_bytes() == device.previous


@pytest.fixture
def driver_lookup(live, lg_g4, monkeypatch):
    """Use a 17-block EDID so the real capacity check needs the card's bound driver."""
    device = live.device
    for _ in range(13):
        lg_g4 = add_extension(lg_g4, "cta")
    assert len(lg_g4.raw) == 2176
    lookup = SimpleNamespace(payload=lg_g4.raw, foreign=_change(device.original, index=12), swap_after=None)
    readlink = Path.readlink

    def driver(path):
        if path != device.drm / "card0/device/driver":
            return readlink(path)
        if device.backup.exists() and device.commands == lookup.swap_after:
            live.active.write_bytes(lookup.foreign)
        return Path("../../../bus/pci/drivers/i915")

    monkeypatch.setattr(Path, "readlink", driver)
    return lookup


@pytest.mark.parametrize("after_reset", [False, True])
def test_driver_lookup_rechecks_display_before_applying_override(live, driver_lookup, after_reset):
    device = live.device
    device.candidate = driver_lookup.payload
    driver_lookup.swap_after = [b"reset"] if after_reset else []
    if after_reset:
        device.node().write_bytes(device.previous)
        live.active.write_bytes(device.previous)
        with pytest.raises(system.OverrideRollbackError, match="connected display changed"):
            device.apply(activate=True, expected_override=device.previous, expected_baseline=device.original)
    else:
        with pytest.raises(ValueError, match="Display changed during preparation"):
            device.apply()
    assert device.commands == ([b"reset"] if after_reset else [])
    assert live.notices == ([DP] if after_reset else [])
    assert live.active.read_bytes() == driver_lookup.foreign and not device.node().read_bytes()
    [(name, path)] = list_backups(str(device.backup))
    saved = system.load_override_snapshot(path)
    assert name == DP and saved.original == (device.previous if after_reset else device.original)
    assert saved.baseline == (device.original if after_reset else None)


@pytest.mark.parametrize("activate", [False, True], ids=["staged", "live"])
def test_reviewed_restore_rechecks_display_after_final_driver_lookup(live, driver_lookup, monkeypatch, activate):
    device = live.device
    device.node().write_bytes(driver_lookup.payload)
    saved = device.apply(activate=activate)
    reviewed = system.review_restore_override(saved, **device.options)
    check_display = system._check_restore_display

    def checked(snapshot, actual):
        check_display(snapshot, actual)
        # The previous EDID has passed validation. Only the final replay lookup remains.
        driver_lookup.swap_after = [device.candidate, b"reset"] if activate else [device.candidate]

    monkeypatch.setattr(system, "_check_restore_display", checked)
    with pytest.raises(ValueError, match="DRM property changed before replay"):
        system.restore_override(saved, confirm=True, reviewed=reviewed, **device.options)
    assert device.commands == ([device.candidate, b"reset"] if activate else [device.candidate])
    assert live.notices == ([DP, DP] if activate else [])
    assert device.node().read_bytes() == (b"" if activate else device.candidate)
    assert live.active.read_bytes() == driver_lookup.foreign
    assert system.load_override_snapshot(saved.backup_path) == saved


@pytest.mark.parametrize("failure", ["denied", "short"])
def test_failed_active_undo_retries_scan_without_resending_echo(immediate, prior_active, failure):
    device = immediate.device
    immediate.actions.append(failure)
    with pytest.raises(OSError):
        system.restore_override(prior_active, confirm=True, **device.options)
    assert device.commands == [device.candidate, device.previous] and immediate.notices == [DP, DP]
    assert immediate.active.read_bytes() == device.node().read_bytes() == device.previous

    saved = system.load_override_snapshot(prior_active.backup_path)
    system.restore_override(saved, confirm=True, **device.options)
    assert device.commands == [device.candidate, device.previous] and immediate.notices == [DP, DP, DP]
    assert immediate.active.read_bytes() == device.node().read_bytes() == device.previous


def test_active_undo_checks_force_before_replaying_payload(immediate, prior_active):
    device = immediate.device
    immediate.force.write_bytes(b"on\n")
    with pytest.raises(ValueError, match="forced"):
        system.restore_override(prior_active, confirm=True, **device.options)
    assert immediate.force.read_bytes() == b"on\n"
    assert device.commands == [device.candidate] and immediate.notices == [DP]
    assert immediate.active.read_bytes() == device.node().read_bytes() == device.candidate

    immediate.force.write_bytes(b"unspecified\n")
    system.restore_override(prior_active, confirm=True, **device.options)
    assert device.commands == [device.candidate, device.previous] and immediate.notices == [DP, DP]
    assert immediate.active.read_bytes() == device.node().read_bytes() == device.previous


def test_active_undo_scans_even_if_original_property_already_returned(immediate, prior_active):
    device = immediate.device
    immediate.active.write_bytes(device.previous)
    system.restore_override(prior_active, confirm=True, **device.options)
    assert device.commands == [device.candidate, device.previous] and immediate.notices == [DP, DP]
    assert immediate.active.read_bytes() == device.node().read_bytes() == device.previous


@pytest.mark.parametrize("drift", ["force", "owner", "owner-during-force"])
def test_immediate_echo_rechecks_ownership_and_force_before_detection(immediate, monkeypatch, drift):
    device = immediate.device
    read = system._read_file

    def change_after_property(path, limit):
        data = read(path, limit)
        if drift == "owner-during-force":
            if path == immediate.force and device.commands == [device.candidate]:
                device.node().write_bytes(device.previous)
        elif path == immediate.active and data == device.candidate:
            if drift == "force":
                immediate.force.write_bytes(b"on\n")
            else:
                device.node().write_bytes(device.previous)
        return data

    monkeypatch.setattr(system, "_read_file", change_after_property)
    if drift == "force":
        with pytest.raises(ValueError, match="forced"):
            device.apply(activate=True)
        assert immediate.force.read_bytes() == b"on\n"
        assert device.commands == [device.candidate, b"reset"]
        assert immediate.active.read_bytes() == device.original and not device.node().read_bytes()
    else:
        with pytest.raises(system.OverrideRollbackError, match=DP):
            device.apply(activate=True)
        assert device.commands == [device.candidate] and device.node().read_bytes() == device.previous
    assert not immediate.notices


@pytest.mark.parametrize("drift", ["property", "owner"])
def test_immediate_echo_cannot_mask_a_post_detect_change(immediate, monkeypatch, drift):
    device = immediate.device
    detect = system._Endpoint.detect

    def changed(target, expected):
        detect(target, expected)
        (immediate.active if drift == "property" else device.node()).write_bytes(device.previous)

    monkeypatch.setattr(system._Endpoint, "detect", changed)
    with (
        pytest.raises((ValueError, OSError)),
        system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options),
    ):
        pytest.fail("A changed display or override cannot be offered for confirmation")
    assert immediate.notices == [DP]
    if drift == "owner":
        assert device.commands == [device.candidate] and device.node().read_bytes() == device.previous
    else:
        assert device.commands == [device.candidate, b"reset"]
        assert immediate.active.read_bytes() == device.original and not device.node().read_bytes()


def test_activation_waits_for_delayed_property(live, monkeypatch):
    device = live.device
    live.actions.append("ignore")
    monkeypatch.setattr(system, "_REPROBE_TIMEOUT", 1.0)

    def update(_delay):
        live.active.write_bytes(device.candidate)

    monkeypatch.setattr(system.time, "sleep", update)
    assert device.apply(activate=True).applied == device.candidate
    assert live.active.read_bytes() == device.candidate and live.notices == [DP]


@pytest.mark.parametrize(("action", "message"), [("ignore", "inactive"), ("denied", "kernel"), ("short", "Short")])
def test_no_prompt_without_live_adoption(live, action, message):
    device = live.device
    live.actions.append(action)
    with (
        pytest.raises(OSError, match=message),
        system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options),
    ):
        pytest.fail("Unverified activation must never reach the confirmation prompt")
    assert device.commands == [device.candidate, b"reset"]
    assert live.notices == [DP] and live.active.read_bytes() == device.original
    assert not device.node().read_bytes()


@pytest.mark.parametrize("prior", ["none", "active"])
def test_interrupt_between_override_send_and_probe(live, monkeypatch, prior):
    device = live.device
    initial = device.original
    if prior == "active":
        initial = device.previous
        device.node().write_bytes(initial)
        live.active.write_bytes(initial)

    def interrupt(_endpoint, expected):
        raise KeyboardInterrupt

    monkeypatch.setattr(system._Endpoint, "detect", interrupt)
    with pytest.raises(KeyboardInterrupt):
        device.apply(activate=True)
    assert live.active.read_bytes() == initial
    assert device.node().read_bytes() == (initial if prior == "active" else b"")
    assert not live.notices


def test_interrupted_reprobe_restores_prior_active_property(live):
    device = live.device
    live.actions.append("interrupt")
    with pytest.raises(KeyboardInterrupt):
        device.apply(activate=True)
    assert live.notices == [DP, DP] and live.active.read_bytes() == device.original
    assert not device.node().read_bytes()


@pytest.mark.parametrize("prior", ["none", "active", "staged"])
def test_failed_undo_readback_retains_retryable_snapshot(live, prior):
    device = live.device
    previous = b"" if prior == "none" else device.previous
    initial = device.previous if prior == "active" else device.original
    live.active.write_bytes(initial)
    device.node().write_bytes(previous)
    live.actions.extend(["adopt", "ignore"])
    with (
        pytest.raises(system.OverrideRollbackError, match="inactive") as error,
        system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options),
    ):
        assert live.active.read_bytes() == device.candidate
    [(name, path)] = list_backups(str(device.backup))
    assert error.value.rollback_failed and name == DP and str(path) in str(error.value)
    assert device.node().read_bytes() == previous
    assert live.active.read_bytes() == device.candidate
    system.restore_override(system.load_override_snapshot(path), confirm=True, **device.options)
    assert device.node().read_bytes() == previous
    assert live.active.read_bytes() == initial


def test_keep_requires_active_readback_and_undo_after_output_failure(live):
    device = live.device
    with (
        pytest.raises(OSError, match="inactive"),
        system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options) as (_, keep),
    ):
        keep()
        live.active.write_bytes(device.original)
    assert live.notices == [DP] and not device.node().read_bytes()
    with (
        pytest.raises(BrokenPipeError),
        system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options) as (_, keep),
    ):
        keep()
        raise BrokenPipeError
    assert live.notices == [DP, DP, DP] and not device.node().read_bytes()
    assert live.active.read_bytes() == device.original


def test_active_trial_cannot_begin_on_stale_readback(live):
    device = live.device
    snapshot = device.apply(activate=True)
    live.active.write_bytes(device.original)
    with pytest.raises(OSError, match="inactive"), system.direct_trial(snapshot, **device.options):
        pytest.fail("Cannot present an inactive staged override for confirmation")
    assert not device.node().read_bytes()
    assert live.notices == [DP]


def test_successful_active_keep_does_not_trigger_a_second_detect(live):
    device = live.device
    with system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options) as (snapshot, keep):
        assert snapshot.activate
        keep()
    assert live.notices == [DP]
    assert live.active.read_bytes() == device.node().read_bytes() == device.candidate


def test_force_change_during_trial_retains_undo_path_without_clearing_force(live):
    device = live.device
    with (
        pytest.raises(system.OverrideRollbackError, match="forced"),
        system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options) as (snapshot, _),
    ):
        live.force.write_bytes(b"on\n")
    assert live.force.read_bytes() == b"on\n"
    assert live.notices == [DP] and not device.node().read_bytes()
    assert live.active.read_bytes() == device.candidate
    live.force.write_bytes(b"unspecified\n")
    system.restore_override(snapshot, confirm=True, **device.options)
    assert live.active.read_bytes() == device.original and live.notices == [DP, DP]


def test_batch_reprobes_only_after_all_targets_have_passed_preflight(live):
    device = live.device
    second = device.node(HDMI).with_name("force")
    second.write_bytes(b"off\n")
    errors = system.write_edid_to_connectors(
        [DP, HDMI], device.candidate, confirm=True, activate=True, **device.options
    )
    assert all(value and "forced" in value for value in errors.values())
    assert not live.notices and not device.commands
    second.write_bytes(b"unspecified\n")
    live.actions.extend(["adopt", "ignore"])
    errors = system.write_edid_to_connectors(
        [DP, HDMI], device.candidate, confirm=True, activate=True, **device.options
    )
    assert all(value and "inactive" in value for value in errors.values())
    assert live.notices == [DP, HDMI, DP]
    assert device.commands == [device.candidate, device.candidate, b"reset", b"reset"]
    for name in [DP, HDMI]:
        assert not device.node(name).read_bytes()
        assert (device.drm / name / "edid").read_bytes() == device.original


@pytest.mark.skipif(os.name != "posix", reason="POSIX connector links")
@pytest.mark.parametrize("endpoint", ["status", "force"])
def test_symlinked_reprobe_endpoint_is_never_written(live, endpoint):
    device = live.device
    node: Path = getattr(live, endpoint)
    target = node.with_name("unrelated")
    node.rename(target)
    node.symlink_to(target)
    prior = target.read_bytes()
    with pytest.raises((OSError, ValueError)):
        device.apply(activate=True)
    assert target.read_bytes() == prior
    assert not device.commands and not live.notices


@pytest.mark.parametrize("activate", [None, 1, "yes"])
def test_invalid_activation_arguments_do_not_write(live, activate):
    with pytest.raises(ValueError, match="activate"):
        live.device.apply(activate=activate)
    assert not live.device.commands and not live.notices


def test_staging_trial_cannot_keep_inactive_bytes(live):
    device = live.device
    with (
        pytest.raises(OSError, match="inactive"),
        system.write_trial(DP, device.candidate, confirm=True, **device.options) as (snapshot, keep),
    ):
        assert not snapshot.activate
        assert live.active.read_bytes() == device.original
        keep()
    assert not live.notices and not device.node().read_bytes()
    staged = device.apply()
    with pytest.raises(OSError, match="inactive"), system.direct_trial(staged, **device.options) as keep:
        keep()
    assert not live.notices and not device.node().read_bytes()


def test_staging_trial_adopted_during_prompt_still_restores_active_property(live):
    device = live.device
    with system.write_trial(DP, device.candidate, confirm=True, **device.options):
        live.active.write_bytes(device.candidate)
    assert live.notices == [DP]
    assert live.active.read_bytes() == device.original and not device.node().read_bytes()


def test_failed_staging_trial_allows_explicit_restore_of_active_property(live):
    device = live.device
    saved = device.apply()
    live.active.write_bytes(device.candidate)
    live.actions.append("ignore")
    with pytest.raises(system.OverrideRollbackError), system.direct_trial(saved, **device.options):
        pass
    assert not device.node().read_bytes() and live.active.read_bytes() == device.candidate
    system.restore_override(
        system.load_override_snapshot(saved.backup_path), confirm=True, activate=True, **device.options
    )
    assert live.notices == [DP, DP] and live.active.read_bytes() == device.original


@pytest.mark.parametrize("path", ["trial", "existing", "group"])
def test_undo_rechecks_ownership_after_a_transient_read_error(live, monkeypatch, path):
    device = live.device
    if path == "existing":
        trial = system.direct_trial(device.apply(activate=True), **device.options)
    elif path == "group":
        edits = [system.DisplayEdit(name, device.original, device.candidate) for name in (HDMI, DP)]
        trial = system.write_group_trial(edits, confirm=True, **device.options)
    else:
        trial = system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options)
    read = system._Endpoint.read
    failed = False

    def transient(target):
        nonlocal failed
        if target.connector == DP and not failed:
            failed = True
            raise OSError("transient override read error")
        return read(target)

    with pytest.raises(system.OverrideRollbackError, match="newer override") as caught, trial:
        device.node().write_bytes(device.previous)
        monkeypatch.setattr(system._Endpoint, "read", transient)
    assert failed and device.node().read_bytes() == device.previous
    assert device.commands.count(b"reset") == (1 if path == "group" else 0)
    assert not device.node(HDMI).read_bytes() and (device.drm / HDMI / "edid").read_bytes() == device.original
    saved = next(s for s in caught.value.snapshots if s.connector == DP)
    assert system.load_override_snapshot(saved.backup_path) == saved


@pytest.mark.parametrize("temporary", [True, False])
def test_undo_needs_ownership_after_completed_write(live, monkeypatch, temporary):
    device = live.device
    read = system._Endpoint.read
    attempts = 0

    def unreliable(target):
        nonlocal attempts
        attempts += 1
        if attempts == 1 or not temporary:
            raise OSError("override status unavailable")
        return read(target)

    def cancel():
        with system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options):
            monkeypatch.setattr(system._Endpoint, "read", unreliable)

    if temporary:
        cancel()
    else:
        with pytest.raises(system.OverrideRollbackError, match="override status unavailable") as caught:
            cancel()
        assert device.commands == [device.candidate]
        assert device.node().read_bytes() == live.active.read_bytes() == device.candidate
        saved, = caught.value.snapshots
        monkeypatch.setattr(system._Endpoint, "read", read)
        system.restore_override(system.load_override_snapshot(saved.backup_path), confirm=True, **device.options)
    assert device.commands == [device.candidate, b"reset"]
    assert not device.node().read_bytes() and live.active.read_bytes() == device.original


@pytest.mark.parametrize("after_reset", [False, True])
def test_interrupted_write_must_not_overwrite_a_new_owner(live, monkeypatch, after_reset):
    device = live.device
    options = {}
    if after_reset:
        device.node().write_bytes(device.previous)
        live.active.write_bytes(device.previous)
        options.update(expected_override=device.previous, expected_baseline=device.original)
    # The other writer can stage bytes without activating them.
    foreign = device.original if after_reset else device.previous
    read = system._Endpoint.read
    observed = False

    def unreliable(target):
        nonlocal observed
        if not device.commands:
            return read(target)
        if not observed:
            observed = True
            if after_reset:
                assert read(target) is None
                device.node().write_bytes(foreign)
                return None
            device.node().write_bytes(foreign)
            return read(target)
        raise OSError("fresh override reads unavailable")

    monkeypatch.setattr(system._Endpoint, "read", unreliable)
    with pytest.raises(system.OverrideRollbackError, match="newer override") as caught:
        device.apply(activate=True, **options)
    assert device.commands == [b"reset" if after_reset else device.candidate]
    assert device.node().read_bytes() == foreign
    saved, = caught.value.snapshots
    assert system.load_override_snapshot(saved.backup_path) == saved


def test_interrupted_command_with_no_readable_state_preserves_backup(live, monkeypatch):
    device = live.device
    read = system._Endpoint.read
    os_read = os.read

    def unavailable(target):
        if device.commands:
            raise OSError("fresh override reads unavailable")
        return read(target)

    def fail_locked(fd, size):
        if os.path.samestat(os.fstat(fd), device.node().stat()):
            raise OSError("locked override unreadable")
        return os_read(fd, size)

    monkeypatch.setattr(system._Endpoint, "read", unavailable)
    monkeypatch.setattr(os, "read", fail_locked)
    with pytest.raises(system.OverrideRollbackError, match="locked override unreadable") as caught:
        device.apply(activate=True)
    assert device.commands == [device.candidate]
    saved, = caught.value.snapshots
    assert system.load_override_snapshot(saved.backup_path) == saved


def test_status_cannot_match_properties_from_different_instants(live, monkeypatch):
    device = live.device
    read = system._read_file

    def change(path, limit):
        if path == device.node():
            # Neither the initial pair nor the new one describes an active override.
            live.active.write_bytes(device.candidate)
            device.node().write_bytes(device.original)
        return read(path, limit)

    monkeypatch.setattr(system, "_read_file", change)
    with pytest.raises(ValueError, match="changed"):
        system.override_status(DP, **device.options)
    assert live.active.read_bytes() != device.node().read_bytes() == device.original


@pytest.mark.parametrize("keep", [True, False], ids=["after_keep", "during_undo"])
def test_trial_preserves_an_override_staged_during_the_final_property_read(live, monkeypatch, keep):
    device = live.device
    device.node().write_bytes(device.original)
    read = system._read_file

    def compete(path, limit):
        if path == live.active and device.node().read_bytes() == device.candidate:
            device.node().write_bytes(device.previous)
        return read(path, limit)

    with (
        pytest.raises(system.OverrideRollbackError, match=DP) as caught,
        system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options) as (saved, retain),
    ):
        if keep:
            retain()
        monkeypatch.setattr(system, "_read_file", compete)
    assert device.commands == [device.candidate] and device.node().read_bytes() == device.previous
    assert live.active.read_bytes() == device.candidate
    assert str(saved.backup_path) in str(caught.value) and system.load_override_snapshot(saved.backup_path) == saved


@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("drift", ["disconnect", "edid", "slot"])
def test_unconfirmed_matching_trial_verifies_every_target_without_rewriting(live, group, drift):
    device = live.device
    names = [HDMI, DP] if group else [DP]
    for name in names:
        device.node(name).write_bytes(device.original)
    if group:
        edits = [system.DisplayEdit(name, device.original, device.original) for name in names]
        trial = system.write_group_trial(edits, confirm=True, **device.options)
    else:
        trial = system.write_trial(DP, device.original, confirm=True, activate=True, **device.options)
    with pytest.raises(system.OverrideRollbackError, match=DP) as caught, trial:
        if drift == "disconnect":
            live.status.write_bytes(b"disconnected\n")
        elif drift == "edid":
            live.active.write_bytes(device.previous)
        else:
            device.node().write_bytes(device.previous)
    assert not device.commands and live.notices == names
    assert device.node().read_bytes() == (device.previous if drift == "slot" else device.original)
    saved = caught.value.snapshots[-1]
    assert saved.connector == DP and str(saved.backup_path) in str(caught.value)
    assert system.load_override_snapshot(saved.backup_path) == saved


@pytest.mark.parametrize("unchanged", [False, True])
def test_group_undo_rechecks_all_members_after_the_last_reprobe(live, monkeypatch, unchanged):
    device = live.device
    active = device.drm / HDMI / "edid"
    if unchanged:
        device.node(HDMI).write_bytes(device.original)
    edits = [
        system.DisplayEdit(DP, device.original, device.candidate),
        system.DisplayEdit(HDMI, device.original, device.original if unchanged else device.candidate),
    ]
    detect = system._Endpoint.detect

    def shared_gpu(target, expected):
        detect(target, expected)
        if target.connector == DP:
            assert active.read_bytes() == device.original
            active.write_bytes(device.previous)

    with (
        pytest.raises(system.OverrideRollbackError, match=HDMI) as caught,
        system.write_group_trial(edits, confirm=True, **device.options) as (snapshots, _),
    ):
        monkeypatch.setattr(system._Endpoint, "detect", shared_gpu)
    assert live.active.read_bytes() == device.original and active.read_bytes() == device.previous
    assert device.node(HDMI).read_bytes() == (device.original if unchanged else b"")
    saved = snapshots[1]
    assert str(saved.backup_path) in str(caught.value) and system.load_override_snapshot(saved.backup_path) == saved


def _empty_after_clear(live, monkeypatch, on_empty=None, **apply_options):
    """Model a reset clearing both debugfs and the DRM property before detect."""
    device = live.device
    snapshot = device.apply(activate=True, **apply_options)
    read = system._read_file
    seen = False

    def reset(fd, data):
        assert data == b"reset"
        device.program(fd, data)
        live.active.write_bytes(b"")

    def observe(path, limit):
        nonlocal seen
        result = read(path, limit)
        if path == live.active and not result and not seen:
            seen = True
            if on_empty:
                on_empty()
        return result

    monkeypatch.setattr(system, "_write_once", reset)
    monkeypatch.setattr(system, "_read_file", observe)
    return snapshot


@pytest.mark.parametrize("ready", ["reread", "detect", "poll"])
def test_reset_waits_for_the_exact_native_property_without_rewriting(live, monkeypatch, ready):
    device = live.device

    def publish():
        live.active.write_bytes(device.original)

    snapshot = _empty_after_clear(live, monkeypatch, publish if ready == "reread" else None)
    if ready == "poll":
        live.actions.append("ignore")
        monkeypatch.setattr(system, "_REPROBE_TIMEOUT", 1.0)
        monkeypatch.setattr(system.time, "sleep", lambda _delay: publish())
    system.restore_override(snapshot, confirm=True, activate=True, **device.options)
    assert live.active.read_bytes() == device.original and not device.node().read_bytes()
    assert device.commands == [device.candidate, b"reset"]
    assert live.notices == ([DP] if ready == "reread" else [DP, DP])


@pytest.mark.parametrize("change", ["display", "malformed", "disconnect", "override", "force"])
def test_empty_reset_rechecks_display_and_ownership_before_detect(live, monkeypatch, change):
    device = live.device
    path, value = {
        "display": (live.active, device.previous),
        "malformed": (live.active, b"short"),
        "disconnect": (live.status, b"disconnected\n"),
        "override": (device.node(), device.previous),
        "force": (live.force, b"on\n"),
    }[change]
    snapshot = _empty_after_clear(live, monkeypatch, lambda: path.write_bytes(value))
    with pytest.raises((ValueError, OSError)):
        system.restore_override(snapshot, confirm=True, activate=True, **device.options)
    assert path.read_bytes() == value and live.notices == [DP]
    assert device.commands == [device.candidate, b"reset"] and snapshot.backup_path.is_file()


@pytest.mark.parametrize("change", ["timeout", "display", "disconnect", "override"])
def test_empty_reset_never_claims_an_unverified_restoration(live, monkeypatch, change):
    device = live.device
    snapshot = _empty_after_clear(live, monkeypatch)
    live.actions.append("ignore")

    def update(_delay):
        if change == "display":
            live.active.write_bytes(device.previous)
        elif change == "disconnect":
            live.status.write_bytes(b"disconnected\n")
        else:
            live.active.write_bytes(device.original)
            device.node().write_bytes(device.previous)

    if change != "timeout":
        monkeypatch.setattr(system, "_REPROBE_TIMEOUT", 1.0)
        monkeypatch.setattr(system.time, "sleep", update)
    with pytest.raises((ValueError, OSError)):
        system.restore_override(snapshot, confirm=True, activate=True, **device.options)
    assert live.notices == [DP, DP] and device.commands == [device.candidate, b"reset"]
    assert device.node().read_bytes() == (device.previous if change == "override" else b"")
    if change == "display":
        assert live.active.read_bytes() == device.previous
    elif change == "disconnect":
        assert live.status.read_bytes() == b"disconnected\n"
    elif change == "timeout":
        with pytest.raises(system._EmptyEdid, match="empty"):
            system.read_edid_from_drm(DP, drm_base=str(device.drm))
        assert not live.active.read_bytes()


@pytest.mark.parametrize("previous", ["staged", "masked"])
@pytest.mark.parametrize("undo", ["manual", "unconfirmed"])
def test_empty_reset_preserves_timeout_and_cannot_replay_previous_override(live, monkeypatch, previous, undo):
    device = live.device
    device.node().write_bytes(device.previous)
    options = {}
    if previous == "masked":
        live.active.write_bytes(device.previous)
        options.update(expected_override=device.previous, expected_baseline=device.original)
    snapshot = _empty_after_clear(live, monkeypatch, **options)
    assert snapshot.previous == device.previous
    assert snapshot.original == (device.previous if previous == "masked" else device.original)
    assert snapshot.baseline == (device.original if previous == "masked" else None)
    commands = [*device.commands, b"reset"]
    notices = [*live.notices, DP]
    live.actions.append("ignore")
    if undo == "manual":
        with pytest.raises(OSError) as error:
            system.restore_override(snapshot, confirm=True, **device.options)
    else:
        with (
            pytest.raises(system.OverrideRollbackError) as error,
            system.direct_trial(snapshot, **device.options),
        ):
            assert live.active.read_bytes() == device.candidate
        assert error.value.snapshots == (snapshot,) and str(snapshot.backup_path) in str(error.value)
    message = str(error.value)
    assert DP in message and "EDID did not return" in message and "backup" in message.lower()
    assert not live.active.read_bytes() and not device.node().read_bytes()
    saved = system.load_override_snapshot(snapshot.backup_path)
    assert saved == snapshot

    # A late native property does not give the caller ownership of the empty slot.
    for edid in (b"", device.original):
        live.active.write_bytes(edid)
        with pytest.raises(ValueError, match="ownership"):
            system.restore_override(saved, confirm=True, **device.options)
        assert live.active.read_bytes() == edid and not device.node().read_bytes()
        assert device.commands == commands and live.notices == notices
    assert system.load_override_snapshot(snapshot.backup_path) == snapshot


def test_empty_edid_does_not_authorize_an_initial_write(live):
    device = live.device
    live.active.write_bytes(b"")
    with pytest.raises(system._EmptyEdid, match="empty"):
        device.apply(activate=True)
    live.active.write_bytes(b"short")
    with pytest.raises(ValueError, match="multiple of 128") as error:
        device.apply(activate=True)
    assert not isinstance(error.value, system._EmptyEdid)
    assert not device.commands and not live.notices
