"""Cross-adapter regression tests. Never use installed loaders or device files."""

from __future__ import annotations

import bz2
import gzip
import json
import lzma
import os
import stat
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path, PurePosixPath
from unittest.mock import patch

import pytest

from edid_wizard import _boot_files as files
from edid_wizard import _bootloader_backends as boot
from edid_wizard import _initramfs_backends as images
from edid_wizard._errors import BootloaderInvocationError, InitramfsRegenerateError, NoSupportedInitramfsError
from tests.persist_lab import clean_kernel

DP = "drm.edid_firmware=DP-1:edid/card0-DP-1.bin"
HDMI = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
FILE = "/lib/firmware/edid/card0-DP-1.bin"
PREFIX = "drm.edid_firmware="


@pytest.fixture(autouse=True)
def no_host_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args, **kwargs):
        pytest.fail("unexpected external command")

    monkeypatch.setattr(boot._subproc, "run", refused)


def _backend(tmp_path: Path, text: str, *, selected: str = "local.conf"):
    entries = tmp_path / "loader" / "entries"
    entries.mkdir(parents=True)
    entry = entries / selected
    entry.write_bytes(text.encode())
    return (
        boot.SystemdBootBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(tmp_path / "plugins"),
            selected_entry=selected,
        ),
        entry,
    )


def _ok(cmd: list[str]):
    return subprocess.CompletedProcess(cmd, 0, b"", b"")


def test_bls_ownership_multiple_options_and_noop(tmp_path: Path) -> None:
    original = (
        "title Display\r\nmachine-id local\r\nlinux /vmlinuz\r\n"
        'options root=UUID=a test="left  right"\r\n\toptions\tro quiet\r\n'
    )
    backend, entry = _backend(tmp_path, original)
    foreign = entry.with_name("foreign.conf")
    foreign.write_bytes(original.replace("local", "foreign").replace("UUID=a", "UUID=b").encode())
    foreign_data = foreign.read_bytes()
    backend.remove_kernel_arg(DP)
    assert entry.read_bytes() == original.encode()
    for arg in (DP, HDMI):
        backend.preflight(arg)
        backend.add_kernel_arg(arg)
        backend.install_recovery_entry(PREFIX)
    assert entry.read_bytes().count(PREFIX.encode()) == 1
    assert 'test="left  right"' in entry.read_text()
    assert backend.has_kernel_arg(DP) and backend.has_kernel_arg(HDMI)
    assert not backend.has_kernel_arg(DP.split(":")[1])
    sibling = entry.with_name("local-edid-recovery.conf")
    safe = sibling.read_bytes()
    assert PREFIX.encode() not in safe
    assert backend.has_recovery_entry()
    backend.remove_kernel_arg(DP)
    backend.remove_recovery_entry()
    assert sibling.read_bytes() == safe
    assert backend.has_recovery_entry()
    assert HDMI in entry.read_text() and not backend.has_kernel_arg(DP)
    assert DP.split("=")[1] not in backend._plugin.read_text()
    backend.remove_kernel_arg(HDMI)
    backend.remove_recovery_entry()
    assert not sibling.exists() and not backend._plugin.exists()
    assert entry.read_bytes() == original.encode() and foreign.read_bytes() == foreign_data


def test_absent_remove_preserves_existing_recovery(tmp_path: Path) -> None:
    backend, entry = _backend(tmp_path, "linux /v\noptions ro\n")
    backend.add_kernel_arg(DP)
    backend.install_recovery_entry(PREFIX)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    backend.remove_kernel_arg(HDMI)
    backend.remove_recovery_entry()
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert entry.read_text().count(DP) == 1


@pytest.mark.parametrize("kind", [boot.SystemdBootBackend, boot.GrubbyBackend])
@pytest.mark.parametrize("other", ["", DP.replace("card0", "card1")])
def test_bls_disagreed_mappings_cannot_be_promoted_to_shared_hook(tmp_path: Path, kind, other: str) -> None:
    _, first = _backend(tmp_path, f"linux /v1\noptions root=a {DP}\n")
    second = first.with_name("second.conf")
    second.write_bytes(f"linux /v2\noptions root=a {other}\n".encode())
    loader = kind(entries_dir=str(first.parent), kernel_install_dir=str(tmp_path / "plugins"))
    before = {p: p.read_bytes() for p in (first, second)}
    for action in (loader.preflight, loader.add_kernel_arg, loader.remove_kernel_arg):
        with pytest.raises(BootloaderInvocationError, match="disagree"):
            action(HDMI)
    assert not loader.has_recovery_entry()
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("kind", [boot.SystemdBootBackend, boot.GrubbyBackend])
def test_bls_shared_hook_retains_other_display_on_drift_and_retry(tmp_path: Path, kind) -> None:
    _, first = _backend(tmp_path, "machine-id local\nlinux /v1\noptions root=a quiet\n")
    second = first.with_name("second.conf")
    second.write_bytes(b"machine-id local\nlinux /v2\noptions root=a rd.luks.uuid=key\n")
    foreign = first.with_name("foreign.conf")
    foreign.write_bytes(b"machine-id other\nlinux /foreign\noptions root=b ro\n")
    loader = kind(
        entries_dir=str(first.parent), kernel_install_dir=str(tmp_path / "plugins"), selected_entry=first.name,
    )
    original = {p: p.read_bytes() for p in (first, second, foreign)}
    for arg in (DP, HDMI):
        loader.preflight(arg)
        loader.add_kernel_arg(arg)
        loader.install_recovery_entry(PREFIX)
    saved = {p: p.read_bytes() for p in (first, second)}
    for p in saved:
        p.write_bytes(saved[p].replace(DP.encode() + b",", PREFIX.encode()))
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert not loader.has_recovery_entry()
    for action in (loader.preflight, loader.add_kernel_arg, loader.remove_kernel_arg):
        with pytest.raises(BootloaderInvocationError, match="hook.*disagree"):
            action(HDMI)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
    for p, data in saved.items():
        p.write_bytes(data)
    assert loader.has_recovery_entry()
    loader.remove_kernel_arg(HDMI)
    loader.remove_recovery_entry()
    assert loader.has_recovery_entry() and loader.has_kernel_arg(DP)
    assert not loader.has_kernel_arg(HDMI)
    loader.remove_kernel_arg(DP)
    loader.remove_recovery_entry()
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == original


