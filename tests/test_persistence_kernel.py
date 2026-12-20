"""No kernel, display, bootloader or service changes. All evidence lives under tmp_path."""

import gzip
from dataclasses import replace
from pathlib import Path

import pytest

from edid_wizard import _initramfs_backends as images
from edid_wizard import persist, system
from edid_wizard._bootloader_backends import BootTarget
from edid_wizard._errors import NoSupportedInitramfsError, PersistError
from edid_wizard.persist import cascade
from edid_wizard.persist.apply import apply_installed

from .persist_lab import DISPLAY, PORT, Image, Lab, display_variant

_RUNNING = "6.18.0-lab"
_TARGET = "6.19.2-next+1"
_OPTION = b"CONFIG_DRM_LOAD_EDID_FIRMWARE"
_YES = _OPTION + b"=y\n"
_NO = b"# " + _OPTION + b" is not set\n"


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    return Lab(tmp_path, monkeypatch)


def _write(lab, name, payload):
    path = lab.kernel_root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _without_config(lab):
    (lab.kernel_root / f"boot/config-{_RUNNING}").unlink()


@pytest.mark.parametrize("location", ["boot/config-{}", "lib/modules/{}/build/.config", "usr/lib/modules/{}/config"])
def test_distinct_next_kernel_must_have_its_own_evidence(lab, location):
    lab.image.releases = (_TARGET,)
    _write(lab, "proc/config.gz", gzip.compress(_YES))
    _write(lab, "sys/module/drm/parameters/edid_firmware", b"\n")
    assert persist.firmware_kernel_support(lab.image).supported is None
    with pytest.raises(NoSupportedInitramfsError, match="Cannot verify"):
        persist.require_firmware_support(lab.image)
    config = _write(lab, location.format(_TARGET), _NO)
    assert persist.firmware_kernel_support(lab.image).supported is False
    with pytest.raises(NoSupportedInitramfsError, match="lacks CONFIG"):
        persist.require_firmware_support(lab.image)
    config.write_bytes(_YES)
    assert persist.require_firmware_support(lab.image) == (_TARGET,)


@pytest.mark.parametrize(("contents", "supported"), [
    (_YES, True), (_NO, False), (_OPTION + b"=n", False), (_OPTION + b"=m", None),
    (b"OTHER_" + _YES, None), (b"# " + _YES, None), (_YES + _NO, None),
])
def test_running_kernel_config_requires_exact_build_evidence(lab, contents, supported):
    _without_config(lab)
    _write(lab, "proc/config.gz", gzip.compress(contents))
    assert persist.firmware_kernel_support(lab.image).supported is supported


def test_running_kernel_without_config_uses_drm_parameter(lab):
    _without_config(lab)
    _write(lab, "proc/config.gz", b"not gzip")
    assert persist.firmware_kernel_support(lab.image).supported is None
    _write(lab, "sys/module/drm/parameters/other", b"")
    assert persist.firmware_kernel_support(lab.image).supported is False
    _write(lab, "sys/module/drm/parameters/edid_firmware", b"\n")
    assert persist.require_firmware_support(lab.image) == (_RUNNING,)
    _write(lab, "proc/config.gz", gzip.compress(_NO))
    support = persist.firmware_kernel_support(lab.image)
    assert support.supported is None and "Conflicting" in support.issue


@pytest.mark.parametrize("releases", [(), ("",), ("../boot/config",), (None,), ("6.1", "../6.2"), "6.18"])
def test_ambiguous_or_unresolved_targets_are_never_treated_as_running(lab, releases):
    lab.image.releases = releases
    with pytest.raises(NoSupportedInitramfsError, match="resolve"):
        persist.require_firmware_support(lab.image)


def test_all_boot_targets_checked_before_mutation_and_auto_selection(lab, monkeypatch):
    lab.image.releases = (_RUNNING, _TARGET, _RUNNING)
    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: "integrity")
    monkeypatch.setattr(cascade, "firmware_backends", lambda: (lab.loader, lab.image))
    config = _write(lab, f"boot/config-{_TARGET}", _NO)
    for invoke in (lambda: lab.install("firmware"), lambda: persist.auto_select_method(PORT)):
        with pytest.raises(NoSupportedInitramfsError, match="6.19.2-next"):
            invoke()
        assert not lab.loader.args and not lab.loader.preflights
        assert not lab.image.registered and lab.image.regenerate_calls == 0
        assert not lab.roots.record(PORT).exists() and not lab.roots.journal(PORT).exists()
        assert not Path(lab.roots.firmware).exists()
    config.write_bytes(_YES)
    assert persist.require_firmware_support(lab.image) == (_RUNNING, _TARGET)
    assert persist.auto_select_method(PORT)[:3] == ("firmware", lab.loader, lab.image)
    lab.install("firmware")
    status = lab.status()
    assert status["firmware_kernel_supported"] is True
    assert status["firmware_kernel_releases"] == [_RUNNING, _TARGET]
    assert status["firmware_install_effective"]
    config.write_bytes(_NO)
    status = lab.status()
    assert status["firmware_kernel_supported"] is False
    assert not status["firmware_install_effective"] and not status["apply_verified"]
    assert any(_TARGET in issue for issue in status["issues"])
    assert lab.remove("firmware")


