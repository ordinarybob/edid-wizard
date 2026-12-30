"""Pure-Python PE/COFF UKI inspection and Secure-Boot-aware UKI backends."""

from __future__ import annotations

import json
import os
import re
import shlex
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Literal

from . import _bootloader_backends as _bb
from . import _initramfs_backends as _ib
from . import _marker_block
from . import _subprocess as _subproc
from ._atomic import atomic_write
from ._boot_files import BootFiles, Reversible
from ._bootloader_backends import BootTarget
from ._errors import (
    BootloaderInvocationError,
    InitramfsRegenerateError,
    NoSupportedInitramfsError,
)
from ._extra_bootloaders import (
    _DEFAULT_SBCTL_KEY_DIRS,
    _probe_sbctl_enrollment,
    _probe_uki_signer,
    assess_uki_safety,
)
from ._logging import get_logger
from ._platform_contract import (
    UKI_CMDLINE_DROPIN_NAME,
    UKI_RECOVERY_SUFFIX,
    SecureBootState,
)

logger = get_logger(__name__)

_PROBE_TIMEOUT: float = 30.0
_REBUILD_TIMEOUT: float = 300.0
_SIGN_TIMEOUT: float = 60.0

_PE32_MAGIC = 0x10B
_PE32PLUS_MAGIC = 0x20B
_CRITICAL_UKI_SECTIONS = frozenset({".cmdline", ".initrd", ".uname", ".linux"})

_MKINITCPIO_FILES_RE = re.compile(r"^FILES\+=\(([^)]*)\)$")
_DRACUT_INSTALL_RE = re.compile(r'^install_items\+="[ \t]*([^"]*)[ \t]*"$')
_PRESET_UKI_RE = re.compile(r"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)_uki=(.*)$")
_PRESET_LIST_RE = re.compile(r"^[ \t]*PRESETS=\(([^)]*)\)[ \t]*(?:#.*)?$")


def _run(cmd: list[str], *, timeout: float = _PROBE_TIMEOUT) -> subprocess.CompletedProcess[bytes]:
    """Run a UKI helper subprocess with explicit timeout discipline."""
    return _subproc.run(cmd, timeout=timeout)


def _check_call(cmd: list[str], context: str, *, timeout: float) -> bytes:
    try:
        result = _run(cmd, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise BootloaderInvocationError(f"{context}: timed out after {timeout}s") from exc
    except PermissionError:
        raise
    except OSError as exc:
        raise BootloaderInvocationError(f"{context}: cannot run {cmd[0]}: {exc}") from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if _bb._is_permission_error_text(stderr):
            raise PermissionError(f"{context}: permission denied: {' '.join(cmd)}: {stderr}")
        raise BootloaderInvocationError(f"{context}: exit {result.returncode}: {stderr}")
    return result.stdout


def _is_regular_file(path: Path, *, propagate_permission: bool = False) -> bool:
    try:
        st = path.lstat()
    except PermissionError:
        if propagate_permission:
            raise
        return False
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)


def _u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 2], "little")


def _u32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "little")


def _resolve_coff_long_name(
    raw_name: bytes,
    data: bytes,
    ptr_to_symtab: int,
    num_symbols: int,
) -> str:
    name_bytes = raw_name.split(b"\x00", 1)[0]
    try:
        name = name_bytes.decode("ascii")
    except UnicodeDecodeError:
        name = name_bytes.decode("utf-8", errors="replace")
    if name.startswith("/") and name[1:].isdigit() and ptr_to_symtab > 0:
        strtab_offset = ptr_to_symtab + num_symbols * 18
        if strtab_offset + 4 <= len(data):
            strtab_size = _u32(data, strtab_offset)
            rel_offset = int(name[1:])
            if 4 <= rel_offset < strtab_size and strtab_offset + rel_offset < len(data):
                end_bound = min(len(data), strtab_offset + strtab_size)
                tail = data[strtab_offset + rel_offset : end_bound]
                resolved, sep, _ = tail.partition(b"\x00")
                if sep:
                    return resolved.decode("utf-8", errors="replace")
    return name