def test_boot_counter_collision_and_recovery_option_drift(tmp_path: Path) -> None:
    loader, entry = _backend(tmp_path, "linux /v\noptions root=a rd.luks.uuid=first\n")
    loader.add_kernel_arg(DP)
    loader.install_recovery_entry(PREFIX)
    sibling = loader._sibling(entry)
    saved = sibling.read_bytes()
    changed = saved.replace(b"uuid=first", b"uuid=second")
    sibling.write_bytes(changed)
    assert not loader.has_recovery_entry()
    sibling.write_bytes(saved)
    other = entry.with_name("local+3-1.conf")
    other.write_bytes(entry.read_bytes().replace(b"uuid=first", b"uuid=second"))
    with pytest.raises(BootloaderInvocationError, match="share a recovery file"):
        loader.preflight(HDMI)
    assert not loader.has_recovery_entry()
    assert sibling.read_bytes() == saved


def _run_bls_hook(loader, root: Path, name: str, event: str = "add") -> None:
    env = {"KERNEL_INSTALL_BOOT_ROOT": str(root), "KERNEL_INSTALL_ENTRY_NAME": name}
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(sys, "argv", ["hook", event, "6.2"]),
        patch.object(os, "fchmod", create=True) if os.name != "posix" else nullcontext(),
        patch.object(subprocess, "check_output", side_effect=AssertionError("Host call")),
    ):
        exec(compile(loader._plugin.read_text(), "kernel-install", "exec"), {})


def test_kernel_install_preserves_rescue_and_future_kernel_ownership(tmp_path: Path) -> None:
    loader, entry = _backend(tmp_path, "machine-id local\nlinux /v\noptions root=a rootflags=subvol=root\n")
    loader.add_kernel_arg(DP)
    loader.install_recovery_entry(PREFIX)
    rescue = entry.with_name("local-0-rescue.conf")
    original = b"machine-id local\nlinux /v-rescue\noptions root=a rootflags=subvol=root\n"
    rescue.write_bytes(original)
    for event in ("add", "remove"):
        with pytest.raises(SystemExit) as exited:
            _run_bls_hook(loader, tmp_path, rescue.stem, event)
        assert exited.value.code == 0
        assert rescue.read_bytes() == original and not loader._sibling(rescue).exists()
    future = entry.with_name("local-6.2+3-0.conf")
    content = b"machine-id local\nlinux /v2\noptions root=a rootflags=subvol=root ro -- root=init\n"
    for key, value in ((b"local", b"other"), (b"root=a", b"root=b"), (b"subvol=root", b"subvol=other")):
        foreign = content.replace(key, value)
        future.write_bytes(foreign)
        with pytest.raises(SystemExit, match="does not belong"):
            _run_bls_hook(loader, tmp_path, "local-6.2")
        assert future.read_bytes() == foreign and not loader._sibling(future).exists()
    future.write_bytes(content)
    _run_bls_hook(loader, tmp_path, future.stem)
    assert loader.has_kernel_arg(DP) and loader.has_recovery_entry()
    sibling = loader._sibling(future)
    saved = sibling.read_bytes()
    foreign = saved.replace(b"root=a", b"root=b")
    sibling.write_bytes(foreign)
    for event in ("add", "remove"):
        with pytest.raises(SystemExit, match="does not belong"):
            _run_bls_hook(loader, tmp_path, "local-6.2", event)
        assert sibling.read_bytes() == foreign
    sibling.write_bytes(saved)
    loader.remove_kernel_arg(DP)
    loader.remove_recovery_entry()
    assert rescue.read_bytes() == original and future.read_bytes() == content
    assert not loader._plugin.exists() and not sibling.exists()


def test_rejects_ambiguous_and_uneditable_roots(tmp_path: Path) -> None:
    backend, entry = _backend(tmp_path, "efi /UKI.efi\noptions quiet\n")
    with pytest.raises(BootloaderInvocationError, match="No editable"):
        backend.add_kernel_arg(DP)
    entry.write_bytes(b"linux /kernel\noptions root=a\n")
    entry.with_name("foreign.conf").write_bytes(b"linux /kernel\noptions root=b\n")
    ambiguous = boot.SystemdBootBackend(entries_dir=str(entry.parent))
    with pytest.raises(BootloaderInvocationError, match="Multiple installations"):
        ambiguous.add_kernel_arg(DP)
    assert ambiguous.has_kernel_arg(DP) is None
    assert entry.read_bytes() == b"linux /kernel\noptions root=a\n"


