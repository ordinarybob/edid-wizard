"""No kernel, display, bootloader or service changes. All evidence lives under tmp_path."""

import gzip
from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard._errors import NoSupportedInitramfsError, PersistError
from edid_wizard.persist import cascade
from edid_wizard.persist.apply import apply_installed

from .persist_lab import DISPLAY, PORT, Lab, display_variant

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
