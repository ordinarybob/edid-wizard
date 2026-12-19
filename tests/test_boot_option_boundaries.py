"""Boot option round trips on private BLS trees and generated menu fixtures."""

from __future__ import annotations

import os
import shlex
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import _bootloader_backends as boot
from edid_wizard._errors import BootloaderInvocationError
from edid_wizard.persist import firmware
from tests.persist_lab import Image

KEY = "drm.edid_firmware="
DP = KEY + "DP-1:edid/card0-DP-1.bin"
HDMI = KEY + "HDMI-A-1:edid/card0-HDMI-A-1.bin"
MANUAL = KEY + "DP-1:external.bin"
OTHER = KEY + "DP-3:other.bin"


def _entry(tmp_path: Path, original: str) -> Path:
    directory = tmp_path / "loader" / "entries"
    directory.mkdir(parents=True)
    entry = directory / "token-6.1.conf"
    entry.write_bytes(original.encode())
    return entry


@pytest.mark.parametrize("loader", [boot.SystemdBootBackend, boot.GrubbyBackend])
@pytest.mark.parametrize("separator", ["--", '"--"'])
def test_init_tail_survives_install_recovery_and_removal(tmp_path: Path, loader, separator: str) -> None:
    tail = f'{separator}\tinit.debug=1  debug \r\noptions root=other "init-mode" init="unfinished'
    original = f'linux /v\r\noptions root=a note="literal -- value"\r\n\toptions\tro\t{tail}'
    entry = _entry(tmp_path, original)
    backend = loader(entries_dir=str(entry.parent), kernel_install_dir=str(tmp_path / "hooks"))
    backend.preflight(DP)
    backend.add_kernel_arg(DP)
    backend.install_recovery_entry(KEY)
    sibling = backend._sibling(entry)
    assert backend.has_kernel_arg(DP) and not backend.has_kernel_arg(HDMI)
    assert HDMI.split("=")[1] not in backend._plugin.read_text()
    assert entry.read_bytes().endswith(tail.encode()) and sibling.read_bytes().endswith(tail.encode())
    assert backend.has_recovery_entry()
    safe = sibling.read_bytes()
    sibling.write_bytes(safe.replace(b"root=other", b"root=changed"))
    assert not backend.has_recovery_entry()
    sibling.write_bytes(safe)
    backend.remove_kernel_arg(DP)
    backend.remove_recovery_entry()
    assert entry.read_bytes() == original.encode()
    assert not sibling.exists() and not backend._plugin.exists()


@pytest.mark.parametrize("tail", [
    f"-- {OTHER}", f'"--"\t{KEY}', '--\noptions "drm.edid-firmware=DP-3:other.bin"', f"-- {HDMI}",
])
def test_bls_and_kernel_update_reject_module_assignments_after_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tail: str,
) -> None:
    original = f"linux /v\noptions ro {tail}\n"
    entry = _entry(tmp_path, original)
    backend = boot.SystemdBootBackend(entries_dir=str(entry.parent), kernel_install_dir=str(tmp_path / "hooks"))
    for operation in (backend.preflight, backend.add_kernel_arg):
        with pytest.raises(BootloaderInvocationError, match="after --"):
            operation(HDMI)
    with pytest.raises(BootloaderInvocationError, match="after --"):
        backend.install_recovery_entry(KEY)
    with pytest.raises(SystemExit, match="after --"):
        _run_plugin(tmp_path, monkeypatch)
    assert entry.read_bytes() == original.encode() and list(entry.parent.iterdir()) == [entry]
    assert not backend._plugin.exists()


def _remove_old_dp(tmp_path: Path, backend) -> None:
    target = tmp_path / "card0-DP-1.bin"
    target.write_bytes(b"old")
    image = Image()
    image.register_firmware_file(str(target))
    image.regenerate()
    firmware.FirmwareTarget(backend, image, DP, str(target)).remove()
    assert not target.exists() and not image.registered and not image.images


