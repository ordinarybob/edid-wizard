"""Driver transport checks use inert connector trees and supplied EDID examples."""

import re
from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard._errors import ConfirmGateError, PersistError
from edid_wizard.modifier import add_extension
from edid_wizard.parser import parse_edid
from edid_wizard.persist import _state
from edid_wizard.validation import validate_candidate, validate_export
from tests import test_delivery_integrity
from tests.persist_lab import DISPLAY, PORT, display_variant
from tests.test_direct_transactions import DP, HDMI

live = test_delivery_integrity.live
delivery = test_delivery_integrity.delivery

LIMIT_ERROR = {"nvidia": "NVIDIA.*2048.*2176", "amdgpu": "AMD.*2048.*2176"}


@pytest.fixture(scope="module")
def sizes():
    document = parse_edid(DISPLAY)
    for _ in range(12):
        document = add_extension(document, "cta")
    limit = document.raw
    larger = add_extension(document, "cta").raw
    assert len(limit) == 2048 and len(larger) == 2176
    return limit, larger


@pytest.fixture
def drivers(monkeypatch):
    """Only substitute card driver links. All other sysfs operations use the existing test device."""
    bound = {"card0": "nvidia", "card1": "nouveau"}
    original = Path.readlink

    def readlink(path):
        if path.name == "driver" and path.parent.name == "device":
            target = bound.get(path.parent.parent.name)
            if isinstance(target, OSError):
                raise target
            if target is None:
                raise FileNotFoundError(path)
            return Path("../../../bus/pci/drivers") / target
        return original(path)

    monkeypatch.setattr(Path, "readlink", readlink)
    return bound


@pytest.fixture(params=["nvidia", "amdgpu"])
def limited_driver(request, drivers):
    drivers["card0"] = request.param
    return request.param


def _check_document_limit(sizes, error):
    limit, larger = sizes
    validate_export(DISPLAY, larger)
    validate_candidate(DISPLAY, larger)
    system.validate_connector_candidate(DP, DISPLAY, limit)
    with pytest.raises(ValueError, match=error):
        system.validate_connector_candidate(DP, DISPLAY, larger)
    # The other card has its own driver binding even with a matching connector suffix.
    system.validate_connector_candidate("card1-DP-1", DISPLAY, larger)


@pytest.mark.parametrize("driver", ["nvidia", "nvidia-drm", "nvidia_drm"])
def test_nvkms_limit_does_not_narrow_document_validation(sizes, drivers, driver):
    drivers["card0"] = driver
    _check_document_limit(sizes, LIMIT_ERROR["nvidia"])


def test_amdgpu_limit_does_not_narrow_document_validation(sizes, drivers):
    drivers["card0"] = "amdgpu"
    _check_document_limit(sizes, LIMIT_ERROR["amdgpu"])


@pytest.mark.parametrize("driver", ["nouveau", "i915", "virtio_gpu"])
def test_distinct_drivers_can_stage_large_edids(live, drivers, sizes, driver):
    drivers["card0"] = driver
    device = live.device
    device.candidate = sizes[1]
    snapshot = device.apply()
    assert device.node().read_bytes() == device.candidate
    system.restore_override(snapshot, confirm=True, **device.options)
    assert not device.node().read_bytes()


@pytest.mark.parametrize("after_reset", [False, True])
def test_driver_lookup_cannot_claim_an_unwritten_prefix(live, drivers, sizes, monkeypatch, after_reset):
    drivers["card0"] = "i915"
    device = live.device
    device.candidate = sizes[1]
    prefix = device.candidate[:7]
    options = {}
    if after_reset:
        device.node().write_bytes(device.previous)
        live.active.write_bytes(device.previous)
        options.update(activate=True, expected_override=device.previous, expected_baseline=device.original)
    readlink = Path.readlink

    def claim(path):
        if (
            path == device.drm / "card0/device/driver" and device.backup.exists()
            and (not after_reset or device.commands == [b"reset"])
        ):
            device.node().write_bytes(prefix)
        return readlink(path)

    monkeypatch.setattr(Path, "readlink", claim)
    if after_reset:
        with pytest.raises(system.OverrideRollbackError, match="newer override") as caught:
            device.apply(**options)
        saved, = caught.value.snapshots
        assert system.load_override_snapshot(saved.backup_path) == saved
    else:
        with pytest.raises(ValueError, match="changed during preparation"):
            device.apply()
    assert device.commands == ([b"reset"] if after_reset else [])
    assert device.node().read_bytes() == prefix and live.active.read_bytes() == device.original


