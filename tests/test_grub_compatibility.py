"""Selection of local GRUB kernel and initramfs pairs across real submenu layouts."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import _bootloader_backends as boot
from edid_wizard import _initramfs_backends as images
from edid_wizard._errors import BootloaderInvocationError, InitramfsRegenerateError, NoSupportedInitramfsError

KEY = "drm.edid_firmware=DP-1:edid/card0-DP-1.bin"
OTHER = "HDMI-A-1:edid/card0-HDMI-A-1.bin"
TOP = "Debian GNU/Linux"
ADV = "Advanced options for Debian GNU/Linux"
DEVICE = "38b336ee-dfe4-46da-9fd9-52f0166f269a"
NEW = "6.12.58-amd64"
OLD = "6.12.57-amd64"
GROUP_ID = f"gnulinux-advanced-{DEVICE}"
OLD_ID = f"gnulinux-{OLD}-advanced-{DEVICE}"
Adapter = boot.UpdateGrubBackend | boot.GrubMkconfigBackend


def _entry(release: str, kind: str) -> str:
    title = TOP if kind == "simple" else f"{TOP}, with Linux {release}"
    identifier = f"gnulinux-{kind}-{DEVICE}" if kind == "simple" else f"gnulinux-{release}-{kind}-{DEVICE}"
    if kind == "recovery":
        title += " (recovery mode)"
    return (
        f"menuentry '{title}' --class 'debian' $menuentry_id_option '{identifier}' {{\n"
        f"  linux /boot/vmlinuz-{release} root=UUID={DEVICE} ro {KEY}\n"
        f"  initrd /boot/intel-ucode.img /boot/initrd.img-{release}\n"
        "}\n"
    )


def _menu() -> str:
    entries = "".join(_entry(rel, kind) for rel in [NEW, OLD] for kind in ["advanced", "recovery"])
    nested = "".join("\t" + line for line in entries.splitlines(keepends=True))
    return (
        "### BEGIN /etc/grub.d/10_linux ###\n"
        "function gfxmode {\n  set gfxpayload=\"$1\"\n}\n"
        + _entry(NEW, "simple")
        + f"submenu '{ADV}' $menuentry_id_option '{GROUP_ID}' {{\n"
        + nested
        + "}\n### END /etc/grub.d/10_linux ###\n"
    )


@pytest.fixture(params=[boot.UpdateGrubBackend, boot.GrubMkconfigBackend])
def loader(tmp_path: Path, request: pytest.FixtureRequest) -> Adapter:
    path = tmp_path / "grub" / "grub.cfg"
    path.parent.mkdir()
    path.write_bytes(_menu().encode())
    cls: type[boot.UpdateGrubBackend] | type[boot.GrubMkconfigBackend] = request.param
    return cls(grub_default_path=str(tmp_path / "defaults"), grub_cfg_path=str(path))


def _select(loader: Adapter, selector: str) -> None:
    Path(loader.grub_default_path).write_bytes(f'  export GRUB_DEFAULT="{selector}" # user selection\n'.encode())


@pytest.mark.parametrize(("selector", "release"), [
    ("0", NEW),
    (f"gnulinux-simple-{DEVICE}", NEW),
    ("1>0", NEW),
    ("1>2", OLD),
    (f"{GROUP_ID}>{OLD_ID}", OLD),
    (f"{ADV}>{TOP}, with Linux {OLD}", OLD),
    (f"{ADV}>{OLD_ID}", OLD),
    (f"{GROUP_ID}>2", OLD),
])
def test_default_path_keeps_selected_kernel_and_images_together(loader: Adapter, selector: str, release: str) -> None:
    _select(loader, selector)
    targets = loader.boot_targets()
    assert len(targets) == 3
    assert targets[0].kernel.name == f"vmlinuz-{release}"
    assert targets[0].initrd.name == f"initrd.img-{release}"
    assert [p.name for p in targets[0].microcode] == ["intel-ucode.img"]
    assert loader.has_kernel_arg(KEY)


@pytest.mark.parametrize("selector", [
    "1", "1>1", "1>3", "1>4", "2>0", OLD_ID, f"{TOP}, with Linux {OLD}",
    "debian", "0>2", "1>", f"{GROUP_ID}>gnulinux-{OLD}-recovery-{DEVICE}",
])
def test_invalid_paths_cannot_prove_active_target(loader: Adapter, selector: str) -> None:
    _select(loader, selector)
    with pytest.raises(BootloaderInvocationError):
        loader.boot_targets()
    assert loader.has_kernel_arg(KEY) is None


def test_saved_and_once_selection_traverse_the_whole_path(loader: Adapter) -> None:
    _select(loader, "saved")
    env = Path(loader.grub_cfg_path).with_name("grubenv")
    env.write_bytes(f"saved_entry={GROUP_ID}>{OLD_ID}\n".encode())
    assert loader.boot_targets()[0].kernel.name == f"vmlinuz-{OLD}"
    env.write_bytes(b"saved_entry=1>2\nnext_entry=1>0\n")
    assert loader.boot_targets()[0].kernel.name == f"vmlinuz-{NEW}"
    env.write_bytes(b"saved_entry=1>2\nnext_entry=1>1\n")
    with pytest.raises(BootloaderInvocationError):
        loader.boot_targets()


@pytest.mark.parametrize("selector", ["0", TOP, f"gnulinux-simple-{DEVICE}"])
def test_same_header_in_external_entry_is_not_local(loader: Adapter, selector: str) -> None:
    _select(loader, selector)
    path = Path(loader.grub_cfg_path)
    path.write_bytes((_entry(NEW, "simple") + _menu()).encode())
    with pytest.raises(BootloaderInvocationError):
        loader.boot_targets()
    _select(loader, "1")
    assert loader.boot_targets()[0].kernel.name == f"vmlinuz-{NEW}"


def test_ambiguous_parent_and_child_names_refuse_even_when_one_target_is_local(loader: Adapter) -> None:
    path = Path(loader.grub_cfg_path)
    path.write_bytes((f"submenu '{ADV}' {{\n" + _entry(NEW, "simple") + "}\n" + _menu()).encode())
    _select(loader, f"{ADV}>{OLD_ID}")
    with pytest.raises(BootloaderInvocationError):
        loader.boot_targets()
    path.write_bytes(_menu().replace(OLD_ID, f"gnulinux-{NEW}-advanced-{DEVICE}").encode())
    _select(loader, f"1>gnulinux-{NEW}-advanced-{DEVICE}")
    with pytest.raises(BootloaderInvocationError):
        loader.boot_targets()


def test_unchanged_lf_and_crlf_menu_paths_with_explicit_id_and_escaped_title(loader: Adapter) -> None:
    path = Path(loader.grub_cfg_path)
    menu = _menu().replace(ADV, "Linux > older").replace(f"$menuentry_id_option '{OLD_ID}'", "--id=old")
    for linebreak in ["\n", "\r\n"]:
        path.write_bytes(menu.replace("\n", linebreak).encode())
        _select(loader, "Linux >> older>old")
        assert loader.boot_targets()[0].kernel.name == f"vmlinuz-{OLD}"


def test_duplicate_or_incomplete_local_section_refused(loader: Adapter) -> None:
    path = Path(loader.grub_cfg_path)
    for menu in [_menu() * 2, _menu().replace("}\n### END", "### END")]:
        path.write_bytes(menu.encode())
        with pytest.raises(BootloaderInvocationError):
            loader.boot_targets()


def _header(*defaults: str) -> bytes:
    setting = "\n".join(f'   set default="{value}"' for value in defaults)
    return (
        '### BEGIN /etc/grub.d/00_header ###\n'
        'if [ "${next_entry}" ]; then\n   set default="${next_entry}"\nelse\n'
        f"{setting}\nfi\n"
        '### END /etc/grub.d/00_header ###\n'
    ).encode()


def test_generated_header_includes_later_distribution_overrides(loader: Adapter) -> None:
    path = Path(loader.grub_cfg_path)
    _select(loader, "0")
    path.write_bytes(_header("1>2") + _menu().encode())
    assert loader.boot_targets()[0].kernel.name == f"vmlinuz-{OLD}"
    path.write_bytes(_header("${saved_entry}") + _menu().encode())
    env = path.with_name("grubenv")
    env.write_bytes(b"saved_entry=1>2\n")
    assert loader.boot_targets()[0].kernel.name == f"vmlinuz-{OLD}"
    env.write_bytes(b"next_entry=1>0\nsaved_entry=1>2\n")
    assert loader.boot_targets()[0].kernel.name == f"vmlinuz-{NEW}"
    path.write_bytes(_header("1>2", "0") + _menu().encode())
    with pytest.raises(BootloaderInvocationError):
        loader.boot_targets()


def test_static_header_does_not_read_an_unused_one_time_entry(loader: Adapter) -> None:
    path = Path(loader.grub_cfg_path)
    path.write_bytes(b'### BEGIN /etc/grub.d/00_header ###\nset default="0"\n'
                     b'### END /etc/grub.d/00_header ###\n' + _menu().encode())
    path.with_name("grubenv").write_bytes(b"next_entry=1>2\n")
    assert loader.boot_targets()[0].kernel.name == f"vmlinuz-{NEW}"


def _defaults(loader: Adapter, *args: str) -> Path:
    generator = loader._grub_d_recovery_path().with_name("10_linux")
    generator.parent.mkdir()
    generator.touch(mode=0o755)
    path = Path(loader.grub_default_path)
    path.write_bytes(boot._rewrite_managed_block("GRUB_DEFAULT=0\n", list(args)).encode())
    return path


@pytest.mark.parametrize(("source", "generated"), [
    ("drm.edid_firmware=DP-1:edid/manual.bin", KEY),
    ("", KEY),
    (KEY, f"{KEY},{OTHER}"),
    (f"{KEY},{OTHER}", KEY),
    (KEY, f"-- {KEY}"),
])
def test_grub_mapping_drift_prevents_preflight_and_writes(loader: Adapter, source: str, generated: str) -> None:
    defaults = _defaults(loader, *source.split())
    cfg = Path(loader.grub_cfg_path)
    cfg.write_bytes(_menu().replace(KEY, generated).encode())
    before = defaults.read_bytes(), cfg.read_bytes()
    with patch.object(boot, "_run") as run:
        for action in (loader.preflight, loader.add_kernel_arg, loader.remove_kernel_arg):
            with pytest.raises(BootloaderInvocationError, match="disagree"):
                action(KEY)
        run.assert_not_called()
    assert (defaults.read_bytes(), cfg.read_bytes()) == before


def test_grub_rechecks_all_normal_entries_after_preflight(loader: Adapter) -> None:
    defaults = _defaults(loader, KEY)
    loader.preflight(KEY)
    cfg = Path(loader.grub_cfg_path)
    old = f"vmlinuz-{OLD} root=UUID={DEVICE} ro {KEY}"
    cfg.write_bytes(_menu().replace(old, f"{old},{OTHER}", 1).encode())
    before = defaults.read_bytes(), cfg.read_bytes()
    with patch.object(boot, "_run") as run, loader.transaction():
        with pytest.raises(BootloaderInvocationError, match="disagree"):
            loader.remove_kernel_arg(KEY)
        run.assert_not_called()
    assert (defaults.read_bytes(), cfg.read_bytes()) == before


def test_grub_matching_manual_selector_cannot_be_claimed(loader: Adapter) -> None:
    manual = "drm.edid_firmware=DP-1:edid/manual.bin"
    defaults = _defaults(loader, manual)
    Path(loader.grub_cfg_path).write_bytes(_menu().replace(KEY, manual).encode())
    before = defaults.read_bytes()
    with patch.object(boot, "_run") as run, pytest.raises(BootloaderInvocationError, match="Conflicting"):
        loader.preflight(KEY)
    run.assert_not_called()
    assert defaults.read_bytes() == before


def test_grub_regeneration_losing_another_connector_rolls_back(loader: Adapter) -> None:
    both = f"{KEY},{OTHER}"
    defaults = _defaults(loader, both)
    cfg = Path(loader.grub_cfg_path)
    cfg.write_bytes(_menu().replace(KEY, both).encode())
    before = defaults.read_bytes(), cfg.read_bytes()

    def lose_both(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        cfg.write_bytes(_menu().replace(KEY, "").encode())
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with (
        patch.object(boot, "_run", side_effect=lose_both) as run,
        pytest.raises(BootloaderInvocationError, match="disagree"),
        loader.transaction(),
    ):
        loader.remove_kernel_arg(KEY)
    run.assert_called_once()
    assert (defaults.read_bytes(), cfg.read_bytes()) == before


def test_grub_shared_alias_refuses_second_assignment_after_quoted_separator(loader: Adapter) -> None:
    alias = f"drm.edid-firmware={OTHER}"
    defaults = _defaults(loader, alias)
    cfg = Path(loader.grub_cfg_path)
    cfg.write_bytes(_menu().replace(KEY, f"'drm.edid_firmware={OTHER}' '--' {KEY}").encode())
    before = defaults.read_bytes(), cfg.read_bytes()
    # A loadable DRM module can receive the second assignment through libkmod.
    assert loader.has_kernel_arg(alias) is None and loader.has_kernel_arg(KEY) is None
    with patch.object(boot, "_run") as run:
        for action in (loader.preflight, loader.add_kernel_arg):
            with pytest.raises(BootloaderInvocationError, match="after --"):
                action(KEY)
        run.assert_not_called()
    assert (defaults.read_bytes(), cfg.read_bytes()) == before


def test_grub_shared_alias_survives_add_and_removal(loader: Adapter) -> None:
    alias = f"drm.edid-firmware={OTHER}"
    defaults = _defaults(loader, alias)
    original = defaults.read_bytes()
    cfg = Path(loader.grub_cfg_path)
    script = loader._grub_d_recovery_path()
    script.write_bytes(boot._render_grub_d_recovery_script("drm.edid_firmware=").encode())
    script.chmod(0o755)

    def generate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        (mapping,) = boot._extract_managed_args(defaults.read_text())
        effective = mapping.replace("edid-firmware", "edid_firmware")
        regular = _menu().replace(KEY, f"'{effective}' '--' init-note=keep")
        recovery = "".join(_entry(release, "advanced") for release in (NEW, OLD))
        recovery = recovery.replace(KEY, "'--' init-note=keep").replace("gnulinux-", "edid-wizard-gnulinux-")
        cfg.write_bytes((
            regular + f"### BEGIN /etc/grub.d/{script.name} ###\n{recovery}### END /etc/grub.d/{script.name} ###\n"
        ).encode())
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    generate([])
    with patch.object(boot, "_run", side_effect=generate) as run, loader.transaction():
        loader.preflight(KEY)
        assert loader.has_kernel_arg(KEY) is False
        loader.add_kernel_arg(KEY)
        assert loader.has_kernel_arg(KEY) and loader.has_kernel_arg(alias)
        loader.remove_kernel_arg(KEY)
        loader.remove_recovery_entry()
        assert loader.has_kernel_arg(KEY) is False and loader.has_kernel_arg(alias)
        assert loader.has_recovery_entry()
        assert run.call_count == 2
    updated = defaults.read_text()
    assert boot._GRUB_MENU_BEGIN in updated and "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu" in updated
    assert boot._rewrite_grub_menu_block(updated, active=False).encode() == original and script.exists()


def test_update_initramfs_binds_each_local_release_once_and_rolls_back_both(tmp_path: Path, loader: Adapter) -> None:
    _select(loader, "1>2")
    original = {
        f"vmlinuz-{OLD}": b"previous kernel",
        f"vmlinuz-{NEW}": b"current kernel",
        f"initrd.img-{OLD}": b"previous image",
        "intel-ucode.img": b"early microcode",
        "initrd.img-6.1.1": b"unrelated",
    }
    for name, data in original.items():
        (tmp_path / name).write_bytes(data)
    update = images.UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))
    candidates: list[images.InitramfsBackend] = [images.DracutBackend(conf_d=str(tmp_path / "conf.d")), update]
    with pytest.raises(NoSupportedInitramfsError, match="existing regular initrd"):
        images.select_image_backend(loader, candidates)
    original[f"initrd.img-{NEW}"] = b"current image"
    (tmp_path / f"initrd.img-{NEW}").write_bytes(b"current image")
    selected = images.select_image_backend(loader, candidates)
    assert selected is update and selected.target_kernel_releases() == (OLD, NEW)
    rebuilt = []

    def build(cmd):
        release = (OLD, NEW)[len(rebuilt)]
        assert cmd == ["update-initramfs", "-u", "-k", release, "-b", str(tmp_path)]
        rebuilt.append(release)
        (tmp_path / f"initrd.img-{release}").write_bytes(b"new contents")
        return subprocess.CompletedProcess(cmd, int(release == NEW), b"", b"failed on second image")

    with (
        patch.object(images._subproc, "find_executable", side_effect=lambda name: name),
        patch.object(images, "_run", side_effect=build),
        pytest.raises(InitramfsRegenerateError, match="second image"),
    ):
        selected.regenerate()
    assert rebuilt == [OLD, NEW]
    assert {name: (tmp_path / name).read_bytes() for name in original} == original