@pytest.mark.parametrize("loader", [boot.SystemdBootBackend, boot.GrubbyBackend])
def test_old_bls_mapping_can_be_removed_when_a_module_option_masks_it(tmp_path: Path, loader) -> None:
    entry = _entry(tmp_path, "linux /v\noptions ro -- debug\n")
    backend = loader(entries_dir=str(entry.parent), kernel_install_dir=str(tmp_path / "hooks"))
    backend.add_kernel_arg(DP)
    backend.install_recovery_entry(KEY)
    assert backend.has_kernel_arg(DP) and backend.has_recovery_entry()
    for path in (entry, backend._sibling(entry)):
        path.write_bytes(path.read_bytes().replace(b"-- debug", f"-- {OTHER}".encode()))
    assert backend.has_kernel_arg(DP) is None
    assert not backend.has_recovery_entry()

    _remove_old_dp(tmp_path, backend)
    assert entry.read_bytes() == f"linux /v\noptions ro -- {OTHER}\n".encode()
    assert not backend._sibling(entry).exists() and not backend._plugin.exists()


@pytest.mark.parametrize("between", ["\t", "\r\noptions quiet "])
@pytest.mark.parametrize("spelling", [KEY, "drm.edid-firmware="])
def test_only_last_manual_assignment_is_effective(tmp_path: Path, between: str, spelling: str) -> None:
    # Repeated defaults must keep their order, since the last fallback wins.
    defaults = "a.bin,b.bin,a.bin,"
    original = f'linux /v\r\noptions root=a "{MANUAL}"{between}{spelling}"DP-3:other.bin,{defaults}"\r\n'
    entry = _entry(tmp_path, original)
    backend = boot.SystemdBootBackend(entries_dir=str(entry.parent), kernel_install_dir=str(tmp_path / "hooks"))
    for arg in (HDMI, DP):
        backend.preflight(arg)
        backend.add_kernel_arg(arg)
        backend.install_recovery_entry(KEY)
        assert backend.has_kernel_arg(arg)
        assert not backend.has_kernel_arg(MANUAL) and backend.has_kernel_arg(OTHER)
        assert backend.has_kernel_arg(KEY + "a.bin") and not backend.has_kernel_arg(KEY + "b.bin")
        assert backend.has_recovery_entry()
    for arg in (DP, HDMI):
        backend.remove_kernel_arg(arg)
        backend.remove_recovery_entry()
        assert backend.has_kernel_arg(OTHER) and not backend.has_kernel_arg(MANUAL)
    assert entry.read_bytes() == original.encode()


def test_migrate_only_matching_wizard_paths_and_keep_shadowed_values_inactive(tmp_path: Path) -> None:
    manual = KEY + "DP-2:edid/card0-DP-8.bin"
    entry = _entry(tmp_path, f'linux /v\noptions "{manual},{DP.split("=")[1]}"\noptions {HDMI}\n')
    backend = boot.SystemdBootBackend(entries_dir=str(entry.parent), kernel_install_dir=str(tmp_path / "hooks"))
    backend.add_kernel_arg(HDMI)
    assert backend.has_kernel_arg(DP) and backend.has_kernel_arg(HDMI)
    assert not backend.has_kernel_arg(manual)
    backend.remove_kernel_arg(DP)
    backend.remove_kernel_arg(HDMI)
    assert manual in entry.read_text()
    assert not backend.has_kernel_arg(manual)


def _run_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KERNEL_INSTALL_BOOT_ROOT", str(tmp_path))
    monkeypatch.setenv("KERNEL_INSTALL_LAYOUT", "bls")
    monkeypatch.setenv("KERNEL_INSTALL_ENTRY_TOKEN", "token")
    monkeypatch.delenv("KERNEL_INSTALL_ENTRY_NAME", raising=False)
    monkeypatch.setattr(sys, "argv", ["plugin", "add", "6.1"])
    if os.name != "posix":
        monkeypatch.setattr(os, "fchmod", lambda fd, mode: None, raising=False)
    body = boot._render_kernel_install_plugin(KEY, (HDMI.split("=")[1],))
    with patch.object(subprocess, "check_output", side_effect=AssertionError("Unexpected host command")):
        exec(compile(body, "kernel-install-plugin", "exec"), {})