@pytest.mark.parametrize("order", ["default", "mixed", "running", "custom"])
def test_firmware_disk_priority_tracks_each_entry_and_the_running_kernel(lab, monkeypatch, tmp_path, order):
    class Builder(Image, images.DracutBackend):
        # Bind real output/release pairs, keeping the lab's private image storage.
        target_kernel_releases = images.DracutBackend.target_kernel_releases

    root = tmp_path / "lib/firmware"
    lab.roots = replace(lab.roots, firmware=str(root / "edid"))
    live = _write(lab, "sys/module/firmware_class/parameters/path", b"\n")
    _write(lab, f"boot/config-{_TARGET}", _YES)

    def entry(release, first):
        kernel = _write(lab, f"boot/vmlinuz-{release}", b"kernel")
        output = _write(lab, f"boot/initramfs-{release}.img", b"image")
        return BootTarget(kernel, output, (), canonical_first=first)

    canonical = entry(_TARGET, True)
    normal = canonical._replace(canonical_first=False)
    other = entry(_RUNNING, False)
    entries = []
    monkeypatch.setattr(lab.loader, "boot_targets", lambda: tuple(entries), raising=False)
    lab.image = Builder()
    prefix = root / "updates" / (_RUNNING if order == "running" else _TARGET)
    if order == "custom":
        prefix = tmp_path / "custom"
    conflict = prefix / "edid" / f"{PORT}.bin"
    conflict.parent.mkdir(parents=True)
    conflict.write_bytes(DISPLAY)

    def select(*, shadow):
        entries[:] = [normal if shadow and order == "default" else canonical]
        if order == "default":
            entries.append(other)  # This release never selects the conflicting file.
        if shadow and order == "mixed":
            entries.append(normal)
        directory = str(root) + "/"
        if shadow and order in {"running", "custom"}:
            directory = "" if order == "running" else str(prefix)
        live.write_text(directory + "\n")
        images.select_image_backend(lab.loader, [lab.image])

    select(shadow=True)
    with pytest.raises(PersistError, match="takes precedence"):
        lab.install("firmware", display_variant())
    assert not lab.loader.preflights and not lab.image.regenerate_calls

    select(shadow=False)
    trial = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    lab.active = display_variant()
    assert lab.status()["apply_verified"]
    select(shadow=True)
    status = lab.status()
    assert not status["firmware_install_effective"] and any(str(conflict) in issue for issue in status["issues"])

    select(shadow=False)
    unit = lab.roots.grace_files(PORT)[-1]
    options = dict(confirm=True, state_dir=lab.roots.state, expected_installation_id=trial.installation_id)

    def change_at_commit(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", unit.name] and not unit.exists():
            select(shadow=True)
        return result

    lab.services.run.side_effect = change_at_commit
    with pytest.raises(persist.ConfirmGateError, match="takes precedence"):
        persist.confirm_grace(PORT, **options)
    assert unit.exists() and unit.name in lab.services.enabled
    lab.services.run.side_effect = lab.services.dispatch
    select(shadow=False)
    assert persist.confirm_grace(PORT, **options)
    assert conflict.read_bytes() == DISPLAY and lab.image.regenerate_calls == 1


def test_unlisted_fallback_keeps_default_disk_search_for_its_release(tmp_path):
    image = images.DracutBackend(conf_d=str(tmp_path / "hooks"))
    output = tmp_path / "primary"
    target = BootTarget(tmp_path / "kernel", output, (), canonical_first=True)
    image._binding = images._Binding((target,), {output: _TARGET, tmp_path / "fallback": _TARGET}, {})
    assert images.default_search_releases(image, (_TARGET,)) == (_TARGET,)


def test_running_kernel_disabled_cannot_claim_active_next_kernel_firmware(lab):
    lab.image.releases = (_TARGET,)
    _write(lab, f"boot/config-{_TARGET}", _YES)
    _write(lab, f"boot/config-{_RUNNING}", _NO)
    _write(lab, "sys/module/drm/parameters/other", b"")
    lab.install("firmware")
    status = lab.status()
    assert status["firmware_kernel_supported"] is True
    assert status["firmware_running_kernel_supported"] is False
    assert not status["apply_verified"] and status["issues"]
    assert lab.remove("firmware")


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_apply_service_rechecks_active_bytes_before_acknowledging(lab, method):
    result = lab.install(method, display_variant())
    lab.activate = False
    with pytest.raises(PersistError, match="activation"):
        apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    assert len(lab.writes) == len(lab.restores) == 1 and lab.active == DISPLAY
    assert lab.roots.record(PORT).exists() and not lab.roots.journal(PORT).exists()
    assert not lab.status()["apply_verified"]
    lab.activate = True
    assert apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    assert lab.status()["apply_verified"]


def test_missing_second_readback_rolls_back_trial_and_active_bytes(lab, monkeypatch):
    def read(connector):
        if lab.writes:
            raise OSError("active property lost")
        return DISPLAY

    monkeypatch.setattr(persist, "read_edid_from_drm", read)
    with pytest.raises(OSError, match="property lost"):
        lab.install("udev", display_variant(), oneshot=True)
    assert len(lab.writes) == len(lab.restores) == 1 and lab.active == DISPLAY
    assert not lab.roots.record(PORT).exists()
    assert all(not p.exists() for p in lab.roots.trial_files(PORT))


def test_direct_rollback_failure_keeps_recovery_evidence(lab, monkeypatch):
    def fail(*args, **kwargs):
        assert kwargs["activate"] is True and kwargs["expected_original"] == DISPLAY
        raise system.OverrideRollbackError("live restore did not verify")

    monkeypatch.setattr(system, "write_edid_to_drm", fail)
    with pytest.raises(PersistError, match="Rollback incomplete"):
        lab.install("udev", display_variant(), oneshot=True)
    assert "live restore did not verify" in lab.roots.journal(PORT).read_text()
    assert not lab.status()["apply_verified"]
    assert not lab.roots.record(PORT).exists()
