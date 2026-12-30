"""Exercise an installed wheel and distribution tools in a disposable guest.

Run as root only in the isolated container or throwaway VM. Registration
uses a unique firmware path and the actual generator's registration hooks.
Boot entries, kernel-install plugin, state, outputs and backups live under
a temporary boot tree. No physical connector, EFI, or service is modified.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from edid_wizard import __version__, cli, persist, system
from edid_wizard._initramfs_backends import select_image_backend
from edid_wizard.modifier.goals import cap_refresh
from edid_wizard.parser import parse_edid
from edid_wizard.persist._paths import Paths

PORT = "card98-HDMI-A-917"
BUILDERS = {
    "update-initramfs": persist.UpdateInitramfsBackend,
    "dracut": persist.DracutBackend,
    "mkinitcpio": persist.MkinitcpioBackend,
    "booster": persist.BoosterBackend,
}
MISSING = "No supported bootloader manager found on this system."


def installed(fixture: Path) -> bytes:
    def run(*args: str) -> str:
        completed = subprocess.run(["edid-wizard", *args], text=True, check=True, capture_output=True, timeout=30)
        return completed.stdout.strip()

    assert run("--version") == __version__
    raw = fixture.read_bytes()
    report = json.loads(run("inspect", str(fixture), "--json"))
    assert report["size"] == len(raw) and report["modes"] and not report["unresolved"]
    return raw


def preview(fixture: Path) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        status = cli.main([
            "persist", PORT, str(fixture), "--method", "firmware",
            "--no-grace", "--allow-untested", "--allow-single-display-unsupervised", "--dry-run",
        ])
    return status, stdout.getvalue(), stderr.getvalue()


def check_unsupported(status: int, stdout: str, stderr: str) -> None:
    assert status == 1 and not stdout and "edid-wizard: " + MISSING in stderr, (status, stdout, stderr)


def kernel_release(requested: str | None) -> str:
    modules = Path("/lib/modules")
    releases = sorted(
        p.name for p in modules.iterdir() if re.fullmatch(r"[0-9][A-Za-z0-9._+~-]*", p.name) and p.is_dir()
    )
    if requested in releases:
        return str(requested)
    if not requested and len(releases) == 1:
        return releases[0]
    raise ValueError(f"Select one installed module tree with --release. Found {releases}")


def targets(root: Path, builder: str, release: str):
    """Create a private BLS tree with a native preset and a version-specific image."""
    kernel = root / f"vmlinuz-{release}"
    for source in (
        Path("/boot") / kernel.name,
        Path("/usr/lib/modules") / release / "vmlinuz",
        Path("/lib/modules") / release / "vmlinuz",
    ):
        if source.is_file() and source.stat().st_size:
            shutil.copyfile(source, kernel)
            break
    else:
        raise FileNotFoundError(f"No installed kernel image for {release} in /boot or its module tree")
    output = (
        root
        / {
            "update-initramfs": f"initrd.img-{release}",
            "dracut": f"initramfs-{release}.img",
            "mkinitcpio": "initramfs-linux.img",
            "booster": f"booster-{release}.img",
        }[builder]
    )
    entries = root / "loader/entries"
    entries.mkdir(parents=True)
    selected = entries / "fixture.conf"
    selected.write_text(
        f"title Test system\nlinux /{kernel.name}\ninitrd /{output.name}\noptions root=LABEL=test quiet\n"
    )
    plugin = root / "kernel/install.d"
    plugin.mkdir(parents=True)
    loader_cls = persist.GrubbyBackend if builder == "dracut" else persist.SystemdBootBackend
    loader = loader_cls(entries_dir=str(entries), kernel_install_dir=str(plugin), selected_entry=selected.name)
    options = {}
    if builder == "mkinitcpio":
        config = root / "mkinitcpio.conf"
        shutil.copyfile("/etc/mkinitcpio.conf", config)
        # A guest has no target host's device tree. Skip hardware-specific autodetection.
        (root / "test.preset").write_text(
            f'ALL_config="{config}"\nALL_kver="{release}"\nPRESETS=("default")\n'
            f'default_image="{output}"\ndefault_options="-S autodetect"\n'
        )
        options = {"conf_path": str(config), "presets_dir": str(root), "conf_d": str(root / "conf.d")}
    if builder == "booster":
        config = root / "booster.yaml"
        config.write_text("universal: true\n")
        options = {"config_path": str(config)}
    actual = BUILDERS[builder]
    assert actual.probe(), f"Missing {builder} tool"
    image = actual(**options)
    assert image.bind_images((output,)) and image.target_kernel_releases() == (release,)
    # Prefer the distribution's existing archive. No writes target /boot.
    stock = Path("/boot") / output.name
    if stock.is_file():
        shutil.copyfile(stock, output)
    elif builder == "update-initramfs":
        subprocess.run(["mkinitramfs", "-o", str(output), release], check=True, timeout=300)
    else:
        image.regenerate()
    candidates = [image if cls is actual else cls() for cls in BUILDERS.values() if cls.probe()]
    assert select_image_backend(loader, candidates) is image
    return loader, image, output, selected


def exercise(root: Path, builder: str, release: str, original: bytes, fixture: Path) -> dict:
    loader, image, output, selected = targets(root, builder, release)
    entry = selected.read_bytes()
    roots = Paths(state=str(root / "state"))
    (firmware,) = roots.primary(PORT, "firmware")
    owner = roots.record(PORT)
    path = str(firmware)
    assert not os.path.lexists(firmware) and not image.is_firmware_file_registered(path)
    assert image.verify_firmware_file(path) is False
    supported = persist.firmware_kernel_support(image)
    arg = persist.get_firmware_kernel_param(PORT)
    with (
        patch.object(persist, "firmware_backends", return_value=(loader, image)),
        patch.object(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=roots)),
    ):
        code, stdout, stderr = preview(fixture)
    assert selected.read_bytes() == entry and not firmware.exists() and not Path(roots.state).exists()
    if supported.supported is False:
        assert code == 1 and not stdout and "lacks CONFIG_DRM_LOAD_EDID_FIRMWARE" in stderr, stderr
        return {"result": "kernel-refused", "reason": supported.issue}
    assert supported.supported is True, supported.issue
    assert code == 0 and arg in stdout and type(image).__name__ in stdout, (code, stdout, stderr)
    options = {"bootloader": loader, "initramfs": image, "grace_state_dir": roots.state, "confirm": True}
    data = fixture.read_bytes()
    before = firmware.parent.is_dir()
    installed = persist.install_firmware_edid(
        PORT,
        data,
        expected_original=original,
        expected_previous_installation_id="",
        **options,
    )
    try:
        assert installed.success and installed.activation == "image_verified" and not installed.apply_verified
        assert installed.path == firmware and firmware.read_bytes() == data
        assert stat.S_IMODE(firmware.stat().st_mode) == 0o644
        assert installed.backup_path and installed.backup_path.is_file()
        assert json.loads(owner.read_bytes())["installation_id"] == installed.installation_id
        assert loader.has_kernel_arg(arg) is True and loader.has_recovery_entry()
        assert image.is_firmware_file_registered(path) and image.verify_firmware_file(path) is True
        assert output.is_file() and output.stat().st_size > len(data)
        digest = hashlib.sha256(firmware.read_bytes()).hexdigest()
    finally:
        removed = persist.remove_firmware_edid(PORT, expected_installation_id=installed.installation_id, **options)
    assert removed and not firmware.exists() and not owner.exists()
    assert selected.read_bytes() == entry and not loader.has_recovery_entry()
    assert not image.is_firmware_file_registered(path) and image.verify_firmware_file(path) is False
    assert not persist.remove_firmware_edid(PORT, **options)
    if not before:
        firmware.parent.rmdir()
    return {"result": "image-verified-and-removed", "sha256": digest, "release": release}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("builder", choices=[*BUILDERS, "unsupported"])
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--release")
    parser.add_argument("--unchanged", action="store_true", help="Exercise the supplied EDID without capping at 100 Hz")
    args = parser.parse_args()
    if not __debug__ or os.environ.get("EDID_WIZARD_DISPOSABLE") != "1":
        parser.error("Require EDID_WIZARD_DISPOSABLE=1 and Python without -O")
    if sys.platform != "linux" or os.geteuid() != 0:
        parser.error("Requires root in a disposable Linux container or guest")
    original = installed(args.fixture)
    with (
        TemporaryDirectory(prefix="edid-probe-") as directory,
        patch.object(system, "read_edid_from_drm", return_value=original),
        patch.object(system, "connector_connected", side_effect=lambda connector: connector == PORT),
        patch.object(persist, "read_edid_from_drm", return_value=original),
        patch.object(persist, "list_drm_connectors", return_value=[PORT]),
        # The synthetic connector starts without a firmware mapping, even if the container host has one.
        patch("edid_wizard.persist._state.running_firmware_override", side_effect=lambda name: name != PORT),
    ):
        root = Path(directory).resolve()
        if not re.fullmatch(r"/[A-Za-z0-9_./+-]+", str(root)):
            raise ValueError("Use a TMPDIR without shell metacharacters")
        fixture = root / "candidate.bin"
        candidate = original if args.unchanged else cap_refresh(parse_edid(original), 100).raw
        assert args.unchanged or candidate != original, "Use --unchanged for EDIDs without modes above 100 Hz"
        fixture.write_bytes(candidate)
        if args.builder == "unsupported":
            check_unsupported(*preview(fixture))
            report = {"result": "missing-bootloader"}
        else:
            report = exercise(root, args.builder, kernel_release(args.release), original, fixture)
    print(json.dumps({"builder": args.builder, "version": __version__, **report}))


if __name__ == "__main__":
    main()
