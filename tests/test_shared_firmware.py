"""A successful image build must not discard another display's working EDID."""

from __future__ import annotations

import gzip
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import _initramfs_backends as images
from edid_wizard import persist
from edid_wizard._errors import InitramfsRegenerateError
from edid_wizard.persist import _kernel, firmware
from tests.persist_lab import clean_kernel
from tests.test_boot_transactions import DP, FILE, HDMI, PREFIX, _archive, _backend, _record

OTHER = "/lib/firmware/edid/card0-HDMI-A-1.bin"
PAYLOAD = b"A" * 128
SIBLING = b"B" * 128


def _contents(root: Path) -> dict[Path, bytes]:
    return {file: file.read_bytes() for file in root.rglob("*") if file.is_file()}


@pytest.mark.parametrize("remove", [False, True])
@pytest.mark.parametrize("registration", [True, False])
@pytest.mark.parametrize("bad_member", [None, b"C" * 128])
@pytest.mark.parametrize("secondary", [False, True], ids=["dracut", "mkinitcpio-fallback"])
def test_shared_firmware_rolls_back_then_retries(
    tmp_path: Path, remove: bool, registration: bool, bad_member: bytes | None, secondary: bool,
) -> None:
    mapping = HDMI + ("," + DP.removeprefix(PREFIX) if remove else "")
    loader, _ = _backend(tmp_path, f"linux /vmlinuz-6\ninitrd /initramfs-6.img\noptions ro {mapping}\n")
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    primary = tmp_path / "initramfs-6.img"
    output = tmp_path / "fallback.img" if secondary else primary
    old = _record("lib/firmware/edid/manual.bin", b"unmanaged")
    old += _record("usr" + OTHER, SIBLING) + _archive(PAYLOAD if remove else None)
    primary.write_bytes(gzip.compress(old))
    generator: images.InitramfsBackend
    if secondary:
        output.write_bytes(old)
        (tmp_path / "linux.preset").write_text(
            f'PRESETS=("default" "fallback")\nALL_kver="6"\ndefault_image="{primary.as_posix()}"\n'
            f'fallback_image="{output.as_posix()}"\n'
        )
        generator = images.MkinitcpioBackend(
            presets_dir=str(tmp_path), conf_path=str(tmp_path / "conf"), conf_d=str(tmp_path / "conf.d"),
        )
    else:
        generator = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    builder = images.select_image_backend(loader, [generator])
    loader.install_recovery_entry(PREFIX)
    if registration:
        builder.register_firmware_file(OTHER)
    if remove:
        builder.register_firmware_file(FILE)
    target = firmware.FirmwareTarget(loader, builder, DP, FILE)
    action = target.remove if remove else target.install
    kernel_root = clean_kernel(tmp_path / "kernel")
    before = _contents(tmp_path)
    read_bytes = Path.read_bytes
    stale_request = False

    def read(path: Path) -> bytes:
        return PAYLOAD if path == Path(FILE) else read_bytes(path)

    def regenerate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        current = _archive(None if remove else PAYLOAD)
        if secondary:
            primary.write_bytes(_record("usr" + OTHER, SIBLING) + current)
        if stale_request:
            current = _archive(PAYLOAD if remove else None)
        sibling = _record(OTHER.lstrip("/"), bad_member) if bad_member else b""
        output.write_bytes(sibling + current)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    check_search_order = firmware._check_search_order

    def isolated_search(path: Path, releases: tuple[str, ...]) -> None:
        assert path == Path(FILE)
        check_search_order(tmp_path / "lib/firmware/edid" / path.name, releases)

    with (
        patch.object(_kernel, "_ROOT", kernel_root),
        patch.object(firmware, "_check_search_order", isolated_search),
        patch.object(images, "_run", side_effect=regenerate),
        patch.object(Path, "read_bytes", read),
        patch.object(firmware, "remove_file"),
        patch.object(persist, "require_firmware_support"),
    ):
        target.preflight(replacing=remove)
        with pytest.raises(InitramfsRegenerateError, match="HDMI-A-1"), target.transaction():
            action()
        assert _contents(tmp_path) == before
        assert loader.has_kernel_arg(HDMI) and loader.has_recovery_entry()
        bad_member = SIBLING
        if secondary:
            stale_request = True
            with pytest.raises(InitramfsRegenerateError, match="generated image"), target.transaction():
                action()
            assert _contents(tmp_path) == before
            stale_request = False
        with target.transaction():
            action()
        assert loader.has_kernel_arg(DP) is (not remove)
        assert loader.has_kernel_arg(HDMI) and loader.has_recovery_entry()
        assert builder.verify_firmware_file(FILE) is (not remove)
        assert builder.is_firmware_file_registered(OTHER) is registration
