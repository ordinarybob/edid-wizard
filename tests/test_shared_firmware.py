"""A successful image build must not discard another display's working EDID."""

from __future__ import annotations

import gzip
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import _initramfs_backends as images
from edid_wizard import persist
from edid_wizard._bootloader_backends import BootTarget
from edid_wizard._errors import BootloaderInvocationError, InitramfsRegenerateError
from edid_wizard.persist import _kernel, firmware
from tests.persist_lab import Image, Lab, Loader, clean_kernel
from tests.test_boot_transactions import DP, FILE, HDMI, PREFIX, _archive, _backend, _firmware_record

OTHER = "/lib/firmware/edid/card0-HDMI-A-1.bin"
PAYLOAD = b"A" * 128
SIBLING = b"B" * 128


@pytest.mark.parametrize("kind", ["dracut", "initramfs-tools", "mkinitcpio", "mkinitcpio-main", "booster"])
def test_peer_registration_rollback_joins_image_transaction(tmp_path: Path, kind: str) -> None:
    hooks = tmp_path / "hooks"
    if kind != "mkinitcpio-main":
        hooks.mkdir()
    main = tmp_path / "mkinitcpio.conf"
    booster = tmp_path / "booster.yaml"
    if kind == "dracut":
        builder = images.DracutBackend(conf_d=str(hooks))
    elif kind == "initramfs-tools":
        builder = images.UpdateInitramfsBackend(hooks_dir=str(hooks))
    elif kind.startswith("mkinitcpio"):
        builder = images.MkinitcpioBackend(conf_d=str(hooks), conf_path=str(main))
    else:
        builder = images.BoosterBackend(config_path=str(booster))
    builder.register_firmware_file(OTHER)
    assert builder.is_firmware_file_registered(OTHER)
    path, = _contents(tmp_path)
    old = path.read_bytes(), path.stat().st_mode
    with pytest.raises(InitramfsRegenerateError, match="active image transaction"):
        images.remember_firmware_registrations(builder, (OTHER,))
    builder._images = (tmp_path / "initrd",)
    with pytest.raises(InitramfsRegenerateError, match="lost peer"), builder.transaction(FILE):
        images.remember_firmware_registrations(builder, (OTHER,))
        path.unlink()
        assert not builder.is_firmware_file_registered(OTHER)
        raise InitramfsRegenerateError("lost peer")
    assert builder.is_firmware_file_registered(OTHER)
    assert (path.read_bytes(), path.stat().st_mode) == old


def _contents(root: Path) -> dict[Path, bytes]:
    return {file: file.read_bytes() for file in root.rglob("*") if file.is_file()}


@pytest.mark.parametrize("peer", [
    "HDMI-A-1:edid/card0-DP-1.bin", "edid/card0-DP-1.bin", "HDMI-A-1:edid/./card0-DP-1.bin",
])
def test_shared_payload_blocks_replacement_and_removal_before_unregister(tmp_path: Path, peer: str) -> None:
    loader, _ = _backend(tmp_path, f"linux /vmlinuz-6\noptions ro {DP},{peer}\n")
    loader.install_recovery_entry(PREFIX)
    payload = tmp_path / "edid" / Path(FILE).name
    payload.parent.mkdir()
    payload.write_bytes(PAYLOAD)
    image = Image()
    image.register_firmware_file(str(payload))
    image.regenerate()
    target = firmware.FirmwareTarget(loader, image, DP, str(payload))
    before = _contents(tmp_path)

    with pytest.raises(BootloaderInvocationError, match="Another active EDID mapping"):
        loader.preflight(DP)
    with (
        patch.object(image, "unregister_firmware_file") as unregister,
        patch.object(firmware, "remove_file") as delete,
        pytest.raises(BootloaderInvocationError, match="Another active EDID mapping"),
        target.transaction(),
    ):
        target.remove()
    unregister.assert_not_called()
    delete.assert_not_called()
    assert image.regenerate_calls == 1 and image.is_firmware_file_registered(str(payload))
    assert _contents(tmp_path) == before


