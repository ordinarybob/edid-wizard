"""Selected kernel and initramfs pairs. All boot paths and build outputs are disposable."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import _bootloader_backends as boot
from edid_wizard import _initramfs_backends as images
from edid_wizard import persist
from edid_wizard._errors import (
    BootloaderInvocationError,
    InitramfsRegenerateError,
    NoSupportedInitramfsError,
    PersistError,
)
from edid_wizard.persist import _kernel
from edid_wizard.persist._paths import Paths
from edid_wizard.persist._state import Installation
from edid_wizard.persist.firmware import FirmwareTarget
from tests.persist_lab import clean_kernel

FILE = "/lib/firmware/edid/card0-DP-1.bin"


@pytest.fixture(autouse=True)
def private_boot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: object, **kwargs: object) -> None:
        pytest.fail("Unexpected external command")

    monkeypatch.setattr("edid_wizard._subprocess.run", blocked)
    monkeypatch.setattr(_kernel, "_ROOT", clean_kernel(tmp_path))
    monkeypatch.setattr(_kernel, "_running_release", lambda: "6.0.1")
    (tmp_path / "boot").mkdir()
    for release, state in (("6.1.1", "y"), ("6.1.2", "n")):
        (tmp_path / "boot" / f"config-{release}").write_text(f"CONFIG_DRM_LOAD_EDID_FIRMWARE={state}\n")
        (tmp_path / f"vmlinuz-{release}").write_bytes(_x86(release))


def _bls(root: Path, text: str, *, grubby: bool = False) -> tuple[boot.BootloaderBackend, Path]:
    directory = root / "loader" / "entries"
    directory.mkdir(parents=True)
    entry = directory / "local.conf"
    entry.write_bytes((text + "options root=UUID=a ro\n").encode())
    cls = boot.GrubbyBackend if grubby else boot.SystemdBootBackend
    return cls(entries_dir=str(directory), kernel_install_dir=str(root / "plugins")), entry


def _dracut(root: Path, loader: boot.BootloaderBackend) -> images.InitramfsBackend:
    return images.select_image_backend(loader, [images.DracutBackend(conf_d=str(root / "dracut"))])


def _x86(release: str) -> bytes:
    header = bytearray(0x800)
    header[0x1F1] = 3
    header[0x202:0x206] = b"HdrS"
    header[0x20E:0x210] = (0x100).to_bytes(2, "little")
    header[0x300:0x300 + len(release)] = release.encode()
    return bytes(header)


def _boot_chain(root: Path, grub: bool) -> boot.BootloaderBackend:
    root.mkdir()
    (root / "vmlinuz-6.1.1").write_bytes(_x86("6.1.1"))
    (root / "intel-ucode.img").write_bytes(b"early")
    (root / "initramfs-6.1.1.img").write_bytes(b"initramfs")
    if not grub:
        return _bls(root, "linux /vmlinuz-6.1.1\ninitrd /intel-ucode.img\ninitrd /initramfs-6.1.1.img\n")[0]
    cfg = root / "grub" / "grub.cfg"
    cfg.parent.mkdir()
    cfg.write_bytes(
        b"### BEGIN /etc/grub.d/10_linux ###\nmenuentry 'Linux' {\n"
        b"  linux /boot/vmlinuz-6.1.1 root=a\n"
        b"  initrd /boot/intel-ucode.img /boot/initramfs-6.1.1.img\n}\n### END /etc/grub.d/10_linux ###\n"
    )
    return boot.UpdateGrubBackend(grub_cfg_path=str(cfg), grub_default_path=str(root / "defaults"))


@pytest.mark.parametrize("grub", [False, True])
@pytest.mark.parametrize("name", ["vmlinuz-6.1.1", "intel-ucode.img"])
def test_every_named_boot_input_must_exist_before_selection(tmp_path: Path, name: str, grub: bool) -> None:
    root = tmp_path / "chain"
    loader = _boot_chain(root, grub)
    path = root / name
    path.unlink()
    assert loader.initrd_paths() == (root / "initramfs-6.1.1.img",)
    with pytest.raises(NoSupportedInitramfsError, match=name):
        _dracut(root, loader)
    path.touch()
    with pytest.raises(NoSupportedInitramfsError, match=name):
        _dracut(root, loader)
    path.unlink()
    path.mkdir()
    with pytest.raises(NoSupportedInitramfsError, match=name):
        _dracut(root, loader)
    assert not (root / "dracut").exists()


@pytest.mark.parametrize("grub", [False, True])
@pytest.mark.parametrize("name", ["vmlinuz-6.1.1", "intel-ucode.img"])
def test_disappearing_boot_input_prevents_commit_and_reuse(tmp_path: Path, name: str, grub: bool) -> None:
    root = tmp_path / "chain"
    loader = _boot_chain(root, grub)
    builder = _dracut(root, loader)
    assert persist.require_firmware_support(builder) == ("6.1.1",)
    with pytest.raises(PersistError, match=name), builder.transaction(FILE):
        builder.register_firmware_file(FILE)
        (root / name).unlink()
    assert not builder.is_firmware_file_registered(FILE)
    assert persist.firmware_kernel_support(builder).supported is None
    with pytest.raises(PersistError, match=name), builder.transaction(FILE):
        pytest.fail("A required boot file disappeared")


@pytest.mark.parametrize("name", ["vmlinuz-6.1.1", "intel-ucode.img"])
def test_changed_boot_input_is_refused_even_with_the_same_kernel_release(tmp_path: Path, name: str) -> None:
    root = tmp_path / "chain"
    loader = _boot_chain(root, grub=False)
    builder = _dracut(root, loader)
    path = root / name
    path.write_bytes(path.read_bytes() + b"new contents")
    with pytest.raises(InitramfsRegenerateError, match="changed"):
        builder.regenerate()
    assert persist.firmware_kernel_support(builder).supported is None


@pytest.mark.skipif(os.name != "posix", reason="Requires Linux symlink semantics")
@pytest.mark.parametrize("name", ["vmlinuz-6.1.1", "intel-ucode.img"])
def test_boot_input_alias_is_checked_and_retargeting_invalidates_plan(tmp_path: Path, name: str) -> None:
    root = tmp_path / "chain"
    loader = _boot_chain(root, grub=True)
    path = root / name
    first, second = root / "one", root / "two"
    path.rename(first)
    second.write_bytes(first.read_bytes())
    path.symlink_to(first.name)
    builder = _dracut(root, loader)
    assert persist.require_firmware_support(builder) == ("6.1.1",)
    path.unlink()
    path.symlink_to(second.name)
    with pytest.raises(InitramfsRegenerateError, match="changed"), builder.transaction(FILE):
        pytest.fail("A boot input alias was redirected to another file")
    path.unlink()
    path.symlink_to("missing")
    with pytest.raises(NoSupportedInitramfsError, match=name):
        _dracut(root, loader)
    path.unlink()
    path.symlink_to("../outside")
    with pytest.raises(BootloaderInvocationError, match="outside boot root"):
        _dracut(root, loader)


@pytest.mark.parametrize("replacement", [b"/vmlinuz-6.1.2", b"/alternate/vmlinuz-6.1.1"])
def test_changed_kernel_same_initrd(tmp_path: Path, replacement: bytes) -> None:
    loader, entry = _bls(tmp_path, "linux /vmlinuz-6.1.1\ninitrd /initramfs-6.1.1.img\n")
    (tmp_path / "alternate").mkdir()
    (tmp_path / "alternate" / "vmlinuz-6.1.1").write_bytes(_x86("6.1.1"))
    (tmp_path / "initramfs-6.1.1.img").write_bytes(b"original")
    builder = _dracut(tmp_path, loader)
    assert persist.require_firmware_support(builder) == ("6.1.1",)
    entry.write_bytes(entry.read_bytes().replace(b"/vmlinuz-6.1.1", replacement))
    status = persist.firmware_kernel_support(builder)
    assert status.supported is None and not status.releases and "changed" in status.issue
    with pytest.raises(InitramfsRegenerateError, match="changed"), builder.transaction(FILE):
        pytest.fail("A different boot kernel was accepted")
    with pytest.raises(InitramfsRegenerateError, match="changed"):
        builder.regenerate()


def test_injected_builder_must_remain_bound_to_the_loader_being_edited(tmp_path: Path) -> None:
    text = "linux /vmlinuz-6.1.1\ninitrd /initramfs-6.1.1.img\n"
    loader, entry = _bls(tmp_path, text)
    other, other_entry = _bls(tmp_path / "other", text)
    image = tmp_path / "initramfs-6.1.1.img"
    image.touch()
    backend = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    record = Installation("card0-DP-1", "firmware", Paths(state=str(tmp_path / "state")), "a" * 64, "b" * 64)
    assert backend.bind_images((image,))
    with pytest.raises(NoSupportedInitramfsError, match="this bootloader"):
        FirmwareTarget.resolve(record, loader, backend)
    builder = images.select_image_backend(loader, [backend])
    with pytest.raises(NoSupportedInitramfsError, match="this bootloader"):
        FirmwareTarget.resolve(record, other, builder)
    assert not record.bootloader and not record.initramfs
    selected = FirmwareTarget.resolve(record, loader, builder)
    assert backend.bind_images((image,))
    with pytest.raises(NoSupportedInitramfsError, match="this bootloader"), selected.transaction():
        pytest.fail("The builder was rebound between resolution and commit")
    assert entry.read_bytes() == other_entry.read_bytes() and not (tmp_path / "dracut").exists()


@pytest.mark.parametrize("kernel", ["vmlinuz-6.1.2", "token/6.1.2/linux", "vmlinuz-linux"])
def test_conflicting_loader_and_builder_releases_fail_before_any_write(tmp_path: Path, kernel: str) -> None:
    loader, entry = _bls(tmp_path, f"linux /{kernel}\ninitrd /initramfs-6.1.1.img\n")
    before = entry.read_bytes()
    (tmp_path / "initramfs-6.1.1.img").write_bytes(b"original")
    (tmp_path / kernel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / kernel).write_bytes(_x86("6.1.2") if kernel == "vmlinuz-linux" else b"kernel")
    with pytest.raises(NoSupportedInitramfsError, match="does not match"):
        _dracut(tmp_path, loader)
    assert entry.read_bytes() == before and not (tmp_path / "dracut").exists()


def test_reject_conflicting_or_unresolved_kernel_evidence(tmp_path: Path) -> None:
    loader, entry = _bls(tmp_path, "linux /vmlinuz-6.1.1\ninitrd /initramfs-6.1.1.img\n")
    (tmp_path / "initramfs-6.1.1.img").write_bytes(b"original")
    (tmp_path / "vmlinuz-6.1.1").write_bytes(_x86("6.1.2"))
    with pytest.raises(NoSupportedInitramfsError, match="Conflicting kernel releases"):
        _dracut(tmp_path, loader)
    entry.write_bytes(entry.read_bytes().replace(b"vmlinuz-6.1.1", b"vmlinuz"))
    (tmp_path / "vmlinuz").write_bytes(b"unknown kernel")
    with pytest.raises(NoSupportedInitramfsError, match="Cannot determine"):
        persist.require_firmware_support(_dracut(tmp_path, loader))


def test_all_entries_are_paired_before_deduplicating_shared_initrd(tmp_path: Path) -> None:
    loader, entry = _bls(tmp_path, "linux /vmlinuz-6.1.1\ninitrd /initramfs-6.1.1.img\n")
    image = tmp_path / "initramfs-6.1.1.img"
    image.write_bytes(b"original")
    other = entry.read_bytes().replace(b"vmlinuz-6.1.1", b"vmlinuz-6.1.2")
    entry.with_name(".backup.conf").write_bytes(other)
    assert _dracut(tmp_path, loader).target_kernel_releases() == ("6.1.1",)
    entry.with_name("other.conf").write_bytes(other)
    assert loader.initrd_paths() == (image,)
    with pytest.raises(NoSupportedInitramfsError, match="does not match"):
        _dracut(tmp_path, loader)


def test_switching_local_default_invalidates_the_same_set_of_images(tmp_path: Path) -> None:
    loader, entry = _bls(tmp_path, "linux /vmlinuz-6.1.1\ninitrd /initramfs-6.1.1.img\n")
    second = entry.with_name("other.conf")
    second.write_bytes(entry.read_bytes().replace(b"6.1.1", b"6.1.2"))
    for release in ("6.1.1", "6.1.2"):
        (tmp_path / f"initramfs-{release}.img").touch()
    with patch.object(loader, "_default_entry", side_effect=[entry, second]):
        builder = _dracut(tmp_path, loader)
        with pytest.raises(InitramfsRegenerateError, match="changed"), builder.transaction(FILE):
            pytest.fail("A changed default was accepted")


def test_in_place_arch_kernel_upgrade_invalidates_mkinitcpio_plan(tmp_path: Path) -> None:
    loader, _ = _bls(tmp_path, "linux /vmlinuz-linux\ninitrd /amd-ucode.img\ninitrd /initramfs-linux.img\n")
    kernel = tmp_path / "vmlinuz-linux"
    output = tmp_path / "initramfs-linux.img"
    (tmp_path / "amd-ucode.img").write_bytes(b"early")
    kernel.write_bytes(_x86("6.1.1"))
    output.write_bytes(b"original")
    (tmp_path / "linux.preset").write_text(
        f'ALL_kver="{kernel.as_posix()}"\nPRESETS=("default")\ndefault_image="{output.as_posix()}"\n'
    )
    backend = images.MkinitcpioBackend(presets_dir=str(tmp_path), conf_path=str(tmp_path / "conf"))
    builder = images.select_image_backend(loader, [backend])
    assert persist.require_firmware_support(builder) == ("6.1.1",)
    with patch.object(images, "_image_identity", return_value=images._image_identity(kernel)):
        kernel.write_bytes(_x86("6.1.2"))
        with pytest.raises(InitramfsRegenerateError, match="changed"), builder.transaction(FILE):
            pytest.fail("The same file name now contains a different kernel release")
    assert output.read_bytes() == b"original"


def test_mkinitcpio_release_belongs_to_its_own_output(tmp_path: Path) -> None:
    loader, entry = _bls(tmp_path, "linux /vmlinuz-6.1.1\ninitrd /normal.img\n")
    entry.with_name("second.conf").write_bytes(b"linux /vmlinuz-6.1.2\ninitrd /fallback.img\noptions root=UUID=a\n")
    first, second = tmp_path / "normal.img", tmp_path / "fallback.img"
    first.touch()
    second.touch()
    preset = tmp_path / "linux.preset"
    preset.write_text(
        f'PRESETS=("fallback" "normal")\nfallback_image="{second.as_posix()}"\n'
        f'fallback_kver="6.1.1"\nnormal_image="{first.as_posix()}"\nnormal_kver="6.1.2"\n'
    )
    backend = images.MkinitcpioBackend(presets_dir=str(tmp_path), conf_path=str(tmp_path / "conf"))
    with pytest.raises(NoSupportedInitramfsError, match="does not match"):
        images.select_image_backend(loader, [backend])
    preset.write_text(
        preset.read_text().replace("6.1.1", "6.1.2").replace('normal_kver="6.1.2"', 'normal_kver="6.1.1"')
    )
    builder = images.select_image_backend(loader, [backend])
    assert builder.target_kernel_releases() == ("6.1.2", "6.1.1")
    with pytest.raises(NoSupportedInitramfsError, match="lacks CONFIG"):
        persist.require_firmware_support(builder)
    preset.write_text(preset.read_text().replace("6.1.2", "6.1.3"))
    with pytest.raises(InitramfsRegenerateError, match="presets changed"), builder.transaction(FILE):
        pytest.fail("A changed preset was accepted")


@pytest.mark.parametrize("extra", [
    'default_efi_image="/efi/Linux.efi"',
    'default_uki="/efi/Linux.efi"',
    'PRESETS+=("fallback")',
    'PRESETS[1]="fallback"',
    'default_options+=" -U /efi/Linux.efi"',
    'default_options="--uefi=/efi/Linux.efi"',
    'default_options="-vU /efi/Linux.efi"',
    'default_options=("-S" "autodetect" "--generated=/other")',
    'default_options="-d /other"',
    'default_options="$extra_options"',
    'default_options="" default_efi_image="/efi/Linux.efi"',
    'default_options= default_uki="/efi/Linux.efi"',
    'PRESETS=("default" "fallback")\nPRESETS=default',
    'default_options=("-v" "-U" "/efi/Linux.efi")\ndefault_options="-n"',
    'source /etc/mkinitcpio.d/more',
])
def test_mkinitcpio_cannot_rebuild_untracked_outputs(tmp_path: Path, extra: str) -> None:
    output = tmp_path / "main.img"
    fallback = tmp_path / "fallback.img"
    output.write_bytes(b"selected")
    fallback.write_bytes(b"other")
    preset = tmp_path / "linux.preset"
    preset.write_text(
        f'ALL_kver="6.1.1"\nPRESETS=("default")\ndefault_image="{output.as_posix()}"\n'
        f'fallback_image="{fallback.as_posix()}"\n{extra}\n'
    )
    builder = images.MkinitcpioBackend(presets_dir=str(tmp_path))
    with patch.object(images, "_run") as run:
        with pytest.raises(InitramfsRegenerateError, match="safely target"):
            builder.bind_images((output,))
        with pytest.raises(InitramfsRegenerateError, match="Select the intended initrd"):
            builder.regenerate()
        run.assert_not_called()
    assert (output.read_bytes(), fallback.read_bytes()) == (b"selected", b"other")


def test_mkinitcpio_selects_only_the_literal_preset(tmp_path: Path) -> None:
    output = tmp_path / "main.img"
    preset = tmp_path / "linux.preset"
    preset.write_text(
        f'ALL_kver="6.1.1"\nPRESETS=("default") # ordinary image\ndefault_image="{output.as_posix()}"\n'
        '#default_uki="/efi/Linux.efi"\ndefault_options=("-S" "autodetect" "--compress=zstd")\t# keep these\n'
    )
    (tmp_path / "other.preset").write_text(
        'PRESETS=("other")\nother_image="/boot/other.img"\nPRESETS+=("fallback")\n'
    )
    builder = images.MkinitcpioBackend(presets_dir=str(tmp_path))
    assert builder.bind_images((output,))
    assert builder.target_kernel_releases() == ("6.1.1",)


def test_fedora_grubby_and_systemd_kernel_install_layouts(tmp_path: Path) -> None:
    release = "6.16.3-200.fc42.x86_64"
    loader, entry = _bls(
        tmp_path, f"linux /vmlinuz-{release}\ninitrd /initramfs-{release}.img $tuned_initrd\n", grubby=True,
    )
    (tmp_path / f"initramfs-{release}.img").touch()
    (tmp_path / f"vmlinuz-{release}").write_bytes(_x86(release))
    assert _dracut(tmp_path, loader).target_kernel_releases() == (release,)
    directory = tmp_path / "token" / release
    directory.mkdir(parents=True)
    (directory / "initrd").touch()
    (directory / "linux").write_bytes(_x86(release))
    entry.write_bytes(f"linux token/{release}/linux\ninitrd token/{release}/initrd\noptions ro\n".encode())
    loader = boot.SystemdBootBackend(entries_dir=str(entry.parent))
    assert _dracut(tmp_path, loader).target_kernel_releases() == (release,)


def test_booster_pkgbase_must_match_the_arch_boot_kernel(tmp_path: Path) -> None:
    loader, _ = _bls(tmp_path, "linux /vmlinuz-linux\ninitrd /intel-ucode.img\ninitrd /booster-linux.img\n")
    modules = tmp_path / "modules" / "6.1.1"
    modules.mkdir(parents=True)
    (modules / "pkgbase").write_text("linux\n")
    (tmp_path / "booster-linux.img").touch()
    (tmp_path / "intel-ucode.img").write_bytes(b"early")
    kernel = tmp_path / "vmlinuz-linux"
    kernel.write_bytes(_x86("6.1.2"))
    backend = images.BoosterBackend(modules_dir=str(modules.parent), config_path=str(tmp_path / "booster.yaml"))
    with pytest.raises(NoSupportedInitramfsError, match="does not match"):
        images.select_image_backend(loader, [backend])
    kernel.write_bytes(_x86("6.1.1"))
    assert persist.require_firmware_support(images.select_image_backend(loader, [backend])) == ("6.1.1",)


def test_grub_cannot_use_init_arguments_to_rebase_boot_images(tmp_path: Path) -> None:
    cfg = tmp_path / "grub" / "grub.cfg"
    cfg.parent.mkdir()
    cfg.write_bytes(
        b"### BEGIN /etc/grub.d/10_linux ###\nmenuentry 'Linux' {\n"
        b"  linux /other/boot/vmlinuz-6.1.1 root=a '--' rootflags=subvol=other\n"
        b"  initrd /other/boot/initrd.img-6.1.1\n}\n### END /etc/grub.d/10_linux ###\n"
    )
    loader = boot.UpdateGrubBackend(grub_cfg_path=str(cfg), grub_default_path=str(tmp_path / "defaults"))
    assert loader.initrd_paths() == (tmp_path / "other" / "boot" / "initrd.img-6.1.1",)


@pytest.mark.parametrize("prefix", ["", "/boot", "/@/boot"])
@pytest.mark.parametrize("cls", [boot.UpdateGrubBackend, boot.GrubMkconfigBackend])
def test_grub_kernel_path_and_early_images_are_bound(
    tmp_path: Path, prefix: str, cls: type[boot.UpdateGrubBackend] | type[boot.GrubMkconfigBackend],
) -> None:
    cfg = tmp_path / "grub" / "grub.cfg"
    cfg.parent.mkdir()
    cfg.write_bytes((
        "### BEGIN /etc/grub.d/10_linux ###\nmenuentry 'Linux' {\n"
        f"  linuxefi '{prefix}/vmlinuz-6.1.1' root=a rootflags=subvol=@ -- rootflags=subvol=foo\n"
        f"  initrdefi {prefix}/intel-ucode.img '{prefix}/initrd.img-6.1.1'\n"
        "}\n### END /etc/grub.d/10_linux ###\n"
    ).encode())
    image = tmp_path / "initrd.img-6.1.1"
    image.touch()
    (tmp_path / "intel-ucode.img").write_bytes(b"early")
    (tmp_path / "amd-ucode.img").write_bytes(b"alternate")
    loader = cls(grub_cfg_path=str(cfg), grub_default_path=str(tmp_path / "defaults"))
    assert loader.initrd_paths() == (image,)
    assert loader.boot_targets()[0].microcode == (tmp_path / "intel-ucode.img",)
    backend = images.UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))
    builder = images.select_image_backend(loader, [backend])
    assert persist.require_firmware_support(builder) == ("6.1.1",)
    original = cfg.read_bytes()
    for old, new in ((b"intel-ucode", b"amd-ucode"), (b"vmlinuz-6.1.1", b"vmlinuz-6.1.2")):
        cfg.write_bytes(original.replace(old, new))
        with pytest.raises(InitramfsRegenerateError, match="changed"), builder.transaction(FILE):
            pytest.fail("A changed GRUB target was accepted")
    with pytest.raises(NoSupportedInitramfsError, match="does not match"):
        images.select_image_backend(loader, [backend])
    cfg.write_bytes(original.replace(b"  linuxefi", b"  linux /vmlinuz-6.1.2\n  linuxefi"))
    with pytest.raises(BootloaderInvocationError, match="kernel or initrd"):
        loader.boot_targets()


def test_grub_saved_default_change_reselects_the_kernel(tmp_path: Path) -> None:
    cfg = tmp_path / "grub" / "grub.cfg"
    cfg.parent.mkdir()
    default = tmp_path / "defaults"
    default.write_bytes(b"GRUB_DEFAULT=saved\n")
    env = cfg.with_name("grubenv")
    env.write_bytes(b"saved_entry=first\n")
    cfg.write_bytes(
        b"### BEGIN /etc/grub.d/10_linux ###\n"
        b"menuentry 'first' {\nlinux /vmlinuz-6.1.1\ninitrd /initrd.img-6.1.1\n}\n"
        b"menuentry 'second' {\nlinux /vmlinuz-6.1.2\ninitrd /initrd.img-6.1.2\n}\n"
        b"### END /etc/grub.d/10_linux ###\n"
    )
    loader = boot.UpdateGrubBackend(grub_cfg_path=str(cfg), grub_default_path=str(default))
    for image in loader.initrd_paths():
        image.touch()
    builder = images.select_image_backend(loader, [images.UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))])
    env.write_bytes(b"saved_entry=first\nnext_entry=second\n")
    with pytest.raises(InitramfsRegenerateError, match="changed"), builder.transaction(FILE):
        pytest.fail("A different default kernel was accepted")


@pytest.mark.parametrize("extra", [
    "linux /vmlinuz-6.1.2", "efi /other.efi", "initrd /unexpected-ucode.img", "initrd /microcode/other.img",
    "initrd /../intel-ucode.img", "initrd $unknown",
])
def test_ambiguous_bls_images_do_not_get_silently_dropped(tmp_path: Path, extra: str) -> None:
    loader, _ = _bls(tmp_path, f"linux /vmlinuz-6.1.1\n{extra}\ninitrd /initramfs-6.1.1.img\n")
    with pytest.raises(BootloaderInvocationError):
        loader.boot_targets()


def test_mid_build_kernel_change_rolls_back_registration_and_image(tmp_path: Path) -> None:
    loader, entry = _bls(tmp_path, "linux /vmlinuz-6.1.1\ninitrd /initramfs-6.1.1.img\n")
    image = tmp_path / "initramfs-6.1.1.img"
    image.write_bytes(b"original")
    builder = _dracut(tmp_path, loader)

    def build(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        assert Path(cmd[0]).name == "dracut" and cmd[1:] == ["--force", str(image), "6.1.1"]
        image.write_bytes(b"replacement")
        entry.write_bytes(entry.read_bytes().replace(b"vmlinuz-6.1.1", b"vmlinuz-6.1.2"))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with patch.object(images, "_run", build), pytest.raises(InitramfsRegenerateError), builder.transaction(FILE):
        builder.register_firmware_file(FILE)
        builder.regenerate()
        pytest.fail("The builder failed to notice the kernel change")
    assert image.read_bytes() == b"original" and not builder.is_firmware_file_registered(FILE)
    assert not list(tmp_path.rglob(".edid-rollback-*"))


@pytest.mark.skipif(os.name != "posix", reason="Requires Linux symlink semantics")
def test_kernel_alias_must_stay_inside_boot_root_and_keep_release(tmp_path: Path) -> None:
    root = tmp_path / "boot"
    loader, _ = _bls(root, "linux /vmlinuz\ninitrd /initramfs-6.1.1.img\n")
    (root / "initramfs-6.1.1.img").touch()
    kernel = root / "vmlinuz"
    for release in ("6.1.1", "6.1.2"):
        (root / f"vmlinuz-{release}").write_bytes(_x86(release))
    kernel.symlink_to("vmlinuz-6.1.1")
    builder = _dracut(root, loader)
    assert persist.require_firmware_support(builder) == ("6.1.1",)
    kernel.unlink()
    kernel.symlink_to("vmlinuz-6.1.2")
    with pytest.raises(NoSupportedInitramfsError, match="does not match"), builder.transaction(FILE):
        pytest.fail("Changed kernel alias accepted")
    kernel.unlink()
    kernel.symlink_to("../outside")
    with pytest.raises(BootloaderInvocationError, match="outside boot root"):
        loader.boot_targets()


def test_preset_protects_auxiliary_kernel_without_a_boot_entry(tmp_path: Path) -> None:
    loader, _ = _bls(tmp_path, "linux /vmlinuz-6.1.1\ninitrd /normal.img\n")
    normal = tmp_path / "normal.img"
    fallback = tmp_path / "fallback.img"
    auxiliary = tmp_path / "vmlinuz-6.1.2"
    normal.write_bytes(b"selected")
    fallback.write_bytes(b"spare")
    preset = tmp_path / "linux.preset"
    contents = (
        f'PRESETS=("normal" "fallback")\nnormal_kver="6.1.1"\nnormal_image="{normal.as_posix()}"\n'
        f'fallback_kver="{auxiliary.as_posix()}"\n'
    )
    preset.write_text(contents + f'fallback_image="{auxiliary.as_posix()}"\n')
    builder = images.MkinitcpioBackend(presets_dir=str(tmp_path), conf_path=str(tmp_path / "conf"))
    with pytest.raises(NoSupportedInitramfsError, match="overwrite a selected kernel"):
        images.select_image_backend(loader, [builder])
    assert auxiliary.read_bytes() == _x86("6.1.2")

    preset.write_text(contents + f'fallback_image="{fallback.as_posix()}"\n')
    selected = images.select_image_backend(loader, [builder])
    assert selected.target_kernel_releases() == ("6.1.1", "6.1.2")
    auxiliary.write_bytes(_x86("6.1.2") + b"new build")
    with pytest.raises(InitramfsRegenerateError, match="changed"):
        selected.regenerate()
    assert (normal.read_bytes(), fallback.read_bytes()) == (b"selected", b"spare")