def test_real_short_write_replays_large_prior_over_the_exact_prefix(live, drivers, sizes, monkeypatch):
    drivers["card0"] = "i915"
    device = live.device
    device.node().write_bytes(sizes[1])

    def interrupt(fd, data):
        if data == device.candidate:
            device.program(fd, data[:7])
            raise OSError("short payload")
        device.program(fd, data)

    monkeypatch.setattr(system, "_write_once", interrupt)
    with pytest.raises(OSError, match="short payload"):
        device.apply()
    assert device.commands == [device.candidate[:7], sizes[1]]
    assert device.node().read_bytes() == sizes[1] and not live.notices


def test_driver_lookup_honors_the_supplied_drm_tree(tmp_path, monkeypatch, sizes):
    paths = []

    def readlink(path):
        paths.append(path)
        return Path("../../drivers/nvidia")

    monkeypatch.setattr(Path, "readlink", readlink)
    with pytest.raises(ValueError, match="NVIDIA"):
        system.validate_driver_capacity("card12-HDMI-A-3", sizes[1], drm_base=str(tmp_path))
    assert paths == [tmp_path / "card12/device/driver"]


@pytest.mark.parametrize("reason", [FileNotFoundError(), PermissionError()])
def test_unknown_driver_prevents_only_an_oversized_request(live, drivers, sizes, reason):
    drivers["card0"] = reason
    device = live.device
    device.candidate = sizes[1]
    with pytest.raises(PermissionError if isinstance(reason, PermissionError) else ValueError):
        device.apply()
    assert not device.commands and not device.backup.exists()
    device.candidate = sizes[0]
    snapshot = device.apply(activate=True)
    assert live.active.read_bytes() == device.candidate
    system.restore_override(snapshot, confirm=True, **device.options)


def _check_single_and_batch_refusal(live, sizes, activate, error):
    device = live.device
    device.candidate = sizes[1]
    with pytest.raises(ValueError, match=error):
        device.apply(activate=activate)
    result = system.write_edid_to_connectors(
        [HDMI, DP], device.candidate, confirm=True, activate=activate, **device.options,
    )
    assert list(result) == [HDMI, DP]
    assert all(re.search(error, message) for message in result.values())
    assert not device.commands and not live.notices and not device.backup.exists()


@pytest.mark.parametrize("activate", [False, True])
def test_nvidia_rejected_before_backup_and_before_single_or_batch_writes(live, drivers, sizes, activate):
    _check_single_and_batch_refusal(live, sizes, activate, LIMIT_ERROR["nvidia"])


@pytest.mark.parametrize("activate", [False, True])
def test_amdgpu_rejected_before_backup_and_before_single_or_batch_writes(live, drivers, sizes, activate):
    drivers["card0"] = "amdgpu"
    _check_single_and_batch_refusal(live, sizes, activate, LIMIT_ERROR["amdgpu"])


def test_group_rejects_second_oversized_target_before_first_backup(live, limited_driver, sizes):
    device = live.device
    edits = [system.DisplayEdit(DP, DISPLAY, sizes[0]), system.DisplayEdit(HDMI, DISPLAY, sizes[1])]
    with (
        pytest.raises(ValueError, match=LIMIT_ERROR[limited_driver]),
        system.write_group_trial(edits, confirm=True, **device.options),
    ):
        pytest.fail("Started a group trial")
    assert not device.commands and not live.notices and not device.backup.exists()


