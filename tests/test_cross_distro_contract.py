"""The distributor must reject incomplete jobs even on hosts without Podman."""

from __future__ import annotations

import hashlib
import importlib
import json
import subprocess
import sys

import pytest

from edid_wizard import __version__, persist, system
from edid_wizard.modifier.goals import cap_refresh
from edid_wizard.parser import parse_edid

probe = importlib.import_module("tests.cross-distro.probe")
runner = importlib.import_module("tests.cross-distro.test_cross_distro_persist")


def test_real_missing_manager_diagnostic(tmp_path, monkeypatch):
    # Force an empty manager inventory without querying any local system.
    monkeypatch.setattr(persist.cascade, "_BOOTLOADER_BACKEND_CASCADE", ())
    raw = runner.FIXTURE.read_bytes()
    monkeypatch.setattr(system, "read_edid_from_drm", lambda port: raw)
    monkeypatch.setenv("EDID_WIZARD_LOG_FORMAT", "")
    fixture = tmp_path / "display.bin"
    fixture.write_bytes(cap_refresh(parse_edid(raw), 100).raw)
    probe.check_unsupported(*probe.preview(fixture))


@pytest.mark.parametrize(
    "result",
    [
        (None, "", "unrelated warning about dracut"),
        (0, "", "Error: " + probe.MISSING),
        (1, "", "unrelated warning about dracut"),
        (64, "", "Error: " + probe.MISSING),
    ],
)
def test_wrong_or_missing_cli_status_fails(result):
    with pytest.raises(AssertionError):
        probe.check_unsupported(*result)


@pytest.mark.parametrize("name", ["build", "pip", "podman"])
def test_preparation_failure_is_fatal(monkeypatch, name):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 7, "", "broken"))
    with pytest.raises(pytest.fail.Exception, match="exited with 7"):
        runner.checked(name)


def test_probe_requires_deliberate_opt_in(monkeypatch):
    monkeypatch.delenv("EDID_WIZARD_DISPOSABLE", raising=False)
    monkeypatch.setattr(sys, "argv", ["probe", "--disposable", "unsupported", "sample"])
    monkeypatch.setattr(probe, "installed", lambda _: pytest.fail("unexpected probe"))
    with pytest.raises(SystemExit) as exc:
        probe.main()
    assert exc.value.code == 2


def test_check_result_fails_on_empty_or_incorrect_archive_data():
    candidate = cap_refresh(parse_edid(runner.FIXTURE.read_bytes()), 100).raw
    report = {
        "result": "image-verified-and-removed",
        "builder": "mkinitcpio",
        "version": __version__,
        "release": "6.18",
        "sha256": hashlib.sha256(candidate).hexdigest(),
    }
    runner.check_result(json.dumps(report), "mkinitcpio")
    for change in ({"sha256": "f" * 64}, {"builder": "booster"}, {"release": ""}, {"result": "ok"}):
        with pytest.raises(AssertionError):
            runner.check_result(json.dumps(report | change), "mkinitcpio")


def test_matrix_covers_all_generators_with_real_wheel():
    assert set(probe.BUILDERS) | {"unsupported"} == {tool for _, tool in runner.MATRIX}
    for distro, tool in runner.MATRIX:
        dockerfile = (runner.HERE / "dockerfiles" / f"{distro}.Dockerfile").read_text(encoding="utf-8")
        assert "RUN python3 -m pip install --no-index" in dockerfile
        assert "RUN edid-wizard --version" in dockerfile
        assert "sudo" not in dockerfile and "|| true" not in dockerfile
        if tool == "unsupported":
            continue
        assert ("initramfs-tools" if tool == "update-initramfs" else tool) in dockerfile