def test_inactive_shared_fallback_does_not_block_removal(tmp_path: Path) -> None:
    tail = "edid/card0-DP-1.bin,edid/fallback.bin"
    loader, entry = _backend(tmp_path, f"linux /vmlinuz-6\noptions ro {DP},{tail}\n")
    loader.install_recovery_entry(PREFIX)
    payload = tmp_path / Path(FILE).name
    payload.write_bytes(PAYLOAD)
    image = Image()
    image.register_firmware_file(str(payload))
    target = firmware.FirmwareTarget(loader, image, DP, str(payload))
    with target.transaction():
        target.remove()
    assert not payload.exists() and not image.is_firmware_file_registered(str(payload))
    assert entry.read_text() == f"linux /vmlinuz-6\noptions ro {PREFIX}{tail}\n"
    assert loader.has_kernel_arg(PREFIX + "edid/fallback.bin")


@pytest.mark.parametrize("remove", [False, True])
@pytest.mark.parametrize(("registration", "peer"), [
    (True, "usr" + OTHER),
    (False, "usr" + OTHER),
    (False, "lib/firmware/updates/6/edid/card0-HDMI-A-1.bin"),
])
@pytest.mark.parametrize("bad_member", [None, b"C" * 128])
@pytest.mark.parametrize("secondary", [False, True], ids=["dracut", "mkinitcpio-fallback"])
def test_shared_firmware_rolls_back_then_retries(
    tmp_path: Path, remove: bool, registration: bool, peer: str, bad_member: bytes | None, secondary: bool,
) -> None:
    mapping = HDMI + ("," + DP.removeprefix(PREFIX) if remove else "")
    loader, _ = _backend(tmp_path, f"linux /vmlinuz-6\ninitrd /initramfs-6.img\noptions ro {mapping}\n")
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    primary = tmp_path / "initramfs-6.img"
    output = tmp_path / "fallback.img" if secondary else primary
    merged = peer.startswith("usr/")
    old = _firmware_record(("usr/" if merged else "") + "lib/firmware/edid/manual.bin", b"unmanaged")
    old += _firmware_record(peer, SIBLING) + _archive(PAYLOAD if remove else None, merged=merged)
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
    expected = ((primary, "6"), (output, "6")) if secondary else ((primary, "6"),)
    assert builder.target_image_releases() == expected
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
        current = _archive(None if remove else PAYLOAD, merged=False)
        if secondary:
            primary.write_bytes(_firmware_record(OTHER.lstrip("/"), SIBLING) + current)
        if stale_request:
            current = _archive(PAYLOAD if remove else None, merged=False)
        sibling = _firmware_record(OTHER.lstrip("/"), bad_member) if bad_member else b""
        output.write_bytes(sibling + current)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    check_search_order = firmware._check_search_order

    def isolated_search(path: Path, releases: tuple[str, ...], image: images.InitramfsBackend) -> None:
        assert path == Path(FILE) and image is builder
        check_search_order(tmp_path / "lib/firmware/edid" / path.name, releases, image)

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


@pytest.mark.parametrize("remove", [False, True])
@pytest.mark.parametrize("damage", ["mapping", "unregistered", "recovery", "registration", "manual"])
def test_rebuild_protects_peer_boot_state(tmp_path: Path, remove: bool, damage: str) -> None:
    peer = "/lib/firmware/edid/manual.bin" if damage == "manual" else OTHER
    argument = HDMI.replace(Path(OTHER).name, Path(peer).name)
    mappings = argument + ("," + DP.removeprefix(PREFIX) if remove else "")
    base = "linux /vmlinuz-6\ninitrd /initramfs-6.img\noptions ro"
    loader, entry = _backend(tmp_path, f"{base} {mappings}\n")
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    output = tmp_path / "initramfs-6.img"
    sibling = _firmware_record(peer.lstrip("/"), SIBLING)
    output.write_bytes(sibling + _archive(PAYLOAD if remove else None, merged=False))
    dracut = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    builder = images.select_image_backend(loader, [dracut])
    loader.install_recovery_entry(PREFIX)
    registered = damage not in {"unregistered", "manual"}
    if registered:
        builder.register_firmware_file(peer)
    if remove:
        builder.register_firmware_file(FILE)
    target = firmware.FirmwareTarget(loader, builder, DP, FILE)
    action = target.remove if remove else target.install
    before = _contents(tmp_path)
    read_bytes = Path.read_bytes
    fail = True

    def read(path: Path) -> bytes:
        return PAYLOAD if path == Path(FILE) else read_bytes(path)

    def regenerate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        # Keep the requested change valid. The only loss is on the other display.
        kept = b"" if fail and damage in {"unregistered", "manual"} else sibling
        output.write_bytes(kept + _archive(None if remove else PAYLOAD, merged=False))
        if fail:
            if damage in {"mapping", "unregistered"}:
                entry.write_text(base + ("" if remove else f" {DP}") + "\n")
            elif damage == "recovery":
                loader._sibling(entry).unlink()
            elif damage == "registration":
                dracut._hook(peer)[0].unlink()
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    error = InitramfsRegenerateError if damage in {"registration", "manual"} else BootloaderInvocationError
    with (
        patch.object(firmware, "_check_search_order"),
        patch.object(images, "_run", side_effect=regenerate),
        patch.object(Path, "read_bytes", read),
        patch.object(firmware, "remove_file"),
        patch.object(persist, "require_firmware_support"),
    ):
        target.preflight(replacing=remove)
        with pytest.raises(error), target.transaction():
            action()
        assert _contents(tmp_path) == before
        assert loader.has_kernel_arg(argument) and loader.has_recovery_entry()
        assert builder.is_firmware_file_registered(peer) is registered

        fail = False
        with target.transaction():
            action()
        assert loader.has_kernel_arg(DP) is (not remove)
        assert loader.has_kernel_arg(argument) and builder.is_firmware_file_registered(peer) is registered
        assert loader.has_recovery_entry() is (not remove or damage != "manual")