@pytest.mark.parametrize("reset", [KEY, KEY + '""', f'"{KEY}"'])
@pytest.mark.parametrize("initial", ["", DP + " "])
def test_manual_reset_survives_updates_and_removal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reset: str,
    initial: str,
) -> None:
    original = f"linux /v\r\noptions ro {initial}{reset}\tquiet -- init.note={MANUAL}\r\n"
    entry = _entry(tmp_path, original)
    backend = boot.SystemdBootBackend(entries_dir=str(entry.parent), kernel_install_dir=str(tmp_path / "hooks"))
    for install in (lambda: backend.add_kernel_arg(HDMI), lambda: _run_plugin(tmp_path, monkeypatch)):
        install()
        installed = entry.read_bytes()
        assert reset.encode() in installed
        assert backend.has_kernel_arg(HDMI) and not backend.has_kernel_arg(DP)
        install()
        assert entry.read_bytes() == installed
        backend.remove_kernel_arg(HDMI)
        assert entry.read_bytes() == original.encode()
        assert not backend.has_kernel_arg(DP)


@pytest.mark.parametrize(("separator", "kernel"), [("--", "/v"), ('"--"', "relative/v")])
def test_update_hook_keeps_only_effective_manual_options_and_preserves_init(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    separator: str,
    kernel: str,
) -> None:
    tail = f'{separator}\tinit.note={MANUAL}  init=abc \r\noptions  init.debug=1  "unclosed\r\n'
    original = (
        f'title Linux\r\nlinux {kernel}\r\noptions test="a -- b" {MANUAL}\r\n'
        f'options ro drm.edid-firmware="DP-3:other.bin" {tail}'
    )
    entry = _entry(tmp_path, original)
    recovery = entry.with_name("token-6.1-edid-recovery.conf")
    _run_plugin(tmp_path, monkeypatch)
    regular, safe = entry.read_bytes(), recovery.read_bytes()
    assert regular.endswith(tail.encode()) and safe.endswith(tail.encode())
    for arg in (MANUAL, DP, OTHER, HDMI):
        assert boot.kernel_arg_present(regular.decode(), arg) == (arg in (OTHER, HDMI))
        assert not boot.kernel_arg_present(safe.decode(), arg)
    _run_plugin(tmp_path, monkeypatch)
    assert entry.read_bytes() == regular and recovery.read_bytes() == safe


@pytest.mark.parametrize("bad", ['note="unclosed', KEY + "HDMI-A-1:manual.bin", KEY + '"a b"'])
def test_update_hook_rejects_unsafe_active_options_before_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad: str,
) -> None:
    original = f"linux /v\noptions {bad} -- debug\n"
    entry = _entry(tmp_path, original)
    with pytest.raises(SystemExit):
        _run_plugin(tmp_path, monkeypatch)
    assert entry.read_bytes() == original.encode() and list(entry.parent.iterdir()) == [entry]


def test_removing_a_prefix_never_activates_a_shadowed_external_mapping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = f"linux /v\noptions root=a {DP},DP-10:manual.bin\n"
    entry = _entry(tmp_path, original)
    backend = boot.SystemdBootBackend(entries_dir=str(entry.parent), kernel_install_dir=str(tmp_path / "hooks"))
    assert not backend.has_kernel_arg(KEY + "DP-10:manual.bin")
    with pytest.raises(BootloaderInvocationError, match="Ambiguous"):
        backend.remove_kernel_arg(DP)
    with pytest.raises(SystemExit, match="conflicts"):
        _run_plugin(tmp_path, monkeypatch)
    assert entry.read_bytes() == original.encode() and list(entry.parent.iterdir()) == [entry]