def test_unusable_prior_override_can_be_cleared_but_cannot_be_replayed(live, limited_driver, sizes):
    device = live.device
    device.node().write_bytes(sizes[1])
    with pytest.raises(ValueError, match=LIMIT_ERROR[limited_driver]):
        device.apply(activate=True)
    assert not device.commands and not device.backup.exists()
    snapshot = system.reset_override(DP, confirm=True, **device.options)
    assert snapshot.previous == sizes[1]
    with pytest.raises(ValueError, match=LIMIT_ERROR[limited_driver]):
        system.restore_override(snapshot, confirm=True, **device.options)
    assert device.commands == [b"reset"] and not device.node().read_bytes()


def test_driver_limit_is_independent_of_saved_display_baseline(limited_driver, sizes, monkeypatch):
    monkeypatch.setattr(_state, "read_installation", lambda *args: pytest.fail("Tried baseline fallback"))
    with pytest.raises(ValueError, match=LIMIT_ERROR[limited_driver]):
        _state.validate_delivery(DP, DISPLAY, sizes[1])


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
def test_persistence_preview_and_commit_reject_oversize_before_publication(delivery, limited_driver, sizes, method):
    with pytest.raises(ValueError, match=LIMIT_ERROR[limited_driver]):
        persist.preflight_candidate(PORT, sizes[1], method, expected_original=DISPLAY)
    with pytest.raises(ValueError, match=LIMIT_ERROR[limited_driver]):
        delivery.install(method, sizes[1])
    assert not delivery.device.commands and not delivery.roots.record(PORT).exists()
    assert not delivery.loader.args and not delivery.image.registered and not delivery.services.enabled


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
def test_driver_change_prevents_false_proof_and_reapplication(delivery, drivers, limited_driver, sizes, method):
    drivers["card0"] = "nouveau"
    result = delivery.install(method, sizes[1])
    drivers["card0"] = limited_driver
    stale = delivery.status()
    assert not stale["apply_verified"] and not stale["firmware_install_effective"]
    assert stale["persisted_hex"] == sizes[1].hex() and stale["effective_hex"] == DISPLAY.hex()
    assert any(re.search(LIMIT_ERROR[limited_driver], issue) for issue in stale["issues"])
    delivery.edid_path.write_bytes(sizes[1])
    if method != "firmware":
        delivery.node.write_bytes(sizes[1])
        with pytest.raises(ValueError, match=LIMIT_ERROR[limited_driver]):
            delivery.apply(result)
        state = system.override_status(PORT)
        assert not state.active and re.search(LIMIT_ERROR[limited_driver], state.activation_issue)
        assert state.original == state.override == sizes[1]
    status = delivery.status()
    assert not status["apply_verified"]
    assert any(re.search(LIMIT_ERROR[limited_driver], issue) for issue in status["issues"])
    assert not delivery.device.commands
    assert delivery.remove(method)


def test_missing_backup_still_reports_driver_limit_and_allows_removal(delivery, drivers, limited_driver, sizes):
    drivers["card0"] = "nouveau"
    item = delivery.install("systemd", sizes[1])
    assert delivery.apply(item)
    item.backup_path.unlink()
    drivers["card0"] = limited_driver
    status = delivery.status()
    assert status["persisted_hex"] == status["effective_hex"] == sizes[1].hex()
    assert status["backup_verified"] is False and not status["apply_verified"]
    assert any(re.search(LIMIT_ERROR[limited_driver], issue) for issue in status["issues"])
    assert delivery.remove("systemd", expected_installation_id=item.installation_id)
    assert delivery.device.commands == [sizes[1]]