def test_replacement_restores_an_unchanged_registration_lost_during_rebuild(tmp_path: Path) -> None:
    loader, _ = _backend(tmp_path, f"linux /vmlinuz-6\ninitrd /initramfs-6.img\noptions ro {DP}\n")
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    output = tmp_path / "initramfs-6.img"
    output.write_bytes(_archive(PAYLOAD))
    dracut = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    builder = images.select_image_backend(loader, [dracut])
    loader.install_recovery_entry(PREFIX)
    builder.register_firmware_file(FILE)
    target = firmware.FirmwareTarget(loader, builder, DP, FILE)
    before = _contents(tmp_path)

    def regenerate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        dracut._hook(FILE)[0].unlink()
        output.write_bytes(_archive(None))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with (
        patch.object(images, "_run", side_effect=regenerate),
        pytest.raises(InitramfsRegenerateError, match="registration"),
        target.transaction(),
    ):
        target.install()
    assert _contents(tmp_path) == before and builder.is_firmware_file_registered(FILE)


@pytest.mark.parametrize("dependency", ["registration", "mapping", "neither"])
def test_rebuild_checks_peers_without_a_loader_inventory(tmp_path: Path, dependency: str) -> None:
    kernel = tmp_path / "vmlinuz-6"
    kernel.write_bytes(b"test kernel")
    output = tmp_path / "initramfs-6.img"
    output.write_bytes(_firmware_record(OTHER.lstrip("/"), SIBLING) + _archive(PAYLOAD, merged=False))

    class BasicLoader(Loader):
        def boot_targets(self) -> tuple[BootTarget, ...]:
            return (BootTarget(kernel, output, ()),)

    loader = BasicLoader()
    loader.add_kernel_arg(DP)
    if dependency == "mapping":
        loader.add_kernel_arg(HDMI)
    loader.install_recovery_entry(PREFIX)
    dracut = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    builder = images.select_image_backend(loader, [dracut])
    builder.register_firmware_file(FILE)
    if dependency == "registration":
        builder.register_firmware_file(OTHER)
    target = firmware.FirmwareTarget(loader, builder, DP, FILE)
    before = _contents(tmp_path)

    def regenerate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        output.write_bytes(_archive(None, merged=False))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with patch.object(images, "_run", side_effect=regenerate), patch.object(firmware, "remove_file"):
        if dependency == "neither":
            with target.transaction():
                target.remove()
            assert not loader.has_kernel_arg(DP) and not builder.is_firmware_file_registered(FILE)
            assert output.read_bytes() == _archive(None, merged=False)
        else:
            with pytest.raises(InitramfsRegenerateError, match="HDMI-A-1"), target.transaction():
                target.remove()
            assert _contents(tmp_path) == before
            assert loader.has_kernel_arg(DP) and loader.has_recovery_entry()
            assert loader.has_kernel_arg(HDMI) is (dependency == "mapping")


