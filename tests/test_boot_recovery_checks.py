"""Offline boot selection, shared ownership and failed removal on disposable trees."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from edid_wizard import _bootloader_backends as boot
from edid_wizard import _initramfs_backends as images
from edid_wizard._errors import BootloaderInvocationError, InitramfsRegenerateError, NoSupportedInitramfsError

PREFIX = "drm.edid_firmware="
FIRST = PREFIX + "DP-1:edid/card0-DP-1.bin"
OTHER = PREFIX + "DP-2:edid/card0-DP-2.bin"
FW = "/lib/firmware/edid/card0-DP-1.bin"
PEER = "/lib/firmware/edid/card0-DP-2.bin"


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    """Never start a tool, even if a test unexpectedly reaches a different command."""

    def reject(*args, **kwargs):
        pytest.fail(f"Unexpected process: {args!r}")

    read = boot._text

    def local(path):
        assert path.resolve().is_relative_to(tmp_path), path
        return read(path)

    monkeypatch.setattr(subprocess, "Popen", reject)
    monkeypatch.setattr(boot, "_run", reject)
    monkeypatch.setattr(images, "_run", reject)
    monkeypatch.setattr(boot, "_text", local)


def state(root):
    """Compare complete on-disk contents and permissions, including any rollback remnants."""
    return {p.relative_to(root): (p.read_bytes(), p.stat().st_mode) for p in root.rglob("*") if p.is_file()}


def entry(root, name="linux.conf", options="quiet"):
    folder = root / "loader/entries"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(
        "title Linux\nsort-key local\nmachine-id machine-a\nlinux /vmlinuz-6.9\n"
        "initrd /intel-ucode.img\ninitrd /initrd.img-6.9\n"
        f"options root=UUID=local rootflags=subvol=@ {options} -- debug\n"
    )
    return path


@pytest.mark.parametrize("boundary", ["\n", "Available Boot Loaders:\n"])
def test_incomplete_active_loader_status_cannot_adopt_an_installed_alternative(tmp_path, monkeypatch, boundary):
    # An interrupted EFI read can leave an incomplete UTF-16 code unit.
    variable = tmp_path / "LoaderInfo-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
    variable.write_bytes(b"\x07\0\0\0" + "systemd-boot ".encode("utf-16-le") + b"2")
    output = f"Current Boot Loader:\n    Features: 1\n{boundary}    Product: systemd-boot 258\n"
    run = Mock(return_value=subprocess.CompletedProcess([], 0, output.encode(), b""))
    monkeypatch.setattr(boot, "_run", run)
    assert not boot._active_loader_is_systemd_boot(str(tmp_path))
    run.assert_called_once_with(["bootctl", "status"])


@pytest.mark.parametrize(
    ("listing", "message"),
    [
        (b'[{"isDefault":', "Unreadable bootctl"),
        (b'{"type":"type1","isDefault":true}', "Malformed bootctl"),
        (b'[{"type":"type2","isDefault":true,"id":"linux.efi"}]', "single default"),
        (b'[{"type":"type1","isDefault":true}]', "Missing bootctl entry identity"),
        (
            json.dumps(
                [{"isDefault": True, "type": "type1", "id": name} for name in ("linux.conf", "older.conf")]
            ).encode(),
            "single default",
        ),
    ],
)
def test_untrusted_default_never_chooses_the_first_bls_entry(tmp_path, monkeypatch, listing, message):
    entry(tmp_path, options=FIRST)
    entry(tmp_path, "older.conf", FIRST)
    responses = {
        ("bootctl", "--print-boot-path"): str(tmp_path).encode(),
        ("bootctl", "list", "--json=short"): listing,
    }
    monkeypatch.setattr(boot, "_run", lambda cmd: subprocess.CompletedProcess(cmd, 0, responses[tuple(cmd)], b""))
    backend = boot.SystemdBootBackend(kernel_install_dir=str(tmp_path / "install.d"), efivars_root=str(tmp_path))
    before = state(tmp_path)
    assert backend.has_kernel_arg(FIRST) is None
    with pytest.raises(BootloaderInvocationError, match=message):
        backend.remove_kernel_arg(FIRST)
    assert state(tmp_path) == before


def test_relative_bootctl_root_is_never_resolved_against_the_process_directory(tmp_path, monkeypatch):
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b"boot\n", b""))
    monkeypatch.setattr(boot, "_run", run)
    backend = boot.SystemdBootBackend(kernel_install_dir=str(tmp_path / "install.d"), efivars_root=str(tmp_path))
    with pytest.raises(BootloaderInvocationError, match="absolute boot root"):
        backend.boot_targets()
    run.assert_called_once_with(["bootctl", "--print-boot-path"])


@pytest.mark.parametrize(
    ("default", "message"),
    [
        (b'kernel="/vmlinuz-6.9"\nargs="quiet"\n', "identify the default grubby"),
        (b'grubby info\nid="linux"\nid="other"\n', "Ambiguous grubby default"),
    ],
)
def test_grubby_shared_kernel_or_conflicting_ids_cannot_select_installation(tmp_path, monkeypatch, default, message):
    first = entry(tmp_path)
    other = entry(tmp_path, "other.conf")
    other.write_text(other.read_text().replace("UUID=local", "UUID=other"))
    backend = boot.GrubbyBackend(kernel_install_dir=str(tmp_path / "install.d"), efivars_root=str(tmp_path))
    monkeypatch.setattr(backend, "_resolve_entries_dir", lambda: first.parent)
    run = Mock(return_value=subprocess.CompletedProcess([], 0, default, b""))
    monkeypatch.setattr(boot, "_run", run)
    before = state(tmp_path)
    with pytest.raises(BootloaderInvocationError, match=message):
        backend.remove_kernel_arg(FIRST)
    run.assert_called_once_with(["grubby", "--info=DEFAULT"])
    assert state(tmp_path) == before


def bls(root, selected):
    return boot.SystemdBootBackend(
        entries_dir=str(selected.parent),
        selected_entry=selected.name,
        kernel_install_dir=str(root / "install.d"),
        efivars_root=str(root / "vars"),
    )


def test_distribution_rescue_default_cannot_authorize_edit_of_regular_entries(tmp_path):
    regular = entry(tmp_path)
    selected = entry(tmp_path, "machine-0-rescue-abc.conf")
    backend = bls(tmp_path, selected)
    before = state(tmp_path)
    with pytest.raises(BootloaderInvocationError, match="rescue kernel"):
        backend.add_kernel_arg(FIRST)
    assert state(tmp_path) == before and FIRST not in regular.read_text()


def test_preflight_preserves_manual_mapping_for_same_connector(tmp_path):
    path = entry(tmp_path, options="quiet drm.edid_firmware=DP-1:edid/custom.bin")
    before = state(tmp_path)
    with pytest.raises(BootloaderInvocationError, match="Conflicting existing mapping"):
        bls(tmp_path, path).preflight(FIRST)
    assert state(tmp_path) == before


def paired(root):
    path = entry(root)
    backend = bls(root, path)
    backend.add_kernel_arg(FIRST)
    backend.add_kernel_arg(OTHER)
    backend.install_recovery_entry(PREFIX)
    assert backend.has_recovery_entry()
    sibling = path.with_name("linux-edid-recovery.conf")
    assert "sort-key" not in sibling.read_text()
    return backend, path, sibling, root / "install.d/95-edid-wizard-recovery.install"


def test_optionless_bls_removal_is_inert_and_restores_the_original_entry(tmp_path):
    path = entry(tmp_path)
    path.write_text(path.read_text().partition("options ")[0])
    backend = bls(tmp_path, path)
    before = state(tmp_path)
    backend.preflight(FIRST)
    backend.remove_kernel_arg(FIRST)
    assert state(tmp_path) == before
    with backend.transaction():
        backend.add_kernel_arg(FIRST)
        backend.install_recovery_entry(PREFIX)
    assert backend.has_kernel_arg(FIRST) and backend.has_recovery_entry()
    with backend.transaction():
        backend.remove_kernel_arg(FIRST)
        backend.remove_recovery_entry()
    assert state(tmp_path) == before


@pytest.mark.parametrize("old,new,reason", [
    ("quiet", "quiet firmware_class.path=/vendor", "custom firmware_class.path"),
    ("-- debug", f"-- debug {FIRST}", "EDID option after --"),
])
def test_partial_removal_rechecks_late_bls_options_for_the_surviving_display(tmp_path, old, new, reason):
    backend, path, sibling, _ = paired(tmp_path)
    before = state(tmp_path)
    with pytest.raises(BootloaderInvocationError, match=reason), backend.transaction():
        expected = boot.expected_firmware_mappings(backend, FIRST, remove=True)
        backend.remove_kernel_arg(FIRST)
        backend.remove_recovery_entry()
        assert boot.verify_firmware_mappings(backend, expected)
        # A builder changes both command lines without changing the kernel's EDID assignment.
        for target in (path, sibling):
            text = target.read_text()
            assert old in text
            target.write_text(text.replace(old, new))
        assert boot.has_stored_kernel_arg(backend, OTHER) is True
        assert boot.has_stored_kernel_arg(backend, FIRST) is False
        boot.verify_firmware_mappings(backend, expected)
    assert state(tmp_path) == before
    assert backend.has_recovery_entry() and backend.has_kernel_arg(FIRST) and backend.has_kernel_arg(OTHER)


@pytest.mark.parametrize("change", ["missing", "kernel", "initrd", "identity", "efi"])
def test_partial_removal_restores_both_owners_if_peer_recovery_would_be_invalid(tmp_path, change):
    backend, _, sibling, _ = paired(tmp_path)
    if change == "missing":
        sibling.unlink()
    else:
        old, new = {
            "kernel": ("vmlinuz-6.9", "vmlinuz-6.8"),
            "initrd": ("initrd.img-6.9", "initrd.img-6.8"),
            "identity": ("machine-a", "machine-b"),
            "efi": ("title ", "efi /stale.efi\ntitle "),
        }[change]
        sibling.write_text(sibling.read_text().replace(old, new))
    before = state(tmp_path)
    assert not backend.has_recovery_entry()
    with (
        pytest.raises(BootloaderInvocationError, match="Remaining BLS recovery entries did not verify"),
        backend.transaction(),
    ):
        backend.remove_kernel_arg(FIRST)
        backend.remove_recovery_entry()
    assert state(tmp_path) == before
    assert backend.has_kernel_arg(FIRST) and backend.has_kernel_arg(OTHER)


def test_disabled_shared_hook_does_not_prove_recovery_until_republished(tmp_path):
    backend, path, sibling, plugin = paired(tmp_path)
    plugin.chmod(0o644)
    assert not backend.has_recovery_entry()
    saved = sibling.read_bytes()
    with backend.transaction():
        backend.remove_kernel_arg(FIRST)
        backend.remove_recovery_entry()
    assert backend.has_recovery_entry() and sibling.read_bytes() == saved
    assert backend.has_kernel_arg(OTHER) and not backend.has_kernel_arg(FIRST)
    assert "quiet " in path.read_text() and " -- debug" in path.read_text()


def test_missing_shared_hook_blocks_removal_without_losing_other_mappings(tmp_path):
    backend, _, _, plugin = paired(tmp_path)
    plugin.unlink()
    before = state(tmp_path)
    with pytest.raises(BootloaderInvocationError, match="no recovery hook"), backend.transaction():
        backend.remove_kernel_arg(FIRST)
        backend.remove_recovery_entry()
    assert state(tmp_path) == before


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("machine-a", "machine-b", "belongs to another installation"),
        ("# Generated by edid-wizard", "# Locally maintained", "unowned recovery file"),
    ],
)
def test_removing_final_mapping_cannot_delete_foreign_recovery_file(tmp_path, old, new, message):
    path = entry(tmp_path, options=FIRST)
    backend = bls(tmp_path, path)
    backend.install_recovery_entry(PREFIX)
    sibling = path.with_name("linux-edid-recovery.conf")
    sibling.write_text(sibling.read_text().replace(old, new))
    before = state(tmp_path)
    with pytest.raises(BootloaderInvocationError, match=message), backend.transaction():
        backend.remove_kernel_arg(FIRST)
        backend.remove_recovery_entry()
    assert state(tmp_path) == before


def grub(root):
    return boot.UpdateGrubBackend(
        grub_default_path=str(root / "grub"), grub_cfg_path=str(root / "grub.cfg"), grub_d_dir=str(root / "grub.d")
    )


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ('GRUB_CMDLINE_LINUX="quiet -- init-arg"', "passes all normal-entry options to init"),
        ('GRUB_CMDLINE_LINUX_DEFAULT="quiet drm.edid_firmware=DP-2:edid/foreign.bin"', "manually configured EDID"),
        ('GRUB_CMDLINE_LINUX="root=UUID=abc', "Cannot parse GRUB_CMDLINE_LINUX"),
        ('GRUB_CMDLINE_LINUX="quiet" splash', "Cannot parse GRUB_CMDLINE_LINUX"),
    ],
)
def test_grub_refuses_unsafe_insertion_without_touching_local_settings(tmp_path, setting, message):
    (tmp_path / "grub").write_text(f"GRUB_TIMEOUT=7\n{setting}\nGRUB_DISABLE_OS_PROBER=true\n")
    before = state(tmp_path)
    with pytest.raises(BootloaderInvocationError, match=message):
        grub(tmp_path).add_kernel_arg(FIRST)
    assert state(tmp_path) == before


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("GRUB_TIMEOUT=2", "Unexpected data"),
        ('GRUB_CMDLINE_LINUX_DEFAULT="quiet"', "Unexpected data"),
        ('GRUB_CMDLINE_LINUX_DEFAULT="quiet $GRUB_CMDLINE_LINUX_DEFAULT"', "Invalid managed GRUB"),
    ],
)
def test_grub_removal_does_not_discard_foreign_content_inside_managed_block(tmp_path, line, message):
    (tmp_path / "grub").write_text(
        "GRUB_TIMEOUT=7\n# BEGIN edid-wizard managed args\n" + line + "\n# END edid-wizard managed args\n"
    )
    before = state(tmp_path)
    with pytest.raises(BootloaderInvocationError, match=message):
        grub(tmp_path).remove_kernel_arg(FIRST)
    assert state(tmp_path) == before


def menu(options, recovery=""):
    return (
        "### BEGIN /etc/grub.d/10_linux ###\n"
        "menuentry 'Linux' {\n"
        f"  linux /vmlinuz-6.9 root=UUID=local {options}\n  initrd /initrd.img-6.9\n}}\n"
        "### END /etc/grub.d/10_linux ###\n"
        "### BEGIN /etc/grub.d/99_edid_wizard_recovery ###\n"
        "menuentry 'Safe Linux' {\n"
        f"  linux /vmlinuz-6.9 root=UUID=local {recovery}\n  initrd /initrd.img-6.9\n}}\n"
        "### END /etc/grub.d/99_edid_wizard_recovery ###\n"
    )


def test_grub_persisted_recovery_requires_enabled_generator_and_clean_generated_options(tmp_path, monkeypatch):
    backend = grub(tmp_path)
    cfg = tmp_path / "grub.cfg"
    monkeypatch.setattr(boot, "_run", Mock(return_value=subprocess.CompletedProcess([], 0, b"", b"")))
    backend.install_recovery_entry(PREFIX)
    cfg.write_text(menu(FIRST))
    assert backend.has_recovery_entry()
    generator = tmp_path / "grub.d/99_edid_wizard_recovery"
    generator.chmod(0o644)
    assert not backend.has_recovery_entry()
    generator.chmod(0o755)
    cfg.write_text(menu(FIRST, OTHER))
    assert not backend.has_recovery_entry()


def test_grub_second_regeneration_failure_restores_source_menu_and_recovery(tmp_path, monkeypatch):
    backend = grub(tmp_path)
    cfg = tmp_path / "grub.cfg"
    defaults = tmp_path / "grub"
    defaults.write_text('GRUB_TIMEOUT=12\nGRUB_CMDLINE_LINUX_DEFAULT="quiet splash"\n')
    monkeypatch.setattr(boot, "_run", Mock(return_value=subprocess.CompletedProcess([], 0, b"", b"")))
    backend.add_kernel_arg(FIRST)
    backend.install_recovery_entry(PREFIX)
    cfg.write_text(menu(FIRST))
    assert backend.has_recovery_entry() and backend.has_kernel_arg(FIRST)
    before = state(tmp_path)
    calls = []

    def regenerate(cmd):
        calls.append(cmd)
        assert Path(cmd[0]).name == "update-grub" and FIRST not in defaults.read_text()
        if len(calls) == 1:
            cfg.write_text(menu("quiet"))
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        assert not (tmp_path / "grub.d/99_edid_wizard_recovery").exists()
        cfg.write_bytes(b"truncated")
        return subprocess.CompletedProcess(cmd, 1, b"", b"menu generation failed")

    monkeypatch.setattr(boot, "_run", regenerate)
    with pytest.raises(BootloaderInvocationError, match="menu generation failed"), backend.transaction():
        backend.remove_kernel_arg(FIRST)
        backend.remove_recovery_entry()
    assert len(calls) == 2 and state(tmp_path) == before
    assert backend.has_recovery_entry() and backend.has_kernel_arg(FIRST)


def arch(root):
    return images.MkinitcpioBackend(
        conf_d=str(root / "conf.d"), conf_path=str(root / "main.conf"), presets_dir=str(root / "presets")
    )


def preset(root, image, extra=""):
    path = root / "presets/linux.preset"
    path.parent.mkdir()
    path.write_text(f'PRESETS=(default)\nALL_kver="6.9"\ndefault_image="{image}"\n' + extra)
    return path


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ('default_options="unfinished\n', "Invalid mkinitcpio preset"),
        ('ALL_config="{root}/different.conf"\n', "Unsupported preset configuration"),
        ('PRESETS=(default fallback)\nfallback_image="relative.img"\n', "Cannot resolve mkinitcpio output"),
        ('PRESETS=(default fallback)\nfallback_image="{root}/initramfs-linux.img"\n', "Duplicate mkinitcpio output"),
    ],
)
def test_mkinitcpio_will_not_bind_a_partially_safe_preset(tmp_path, extra, message):
    image = tmp_path / "initramfs-linux.img"
    image.write_bytes(b"running")
    preset(tmp_path, image, extra.format(root=tmp_path))
    before = state(tmp_path)
    builder = arch(tmp_path)
    with pytest.raises(InitramfsRegenerateError, match=message):
        builder.bind_images((image,))
    with pytest.raises(InitramfsRegenerateError, match="Select and verify"), builder.transaction(FW):
        pytest.fail("Failed selection permitted a firmware edit")
    assert state(tmp_path) == before


def test_preset_reusing_kernel_or_microcode_output_is_refused(tmp_path):
    kernel = tmp_path / "vmlinuz-6.9"
    microcode = tmp_path / "intel-ucode.img"
    image = tmp_path / "initramfs-linux.img"
    for path in (kernel, microcode, image):
        path.write_bytes(path.name.encode())
    preset(tmp_path, image, f'PRESETS=(default fallback)\nfallback_image="{microcode}"\n')
    loader = Mock(boot_targets=Mock(return_value=(boot.BootTarget(kernel, image, (microcode,)),)))
    before = state(tmp_path)
    with pytest.raises(NoSupportedInitramfsError, match="overwrite a selected kernel or early initrd"):
        images.select_image_backend(loader, [arch(tmp_path)])
    assert state(tmp_path) == before


def test_image_selection_refuses_two_actual_generators_claiming_the_same_output(tmp_path):
    image = tmp_path / "initramfs-6.9.img"
    image.write_bytes(b"original")
    preset(tmp_path, image)
    loader = Mock(boot_targets=Mock(return_value=(boot.BootTarget(tmp_path / "vmlinuz-6.9", image, ()),)))
    before = state(tmp_path)
    with pytest.raises(NoSupportedInitramfsError, match="one generator"):
        images.select_image_backend(loader, [arch(tmp_path), images.DracutBackend(conf_d=str(tmp_path))])
    assert state(tmp_path) == before


def test_mkinitcpio_main_block_changed_by_another_tool_prevents_uninstall(tmp_path):
    path = tmp_path / "main.conf"
    path.write_text("MODULES=(nvidia)\nHOOKS=(base systemd)\n")
    backend = arch(tmp_path)
    backend.register_firmware_file(FW)
    path.write_text(path.read_text().replace("FILES+=", "FILES="))
    before = state(tmp_path)
    assert not backend.is_firmware_file_registered(FW)
    with pytest.raises(InitramfsRegenerateError, match="Unexpected managed configuration"):
        backend.unregister_firmware_file(FW)
    assert state(tmp_path) == before


def test_mkinitcpio_rejects_conflicting_drop_in_on_install_and_uninstall(tmp_path):
    directory = tmp_path / "conf.d"
    directory.mkdir()
    (directory / "edid-wizard-card0-DP-1.conf").write_text("FILES+=(/keys/other)\n")
    before = state(tmp_path)
    backend = arch(tmp_path)
    for action in (backend.register_firmware_file, backend.unregister_firmware_file):
        with pytest.raises(InitramfsRegenerateError, match="Unrecognized mkinitcpio drop-in"):
            action(FW)
        assert state(tmp_path) == before


def test_failed_uninstall_restores_both_initrd_images_executable_hook_and_peer(tmp_path, monkeypatch):
    directory = tmp_path / "hooks"
    backend = images.UpdateInitramfsBackend(hooks_dir=str(directory))
    backend.register_firmware_file(FW)
    backend.register_firmware_file(PEER)
    (directory / "other").write_bytes(b"local hook")
    outputs = [tmp_path / f"initrd.img-{release}" for release in ("6.8", "6.9")]
    for path in outputs:
        path.write_bytes(path.name.encode())
    assert backend.bind_images(tuple(outputs))
    calls = []
    before = state(tmp_path)

    def build(cmd):
        assert not backend.is_firmware_file_registered(FW)
        assert backend.is_firmware_file_registered(PEER)
        release = ("6.8", "6.9")[len(calls)]
        assert Path(cmd[0]).name == "update-initramfs" and cmd[1:] == ["-u", "-k", release, "-b", str(tmp_path)]
        calls.append(cmd)
        if release == "6.9":
            raise FileNotFoundError("builder unavailable")
        outputs[0].write_bytes(b"new image")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(images, "_run", build)
    with pytest.raises(InitramfsRegenerateError, match="cannot run .*update-initramfs"), backend.transaction(FW):
        backend.unregister_firmware_file(FW)
        backend.regenerate()
    assert len(calls) == 2 and state(tmp_path) == before
    assert backend.is_firmware_file_registered(FW)
    assert backend.is_firmware_file_registered(PEER)


def test_invalid_new_initrd_selection_cannot_reuse_previous_kernel(tmp_path):
    backend = images.UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))
    assert backend.bind_images((tmp_path / "initrd.img-6.9",))
    assert not backend.bind_images((tmp_path / "initrd.img-backup",))
    with pytest.raises(InitramfsRegenerateError, match="Select the intended initrd"):
        backend.regenerate()


def booster(root):
    return images.BoosterBackend(config_path=str(root / "booster.yaml"), modules_dir=str(root / "modules"))


def test_booster_refuses_to_guess_between_installed_releases_of_one_pkgbase(tmp_path):
    backend = booster(tmp_path)
    image = tmp_path / "booster-linux.img"
    image.write_bytes(b"original")
    for version in ("6.8", "6.9"):
        modules = tmp_path / "modules" / version
        modules.mkdir(parents=True)
        (modules / "pkgbase").write_text("linux\n")
        if version == "6.8":
            assert backend.bind_images((image,))
            assert backend.target_kernel_releases() == ("6.8",)
    assert not backend.bind_images((image,))
    with pytest.raises(InitramfsRegenerateError, match="requires a selected output"):
        backend.regenerate()
    assert image.read_bytes() == b"original"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("duplicate-key", "Duplicate extra_files"),
        ("duplicate-path", "Duplicate Booster managed"),
        ("replaced-inherited", "no longer matches saved scalar"),
        ("foreign-saved-key", "Invalid original Booster scalar"),
        ("missing-saved-value", "Invalid saved Booster scalar"),
    ],
)
def test_booster_uninstall_preserves_config_when_original_or_current_values_disagree(tmp_path, change, reason):
    config = tmp_path / "booster.yaml"
    config.write_text("compression: zstd\nextra_files: /keys/root  # machine key\nuniversal: true\n")
    backend = booster(tmp_path)
    backend.register_firmware_file(FW)
    backend.register_firmware_file(PEER)
    original = config.read_text()
    if change == "duplicate-key":
        changed = original + "extra_files: /keys/user\n"
    elif change == "duplicate-path":
        changed = original.replace(PEER, FW)
    elif change == "replaced-inherited":
        changed = original.replace("extra_files: /keys/root,", "extra_files: /keys/local,")
    elif change == "foreign-saved-key":
        changed = original.replace('["extra_files",', '["modules",')
    else:
        changed = original.replace('["extra_files", ', "[")
    assert changed != original
    config.write_text(changed)
    before = state(tmp_path)
    assert not backend.is_firmware_file_registered(FW)
    with pytest.raises(InitramfsRegenerateError, match=reason):
        backend.unregister_firmware_file(FW)
    assert state(tmp_path) == before


def test_booster_existing_registration_remains_owned_by_the_administrator(tmp_path):
    config = tmp_path / "booster.yaml"
    config.write_text(f"universal: true\nextra_files: {FW},/keys/root  # local\n")
    backend = booster(tmp_path)
    before = state(tmp_path)
    with pytest.raises(InitramfsRegenerateError, match="unowned registration"):
        backend.register_firmware_file(FW)
    backend.unregister_firmware_file(FW)
    assert state(tmp_path) == before
    backend.register_firmware_file(PEER)
    assert backend.is_firmware_file_registered(PEER) and not backend.is_firmware_file_registered(FW)
    backend.unregister_firmware_file(PEER)
    assert state(tmp_path) == before


@pytest.mark.parametrize(
    ("prior", "changed", "message"),
    [
        ("/boot/vmlinuz-6.9", "/boot/other/vmlinuz-6.9", "disagree on the kernel"),
        ("/initramfs-6.9.img", "/other/initramfs-6.9.img", "disagree on initrd"),
        ("/boot/intel-ucode.img\n", "", "disagree on initrd"),
        ('initrd="', 'initrd="/boot/other.img"\ninitrd="', "Ambiguous grubby"),
        ('$tuned_initrd"', "$tuned_initrd", "Unterminated grubby"),
    ],
)
def test_grubby_rechecks_ordered_images_before_build_or_removal(tmp_path, monkeypatch, prior, changed, message):
    path = entry(tmp_path, options=FIRST)
    path.write_text(path.read_text().replace("initrd.img-6.9", "initramfs-6.9.img $tuned_initrd"))
    kernel, early, image = (tmp_path / name for name in ("vmlinuz-6.9", "intel-ucode.img", "initramfs-6.9.img"))
    for target in (kernel, early, image):
        target.write_bytes(target.name.encode())
    backend = boot.GrubbyBackend(kernel_install_dir=str(tmp_path / "install.d"), efivars_root=str(tmp_path))
    monkeypatch.setattr(backend, "_resolve_entries_dir", lambda: path.parent)
    monkeypatch.setattr(boot._subproc, "find_executable", lambda name: "/usr/sbin/grubby" if name == "grubby" else None)
    read = boot._text
    local = {"/etc/machine-id": "machine-a", "/proc/cmdline": "root=UUID=local rootflags=subvol=@"}
    monkeypatch.setattr(boot, "_text", lambda p: local[p.as_posix()] if p.as_posix() in local else read(p))
    default = (
        f'id="linux"\nkernel="/boot/vmlinuz-6.9"\nargs="ro {FIRST}"\n'
        'initrd="/boot/intel-ucode.img\n/initramfs-6.9.img $tuned_initrd"\n'
    )
    query = Mock(return_value=default.encode())
    monkeypatch.setattr(boot, "_check_call", query)
    before = state(tmp_path)
    assert backend.boot_targets() == (boot.BootTarget(kernel, image, (early,)),)
    assert backend.has_kernel_arg(FIRST) is True
    builder = images.select_image_backend(backend, [images.DracutBackend(conf_d=str(tmp_path / "conf.d"))])
    assert builder.target_kernel_releases() == ("6.9",)
    query.return_value = default.replace(prior, changed).encode()
    assert backend.has_kernel_arg(FIRST) is None
    with pytest.raises(BootloaderInvocationError, match=message):
        builder.regenerate()
    with pytest.raises(BootloaderInvocationError, match=message):
        backend.remove_kernel_arg(FIRST)
    assert state(tmp_path) == before