def inspect_uki_pe_sections(
    efi_path: Path,
    *,
    max_bytes: int = 256 * 1024 * 1024,
) -> dict[str, bytes]:
    """Parse a PE32 / PE32+ UKI binary using stdlib only and return section bytes."""
    path = Path(efi_path)
    try:
        st = path.lstat()
    except PermissionError:
        raise
    except OSError as exc:
        raise ValueError(f"Cannot inspect PE file {path}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Refusing to inspect non-regular PE file: {path}")
    if st.st_size > max_bytes:
        raise ValueError(f"PE file {path} exceeds size limit ({st.st_size} > {max_bytes})")
    if st.st_size < 0x40:
        raise ValueError(f"Truncated DOS header in PE file: {path}")

    try:
        with path.open("rb") as fh:
            data = fh.read(max_bytes + 1)
    except PermissionError:
        raise
    except OSError as exc:
        raise ValueError(f"Cannot read PE file {path}: {exc}") from exc

    file_len = len(data)
    if file_len > max_bytes:
        raise ValueError(f"PE file {path} exceeded size limit while reading ({max_bytes} bytes)")
    if file_len < 0x40:
        raise ValueError(f"Truncated DOS header in PE file: {path}")
    if data[:2] != b"MZ":
        raise ValueError(f"Invalid PE file {path}: missing MZ signature")

    e_lfanew = _u32(data, 0x3C)
    if e_lfanew < 0x40 or e_lfanew + 24 > file_len:
        raise ValueError(f"Invalid PE header offset in {path}: e_lfanew={e_lfanew}")
    if data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        raise ValueError(f"Invalid PE file {path}: missing PE\\x00\\x00 signature")

    coff_offset = e_lfanew + 4
    num_sections = _u16(data, coff_offset + 2)
    ptr_to_symtab = _u32(data, coff_offset + 8)
    num_symbols = _u32(data, coff_offset + 12)
    size_of_opt_header = _u16(data, coff_offset + 16)
    opt_offset = coff_offset + 20
    if size_of_opt_header < 2 or opt_offset + size_of_opt_header > file_len:
        raise ValueError(f"Malformed or truncated PE optional header in {path}")
    opt_magic = _u16(data, opt_offset)
    if opt_magic not in (_PE32_MAGIC, _PE32PLUS_MAGIC):
        raise ValueError(f"Unsupported PE optional header magic 0x{opt_magic:04x} in {path}")

    sec_table_offset = opt_offset + size_of_opt_header
    sec_table_end = sec_table_offset + num_sections * 40
    if sec_table_end > file_len:
        raise ValueError(f"Truncated PE section table in {path}")

    sections: dict[str, bytes] = {}
    total_copied = 0
    for index in range(num_sections):
        hdr_off = sec_table_offset + index * 40
        raw_name = data[hdr_off : hdr_off + 8]
        virtual_size = _u32(data, hdr_off + 8)
        size_of_raw_data = _u32(data, hdr_off + 16)
        ptr_to_raw_data = _u32(data, hdr_off + 20)
        name = _resolve_coff_long_name(raw_name, data, ptr_to_symtab, num_symbols)
        if name in sections and name in _CRITICAL_UKI_SECTIONS:
            raise ValueError(f"Duplicate critical PE section {name!r} in {path}")
        if size_of_raw_data == 0:
            if ptr_to_raw_data > file_len:
                raise ValueError(f"PE section {name!r} pointer out of bounds in {path}")
            section_bytes = b""
        else:
            if ptr_to_raw_data > file_len or ptr_to_raw_data + size_of_raw_data > file_len:
                raise ValueError(f"PE section {name!r} data exceeds file bounds in {path}")
            length = min(virtual_size, size_of_raw_data) if virtual_size > 0 else size_of_raw_data
            total_copied += length
            if total_copied > max_bytes:
                raise ValueError(
                    f"Cumulative PE section bytes in {path} exceed limit ({total_copied} > {max_bytes})"
                )
            section_bytes = data[ptr_to_raw_data : ptr_to_raw_data + length]
        sections[name] = section_bytes

    return sections


def _decode_uki_cmdline(raw: bytes) -> str:
    stripped = raw.rstrip(b"\x00")
    if b"\x00" in stripped:
        raise ValueError("Unexpected embedded NUL byte in UKI .cmdline section")
    return stripped.decode("utf-8").strip()


def _discover_active_uki() -> Path | None:
    """Return the active default Type #2 UKI `.efi` path from `bootctl list --json=short`."""
    bootctl_bin = _subproc.find_executable("bootctl") or "bootctl"
    try:
        result = _run([bootctl_bin, "list", "--json=short"], timeout=_PROBE_TIMEOUT)
    except PermissionError:
        raise
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if _bb._is_permission_error_text(stderr):
            raise PermissionError(f"Cannot list boot entries via bootctl: {stderr}")
        return None
    try:
        listing = json.loads(result.stdout)
    except ValueError:
        return None
    if not isinstance(listing, list):
        return None
    defaults = [row for row in listing if isinstance(row, dict) and row.get("isDefault") is True]
    if len(defaults) != 1:
        return None
    default = defaults[0]
    if default.get("type") != "type2":
        return None

    candidates: list[Path] = []
    raw_path = default.get("path")
    root = default.get("root")
    if isinstance(raw_path, str) and raw_path:
        p = Path(raw_path)
        candidates.append(p)
        if isinstance(root, str) and root:
            candidates.append(Path(root) / raw_path.lstrip("/"))
    raw_efi = default.get("efi")
    if isinstance(raw_efi, str) and raw_efi:
        if isinstance(root, str) and root:
            candidates.append(Path(root) / raw_efi.lstrip("/"))
        candidates.append(Path(raw_efi))

    perm_error: PermissionError | None = None
    for candidate in dict.fromkeys(candidates):
        if candidate.suffix.lower() != ".efi" or candidate.name.lower().endswith(UKI_RECOVERY_SUFFIX):
            continue
        try:
            if _is_regular_file(candidate, propagate_permission=True):
                return candidate
        except PermissionError as exc:
            perm_error = perm_error or exc
    if perm_error is not None:
        raise perm_error
    return None


def _cmdline_has_edid(cmdline: str, token_prefix: str = _bb._EDID) -> bool:
    prefix = token_prefix.rstrip("=") + "="
    aliases = (prefix, _bb._EDID_ALIAS) if prefix == _bb._EDID else (prefix,)
    return any(
        word.startswith(aliases)
        for _, _, word in _bb._kernel_tokens([cmdline], kmod=True)
    )


def _same_path(left: Path, right: Path) -> bool:
    if left == right:
        return True
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return False


def _parse_mkinitcpio_preset_ukis(preset_path: Path) -> tuple[tuple[Path, ...], list[str]]:
    """Return active `*_uki` paths declared in a mkinitcpio preset and any dynamic/unresolvable names."""
    try:
        text = preset_path.read_bytes().decode("utf-8", errors="replace")
    except PermissionError:
        raise
    except OSError:
        return (), []
    active_presets: list[str] | None = None
    uki_by_name: dict[str, str | None] = {}
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        list_match = _PRESET_LIST_RE.match(raw_line)
        if list_match:
            try:
                active_presets = shlex.split(list_match[1], comments=True)
            except ValueError:
                active_presets = []
            continue
        uki_match = _PRESET_UKI_RE.match(raw_line)
        if uki_match:
            name = uki_match[1]
            raw_rhs = uki_match[2].strip()
            if not raw_rhs:
                uki_by_name.pop(name, None)
                continue
            try:
                parts = shlex.split(raw_rhs, comments=True)
            except ValueError:
                uki_by_name[name] = None
                continue
            if not parts or parts == [""]:
                uki_by_name.pop(name, None)
                continue
            if len(parts) != 1 or any(ch in parts[0] for ch in ("$", "`")) or not Path(parts[0]).is_absolute():
                uki_by_name[name] = None
                continue
            uki_by_name[name] = parts[0]
    selected_names = active_presets if active_presets is not None else list(uki_by_name)
    ukis: list[Path] = []
    unresolvable: list[str] = []
    for name in selected_names:
        if name not in uki_by_name:
            continue
        value = uki_by_name[name]
        if value is None:
            unresolvable.append(f"{name}_uki")
            continue
        ukis.append(Path(value))
    return tuple(dict.fromkeys(ukis)), unresolvable