@pytest.mark.parametrize("method", ["systemd", "firmware"])
def test_grace_does_not_replace_a_generation_it_could_not_restore(delivery, drivers, limited_driver, sizes, method):
    drivers["card0"] = "nouveau"
    first = delivery.install(method, sizes[1])
    drivers["card0"] = limited_driver
    with pytest.raises(ValueError, match=LIMIT_ERROR[limited_driver]):
        delivery.install(method, DISPLAY, install_grace=True)
    assert first.path.read_bytes() == sizes[1] and delivery.remove(method)


@pytest.mark.parametrize("method", ["systemd", "udev"])
@pytest.mark.parametrize("active", [False, True], ids=["staged", "active"])
def test_driver_change_blocks_replacement_of_an_unreplayable_override(
    delivery, drivers, limited_driver, sizes, method, active,
):
    limit, larger = sizes
    drivers["card0"] = "nouveau"
    first = delivery.install(method, larger)
    owner = _state.read_installation(PORT)
    delivery.node.write_bytes(larger)
    if active:
        delivery.edid_path.write_bytes(larger)
    drivers["card0"] = limited_driver
    original = delivery.edid_path.read_bytes()
    with pytest.raises(ConfirmGateError, match=LIMIT_ERROR[limited_driver] + ".*clear-override"):
        persist.preflight_candidate(PORT, limit, method, expected_original=original, roots=owner.roots)
    with pytest.raises(ConfirmGateError, match=LIMIT_ERROR[limited_driver] + ".*clear-override"):
        delivery.install(method, limit, expected_original=original)
    assert first.path.read_bytes() == larger and _state.read_installation(PORT) == owner
    assert not delivery.device.commands and delivery.node.read_bytes() == larger
    assert delivery.remove(method)


@pytest.mark.parametrize("method", ["systemd", "firmware"])
def test_grace_will_not_republish_an_unsupported_override_on_a_later_boot(
    delivery, drivers, limited_driver, sizes, method,
):
    drivers["card0"] = "nouveau"
    delivery.install(method, sizes[1])
    trial = delivery.install(method, DISPLAY, install_grace=True)
    assert delivery.reboot(trial) == "record-test-boot"
    drivers["card0"] = limited_driver
    with pytest.raises(PersistError, match="Cannot restore prior installation") as failure:
        delivery.reboot(trial)
    assert re.search(LIMIT_ERROR[limited_driver], str(failure.value.__cause__))
    assert trial.path.read_bytes() == DISPLAY
    assert trial.backup_path.exists() and delivery.remove(method)


@pytest.mark.usefixtures("limited_driver")
def test_driver_limit_can_be_activated_cleared_and_replayed(live, sizes):
    device = live.device
    limit = sizes[0]
    device.candidate = limit
    device.apply(activate=True)
    assert live.active.read_bytes() == device.node().read_bytes() == limit
    saved = system.reset_override(DP, confirm=True, **device.options)
    assert saved.previous == limit and not device.node().read_bytes()
    system.restore_override(system.load_override_snapshot(saved.backup_path), confirm=True, **device.options)
    assert system.override_status(DP, **device.options).active
    assert device.commands == [limit, b"reset", limit]


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
@pytest.mark.usefixtures("limited_driver")
def test_driver_limit_can_be_verified_and_replaced(delivery, sizes, method):
    limit = sizes[0]
    first = delivery.install(method, limit)
    if method == "firmware":
        delivery.edid_path.write_bytes(limit)
        assert delivery.status()["firmware_install_effective"]
    else:
        assert delivery.apply(first)
    status = delivery.status()
    assert status["apply_verified"] and status["persisted_hex"] == status["effective_hex"] == limit.hex()
    replacement_data = display_variant()
    replacement = delivery.install(method, replacement_data, expected_original=limit)
    if method == "firmware":
        delivery.edid_path.write_bytes(replacement_data)
    else:
        assert delivery.apply(replacement)
    assert delivery.status()["apply_verified"]
    assert replacement.path.read_bytes() == delivery.edid_path.read_bytes() == replacement_data
    assert delivery.remove(method)