@pytest.mark.parametrize("kernel", ["linux ../other", "linux /v\nlinux /v2", "linux /v\nefi /image.efi"])
def test_update_hook_rejects_ambiguous_kernel_before_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kernel: str,
) -> None:
    original = f"{kernel}\noptions root=a -- debug\n"
    entry = _entry(tmp_path, original)
    with pytest.raises(SystemExit, match="single Linux kernel"):
        _run_plugin(tmp_path, monkeypatch)
    assert entry.read_bytes() == original.encode() and list(entry.parent.iterdir()) == [entry]


@pytest.mark.parametrize("failed_stage", [1, 2, 3, 4])
def test_update_hook_short_write_preserves_both_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed_stage: int,
) -> None:
    entry = _entry(tmp_path, "linux /v\noptions ro -- debug\n")
    recovery = entry.with_name("token-6.1-edid-recovery.conf")
    recovery.write_bytes(b"# Generated by edid-wizard\nlinux /previous\n")
    before = {p: p.read_bytes() for p in entry.parent.iterdir()}
    fdopen = os.fdopen
    calls = 0

    @contextmanager
    def short_write(fd, mode):
        nonlocal calls
        with fdopen(fd, mode) as stream:
            calls += 1
            if calls == failed_stage:
                write = stream.write

                def truncate(data):
                    written = write(data[:7])
                    # Simulate a corrupt rollback copy reporting a full write.
                    return len(data) if failed_stage == 4 else written

                with patch.object(stream, "write", truncate):
                    yield stream
            else:
                yield stream

    monkeypatch.setattr(os, "fdopen", short_write)
    with pytest.raises(OSError, match="did not verify" if failed_stage == 4 else "Short write"):
        _run_plugin(tmp_path, monkeypatch)
    assert {p: p.read_bytes() for p in entry.parent.iterdir()} == before


@pytest.mark.parametrize("has_recovery", [False, True])
@pytest.mark.parametrize("destination", ["regular", "recovery"])
@pytest.mark.parametrize("after", [False, True])
def test_update_hook_restores_pair_across_publication_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    has_recovery: bool,
    destination: str,
    after: bool,
) -> None:
    entry = _entry(tmp_path, "linux /v\noptions ro -- debug\n")
    recovery = entry.with_name("token-6.1-edid-recovery.conf")
    if has_recovery:
        recovery.write_bytes(b"# Generated by edid-wizard\r\nlinux /previous\r\n")
        if os.name == "posix":
            recovery.chmod(0o640)

    def snapshot():
        return {p: (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns) for p in entry.parent.iterdir()}

    before = snapshot()
    replace = os.replace
    target = entry if destination == "regular" else recovery

    def fail(source, path):
        if Path(path) == target:
            if after:
                replace(source, path)
            raise OSError("injected publication error")
        replace(source, path)

    with patch.object(os, "replace", fail), pytest.raises(OSError, match="injected publication error") as caught:
        _run_plugin(tmp_path, monkeypatch)
    assert "rollback" not in str(caught.value).lower()
    assert snapshot() == before
    _run_plugin(tmp_path, monkeypatch)
    assert boot.kernel_arg_present(entry.read_text(), HDMI) and "linux /v" in recovery.read_text()
    assert set(entry.parent.iterdir()) == {entry, recovery}


@pytest.mark.parametrize("failed_restore", ["regular", "recovery"])
def test_update_hook_retains_original_and_names_it_on_incomplete_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed_restore: str,
) -> None:
    original = b"linux /v\noptions root=a\n"
    entry = _entry(tmp_path, original.decode())
    recovery = entry.with_name("token-6.1-edid-recovery.conf")
    saved_recovery = b"# Generated by edid-wizard\nlinux /previous\n"
    recovery.write_bytes(saved_recovery)
    target = recovery if failed_restore == "recovery" else entry
    replace = os.replace
    published = False

    def fail(source, path):
        nonlocal published
        if Path(path) == target and published:
            raise OSError("failed to restore " + failed_restore)
        replace(source, path)
        if Path(path) == entry and not published:
            published = True
            raise OSError("regular failed after rename")

    with patch.object(os, "replace", fail), pytest.raises(OSError, match="rollback") as caught:
        _run_plugin(tmp_path, monkeypatch)
    if target == recovery:
        assert entry.read_bytes() == original
    else:
        assert recovery.read_bytes() == saved_recovery
    (copy,) = set(entry.parent.iterdir()) - {entry, recovery}
    assert copy.read_bytes() == (saved_recovery if target == recovery else original)
    assert copy.suffix != ".conf"
    assert all(x in str(caught.value) for x in (str(copy), "failed to restore", "regular failed after rename"))