class UkiBootBackend(_bb._BootAdapter):
    """Secure-Boot-aware bootloader backend for Unified Kernel Images (Type #2 .efi)."""

    supports_recovery_entry: bool = True

    def __init__(
        self,
        uki_path: str | None = None,
        cmdline_dir: str = "/etc/cmdline.d",
        builder_cmd: list[str] | None = None,
        efivars_root: str = "/sys/firmware/efi/efivars",
        sbctl_bin: str | None = None,
        sbctl_key_dirs: tuple[str, ...] = _DEFAULT_SBCTL_KEY_DIRS,
        mkinitcpio_preset_dir: str = "/etc/mkinitcpio.d",
        kernel_cmdline_file: str = "/etc/kernel/cmdline",
        loader_conf_path: str | None = None,
    ) -> None:
        self._uki_path_override = uki_path
        self._cmdline_dir = Path(cmdline_dir)
        self._builder_cmd = list(builder_cmd) if builder_cmd is not None else None
        self._efivars_root = efivars_root
        self._sbctl_bin = sbctl_bin
        self._sbctl_key_dirs = sbctl_key_dirs
        self._mkinitcpio_preset_dir = Path(mkinitcpio_preset_dir)
        self._kernel_cmdline_file = Path(kernel_cmdline_file)
        self._loader_conf_override = loader_conf_path

    def _resolve_sbctl_bin(self) -> str:
        if self._sbctl_bin is not None:
            return self._sbctl_bin
        return _subproc.find_executable("sbctl") or "sbctl"

    @classmethod
    def probe(cls) -> bool:
        return _discover_active_uki() is not None

    def safety_state(self) -> SecureBootState:
        return assess_uki_safety(
            efivars_root=self._efivars_root,
            sbctl_bin=self._sbctl_bin,
            sbctl_key_dirs=self._sbctl_key_dirs,
        )

    def _resolve_uki_path(self) -> Path:
        if self._uki_path_override is not None:
            return Path(self._uki_path_override)
        found = _discover_active_uki()
        if found is None:
            raise BootloaderInvocationError(
                "Cannot identify an active Type #2 UKI .efi image from `bootctl list --json=short`"
            )
        return found

    @property
    def uki_path(self) -> Path:
        return self._resolve_uki_path()

    def _cmdline_dropin_path(self) -> Path:
        return self._cmdline_dir / UKI_CMDLINE_DROPIN_NAME

    def _resolve_loader_conf_path(self) -> Path | None:
        if self._loader_conf_override is not None:
            return Path(self._loader_conf_override)
        if self._uki_path_override is None:
            esp = _bb._bootctl_esp_path(runner=lambda cmd: _run(cmd, timeout=_PROBE_TIMEOUT))
            if esp is not None:
                return esp / "loader" / "loader.conf"
        efi = self._resolve_uki_path()
        for anc in dict.fromkeys((efi.parent, efi.parent.parent, efi.parent.parent.parent)):
            candidate = anc / "loader" / "loader.conf"
            if candidate.exists() or candidate.is_symlink():
                return candidate
        return None

    def _read_loader_conf(self, loader_conf: Path) -> str | None:
        if loader_conf.is_symlink():
            raise BootloaderInvocationError(f"Refusing to operate on symlink loader config: {loader_conf}")
        if not loader_conf.is_file():
            return None
        try:
            text = loader_conf.read_bytes().decode("utf-8")
        except PermissionError:
            raise
        except (OSError, UnicodeError) as exc:
            raise BootloaderInvocationError(f"Cannot read loader config {loader_conf}: {exc}") from exc
        _marker_block.assert_paired_markers(
            text,
            begin=_bb._LOADER_MENU_BEGIN,
            end=_bb._LOADER_MENU_END,
            context=str(loader_conf),
            exc_factory=BootloaderInvocationError,
        )
        return text

    def _sync_loader_timeout(self, files: BootFiles, *, active: bool) -> None:
        loader_conf = self._resolve_loader_conf_path()
        if loader_conf is None:
            if active:
                logger.warning(
                    "systemd-boot loader.conf not found for UKI %s; cannot ensure boot menu is visible "
                    "during firmware trial.",
                    self._resolve_uki_path(),
                )
            return
        text = self._read_loader_conf(loader_conf)
        if text is None:
            if active:
                logger.warning(
                    "systemd-boot loader config %s not found; cannot ensure boot menu is visible "
                    "during firmware trial.",
                    loader_conf,
                )
            return
        bare = _marker_block.rewrite_block(
            text,
            begin=_bb._LOADER_MENU_BEGIN,
            end=_bb._LOADER_MENU_END,
            body="",
        )
        body = _bb._LOADER_MENU_BODY if (active and _bb._loader_needs_visible_menu(bare)) else ""
        updated = _marker_block.rewrite_block(
            text,
            begin=_bb._LOADER_MENU_BEGIN,
            end=_bb._LOADER_MENU_END,
            body=body,
        )
        if updated != text:
            try:
                files.write(loader_conf, updated)
            except OSError as exc:
                raise BootloaderInvocationError(f"Cannot write loader config {loader_conf}: {exc}") from exc

    def recovery_uki_path(self) -> Path:
        efi = self._resolve_uki_path()
        if efi.name.lower().endswith(UKI_RECOVERY_SUFFIX):
            raise BootloaderInvocationError(f"Refusing to derive recovery UKI from recovery image {efi}")
        return efi.with_name(f"{efi.stem}{UKI_RECOVERY_SUFFIX}")

    def _inspect_efi(self, path: Path) -> dict[str, bytes]:
        if path.suffix.lower() != ".efi":
            raise BootloaderInvocationError(f"Expected a .efi UKI image path, got: {path}")
        try:
            st = path.lstat()
        except FileNotFoundError as exc:
            raise BootloaderInvocationError(f"UKI image does not exist: {path}") from exc
        except PermissionError:
            raise
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot inspect UKI image {path}: {exc}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise BootloaderInvocationError(f"Refusing to operate on symlink UKI image: {path}")
        if not stat.S_ISREG(st.st_mode):
            raise BootloaderInvocationError(f"UKI image is not a regular file: {path}")
        try:
            sections = inspect_uki_pe_sections(path)
        except ValueError as exc:
            raise BootloaderInvocationError(f"Invalid UKI PE image {path}: {exc}") from exc
        if ".cmdline" not in sections or ".initrd" not in sections:
            raise BootloaderInvocationError(
                f"UKI image {path} is missing required .cmdline or .initrd PE sections"
            )
        return sections

    def _read_dropin_text(self) -> str:
        dropin = self._cmdline_dropin_path()
        if dropin.is_symlink():
            raise BootloaderInvocationError(f"Refusing to operate on symlink cmdline drop-in: {dropin}")
        try:
            return dropin.read_bytes().decode("utf-8")
        except FileNotFoundError:
            return ""
        except PermissionError:
            raise
        except (OSError, UnicodeError) as exc:
            raise BootloaderInvocationError(f"Cannot read cmdline drop-in {dropin}: {exc}") from exc

    def _check_esp_free_space(self, efi: Path, target_ukis: tuple[Path, ...], recovery: Path) -> None:
        statvfs_fn = getattr(os, "statvfs", None)
        if statvfs_fn is None:
            return
        all_ukis = tuple(dict.fromkeys((efi, *target_ukis)))
        required_by_dev: dict[int, tuple[Path, int]] = {}
        efi_stat = efi.lstat()
        efi_size = efi_stat.st_size
        for target_uki in all_ukis:
            try:
                st = target_uki.lstat()
            except FileNotFoundError:
                continue
            parent, prev = required_by_dev.get(st.st_dev, (target_uki.parent, 0))
            required_by_dev[st.st_dev] = (parent, prev + st.st_size)
        rec_extra = efi_size
        try:
            rec_stat = recovery.lstat()
        except FileNotFoundError:
            rec_stat = None
        if rec_stat is not None:
            rec_extra += rec_stat.st_size
        parent, prev = required_by_dev.get(efi_stat.st_dev, (efi.parent, 0))
        required_by_dev[efi_stat.st_dev] = (parent, prev + rec_extra)
        for directory, required_bytes in required_by_dev.values():
            vfs = statvfs_fn(directory)
            free_bytes = int(vfs.f_bavail) * int(vfs.f_frsize)
            if free_bytes < required_bytes:
                req_mb = required_bytes / (1024 * 1024)
                free_mb = free_bytes / (1024 * 1024)
                raise BootloaderInvocationError(
                    f"Insufficient free space on {directory} for UKI rollback and recovery copies "
                    f"(need {req_mb:.1f} MiB, only {free_mb:.1f} MiB free). Free space on the ESP before "
                    "retrying (or, if kernel_lockdown is inactive, use --method systemd or --method udev)."
                )

    def _raise_if_sbctl_permission_error(self, state: SecureBootState) -> None:
        if state.enabled is not True:
            return
        signer, key_perm_error = _probe_uki_signer(
            sbctl_bin=self._sbctl_bin,
            sbctl_key_dirs=self._sbctl_key_dirs,
        )
        if signer is None and key_perm_error is not None:
            raise PermissionError(
                f"Cannot verify sbctl signing keys without administrator privileges: {key_perm_error}"
            ) from key_perm_error
        if signer == "sbctl":
            resolved = self._sbctl_bin if self._sbctl_bin is not None else _subproc.find_executable("sbctl")
            if resolved:
                _, enroll_perm_error = _probe_sbctl_enrollment(resolved)
                if enroll_perm_error is not None:
                    raise enroll_perm_error

    def preflight(self, arg: str) -> None:
        state = self.safety_state()
        if not state.can_rebuild_uki:
            self._raise_if_sbctl_permission_error(state)
            raise BootloaderInvocationError(state.reason)

        efi = self._resolve_uki_path()
        sections = self._inspect_efi(efi)

        if state.enabled is True:
            sbctl = self._resolve_sbctl_bin()
            try:
                verify_result = _run([sbctl, "verify", str(efi)], timeout=_PROBE_TIMEOUT)
            except subprocess.TimeoutExpired as exc:
                raise BootloaderInvocationError(
                    f"Timed out verifying Secure Boot signature of active UKI {efi} with sbctl"
                ) from exc
            except PermissionError:
                raise
            except OSError as exc:
                raise BootloaderInvocationError(
                    f"Cannot run sbctl verify on active UKI {efi}: {exc}"
                ) from exc
            if verify_result.returncode != 0:
                stderr = verify_result.stderr.decode("utf-8", errors="replace").strip()
                if _bb._is_permission_error_text(stderr):
                    raise PermissionError(
                        f"Permission denied running sbctl verify on active UKI {efi}: {stderr}"
                    )
                detail = f": {stderr}" if stderr else ""
                raise BootloaderInvocationError(
                    f"Active UKI {efi} is not signed by the enrolled sbctl key{detail}. "
                    "Sign and verify your UKI with sbctl first "
                    "(if kernel_lockdown is inactive, --method systemd or --method udev avoids rebuilding the UKI)."
                )

        if not _bb._ARG.fullmatch(arg):
            raise BootloaderInvocationError(f"Unsupported kernel argument {arg!r}; expected key=value")

        try:
            uki_cmdline = _decode_uki_cmdline(sections[".cmdline"])
        except (ValueError, UnicodeError) as exc:
            raise BootloaderInvocationError(f"Unreadable .cmdline section in {efi}: {exc}") from exc

        _bb._check_firmware_options([uki_cmdline])
        dropin_text = self._read_dropin_text().strip()
        if dropin_text:
            _bb._check_firmware_options([dropin_text])
        _bb._edit_options([dropin_text], arg, remove=False)

        if arg.startswith((_bb._EDID, _bb._EDID_ALIAS)):
            requested = _bb._mappings(arg)
            selectors = {v.split(":", 1)[0] for v in requested if ":" in v}
            for row in (uki_cmdline, dropin_text):
                for item in _bb._effective_mappings([row]):
                    if item.split(":", 1)[0] in selectors and item not in requested:
                        raise BootloaderInvocationError(f"Conflicting existing mapping {item}")

        dropin_edid_tokens = (
            [word for _, _, word in _bb._kernel_tokens([dropin_text]) if word.startswith(_bb._EDID)]
            if dropin_text
            else []
        )
        dropin_mappings = set(_bb._effective_mappings([dropin_text])) if dropin_text else set()
        uki_edid_tokens = [
            word for _, _, word in _bb._kernel_tokens([uki_cmdline]) if word.startswith(_bb._EDID)
        ]
        unowned_tokens: list[str] = []
        if len(uki_edid_tokens) > len(dropin_edid_tokens):
            unowned_tokens.extend(uki_edid_tokens)
        else:
            for word in uki_edid_tokens:
                mappings = _bb._mappings(word)
                if not mappings or any(item not in dropin_mappings for item in mappings):
                    unowned_tokens.append(word)
        if unowned_tokens:
            raise BootloaderInvocationError(
                f"Found a manually configured drm.edid_firmware option ({', '.join(unowned_tokens)}) "
                f"in UKI {efi} .cmdline outside edid-wizard's drop-in {self._cmdline_dropin_path()}."
            )

        recovery = self.recovery_uki_path()
        if recovery.is_symlink():
            raise BootloaderInvocationError(f"Refusing to overwrite symlink recovery UKI: {recovery}")
        loader_conf = self._resolve_loader_conf_path()
        if loader_conf is not None:
            self._read_loader_conf(loader_conf)
        _, target_ukis = self._resolve_builder_cmd(efi)
        self._check_esp_free_space(efi, target_ukis, recovery)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        efi = self._resolve_uki_path()
        _, target_ukis = self._resolve_builder_cmd(efi)
        recovery = self.recovery_uki_path()
        dropin = self._cmdline_dropin_path()
        loader_conf = self._resolve_loader_conf_path()
        with self._changes() as files:
            try:
                for target_uki in dict.fromkeys((efi, *target_ukis)):
                    files.remember(target_uki)
                files.remember(recovery)
                files.remember(dropin)
                if loader_conf is not None and not loader_conf.is_symlink() and loader_conf.is_file():
                    files.remember(loader_conf)
            except OSError as exc:
                raise BootloaderInvocationError(f"Cannot snapshot UKI boot files: {exc}") from exc
            yield

    def install_recovery_entry(self, kernel_arg_to_strip: str) -> None:
        efi = self._resolve_uki_path()
        sections = self._inspect_efi(efi)
        recovery = self.recovery_uki_path()
        if recovery.is_symlink():
            raise BootloaderInvocationError(f"Refusing to overwrite symlink recovery UKI: {recovery}")
        try:
            cmdline = _decode_uki_cmdline(sections[".cmdline"])
        except (ValueError, UnicodeError) as exc:
            raise BootloaderInvocationError(f"Unreadable .cmdline section in {efi}: {exc}") from exc

        if _cmdline_has_edid(cmdline, kernel_arg_to_strip) or _cmdline_has_edid(cmdline, _bb._EDID):
            if self.has_recovery_entry():
                with self._changes() as files:
                    self._sync_loader_timeout(files, active=True)
                return
            raise BootloaderInvocationError(
                f"Refusing to copy {efi} as a recovery UKI because its .cmdline already contains drm.edid_firmware="
            )

        try:
            with efi.open("rb") as fh:
                raw_bytes = fh.read()
            with self._changes() as files:
                files.remember(recovery)
                recovery.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(recovery, raw_bytes, mode=0o644)
                self._sync_loader_timeout(files, active=True)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot write recovery UKI {recovery}: {exc}") from exc

    def remove_recovery_entry(self) -> None:
        recovery = self.recovery_uki_path()
        remove_file = False
        try:
            st = recovery.lstat()
        except FileNotFoundError:
            st = None
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot inspect recovery UKI {recovery}: {exc}") from exc
        if st is not None:
            if stat.S_ISLNK(st.st_mode):
                raise BootloaderInvocationError(f"Refusing to remove symlink recovery UKI: {recovery}")
            if not stat.S_ISREG(st.st_mode):
                raise BootloaderInvocationError(f"Refusing to remove non-regular recovery UKI: {recovery}")
            remove_file = True
        with self._changes() as files:
            if remove_file:
                try:
                    files.remove(recovery)
                except OSError as exc:
                    raise BootloaderInvocationError(f"Cannot remove recovery UKI {recovery}: {exc}") from exc
            self._sync_loader_timeout(files, active=False)

    def has_recovery_entry(self) -> bool:
        try:
            recovery = self.recovery_uki_path()
            sections = self._inspect_efi(recovery)
            cmdline = _decode_uki_cmdline(sections[".cmdline"])
            return not _cmdline_has_edid(cmdline, _bb._EDID)
        except (BootloaderInvocationError, OSError, ValueError, UnicodeError):
            return False

    def _edit_cmdline_dropin(self, arg: str, *, remove: bool) -> None:
        if not _bb._ARG.fullmatch(arg):
            raise BootloaderInvocationError(f"Unsupported kernel argument {arg!r}")
        dropin = self._cmdline_dropin_path()
        current = self._read_dropin_text().strip()
        if not remove and current:
            _bb._check_firmware_options([current])
        updated = _bb._edit_options([current], arg, remove=remove)[0].strip()
        if remove and not dropin.exists():
            return
        try:
            with self._changes() as files:
                if updated:
                    files.write(dropin, updated + "\n")
                else:
                    files.remove(dropin)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot update UKI cmdline drop-in {dropin}: {exc}") from exc

    def add_kernel_arg(self, arg: str) -> None:
        self._edit_cmdline_dropin(arg, remove=False)

    def remove_kernel_arg(self, arg: str) -> None:
        self._edit_cmdline_dropin(arg, remove=True)

    def _matching_mkinitcpio_presets(self, efi: Path) -> list[tuple[Path, str, tuple[Path, ...], list[str]]]:
        preset_dir = self._mkinitcpio_preset_dir
        matches: list[tuple[Path, str, tuple[Path, ...], list[str]]] = []
        try:
            with os.scandir(preset_dir) as it:
                preset_paths = sorted(
                    (Path(entry.path) for entry in it if entry.name.endswith(".preset")),
                    key=lambda p: p.name,
                )
        except FileNotFoundError:
            return []
        for preset in preset_paths:
            if not _is_regular_file(preset, propagate_permission=True):
                continue
            preset_ukis, unresolvable = _parse_mkinitcpio_preset_ukis(preset)
            if any(_same_path(candidate, efi) for candidate in preset_ukis):
                normalized = tuple(
                    dict.fromkeys(
                        efi if _same_path(candidate, efi) else candidate for candidate in preset_ukis
                    )
                )
                matches.append((preset, preset.stem, normalized, unresolvable))
        return matches

    def _has_other_cmdline_dropins(self) -> bool:
        try:
            with os.scandir(self._cmdline_dir) as it:
                return any(
                    entry.name.endswith(".conf") and entry.name != UKI_CMDLINE_DROPIN_NAME
                    for entry in it
                )
        except FileNotFoundError:
            return False

    def _dracut_cmdline_override(self) -> str | None:
        check_file = (
            str(self._cmdline_dir) == "/etc/cmdline.d"
            or str(self._kernel_cmdline_file) != "/etc/kernel/cmdline"
        )
        if not check_file:
            return None
        if self._kernel_cmdline_file.is_symlink():
            raise BootloaderInvocationError(
                f"Refusing to read symlink kernel cmdline file {self._kernel_cmdline_file}"
            )
        if not self._kernel_cmdline_file.is_file() or self._has_other_cmdline_dropins():
            return None
        try:
            base = self._kernel_cmdline_file.read_bytes().decode("utf-8").strip()
        except PermissionError:
            raise
        except (OSError, UnicodeError) as exc:
            raise BootloaderInvocationError(
                f"Cannot read kernel cmdline file {self._kernel_cmdline_file}: {exc}"
            ) from exc
        if not base:
            return None
        dropin_text = self._read_dropin_text().strip()
        if any(word.startswith(_bb._EDID) for _, _, word in _bb._kernel_tokens([base])):
            raise BootloaderInvocationError(
                f"Found a manually configured drm.edid_firmware option in {self._kernel_cmdline_file} "
                f"outside edid-wizard's drop-in {self._cmdline_dropin_path()}."
            )
        _bb._check_firmware_options([base])
        return f"{base} {dropin_text}".strip() if dropin_text else base

    def _resolve_builder_cmd(self, efi: Path) -> tuple[list[str], tuple[Path, ...]]:
        if self._builder_cmd is not None:
            if not self._builder_cmd:
                raise BootloaderInvocationError("Configured UKI builder command is empty")
            return list(self._builder_cmd), (efi,)
        mk_bin = _subproc.find_executable("mkinitcpio")
        dr_bin = _subproc.find_executable("dracut")
        if mk_bin is not None:
            check_kernel_cmdline = (
                str(self._cmdline_dir) == "/etc/cmdline.d"
                or str(self._kernel_cmdline_file) != "/etc/kernel/cmdline"
            )
            matches = self._matching_mkinitcpio_presets(efi)
            if matches:
                if check_kernel_cmdline and (
                    self._kernel_cmdline_file.exists() or self._kernel_cmdline_file.is_symlink()
                ):
                    raise BootloaderInvocationError(
                        f"{self._kernel_cmdline_file} takes precedence over {self._cmdline_dir}/ in mkinitcpio; "
                        f"migrate to {self._cmdline_dir}/ (or, if kernel_lockdown is inactive, use "
                        "--method systemd / --method udev)."
                    )
                if len(matches) > 1:
                    stems = ", ".join(stem for _, stem, _, _ in matches)
                    raise BootloaderInvocationError(
                        f"Multiple mkinitcpio presets in {self._mkinitcpio_preset_dir} declare UKI output "
                        f"{efi}: {stems}"
                    )
                preset_path, preset_stem, target_ukis, unresolvable = matches[0]
                if unresolvable:
                    raise BootloaderInvocationError(
                        f"mkinitcpio preset {preset_stem!r} ({preset_path}) declares dynamic or unresolvable "
                        f"*_uki outputs: {', '.join(unresolvable)}"
                    )
                return [mk_bin, "-p", preset_stem], target_ukis
            if dr_bin is None:
                if check_kernel_cmdline and (
                    self._kernel_cmdline_file.exists() or self._kernel_cmdline_file.is_symlink()
                ):
                    raise BootloaderInvocationError(
                        f"{self._kernel_cmdline_file} takes precedence over {self._cmdline_dir}/ in mkinitcpio; "
                        f"migrate to {self._cmdline_dir}/ (or, if kernel_lockdown is inactive, use "
                        "--method systemd / --method udev)."
                    )
                raise BootloaderInvocationError(
                    f"No mkinitcpio preset in {self._mkinitcpio_preset_dir} declares UKI output {efi}"
                )
            logger.info(
                "No mkinitcpio preset in %s matched UKI %s; falling back to dracut.",
                self._mkinitcpio_preset_dir,
                efi,
            )
        if dr_bin is not None:
            sections = self._inspect_efi(efi)
            kver = _extract_uki_pe_release(sections)
            if kver is None:
                raise BootloaderInvocationError(
                    f"Cannot determine kernel version (kver) from PE sections (.uname / .linux) in {efi}"
                )
            cmd = [dr_bin, "--force", "--uefi", "--kver", kver]
            cmdline_override = self._dracut_cmdline_override()
            if cmdline_override is not None:
                cmd.extend(["--kernel-cmdline", cmdline_override])
            cmd.append(str(efi))
            return cmd, (efi,)
        raise BootloaderInvocationError("No supported UKI builder found (expected mkinitcpio or dracut)")

    def rebuild_and_sign(self) -> None:
        state = self.safety_state()
        if not state.can_rebuild_uki:
            raise BootloaderInvocationError(state.reason)
        efi = self._resolve_uki_path()
        cmd, target_ukis = self._resolve_builder_cmd(efi)
        all_ukis = tuple(dict.fromkeys((efi, *target_ukis)))
        with self._changes() as files:
            try:
                for target_uki in all_ukis:
                    files.remember(target_uki)
            except OSError as exc:
                raise BootloaderInvocationError(f"Cannot snapshot UKI image(s): {exc}") from exc
            _check_call(cmd, f"UKI rebuild ({cmd[0]})", timeout=_REBUILD_TIMEOUT)
            if state.enabled is True:
                sbctl = self._resolve_sbctl_bin()
                for target_uki in all_ukis:
                    _check_call(
                        [sbctl, "sign", "-s", str(target_uki)],
                        f"UKI Secure Boot signing ({target_uki})",
                        timeout=_SIGN_TIMEOUT,
                    )

    def has_kernel_arg(self, arg: str, *, for_removal: bool = False) -> bool | None:
        try:
            efi = self._resolve_uki_path()
            sections = self._inspect_efi(efi)
            cmdline = _decode_uki_cmdline(sections[".cmdline"])
            return _bb._entry_has_arg(cmdline, arg, for_removal=for_removal)
        except (BootloaderInvocationError, OSError, ValueError, UnicodeError):
            return None

    def boot_targets(self) -> tuple[BootTarget, ...]:
        efi = self._resolve_uki_path()
        sections = self._inspect_efi(efi)
        try:
            cmdline = _decode_uki_cmdline(sections[".cmdline"])
        except (ValueError, UnicodeError) as exc:
            raise BootloaderInvocationError(f"Unreadable .cmdline section in {efi}: {exc}") from exc
        first = _bb._firmware_directory([cmdline]) == "/lib/firmware"
        return (BootTarget(kernel=efi, initrd=efi, microcode=(), canonical_first=first),)


