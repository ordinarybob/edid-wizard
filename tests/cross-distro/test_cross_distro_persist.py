"""Opt in with bash scripts/test-cross-distro. No host paths are shared with the guest."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from pathlib import Path

import pytest

from edid_wizard import __version__
from edid_wizard.modifier.goals import cap_refresh
from edid_wizard.parser import parse_edid
from tests.release_build import PROJECT, stage_sources

pytestmark = pytest.mark.cross_distro
HERE = Path(__file__).resolve().parent
FIXTURE = PROJECT / "fixtures/lg-g4-oled.bin"
MATRIX = [
    ("debian12", "update-initramfs"),
    ("ubuntu2404", "update-initramfs"),
    ("fedora44", "dracut"),
    ("archlinux", "mkinitcpio"),
    ("archlinux-booster", "booster"),
    ("alpine323", "unsupported"),
]


def progress(message: str) -> None:
    # Only the verification harness passes this descriptor. A lost progress
    # stream must never prevent cleanup of the disposable container and image.
    if fd := os.environ.get("EDID_WIZARD_PROGRESS_FD"):
        with suppress(OSError, ValueError):
            os.write(int(fd), f"Podman {message}\n".encode())


def checked(*cmd: str, timeout: float = 1200, cleanup: bool = False) -> str:
    if not cleanup and (deadline := os.environ.get("EDID_WIZARD_DISTRO_DEADLINE")):
        timeout = min(timeout, float(deadline) - time.monotonic())
        if timeout <= 0:
            pytest.fail("Distribution probe deadline reached")
    result = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    if result.returncode != 0:
        pytest.fail(f"{cmd} exited with {result.returncode}\n" + (result.stdout + result.stderr)[-6000:])
    return result.stdout.strip()


@pytest.fixture(scope="session")
def context(tmp_path_factory):
    if os.environ.get("EDID_WIZARD_CROSS_DISTRO") != "1":
        pytest.skip("Requires explicit opt-in. Run bash scripts/test-cross-distro on a Podman host.")
    if not shutil.which("podman"):
        pytest.fail("The requested distribution suite requires Podman")
    progress("checking the engine and preparing the wheel")
    checked("podman", "info", timeout=60)
    root = tmp_path_factory.mktemp("edid-distro")
    source = root / "source"
    folder = root / "context"
    stage_sources(source)
    checked(sys.executable, "-m", "build", "--wheel", "--no-isolation", "--outdir", str(folder), str(source))
    wheels = list(folder.glob("*.whl"))
    assert len(wheels) == 1 and wheels[0].name == f"edid_wizard-{__version__}-py3-none-any.whl"
    shutil.copyfile(HERE / "probe.py", folder / "probe.py")
    shutil.copyfile(FIXTURE, folder / "display.bin")
    return folder


def check_result(text: str, builder: str) -> str:
    report = json.loads(text.splitlines()[-1])
    assert report["version"] == __version__ and report["builder"] == builder
    if builder == "unsupported":
        assert report["result"] == "missing-bootloader"
    elif report["result"] == "kernel-refused":
        # Distinguish a disabled kernel from successful image verification.
        assert "lacks CONFIG_DRM_LOAD_EDID_FIRMWARE" in report["reason"]
        print(report["reason"])
    else:
        assert report["result"] == "image-verified-and-removed" and report["release"]
        data = cap_refresh(parse_edid(FIXTURE.read_bytes()), 100).raw
        assert report["sha256"] == hashlib.sha256(data).hexdigest()
    return report["result"]


@pytest.mark.parametrize(("distro", "builder"), MATRIX)
def test_disposable_install_and_removal(context, distro, builder):
    name = "edid-wizard-test-" + uuid.uuid4().hex
    tag = "localhost/" + name
    recipe = HERE / "dockerfiles" / (distro + ".Dockerfile")
    try:
        progress(f"{distro} building")
        checked("podman", "build", "--force-rm", "--layers=false", "--tag", tag, "--file", str(recipe), str(context))
        progress(f"{distro} running {builder}")
        report = checked(
            "podman",
            "run",
            "--rm",
            "--name",
            name,
            "--network=none",
            "--security-opt=no-new-privileges",
            "--env",
            "EDID_WIZARD_DISPOSABLE=1",
            tag,
            "python3",
            "/probe/probe.py",
            "--disposable",
            builder,
            "/probe/display.bin",
        )
        outcome = check_result(report, builder)
    finally:
        progress(f"{distro} cleaning up")
        try:
            checked("podman", "rm", "--force", "--ignore", name, timeout=20, cleanup=True)
        finally:
            checked("podman", "rmi", "--ignore", tag, timeout=40, cleanup=True)
    progress(f"{distro} passed ({outcome})")