@pytest.mark.skipif(os.name != "posix", reason="Requires directory file descriptors")
def test_update_hook_restores_both_files_on_directory_sync_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = _entry(tmp_path, "linux /v\noptions root=a\n")
    recovery = entry.with_name("token-6.1-edid-recovery.conf")
    recovery.write_bytes(b"# Generated by edid-wizard\nlinux /previous\n")
    before = {p: p.read_bytes() for p in entry.parent.iterdir()}
    sync = os.fsync
    directory_calls = 0

    def fail_once(fd):
        nonlocal directory_calls
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            directory_calls += 1
            if directory_calls == 1:
                raise OSError("directory sync failed")
        sync(fd)

    with patch.object(os, "fsync", fail_once), pytest.raises(OSError, match="directory sync failed"):
        _run_plugin(tmp_path, monkeypatch)
    assert directory_calls == 2
    assert {p: p.read_bytes() for p in entry.parent.iterdir()} == before


@pytest.mark.parametrize("kind", [boot.GrubMkconfigBackend, boot.UpdateGrubBackend])
@pytest.mark.parametrize("separator", ["--", '"--"', "'--'"])
def test_grub_migrates_old_append_and_preserves_init_in_both_menus(
    tmp_path: Path,
    kind,
    capsys,
    separator: str,
) -> None:
    tail = f'{separator}\tinit.note={MANUAL}  root=other "init-debug"'
    original = f"""GRUB_CMDLINE_LINUX='root=a test="a -- b"'
GRUB_CMDLINE_LINUX_DEFAULT={shlex.quote("quiet " + tail)}
"""
    previous = f'{boot._GRUB_DEFAULT_BEGIN}\nGRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT {DP}"\n'
    defaults = tmp_path / "grub"
    defaults.write_bytes((original + previous + boot._GRUB_DEFAULT_END + "\n").encode())
    backend = kind(grub_default_path=str(defaults))
    with patch.object(boot, "_run", return_value=subprocess.CompletedProcess([], 0)):
        backend.add_kernel_arg(DP)
        backend.install_recovery_entry(KEY)
    assert f'GRUB_CMDLINE_LINUX_DEFAULT="{DP} $GRUB_CMDLINE_LINUX_DEFAULT"' in defaults.read_text()
    script = backend._grub_d_recovery_path()
    common = 'root=a test="a -- b"'
    env = {"GRUB_CMDLINE_LINUX": common, "GRUB_CMDLINE_LINUX_DEFAULT": f"{DP} quiet {tail}"}
    menu = f"menuentry 'Linux' {{\n linux /v {common} quiet {tail}\n initrd /initrd\n}}\n"
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, menu.encode())) as run,
    ):
        exec(compile(script.read_text(), "grub-generator", "exec"), {"__file__": str(script)})
    forwarded = run.call_args.kwargs["env"]
    assert forwarded["GRUB_CMDLINE_LINUX_DEFAULT"] == f"quiet {tail}"
    assert forwarded["GRUB_CMDLINE_LINUX"] == common
    recovery = capsys.readouterr().out
    assert tail in recovery
    regular = menu.replace(" quiet ", f" {DP} quiet ")
    cfg = Path(backend.grub_cfg_path)
    cfg.write_bytes(
        "".join(
            f"### BEGIN /etc/grub.d/{name} ###\n{content}### END /etc/grub.d/{name} ###\n"
            for name, content in [("10_linux", regular), (script.name, recovery)]
        ).encode()
    )
    assert backend.has_kernel_arg(DP) and not backend.has_kernel_arg(HDMI)
    assert backend.has_recovery_entry()
    with patch.object(boot, "_run", return_value=subprocess.CompletedProcess([], 0)):
        backend.remove_kernel_arg(DP)
        backend.remove_recovery_entry()
    assert defaults.read_bytes() == original.encode()