# ---------------------------------------------------------------------------
# UKI Initramfs Backend
# ---------------------------------------------------------------------------


def _kernel_release_from_linux_bytes(linux: bytes) -> str | None:
    if len(linux) < 0x210 or linux[0x202:0x206] != b"HdrS":
        return None
    offset = int.from_bytes(linux[0x20E:0x210], "little")
    limit = 0x200 * (linux[0x1F1] or 4)
    if 0 < offset < limit and 0x200 + limit <= len(linux):
        version, end, _ = linux[0x200 + offset : 0x200 + limit].partition(b"\x00")
        release = version.partition(b" ")[0].decode("ascii", errors="replace")
        if end and _ib._RELEASE_RE.fullmatch(release):
            return release
    return None


def _extract_uki_pe_release(sections: dict[str, bytes]) -> str | None:
    raw_uname = sections.get(".uname")
    if raw_uname is not None:
        decoded = raw_uname.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
        if decoded:
            token = decoded.split()[0]
            if _ib._RELEASE_RE.fullmatch(token):
                return token
    raw_linux = sections.get(".linux")
    if raw_linux is not None:
        return _kernel_release_from_linux_bytes(raw_linux)
    return None


def _extract_uki_release(sections: dict[str, bytes], efi_path: Path) -> str | None:
    release = _extract_uki_pe_release(sections)
    if release is not None:
        return release
    match = re.search(r"-([0-9][A-Za-z0-9._+~-]*)$", efi_path.stem)
    if match and _ib._RELEASE_RE.fullmatch(match[1]):
        return match[1]
    return None