def test_injected_loader_keeps_shared_recovery_on_removal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab = Lab(tmp_path, monkeypatch)
    first = lab.install("firmware")
    peer = lab.install("firmware", connector="card1-DP-2")
    before = lab.loader.args.copy(), lab.image.images.copy()
    regenerate = lab.image.regenerate

    def damage() -> None:
        regenerate()
        lab.loader.recovery = False

    monkeypatch.setattr(lab.image, "regenerate", damage)
    with pytest.raises(BootloaderInvocationError, match="Recovery entry"):
        lab.remove("firmware", expected_installation_id=first.installation_id)
    assert (lab.loader.args, lab.image.images) == before and lab.loader.has_recovery_entry()
    assert first.path.is_file() and peer.path.is_file()


@pytest.mark.parametrize("remove", [False, True])
@pytest.mark.parametrize(("shared", "missing"), [(False, "canonical"), (True, "canonical"), (True, "updates")])
def test_explicit_firmware_root_preserves_each_boot_entry_on_one_image(
    tmp_path: Path, remove: bool, shared: bool, missing: str,
) -> None:
    mapping = HDMI + ("," + DP.removeprefix(PREFIX) if remove else "")
    common = "linux /vmlinuz-6\ninitrd /initramfs-6.img\noptions root=local "
    loader, entry = _backend(tmp_path, f"{common}firmware_class.path=/lib/firmware/ {mapping}\n")
    if shared:
        entry.with_name("normal.conf").write_bytes(f"{common}{mapping}\n".encode())
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    output = tmp_path / "initramfs-6.img"
    canonical = _firmware_record(OTHER.lstrip("/"), PAYLOAD)
    updates = _firmware_record("lib/firmware/updates/6/edid/card0-HDMI-A-1.bin", SIBLING)
    output.write_bytes(canonical + updates + _archive(PAYLOAD if remove else None, merged=False))
    builder = images.select_image_backend(loader, [images.DracutBackend(conf_d=str(tmp_path / "dracut"))])
    loader.install_recovery_entry(PREFIX)
    if remove:
        builder.register_firmware_file(FILE)
    target = firmware.FirmwareTarget(loader, builder, DP, FILE)
    action = target.remove if remove else target.install
    expected = (True, False) if shared else (True,)
    assert tuple(t.canonical_first for t in loader.boot_targets()) == expected
    before = _contents(tmp_path)
    read_bytes = Path.read_bytes

    def read(path: Path) -> bytes:
        return PAYLOAD if path == Path(FILE) else read_bytes(path)

    peer = updates if missing == "canonical" else canonical

    def regenerate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        output.write_bytes(peer + _archive(None if remove else PAYLOAD, merged=False))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with (
        patch.object(firmware, "_check_search_order"),
        patch.object(firmware, "remove_file"),
        patch.object(images, "_run", side_effect=regenerate),
        patch.object(Path, "read_bytes", read),
    ):
        with pytest.raises(InitramfsRegenerateError, match="HDMI-A-1"), target.transaction():
            action()
        assert _contents(tmp_path) == before
        # Only the explicit entry needs the canonical version. A shared image
        # must also retain the payload selected by the normal entry.
        peer = canonical + updates if shared else canonical
        with target.transaction():
            action()
        assert loader.has_kernel_arg(HDMI) and loader.has_recovery_entry()
        assert loader.has_kernel_arg(DP) is (not remove)


@pytest.mark.parametrize("reverse", [False, True])
def test_rebuild_preserves_the_first_effective_peer_per_release(tmp_path: Path, reverse: bool) -> None:
    builder = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    outputs = (tmp_path / "initramfs-6.img", tmp_path / "initramfs-7.img")
    assert builder.bind_images(outputs)
    records = [
        _firmware_record(f"lib/firmware/{prefix}edid/card0-HDMI-A-1.bin", data)
        for prefix, data in (("updates/6/", SIBLING), ("updates/", PAYLOAD), ("7/", b"C" * 128), ("", b"D" * 128))
    ]
    if reverse:
        records.reverse()
    for output in outputs:
        output.write_bytes(b"".join(records) + _archive(PAYLOAD, merged=False))

    def regenerate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        # The effective bytes can move, even when the old image also held a
        # different canonical copy that never won the firmware search.
        data = SIBLING if cmd[-1] == "6" else PAYLOAD
        Path(cmd[-2]).write_bytes(_firmware_record(OTHER.lstrip("/"), data) + _archive(None, merged=False))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with patch.object(images, "_run", side_effect=regenerate), builder.transaction(FILE):
        builder.regenerate()
        assert images.verify_regenerated_firmware(builder, FILE, lambda path: path == OTHER) is False