def test_grub_common_init_boundary_protects_default_and_recovery_options(tmp_path: Path, capsys) -> None:
    original = f'GRUB_CMDLINE_LINUX="root=a -- {DP}"\nGRUB_CMDLINE_LINUX_DEFAULT="quiet {HDMI}"\n'
    defaults = tmp_path / "grub"
    defaults.write_bytes(original.encode())
    backend = boot.UpdateGrubBackend(grub_default_path=str(defaults))
    with patch.object(boot, "_run") as run, pytest.raises(BootloaderInvocationError, match="init"):
        backend.add_kernel_arg(DP)
    run.assert_not_called()
    assert defaults.read_bytes() == original.encode()
    env = {"GRUB_CMDLINE_LINUX": f"root=a -- {DP}", "GRUB_CMDLINE_LINUX_DEFAULT": f"quiet {HDMI}"}
    menu = f"menuentry 'Linux' {{\n linux /v root=a -- {DP} quiet {HDMI}\n initrd /i\n}}\n"
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, menu.encode())) as run,
        pytest.raises(SystemExit) as stop,
    ):
        body = boot._render_grub_d_recovery_script(KEY)
        exec(compile(body, "grub-generator", "exec"), {"__file__": str(tmp_path / "99_recovery")})
    run.assert_not_called()
    output = capsys.readouterr()
    assert stop.value.code == 0 and "after --" in output.err and not output.out


@pytest.mark.parametrize("tail", [f"-- {OTHER}", "-- 'drm.edid-firmware='"])
def test_generated_grub_tail_cannot_claim_firmware_or_recovery(
    tmp_path: Path, capsys, tail: str,
) -> None:
    defaults = tmp_path / "grub"
    defaults.write_text(boot._rewrite_managed_block("", [DP]))
    backend = boot.UpdateGrubBackend(grub_default_path=str(defaults))
    script = backend._grub_d_recovery_path()
    script.parent.mkdir(exist_ok=True)
    script.write_text(boot._render_grub_d_recovery_script(KEY))
    script.chmod(0o755)
    menu = f"menuentry 'Linux' {{\n linux /v root=a {DP} {tail}\n initrd /i\n}}\n"
    recovery = menu.replace(DP + " ", "")
    cfg = Path(backend.grub_cfg_path)
    cfg.write_bytes(
        "".join(
            f"### BEGIN /etc/grub.d/{name} ###\n{content}### END /etc/grub.d/{name} ###\n"
            for name, content in [("10_linux", menu), (script.name, recovery)]
        ).encode()
    )
    assert backend.has_kernel_arg(DP) is None and not backend.has_recovery_entry()
    assert boot.has_stored_kernel_arg(backend, DP) is True
    with pytest.raises(BootloaderInvocationError, match="after --"):
        backend.preflight(DP)
    with (
        patch.dict(os.environ, {}, clear=True),
        patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, recovery.encode())),
        pytest.raises(SystemExit) as stop,
    ):
        exec(compile(script.read_text(), "grub-generator", "exec"), {"__file__": str(script)})
    output = capsys.readouterr()
    assert stop.value.code == 0 and "after --" in output.err and not output.out

    def regenerate(cmd):
        cfg.write_bytes(f"### BEGIN /etc/grub.d/10_linux ###\n{recovery}### END /etc/grub.d/10_linux ###\n".encode())
        return subprocess.CompletedProcess(cmd, 0)

    with patch.object(boot, "_run", side_effect=regenerate):
        _remove_old_dp(tmp_path, backend)
    assert DP not in defaults.read_text() and not script.exists()
    assert tail in cfg.read_text() and boot.has_stored_kernel_arg(backend, DP) is False