def test_selected_bootctl_default_and_local_identity(tmp_path: Path) -> None:
    backend, entry = _backend(tmp_path, "machine-id host\nlinux /v\noptions root=a\n")
    other = entry.with_name("unrelated.conf")
    other.write_bytes(b"machine-id foreign\nlinux /v\noptions root=b\n")
    backend = boot.SystemdBootBackend(kernel_install_dir=str(tmp_path / "plugins"))
    read_text = boot._text

    cmdline = "root=a"

    def local_text(p: Path) -> str:
        if p == Path("/etc/machine-id"):
            return "host"
        if p == Path("/proc/cmdline"):
            return cmdline
        assert p.is_relative_to(tmp_path)
        return read_text(p)

    def result(cmd, context):
        if "--print-boot-path" in cmd:
            return str(tmp_path).encode()
        return json.dumps([{"type": "type1", "path": str(selected), "isDefault": True}]).encode()

    with patch.object(boot, "_check_call", side_effect=result), patch.object(boot, "_text", side_effect=local_text):
        selected = other
        with pytest.raises(BootloaderInvocationError, match="current installation"):
            backend.add_kernel_arg(DP)
        selected = entry
        for flags in ("subvol=other", "ro,subvolid=5"):
            cmdline = f"root=a rootflags={flags}"
            with pytest.raises(BootloaderInvocationError, match="current installation"):
                backend.add_kernel_arg(DP)
        cmdline = "root=a"
        backend.add_kernel_arg(DP)
        assert backend.has_kernel_arg(DP) is True
    assert other.read_bytes() == b"machine-id foreign\nlinux /v\noptions root=b\n"


def test_exact_mapping_and_kernel_precedence() -> None:
    merged = DP + "," + HDMI.split("=")[1]
    assert boot.kernel_arg_present(merged, DP)
    assert boot.kernel_arg_present(merged, HDMI)
    assert not boot.kernel_arg_present(DP + " " + HDMI, DP)
    assert not boot.kernel_arg_present(DP + ".old", DP)
    assert not boot.kernel_arg_present(DP.replace("DP-1:", "DP-2:"), DP)
    assert not boot.kernel_arg_present('test="two  words" -- ' + DP, DP)
    assert not boot.kernel_arg_present(DP + ",DP-10:edid/X", PREFIX + "DP-10:edid/X")
    assert boot.kernel_arg_present('test="two  words" ' + DP + " -- extra", DP)


def test_quotes_and_legacy_duplicate_mappings(tmp_path: Path) -> None:
    backend, entry = _backend(tmp_path, f'linux /v\noptions {DP} test="x  y"\noptions {HDMI}\n')
    backend.add_kernel_arg(HDMI)
    assert entry.read_text().count(PREFIX) == 1
    assert backend.has_kernel_arg(DP) and backend.has_kernel_arg(HDMI)
    assert 'test="x  y"' in entry.read_text()
    with pytest.raises(BootloaderInvocationError, match="Ambiguous"):
        backend.add_kernel_arg(PREFIX + "DP-10:edid/card0-DP-10.bin")


def test_second_write_and_later_backend_failure_restore_all(tmp_path: Path) -> None:
    original = b"linux /v\noptions quiet\n"
    backend, first = _backend(tmp_path, original.decode())
    second = first.with_name("second.conf")
    second.write_bytes(original)
    real = files.atomic_write

    def fault(path: Path, data: bytes, **kwargs) -> None:
        if path == second:
            raise OSError("injected short write")
        real(path, data, **kwargs)

    with patch.object(files, "atomic_write", side_effect=fault), pytest.raises(BootloaderInvocationError):
        backend.add_kernel_arg(DP)
    assert first.read_bytes() == second.read_bytes() == original
    with pytest.raises(RuntimeError), backend.transaction():
        backend.add_kernel_arg(DP)
        backend.install_recovery_entry(PREFIX)
        raise RuntimeError("late error")
    assert first.read_bytes() == second.read_bytes() == original
    assert {p for p in tmp_path.rglob("*") if p.is_file()} == {first, second}


def test_rollback_failure_keeps_the_independent_copy(tmp_path: Path) -> None:
    original = b"linux /v\noptions quiet\n"
    backend, entry = _backend(tmp_path, original.decode())
    replace = os.replace

    def fault(src, dest):
        if Path(src).name.startswith(".edid-rollback-"):
            raise OSError("cannot restore")
        return replace(src, dest)

    with (
        patch.object(os, "replace", side_effect=fault),
        pytest.raises(files.BootRollbackError) as error,
        backend.transaction(),
    ):
        backend.add_kernel_arg(HDMI)
        raise RuntimeError("build failed")
    (saved,) = entry.parent.glob(".edid-rollback-*")
    assert error.value.rollback_failed and str(saved) in str(error.value)
    assert saved.read_bytes() == original


