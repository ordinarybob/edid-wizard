"""Verify DRM firmware override support for the boot entries and all builder outputs.

The kernel feature is CONFIG_DRM_LOAD_EDID_FIRMWARE. Both /proc/config.gz
and the DRM module parameter describe the running kernel alone.
https://docs.kernel.org/admin-guide/edid.html
https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid_load.c.html
"""

from __future__ import annotations

import gzip
import mmap
import os
import platform
import zlib
from dataclasses import dataclass
from pathlib import Path

from .._bootloader_backends import _effective_mappings, _selected_mapping
from .._errors import NoSupportedInitramfsError, PersistError
from .._initramfs_backends import _RELEASE_RE, InitramfsBackend
from .._naming import extract_connector_suffix

_ROOT = Path("/")
_OPTION = "CONFIG_DRM_LOAD_EDID_FIRMWARE"
_running_release = platform.release


def _module_parameter(module: str, name: str) -> str | None:
    """Read the live string, removing only the newline added by param_get_string()."""
    path = _ROOT / "sys/module" / module / "parameters" / name
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    # scnprintf may have truncated its own newline at the sysfs page boundary.
    if len(raw) == mmap.PAGESIZE - 1 and raw.endswith(b"\n"):
        raise OSError(f"Cannot distinguish a stored newline from sysfs padding in {path}")
    return os.fsdecode(raw.removesuffix(b"\n"))


def _running_selection(selector: str | None) -> str | None:
    """Return None for a missing parameter and an empty string for no match."""
    value = _module_parameter("drm", "edid_firmware")
    if value is None:
        return None
    # DRM decides which entry wins before stripping one newline from its filename.
    selected = _selected_mapping(value.split(","), selector)
    return (selected or "").removesuffix("\n")


def running_firmware_mapping(arg: str) -> bool | None:
    """Only the exact selected entry can establish ownership of a mapping."""
    item = arg.partition("=")[2]
    selector, colon, _ = item.partition(":")
    selected = _running_selection(selector if colon else None)
    return None if selected is None else bool(item) and selected == item


def running_firmware_override(connector: str) -> bool:
    """Check live and boot selections independently before accepting a new baseline."""
    selector = extract_connector_suffix(connector)
    selected = _running_selection(selector)
    if selected and selected.split(":", 1)[-1]:
        return True
    # Changing the module parameter does not refresh DRM's cached EDID property.
    # procfs terminates even an empty command line with a newline. An absent,
    # masked or incomplete file cannot establish the original boot selection.
    line = os.fsdecode((_ROOT / "proc/cmdline").read_bytes())
    if not line.endswith("\n"):
        raise OSError("Cannot read a complete /proc/cmdline")
    options = line.removesuffix("\n")
    # Built-in DRM stops at --. libkmod can pick up a module option on either side.
    for kmod in ((False, True) if "--" in options else (False,)):
        boot = _selected_mapping(_effective_mappings([options], kmod=kmod), selector)
        if boot and boot.split(":", 1)[-1]:
            return True
    return False


def custom_firmware_directory() -> Path | None:
    """The running firmware loader searches this location before its default paths."""
    value = _module_parameter("firmware_class", "path")
    if not value:
        return None
    # fw_get_filesystem_firmware truncates the prefix at the first newline.
    directory = Path(value.partition("\n")[0] or "/")
    if not directory.is_absolute():
        raise PersistError("Cannot verify a relative firmware_class.path")
    return directory


@dataclass(frozen=True)
class KernelSupport:
    releases: tuple[str, ...]
    supported: bool | None
    issue: str = ""


def _probe(release: str, running: str) -> KernelSupport:
    """Collect only release-specific build evidence. Conflicting evidence cannot prove support."""
    configs = [_ROOT / "boot" / f"config-{release}"]
    for base in ("lib/modules", "usr/lib/modules"):
        modules = _ROOT / base / release
        configs.extend((modules / "config", modules / "build" / ".config"))
    enabled: set[str] = set()
    disabled: set[str] = set()
    if release == running:
        configs.append(_ROOT / "proc/config.gz")
        drm = _ROOT / "sys/module/drm"
        parameter = drm / "parameters/edid_firmware"
        if parameter.is_file():
            enabled.add(str(parameter))
        elif drm.is_dir():
            disabled.add(f"loaded DRM has no {parameter}")
    seen = set()
    for path in configs:
        try:
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            with (
                gzip.open(path, "rt", encoding="ascii", errors="replace")
                if path.suffix == ".gz" else path.open(encoding="ascii", errors="replace")
            ) as stream:
                lines = {line.strip() for line in stream if _OPTION in line}
        except (OSError, EOFError, zlib.error):
            continue
        if f"{_OPTION}=y" in lines:
            enabled.add(str(path))
        if {f"{_OPTION}=n", f"# {_OPTION} is not set"}.intersection(lines):
            disabled.add(str(path))
    if enabled and disabled:
        detail = ", ".join(sorted(enabled | disabled))
        return KernelSupport((release,), None, f"Conflicting {_OPTION} evidence for kernel {release}: {detail}")
    if disabled:
        detail = ", ".join(sorted(disabled))
        return KernelSupport((release,), False, f"Kernel {release} lacks {_OPTION} ({detail})")
    if not enabled:
        return KernelSupport(
            (release,), None, f"Cannot verify {_OPTION} for kernel {release}. Check /boot/config-{release}.",
        )
    return KernelSupport((release,), True)


def running_kernel_support() -> KernelSupport:
    release = _running_release()
    return _probe(release, release)


def firmware_kernel_support(initramfs: InitramfsBackend) -> KernelSupport:
    """Check every target, including any installed kernel different from the running kernel."""
    try:
        releases = initramfs.target_kernel_releases()
    except (AttributeError, OSError, ValueError, PersistError) as exc:
        return KernelSupport((), None, f"Cannot resolve target kernel releases: {exc}")
    if not isinstance(releases, tuple) or not releases or not all(
        isinstance(v, str) and _RELEASE_RE.fullmatch(v) for v in releases
    ):
        return KernelSupport((), None, "Cannot resolve all target kernel releases")
    unique = tuple(dict.fromkeys(releases))
    running = _running_release()
    checks = [_probe(version, running) for version in unique]
    if all(check.supported for check in checks):
        return KernelSupport(unique, True)
    known_absent = any(check.supported is False for check in checks)
    return KernelSupport(unique, False if known_absent else None, " ".join(c.issue for c in checks if c.issue))


def require_firmware_support(initramfs: InitramfsBackend) -> tuple[str, ...]:
    """Refuse installation before changing files if the selected kernels cannot load DRM EDIDs."""
    support = firmware_kernel_support(initramfs)
    if support.supported is not True:
        raise NoSupportedInitramfsError(support.issue)
    return support.releases