class UkiInitramfsBackend(Reversible):
    """Initramfs backend paired with `UkiBootBackend` for UKI firmware embedding."""

    def __init__(
        self,
        uki_loader: UkiBootBackend | None = None,
        *,
        builder: Literal["mkinitcpio", "dracut"] | None = None,
        mkinitcpio_conf_d: str = "/etc/mkinitcpio.conf.d",
        dracut_conf_d: str = "/etc/dracut.conf.d",
        dropin_path: str | None = None,
    ) -> None:
        self._uki_loader = uki_loader if uki_loader is not None else UkiBootBackend()
        self._builder_override = builder
        self._mkinitcpio_conf_d = Path(mkinitcpio_conf_d)
        self._dracut_conf_d = Path(dracut_conf_d)
        self._dropin_override = Path(dropin_path) if dropin_path is not None else None

    @classmethod
    def probe(cls) -> bool:
        return UkiBootBackend.probe() and (
            _subproc.find_executable("mkinitcpio") is not None
            or _subproc.find_executable("dracut") is not None
        )

    def _resolve_builder(self) -> Literal["mkinitcpio", "dracut"]:
        if self._builder_override is not None:
            return self._builder_override
        if self._uki_loader._builder_cmd:
            tool = Path(self._uki_loader._builder_cmd[0]).name.lower()
            if "dracut" in tool:
                return "dracut"
            if "mkinitcpio" in tool:
                return "mkinitcpio"
        if self._dropin_override is not None:
            return "dracut" if "dracut" in str(self._dropin_override).lower() else "mkinitcpio"
        custom_mk = str(self._mkinitcpio_conf_d) != "/etc/mkinitcpio.conf.d"
        custom_dr = str(self._dracut_conf_d) != "/etc/dracut.conf.d"
        if custom_mk and not custom_dr:
            return "mkinitcpio"
        if custom_dr and not custom_mk:
            return "dracut"
        has_mk = _subproc.find_executable("mkinitcpio") is not None
        has_dr = _subproc.find_executable("dracut") is not None
        if has_mk and has_dr:
            try:
                efi = self._uki_loader.uki_path
                if self._uki_loader._matching_mkinitcpio_presets(efi):
                    return "mkinitcpio"
                return "dracut"
            except PermissionError:
                raise
            except (BootloaderInvocationError, OSError, ValueError):
                return "mkinitcpio"
        if has_mk or self._mkinitcpio_conf_d.is_dir():
            return "mkinitcpio"
        if has_dr or self._dracut_conf_d.is_dir():
            return "dracut"
        raise InitramfsRegenerateError("No supported UKI initramfs builder found (expected mkinitcpio or dracut)")

    def _dropin_path(self) -> Path:
        if self._dropin_override is not None:
            return self._dropin_override
        builder = self._resolve_builder()
        base = self._mkinitcpio_conf_d if builder == "mkinitcpio" else self._dracut_conf_d
        return base / UKI_CMDLINE_DROPIN_NAME

    def _parse_dropin(self, dropin: Path, builder: Literal["mkinitcpio", "dracut"]) -> list[str]:
        if dropin.is_symlink():
            raise InitramfsRegenerateError(f"Refusing to access symlink UKI firmware drop-in: {dropin}")
        try:
            text = dropin.read_bytes().decode("utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeError) as exc:
            raise InitramfsRegenerateError(f"Cannot read UKI firmware drop-in {dropin}: {exc}") from exc

        paths: list[str] = []
        pattern = _MKINITCPIO_FILES_RE if builder == "mkinitcpio" else _DRACUT_INSTALL_RE
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            match = pattern.fullmatch(line)
            if not match:
                raise InitramfsRegenerateError(f"Unrecognized line in UKI firmware drop-in {dropin}: {line!r}")
            for item in match[1].split():
                _ib._assert_safe_firmware_path(item)
                if item not in paths:
                    paths.append(item)
        return paths

    @staticmethod
    def _render_dropin(paths: list[str], builder: Literal["mkinitcpio", "dracut"]) -> str:
        if builder == "mkinitcpio":
            return "".join(f"FILES+=({p})\n" for p in paths)
        return "".join(f'install_items+=" {p} "\n' for p in paths)

    def target_kernel_releases(self) -> tuple[str, ...]:
        try:
            efi = self._uki_loader.uki_path
            sections = inspect_uki_pe_sections(efi)
        except (BootloaderInvocationError, ValueError, OSError) as exc:
            raise NoSupportedInitramfsError(f"Cannot inspect UKI image for kernel release: {exc}") from exc
        release = _extract_uki_release(sections, efi)
        if release is None:
            raise NoSupportedInitramfsError(f"Cannot determine kernel release from UKI {efi}")
        return (release,)

    def regenerate(self) -> None:
        try:
            self._uki_loader.rebuild_and_sign()
        except BootloaderInvocationError as exc:
            raise InitramfsRegenerateError(str(exc)) from exc

    @contextmanager
    def transaction(self, path: str) -> Iterator[None]:
        _ib._assert_safe_firmware_path(path)
        dropin = self._dropin_path()
        with self._changes() as files:
            try:
                files.remember(dropin)
            except OSError as exc:
                raise InitramfsRegenerateError(f"Cannot snapshot UKI initramfs state: {exc}") from exc
            yield

    def register_firmware_file(self, path: str) -> None:
        _ib._assert_safe_firmware_path(path)
        builder = self._resolve_builder()
        dropin = self._dropin_path()
        current = self._parse_dropin(dropin, builder)
        if path in current:
            return
        updated = self._render_dropin([*current, path], builder)
        try:
            with self._changes() as files:
                files.write(dropin, updated)
        except OSError as exc:
            raise InitramfsRegenerateError(f"Cannot write UKI firmware drop-in {dropin}: {exc}") from exc

    def unregister_firmware_file(self, path: str) -> None:
        _ib._assert_safe_firmware_path(path)
        builder = self._resolve_builder()
        dropin = self._dropin_path()
        current = self._parse_dropin(dropin, builder)
        if path not in current:
            return
        remaining = [item for item in current if item != path]
        try:
            with self._changes() as files:
                if remaining:
                    files.write(dropin, self._render_dropin(remaining, builder))
                else:
                    files.remove(dropin)
        except OSError as exc:
            raise InitramfsRegenerateError(f"Cannot update UKI firmware drop-in {dropin}: {exc}") from exc

    def is_firmware_file_registered(self, path: str) -> bool:
        _ib._assert_safe_firmware_path(path)
        try:
            builder = self._resolve_builder()
            dropin = self._dropin_path()
            return path in self._parse_dropin(dropin, builder)
        except (OSError, ValueError, InitramfsRegenerateError):
            return False

    def verify_firmware_file(self, path: str) -> bool | None:
        """Verify exact embedded EDID bytes inside the UKI's `.initrd` PE section."""
        _ib._assert_safe_firmware_path(path)
        try:
            efi = self._uki_loader.uki_path
            sections = inspect_uki_pe_sections(efi)
            initrd_bytes = sections.get(".initrd")
            if not initrd_bytes:
                return None
            cmdline = _decode_uki_cmdline(sections[".cmdline"]) if ".cmdline" in sections else ""
            canonical_first = _bb._firmware_directory([cmdline]) == "/lib/firmware"
            release = _extract_uki_release(sections, efi) or "0"

            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(prefix=".edid-uki-initrd-", suffix=".img", delete=False) as tmp:
                    tmp_path = Path(tmp.name)
                    tmp.write(initrd_bytes)
                    tmp.flush()
                actual = _ib._image_members(tmp_path, {path}.__contains__, release)
            finally:
                if tmp_path is not None:
                    with suppress(OSError):
                        tmp_path.unlink()

            managed = actual.canonical.get(path)
            if managed is not None and actual.selected(path, canonical_first=canonical_first) != managed:
                raise ValueError(f"A higher-priority firmware file overrides {path} in UKI .initrd")
            if managed is None:
                return False
            expected = Path(path).read_bytes()
            if expected and managed == expected:
                return True
        except (*_ib._INSPECTION_ERRORS, BootloaderInvocationError, UnicodeError) as exc:
            logger.warning("Cannot verify %s in UKI .initrd: %s", path, exc)
        return None


__all__ = [
    "inspect_uki_pe_sections",
    "UkiBootBackend",
    "UkiInitramfsBackend",
]