@pytest.mark.parametrize("kind", [boot.UpdateGrubBackend, boot.GrubMkconfigBackend])
def test_grub_shared_recovery_and_removal_retry(tmp_path: Path, kind) -> None:
    default = tmp_path / "defaults"
    original = b"GRUB_DEFAULT=0\n"
    default.write_bytes(original)
    backend = kind(grub_default_path=str(default), grub_d_dir=str(tmp_path / "grub.d"))
    menu = Path(backend.grub_cfg_path)
    script = backend._grub_d_recovery_path()

    def generate(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        args = " ".join(boot._extract_managed_args(default.read_text()))
        sections = [("10_linux", args)]
        if script.exists():
            sections.append((script.name, ""))
        menu.write_bytes("".join(
            f"### BEGIN /etc/grub.d/{name} ###\nmenuentry '{name}' {{\n"
            f" linux /vmlinuz root=local {options}\n initrd /initrd\n}}\n### END /etc/grub.d/{name} ###\n"
            for name, options in sections
        ).encode())
        return _ok(cmd)

    with patch.object(boot, "_run", side_effect=generate):
        backend.add_kernel_arg(DP)
        backend.add_kernel_arg(HDMI)
        backend.install_recovery_entry(PREFIX)
        assert default.read_text().count(PREFIX) == 1
        backend.remove_kernel_arg(DP)
        backend.remove_recovery_entry()
        assert backend.has_recovery_entry()
        assert HDMI in default.read_text()
    with patch.object(boot, "_run", side_effect=PermissionError), pytest.raises(PermissionError):
        backend.remove_kernel_arg(HDMI)
    assert HDMI in default.read_text()
    with patch.object(boot, "_run", side_effect=generate):
        backend.remove_kernel_arg(HDMI)
        backend.remove_recovery_entry()
    assert not backend._grub_d_recovery_path().exists()
    assert default.read_bytes() == original


def _record(name: str, data: bytes, *, mode: int = 0o100644) -> bytes:
    raw = name.encode() + b"\0"
    fields = (1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(raw), 0)
    body = b"070701" + b"".join(f"{v:08x}".encode() for v in fields) + raw
    return body + bytes(-len(body) % 4) + data + bytes(-len(data) % 4)


def _parents(name: str) -> bytes:
    return b"".join(
        _record(str(parent), b"", mode=0o040755) for parent in reversed(PurePosixPath(name).parents) if parent.parts
    )


def _firmware_record(name: str, data: bytes) -> bytes:
    return _parents(name) + _record(name, data)


def _archive(content: bytes | None, *, merged: bool = True) -> bytes:
    body = _record("init", b"valid")
    if merged:
        body += _record("lib", b"usr/lib", mode=0o120777)
    if content is not None:
        body += _firmware_record("usr" + FILE if merged else FILE.lstrip("/"), content)
    return body + _record("TRAILER!!!", b"")


@pytest.mark.parametrize("compress", [gzip.compress, bz2.compress, lzma.compress, bytes])
def test_image_verification_checks_actual_payload(tmp_path: Path, compress) -> None:
    backend, _ = _backend(tmp_path, "linux /vmlinuz-6\ninitrd /intel-ucode.img\ninitrd /initramfs-6.img\noptions ro\n")
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    (tmp_path / "intel-ucode.img").write_bytes(_record("kernel/x86/microcode", b"early"))
    image = tmp_path / "initramfs-6.img"
    early = _record("kernel/x86/microcode", b"early") + _record("TRAILER!!!", b"") + bytes(100)
    image.write_bytes(early + compress(_archive(b"A" * 512)))
    selected = images.select_image_backend(backend, [images.DracutBackend(conf_d=str(tmp_path / "dracut"))])
    with patch.object(Path, "read_bytes", return_value=b"A" * 512):
        assert selected.verify_firmware_file(FILE) is True
        image.write_bytes(early + compress(_archive(b"B" * 512)))
        assert selected.verify_firmware_file(FILE) is None
        image.write_bytes(early + compress(_archive(None)))
        assert selected.verify_firmware_file(FILE) is False
        image.write_bytes(early + compress(_archive(None))[:8])
        assert selected.verify_firmware_file(FILE) is None


def test_same_inode_size_and_timestamp_do_not_reuse_old_firmware(tmp_path: Path) -> None:
    image = tmp_path / "initramfs-6.img"
    image.write_bytes(_archive(b"A" * 512))
    backend = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    assert backend.bind_images((image,))
    identity = images._image_identity(image)
    with (
        patch.object(images, "_image_identity", return_value=identity),
        patch.object(Path, "read_bytes", return_value=b"A" * 512),
    ):
        assert backend.verify_firmware_file(FILE) is True
        image.write_bytes(_archive(b"B" * 512))
        assert backend.verify_firmware_file(FILE) is None
        image.write_bytes(_archive(b"A" * 512))
        assert backend.verify_firmware_file(FILE) is True


@pytest.mark.parametrize(("name", "target"), [
    ("lib", b"usr/lib"),
    ("./lib", b"/usr/lib"),
    ("lib", b"./usr/lib/"),
    ("lib", b"usr/lib\0"),
    ("lib/firmware", b"../usr/lib/firmware"),
    ("/lib/firmware", b"/usr/lib/firmware"),
])
def test_merged_usr_firmware_needs_an_archive_link(tmp_path: Path, name: str, target: bytes) -> None:
    backend = images.DracutBackend(conf_d=str(tmp_path / "conf"))
    image = tmp_path / "initramfs-6.img"
    assert backend.bind_images((image,))
    payload = b"A" * 128
    link = _parents(name.lstrip("/")) + _record(name, target, mode=0o120777)
    body = _firmware_record("usr" + FILE, payload) + _archive(None, merged=False)
    with patch.object(Path, "read_bytes", return_value=payload):
        for contents in (link + gzip.compress(body), gzip.compress(body + link)):
            image.write_bytes(contents)
            assert backend.verify_firmware_file(FILE) is True


def test_unreachable_usr_firmware_is_neither_verified_nor_assumed_absent(tmp_path: Path) -> None:
    backend = images.DracutBackend(conf_d=str(tmp_path / "conf"))
    image = tmp_path / "initramfs-6.img"
    assert backend.bind_images((image,))
    payload = b"A" * 128
    body = _firmware_record("usr" + FILE, payload) + _archive(None, merged=False)
    link = _record("lib", b"usr/lib", mode=0o120777)
    with patch.object(Path, "read_bytes", return_value=payload):
        for contents in (
            body,
            _record("lib", b"usr/lib") + body,
            _record("lib", b"", mode=0o040755) + body,
            _record("lib", b"usr/lib64", mode=0o120777) + body,
            _record("lib", b"", mode=0o040755) + _record("lib/firmware", b"usr/lib/firmware", mode=0o120777) + body,
            link + body + _record("lib", b"elsewhere", mode=0o120777),
            link + _record("usr" + FILE, payload) + _parents("usr" + FILE) + _archive(None, merged=False),
        ):
            image.write_bytes(contents)
            assert backend.verify_firmware_file(FILE) is None
        # With two independent trees, only /lib is on the kernel search path.
        image.write_bytes(_firmware_record("usr" + FILE, b"B" * 128) + _archive(payload, merged=False))
        assert backend.verify_firmware_file(FILE) is True


def test_reviewed_image_releases_recheck_boot_inputs(tmp_path: Path) -> None:
    loader, entry = _backend(tmp_path, "linux /vmlinuz-6\ninitrd /initramfs-6.img\noptions ro\n")
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    image = tmp_path / "initramfs-6.img"
    image.write_bytes(_archive(None))
    builder = images.select_image_backend(loader, [images.DracutBackend(conf_d=str(tmp_path / "conf"))])
    assert builder.target_image_releases() == ((image, "6"),)
    (tmp_path / "vmlinuz-7").write_bytes(b"next kernel")
    entry.write_bytes(entry.read_bytes().replace(b"vmlinuz-6", b"vmlinuz-7"))
    with pytest.raises(InitramfsRegenerateError, match="changed"):
        builder.target_image_releases()


def test_regeneration_rollback_restores_inputs_and_output(tmp_path: Path) -> None:
    backend, entry = _backend(tmp_path, "linux /vmlinuz-6\ninitrd /initramfs-6.img\noptions ro\n")
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    original = entry.read_bytes()
    image = tmp_path / "initramfs-6.img"
    image.write_bytes(b"old")
    builder = images.select_image_backend(backend, [images.DracutBackend(conf_d=str(tmp_path / "dracut"))])

    def failed(cmd):
        assert Path(cmd[0]).name == "dracut" and cmd[1:] == ["--force", str(image), "6"]
        image.write_bytes(b"truncated")
        return subprocess.CompletedProcess(cmd, 1, b"", b"out of space")

    with (
        pytest.raises(InitramfsRegenerateError),
        patch.object(images, "_run", side_effect=failed),
        backend.transaction(),
        builder.transaction(FILE),
    ):
        backend.add_kernel_arg(DP)
        builder.register_firmware_file(FILE)
        backend.install_recovery_entry(PREFIX)
        builder.regenerate()
    assert image.read_bytes() == b"old" and entry.read_bytes() == original
    assert not builder.is_firmware_file_registered(FILE)
    assert not backend.has_recovery_entry()
    assert not list(tmp_path.rglob(".edid-rollback-*"))


def test_booster_preserves_single_original_scalar(tmp_path: Path) -> None:
    config = tmp_path / "booster.yaml"
    original = b"compression: zstd\r\nextra_files: '/keep,fsck' # local\r\nnetwork:\r\n  dhcp: true\r\n"
    config.write_bytes(original)
    backend = images.BoosterBackend(config_path=str(config))
    backend.unregister_firmware_file(FILE)
    assert config.read_bytes() == original
    backend.register_firmware_file(FILE)
    text = config.read_text()
    assert text.count("extra_files:") == 1
    assert "extra_files: /keep,fsck," + FILE in text
    assert backend.is_firmware_file_registered(FILE)
    backend.unregister_firmware_file(FILE)
    assert config.read_bytes() == original


def test_mkinitcpio_directory_drift_and_explicit_preset(tmp_path: Path) -> None:
    conf = tmp_path / "mkinitcpio.conf"
    conf.write_bytes(b"HOOKS=(base)\n")
    drop = tmp_path / "conf.d"
    presets = tmp_path / "presets"
    presets.mkdir()
    builder = images.MkinitcpioBackend(
        conf_path=str(conf),
        conf_d=str(drop),
        presets_dir=str(presets),
    )
    builder.register_firmware_file(FILE)
    drop.mkdir()
    assert builder.is_firmware_file_registered(FILE)
    builder.unregister_firmware_file(FILE)
    assert conf.read_bytes() == b"HOOKS=(base)\n"
    image = tmp_path / "initramfs-linux.img"
    image.write_bytes(b"original")
    preset = presets / "linux.preset"
    preset.write_text(f'ALL_config="{conf.as_posix()}"\nPRESETS=("default")\ndefault_image="{image.as_posix()}"\n')
    assert builder.bind_images((image,))
    builder.register_firmware_file(FILE)
    assert FILE in conf.read_text() and not list(drop.iterdir())
    with patch.object(images, "_run", side_effect=_ok) as runner:
        builder.regenerate()
    runner.assert_called_once_with(["mkinitcpio", "-p", str(preset)])


def test_choose_booster_instead_of_first_command(tmp_path: Path) -> None:
    backend, _ = _backend(tmp_path, "linux /vmlinuz-6.9\ninitrd /booster-linux.img\noptions ro\n")
    (tmp_path / "vmlinuz-6.9").write_bytes(b"test kernel")
    img = tmp_path / "booster-linux.img"
    img.write_bytes(b"old")
    modules = tmp_path / "modules"
    (modules / "6.9").mkdir(parents=True)
    (modules / "6.9" / "pkgbase").write_text("linux\n")
    candidates = [
        images.MkinitcpioBackend(presets_dir=str(tmp_path / "presets")),
        images.BoosterBackend(config_path=str(tmp_path / "booster.yaml"), modules_dir=str(modules)),
    ]
    assert images.select_image_backend(backend, candidates) is candidates[1]
    with pytest.raises(NoSupportedInitramfsError):
        images.select_image_backend(backend, candidates[:1])


def test_nonexecutable_and_commented_hooks(tmp_path: Path) -> None:
    d = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    i = images.UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))
    m = images.MkinitcpioBackend(
        conf_d=str(tmp_path / "m"),
        conf_path=str(tmp_path / "mk.conf"),
    )
    (tmp_path / "m").mkdir()
    for b in (d, i, m):
        b.register_firmware_file(FILE)
        assert b.is_firmware_file_registered(FILE)
        path = b._drop_in_path(FILE) if b is m else b._hook(FILE)[0]
        path.write_bytes(b"#" + path.read_bytes())
        assert not b.is_firmware_file_registered(FILE)
        with pytest.raises(InitramfsRegenerateError):
            b.unregister_firmware_file(FILE)
        path.unlink()
    if os.name == "posix":
        i.register_firmware_file(FILE)
        hook = i._hook(FILE)[0]
        hook.chmod(0o644)
        assert not i.is_firmware_file_registered(FILE)
        i.register_firmware_file(FILE)
        assert hook.stat().st_mode & 0o111


@pytest.mark.parametrize("kind", ["dracut", "update", "booster", "mkinitcpio"])
def test_bound_builder_reports_every_target_kernel_and_forgets_stale_results(tmp_path: Path, kind: str) -> None:
    first, other = "6.12.42-1-amd64", "6.18.0-rc2+"
    backend: images._ImageBackend
    if kind == "dracut":
        backend = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
        selected = (tmp_path / f"initramfs-{first}.img", tmp_path / first / "initrd", tmp_path / other / "initramfs")
    elif kind == "update":
        backend = images.UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))
        selected = (tmp_path / f"initrd.img-{first}", tmp_path / f"initrd.img-{other}")
    elif kind == "booster":
        modules = tmp_path / "modules"
        for release, name in [(first, "linux"), (other, "linux-testing")]:
            (modules / release).mkdir(parents=True)
            (modules / release / "pkgbase").write_text(name + "\n")
        backend = images.BoosterBackend(config_path=str(tmp_path / "booster.yaml"), modules_dir=str(modules))
        selected = (tmp_path / "booster-linux.img", tmp_path / f"booster-{other}.img")
    else:
        backend = images.MkinitcpioBackend(presets_dir=str(tmp_path))
        selected = (tmp_path / "initramfs-linux.img",)
        fallback = tmp_path / "initramfs-linux-fallback.img"
        (tmp_path / "linux.preset").write_text(
            f'ALL_kver="{first}"\nPRESETS=("default" "fallback")\n'
            f'default_image="{selected[0].as_posix()}"\n'
            f'fallback_image="{fallback.as_posix()}"\nfallback_kver="{other}"\n'
        )
    with pytest.raises(NoSupportedInitramfsError):
        backend.target_kernel_releases()
    assert backend.bind_images(selected)
    assert backend.target_kernel_releases() == (first, other)
    outputs = (*selected, fallback) if kind == "mkinitcpio" else selected
    assert backend.target_image_releases() == tuple((p, other if p == outputs[-1] else first) for p in outputs)
    assert not backend.bind_images((tmp_path / "unknown.img",))
    with pytest.raises(NoSupportedInitramfsError):
        backend.target_kernel_releases()
    with pytest.raises(NoSupportedInitramfsError):
        backend.target_image_releases()


@pytest.mark.parametrize("error", ["", "missing", "no-signature", "pointer", "non-release", "unterminated"])
def test_mkinitcpio_kernel_image_header_controls_release(tmp_path: Path, error: str) -> None:
    release = "6.18.2-arch1-1"
    data = bytearray(0x800)
    data[0x1F1] = 3
    data[0x202:0x206] = b"HdrS" if error != "no-signature" else bytes(4)
    data[0x20E:0x210] = (0x600 if error == "pointer" else 0x100).to_bytes(2, "little")
    message = b"../invalid" if error == "non-release" else release.encode() + b" (builder@machine)"
    data[0x300:] = message.ljust(0x500, b"!" if error == "unterminated" else b"\0")
    kernel = tmp_path / "vmlinuz-linux"
    if error != "missing":
        kernel.write_bytes(data)
    output = tmp_path / "initramfs-linux.img"
    preset = tmp_path / "linux.preset"
    preset.write_text(f'ALL_kver="{kernel.as_posix()}"\nPRESETS=("default")\ndefault_image="{output.as_posix()}"\n')
    backend = images.MkinitcpioBackend(presets_dir=str(tmp_path))
    assert backend.bind_images((output,))
    if error:
        with pytest.raises(NoSupportedInitramfsError):
            backend.target_kernel_releases()
    else:
        assert backend.target_kernel_releases() == (release,)
        preset.write_text(preset.read_text().replace("vmlinuz-linux", "other-kernel"))
        with patch.object(images, "_run") as run, pytest.raises(InitramfsRegenerateError, match="changed"):
            backend.regenerate()
        run.assert_not_called()


@pytest.mark.parametrize("value", [None, "none", "$KERNELVERSION", "../../different", "linux"])
def test_unknown_mkinitcpio_release_is_not_the_running_kernel(tmp_path: Path, value: str | None) -> None:
    output = tmp_path / "initramfs-linux.img"
    preamble = "" if value is None else f'ALL_kver="{value}"\n'
    (tmp_path / "linux.preset").write_text(preamble + f'PRESETS=("default")\ndefault_image="{output.as_posix()}"\n')
    backend = images.MkinitcpioBackend(presets_dir=str(tmp_path))
    assert backend.bind_images((output,))
    with pytest.raises(NoSupportedInitramfsError):
        backend.target_kernel_releases()


@pytest.mark.parametrize("flag", ["-k 6.1", "--kernel=6.1"])
def test_mkinitcpio_options_cannot_redirect_target_kernel(tmp_path: Path, flag: str) -> None:
    output = tmp_path / "initramfs-linux.img"
    (tmp_path / "linux.preset").write_text(
        f'ALL_kver="6.18"\nPRESETS=("default")\ndefault_image="{output.as_posix()}"\ndefault_options="{flag}"\n'
    )
    backend = images.MkinitcpioBackend(presets_dir=str(tmp_path))
    with pytest.raises(InitramfsRegenerateError, match="safely target"):
        backend.bind_images((output,))


@pytest.mark.parametrize("prefix", ["updates/6", "updates", "6"])
@pytest.mark.parametrize("root", ["lib", "usr/lib"])
def test_image_shadow_cannot_verify_a_different_edid(tmp_path: Path, prefix: str, root: str) -> None:
    """The selected kernel resolves its updates and version folders first."""
    expected = b"A" * 512
    filename = f"{root}/firmware/{prefix}/edid/{Path(FILE).name}"
    image = tmp_path / "initramfs-6.img"
    archive = _archive(expected, merged=root == "usr/lib")
    image.write_bytes(archive)
    builder = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    assert builder.bind_images((image,))
    with patch.object(Path, "read_bytes", return_value=expected):
        for data, verdict in ((expected, True), (b"B" * 512, None)):
            other = _firmware_record(filename, data)
            for contents in (other + archive, archive + other):
                image.write_bytes(gzip.compress(contents))
                assert builder.verify_firmware_file(FILE) is verdict
        # An unmanaged copy cannot satisfy verification if the managed file was omitted.
        image.write_bytes(_firmware_record(filename, expected) + _archive(None, merged=root == "usr/lib"))
        assert builder.verify_firmware_file(FILE) is False
        image.write_bytes(_firmware_record(filename.replace(prefix + "/", "updates/16/"), b"B" * 512) + archive)
        assert builder.verify_firmware_file(FILE) is True


def test_firmware_preflight_checks_every_selected_release_before_install(tmp_path: Path, monkeypatch):
    from edid_wizard._errors import PersistError
    from edid_wizard.persist.firmware import _check_search_order

    monkeypatch.setattr("edid_wizard.persist._kernel._ROOT", clean_kernel(tmp_path / "kernel"))
    monkeypatch.setattr("edid_wizard.persist._kernel._running_release", lambda: "6.1.20")
    path = tmp_path / "edid" / Path(FILE).name
    other = tmp_path / "updates/6.1.2/edid" / path.name
    other.parent.mkdir(parents=True)
    other.write_bytes(b"unmanaged")
    _check_search_order(path, ("6.1.20",))
    with pytest.raises(PersistError, match="takes precedence"):
        _check_search_order(path, ("6.1.20", "6.1.2"))
    monkeypatch.setattr("edid_wizard.persist._kernel._running_release", lambda: "6.1.2")
    with pytest.raises(PersistError, match="takes precedence"):
        _check_search_order(path, ("6.1.20",))
    with patch.object(Path, "lstat", side_effect=PermissionError), pytest.raises(PersistError, match="Cannot check"):
        _check_search_order(path, ("6.1.2",))
    assert other.read_bytes() == b"unmanaged" and not path.exists()


def test_equal_size_rollback_corruption_prevents_regeneration(tmp_path: Path, monkeypatch) -> None:
    image = tmp_path / "initramfs-6.img"
    original = b"A" * (1024 * 1024) + b"end"
    image.write_bytes(original)
    builder = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    assert builder.bind_images((image,))
    copy = files.shutil.copyfileobj

    def corrupt(src, dst, length):
        copy(src, dst, length)
        dst.seek(-1, os.SEEK_END)
        dst.write(b"X")

    monkeypatch.setattr(files.shutil, "copyfileobj", corrupt)
    with patch.object(images, "_run") as run, pytest.raises(OSError, match="Incomplete rollback copy"):
        builder.regenerate()
    run.assert_not_called()
    assert image.read_bytes() == original
    assert list(tmp_path.iterdir()) == [image]


def test_rollback_copy_must_keep_the_original_group_before_publication(tmp_path: Path, monkeypatch) -> None:
    entry = tmp_path / "entry.conf"
    initial = b"options quiet\n"
    entry.write_bytes(initial)
    # Model a boot volume where the existing entry belongs to a different group
    # and the volume refuses to give a new file that group. Never change an owner.
    real_stat = Path.lstat
    original = entry.lstat()
    details = list(original)
    details[stat.ST_GID] = original.st_gid + 1
    foreign = os.stat_result(details)
    monkeypatch.setattr(Path, "lstat", lambda path: foreign if path == entry else real_stat(path))
    transaction = files.BootFiles()
    with (
        patch.object(os, "fchown", side_effect=PermissionError("cannot preserve group"), create=True) as chown,
        patch.object(files, "atomic_write") as publish,
        pytest.raises(PermissionError, match="cannot preserve group"),
    ):
        transaction.write(entry, f"options quiet {DP}\n")
    assert chown.call_count == 1 and chown.call_args.args[1:] == (original.st_uid, foreign.st_gid)
    publish.assert_not_called()
    assert not transaction.saved and entry.read_bytes() == initial
    assert list(tmp_path.iterdir()) == [entry]


def test_changed_source_during_backup_prevents_boot_edit(tmp_path: Path, monkeypatch) -> None:
    entry = tmp_path / "entry.conf"
    entry.write_bytes(b"options quiet\n")
    original = entry.stat()
    copy = files.shutil.copyfileobj

    def changed(src, dst, length):
        copy(src, dst, length)
        os.utime(entry, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))

    monkeypatch.setattr(files.shutil, "copyfileobj", changed)
    transaction = files.BootFiles()
    with patch.object(files, "atomic_write") as publish, pytest.raises(OSError, match="changed during backup"):
        transaction.write(entry, f"options quiet {DP}\n")
    publish.assert_not_called()
    assert not transaction.saved
    assert entry.read_bytes() == b"options quiet\n"
    assert list(tmp_path.iterdir()) == [entry]


@pytest.mark.parametrize("damage", ["same-size", "timestamp-only"])
def test_failed_builder_restores_image_bytes_and_metadata(tmp_path: Path, damage: str) -> None:
    image = tmp_path / "initramfs-6.img"
    image.write_bytes(b"old")
    os.utime(image, (1_700_000_000, 1_700_000_000))
    original = image.stat()
    builder = images.DracutBackend(conf_d=str(tmp_path / "dracut"))
    assert builder.bind_images((image,))

    def fail(cmd):
        if damage == "same-size":
            image.write_bytes(b"bad")
            os.utime(image, ns=(original.st_atime_ns, original.st_mtime_ns))
        else:
            os.utime(image, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))
        return subprocess.CompletedProcess(cmd, 1, b"", b"builder failed")

    with patch.object(images, "_run", side_effect=fail) as run, pytest.raises(InitramfsRegenerateError):
        builder.regenerate()
    assert (
        run.call_count == 1
        and Path(run.call_args.args[0][0]).name == "dracut"
        and run.call_args.args[0][1:] == ["--force", str(image), "6"]
    )
    restored = image.stat()
    assert image.read_bytes() == b"old"
    assert restored.st_mtime_ns == original.st_mtime_ns
    assert restored.st_mode == original.st_mode
    assert (restored.st_uid, restored.st_gid) == (original.st_uid, original.st_gid)
    assert list(tmp_path.iterdir()) == [image]


@pytest.mark.parametrize(("magic", "tool"), [
    (b"\x28\xb5\x2f\xfd", "zstd"),
    (b"\x04\x22\x4d\x18", "lz4"),
    (b"\x02\x21\x4c\x18", "lz4"),
    (b"\x89LZO", "lzop"),
])
def test_external_decoder_starts_after_early_cpio_and_requires_success(tmp_path: Path, magic: bytes, tool: str) -> None:
    image = tmp_path / "initrd.img-6.9"
    early = _record("kernel/x86/microcode", b"early") + _record("TRAILER!!!", b"")
    frame = magic + b"synthetic compressed frame"
    image.write_bytes(early + bytes(4096 - len(early)) + frame)
    builder = images.UpdateInitramfsBackend(hooks_dir=str(tmp_path / "hooks"))
    assert builder.bind_images((image,))
    payload = b"A" * 256

    def decode(cmd, *, stdin, stdout, stderr, capture_output, timeout):
        assert cmd == [tool, "-dc"] and not capture_output
        assert stderr == subprocess.PIPE and timeout > 0
        # A child process reads the descriptor, not the caller's buffered stream.
        assert os.read(stdin.fileno(), len(frame) + 1) == frame
        stdout.write(_archive(payload))
        return subprocess.CompletedProcess(cmd, exit_code)

    with (
        patch.object(images._subproc, "run", side_effect=decode),
        patch.object(Path, "read_bytes", return_value=payload),
    ):
        exit_code = 0
        assert builder.verify_firmware_file(FILE) is True
        exit_code = 1
        assert builder.verify_firmware_file(FILE) is None


def test_crc_image_requires_an_intact_unambiguous_firmware_member_and_init(tmp_path: Path) -> None:
    builder = images.DracutBackend(conf_d=str(tmp_path / "conf.d"))
    image = tmp_path / "initramfs-6.9.img"
    assert builder.bind_images((image,))
    payload = b"A" * 256
    record = _record("usr" + FILE, payload)
    crc = b"070702" + record[6:102] + f"{sum(payload):08x}".encode() + record[110:]
    init = _record("init", b"program") + _record("lib", b"usr/lib", mode=0o120777) + _parents("usr" + FILE)
    end = _record("TRAILER!!!", b"")
    with patch.object(Path, "read_bytes", return_value=payload):
        image.write_bytes(gzip.compress(init + crc + end))
        assert builder.verify_firmware_file(FILE) is True
        for invalid in (
            init + crc[:102] + b"00000000" + crc[110:] + end,
            init + crc + _record(FILE, b"B" * 256) + end,
            crc + end,
            init + crc + end + b"damaged second archive",
        ):
            image.write_bytes(gzip.compress(invalid))
            assert builder.verify_firmware_file(FILE) is None
