"""Secure Boot assessment and extra bootloader adapters (Limine, rEFInd)."""

from __future__ import annotations

import json
import re
import stat
import subprocess
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from . import _bootloader_backends as _bb
from . import _marker_block
from . import _subprocess as _subproc
from ._boot_files import BootFiles
from ._bootloader_backends import BootTarget
from ._errors import BootloaderInvocationError
from ._platform_contract import (
    EFIVAR_ATTR_PREFIX_LEN,
    LIMINE_CONF_CANDIDATES,
    REFIND_CONF_CANDIDATES,
    REFIND_LINUX_CONF_PATH,
    SECURE_BOOT_GUID,
    SecureBootState,
)

_SUBPROCESS_TIMEOUT: float = 30.0
_DEFAULT_SBCTL_KEY_DIRS: tuple[str, ...] = (
    "/var/lib/sbctl/keys",
    "/usr/share/secureboot/keys",
)

_MENU_BEGIN = "# BEGIN edid-wizard managed recovery menu"
_MENU_END = "# END edid-wizard managed recovery menu"
_RECOVERY_BEGIN = "# BEGIN edid-wizard recovery"
_RECOVERY_END = "# END edid-wizard recovery"

_LIMINE_MENU_BODY = "timeout: 10"
_REFIND_MENU_BODY = "timeout 10"

_LIMINE_KV_RE = re.compile(r"^([ \t]*)([A-Za-z_][A-Za-z0-9_]*)([ \t]*:[ \t]*)([^\r\n]*)(\r?\n)?$")
_LIMINE_LOCAL_URI_RE = re.compile(r"^(?:boot\(\):)?(/.*)$", re.IGNORECASE)
_LIMINE_FOREIGN_URI_RE = re.compile(r"^[A-Za-z0-9_]+\([^)]*\):/.*$")
_LIMINE_HASH_RE = re.compile(r"#([0-9a-fA-F]{128})$")
_REFIND_STANZA_RE = re.compile(
    r'^([ \t]*)"([^"\r\n]+)"([ \t]+)"([^"\r\n]*)"([ \t]*(?:#[^\r\n]*)?)(\r?\n)?$'
)


def _run(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Run a bootloader probe subprocess with the standard timeout."""
    return _subproc.run(cmd, timeout=_SUBPROCESS_TIMEOUT)


def _read_efi_loader_info(efivars_root: str = "/sys/firmware/efi/efivars") -> str | None:
    """Delegate to the shared EFI LoaderInfo reader."""
    return _bb._read_efi_loader_info(efivars_root)


def _is_regular_file(path: Path) -> bool:
    """Return True iff `path` exists as a regular file and is not a symlink."""
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)


def _is_readable_regular_file(path: Path, *, propagate_permission: bool = False) -> bool:
    """Return True iff `path` is a readable non-symlink regular file."""
    try:
        st = path.lstat()
    except PermissionError:
        if propagate_permission:
            raise
        return False
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    try:
        with path.open("rb"):
            return True
    except PermissionError:
        if propagate_permission:
            raise
        return False
    except OSError:
        return False


def _probe_nonempty_readable_regular_file(path: Path) -> tuple[bool, PermissionError | None]:
    """Check whether `path` is a non-symlink, readable, non-empty regular file."""
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
            return False, None
        with path.open("rb") as fh:
            return bool(fh.read(1)), None
    except PermissionError as exc:
        return False, exc
    except OSError:
        return False, None


def _probe_sbctl_enrollment(sbctl_bin: str) -> tuple[bool, PermissionError | None]:
    """Return `(enrolled, permission_error)` from `sbctl status --json`."""
    if not sbctl_bin:
        return False, None
    try:
        result = _run([sbctl_bin, "status", "--json"])
    except PermissionError as exc:
        return False, exc
    except (OSError, subprocess.TimeoutExpired):
        return False, None
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if _bb._is_permission_error_text(stderr):
            return False, PermissionError(f"sbctl status requires administrator privileges: {stderr}")
        return False, None
    try:
        data = json.loads(result.stdout)
    except (ValueError, TypeError):
        return False, None
    enrolled = (
        isinstance(data, dict)
        and data.get("installed") is True
        and data.get("setup_mode") is False
        and data.get("secure_boot") is True
    )
    return enrolled, None


def _sbctl_keys_enrolled(sbctl_bin: str) -> bool:
    """Return True iff `sbctl status --json` confirms keys are enrolled and Secure Boot is active."""
    enrolled, _ = _probe_sbctl_enrollment(sbctl_bin)
    return enrolled


def _require_regular_file(path: Path, label: str) -> None:
    """Raise BootloaderInvocationError unless `path` is an existing non-symlink regular file."""
    try:
        st = path.lstat()
    except FileNotFoundError as exc:
        raise BootloaderInvocationError(f"{label} does not exist: {path}") from exc
    except PermissionError:
        raise
    except OSError as exc:
        raise BootloaderInvocationError(f"Cannot inspect {label} {path}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise BootloaderInvocationError(f"Refusing to operate on symlink {label}: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise BootloaderInvocationError(f"{label} is not a regular file: {path}")


def _read_regular_text(path: Path, label: str) -> str:
    _require_regular_file(path, label)
    try:
        return path.read_bytes().decode("utf-8")
    except PermissionError:
        raise
    except (OSError, UnicodeError) as exc:
        raise BootloaderInvocationError(f"Cannot read {label} {path}: {exc}") from exc


def _bootctl_loader_product() -> str | None:
    """Extract the active boot loader Product string from `bootctl status`, or None."""
    status = _bb._parse_bootctl_status(runner=_run)
    if status.permission_denied and not status.product:
        raise PermissionError("Cannot inspect active boot loader via bootctl status: permission denied")
    return status.product


def _active_loader_product(efivars_root: str = "/sys/firmware/efi/efivars") -> str | None:
    """Return the active boot loader product name from EFI LoaderInfo or bootctl."""
    info = _read_efi_loader_info(efivars_root)
    if info and info.strip().casefold() not in ("", "n/a", "unknown"):
        return info.strip()
    product = _bootctl_loader_product()
    if product and product.strip().casefold() not in ("", "n/a", "unknown"):
        return product.strip()
    return None


def _is_competing_loader_for_limine(product: str | None) -> bool:
    """True when a reported active boot loader is not Limine; None preserves BIOS fallback."""
    return bool(product and "limine" not in product.casefold())


def detect_secure_boot(efivars_root: str = "/sys/firmware/efi/efivars") -> bool | None:
    """Detect UEFI Secure Boot state from efivarfs (`True`, `False`, or `None`)."""
    path = Path(efivars_root) / f"SecureBoot-{SECURE_BOOT_GUID}"
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode):
            return None
        with path.open("rb") as fh:
            blob = fh.read(EFIVAR_ATTR_PREFIX_LEN + 8)
    except OSError:
        return None
    if len(blob) < EFIVAR_ATTR_PREFIX_LEN + 1:
        return None
    value = blob[EFIVAR_ATTR_PREFIX_LEN]
    if value == 1:
        return True
    if value == 0:
        return False
    return None


def _probe_uki_signer(
    *,
    sbctl_bin: str | None = None,
    sbctl_key_dirs: tuple[str, ...] = _DEFAULT_SBCTL_KEY_DIRS,
) -> tuple[str | None, PermissionError | None]:
    """Return `("sbctl", None)` when keys are readable, or `(None, perm_err)` if blocked."""
    sbctl = sbctl_bin if sbctl_bin is not None else _subproc.find_executable("sbctl")
    if not sbctl:
        return None, None
    perm_error: PermissionError | None = None
    for directory in sbctl_key_dirs:
        key_dir = Path(directory) / "db"
        key_ok, key_err = _probe_nonempty_readable_regular_file(key_dir / "db.key")
        if key_err is not None:
            perm_error = perm_error or key_err
            continue
        pem_ok, pem_err = _probe_nonempty_readable_regular_file(key_dir / "db.pem")
        if pem_err is not None:
            perm_error = perm_error or pem_err
            continue
        if key_ok and pem_ok:
            return "sbctl", None
    return None, perm_error


def detect_uki_signer(
    *,
    sbctl_bin: str | None = None,
    sbctl_key_dirs: tuple[str, ...] = _DEFAULT_SBCTL_KEY_DIRS,
) -> str | None:
    """Return `"sbctl"` when sbctl and readable non-empty signing keys (`db/db.key`, `db/db.pem`) exist.

    Raises `PermissionError` when `sbctl` is installed but key directories/files
    cannot be read with current privileges (rather than misreporting absent keys).
    """
    signer, perm_error = _probe_uki_signer(sbctl_bin=sbctl_bin, sbctl_key_dirs=sbctl_key_dirs)
    if signer is None and perm_error is not None:
        raise perm_error
    return signer


def assess_uki_safety(
    *,
    efivars_root: str = "/sys/firmware/efi/efivars",
    sbctl_bin: str | None = None,
    sbctl_key_dirs: tuple[str, ...] = _DEFAULT_SBCTL_KEY_DIRS,
) -> SecureBootState:
    """Assess whether rebuilding a UKI on this host is safe under UEFI Secure Boot."""
    sb = detect_secure_boot(efivars_root)
    signer, key_perm_error = _probe_uki_signer(sbctl_bin=sbctl_bin, sbctl_key_dirs=sbctl_key_dirs)
    if sb is False:
        return SecureBootState(
            enabled=False,
            uki_signer=signer,
            can_rebuild_uki=True,
            reason="UEFI Secure Boot is disabled; UKI rebuild is safe with a paired recovery image.",
        )
    if sb is True and signer == "sbctl":
        resolved_sbctl = sbctl_bin if sbctl_bin is not None else _subproc.find_executable("sbctl")
        enrolled, enroll_perm_error = (
            _probe_sbctl_enrollment(resolved_sbctl) if resolved_sbctl else (False, None)
        )
        if enrolled:
            return SecureBootState(
                enabled=True,
                uki_signer=signer,
                can_rebuild_uki=True,
                reason=f"UEFI Secure Boot is active with verified {signer} signing keys.",
            )
        if enroll_perm_error is not None:
            return SecureBootState(
                enabled=True,
                uki_signer=signer,
                can_rebuild_uki=False,
                reason=(
                    "UEFI Secure Boot is active and sbctl signing keys were detected, "
                    "but sbctl enrollment status cannot be verified without administrator privileges "
                    f"({enroll_perm_error}). Run as administrator to verify."
                ),
            )
        return SecureBootState(
            enabled=True,
            uki_signer=signer,
            can_rebuild_uki=False,
            reason=(
                "UEFI Secure Boot is active, but sbctl signing keys are not enrolled in firmware "
                "(or sbctl status could not confirm enrollment). Enroll your sbctl keys first, "
                "or (if kernel_lockdown is inactive) use --method systemd / --method udev."
            ),
        )
    if sb is True and key_perm_error is not None:
        return SecureBootState(
            enabled=True,
            uki_signer="sbctl",
            can_rebuild_uki=False,
            reason=(
                "UEFI Secure Boot is enabled and sbctl is installed, but signing keys cannot be verified "
                f"without administrator privileges ({key_perm_error}). Run as administrator to verify "
                "sbctl signing capability."
            ),
        )
    if sb is True:
        return SecureBootState(
            enabled=True,
            uki_signer=None,
            can_rebuild_uki=False,
            reason=(
                "UEFI Secure Boot is enabled and no configured UKI signing tool (such as sbctl) was found. "
                "Rebuilding an unsigned UKI would fail Secure Boot verification. "
                "Configure sbctl (or disable Secure Boot); if kernel_lockdown is inactive, "
                "--method systemd or --method udev avoids rebuilding the UKI."
            ),
        )
    return SecureBootState(
        enabled=None,
        uki_signer=signer,
        can_rebuild_uki=False,
        reason=(
            "Could not determine UEFI Secure Boot state. "
            "Refusing UKI rebuild to avoid an unbootable image "
            "(if kernel_lockdown is inactive, --method systemd or --method udev avoids rebuilding the UKI)."
        ),
    )


def _has_wizard_mapping(rows: list[str]) -> bool:
    return any(_bb._WIZARD_MAPPING.fullmatch(m) for m in _bb._effective_mappings(rows))


def _check_no_conflicting_mapping(rows: list[str], arg: str) -> None:
    if not arg.startswith((_bb._EDID, _bb._EDID_ALIAS)):
        return
    requested = _bb._mappings(arg)
    selectors = {v.split(":", 1)[0] for v in requested if ":" in v}
    for item in _bb._effective_mappings(rows):
        if item.split(":", 1)[0] in selectors and item not in requested:
            raise BootloaderInvocationError(f"Conflicting existing mapping {item}")


# ---------------------------------------------------------------------------
# Limine v8+ backend
# ---------------------------------------------------------------------------


@dataclass
class _LimineEntry:
    name: str
    header_idx: int
    end_idx: int
    in_recovery: bool
    depth: int = 1
    is_group: bool = False
    menu_path: tuple[str, ...] = ()
    protocol: str | None = None
    kernel_paths: list[str] = field(default_factory=list)
    module_paths: list[str] = field(default_factory=list)
    cmdline_lines: list[tuple[int, str, str, str]] = field(default_factory=list)
    indent: str = ""


def _assert_limine_markers(text: str, path: Path) -> None:
    _marker_block.assert_paired_markers(
        text,
        begin=_MENU_BEGIN,
        end=_MENU_END,
        context=str(path),
        exc_factory=BootloaderInvocationError,
    )
    _marker_block.assert_paired_markers(
        text,
        begin=_RECOVERY_BEGIN,
        end=_RECOVERY_END,
        context=str(path),
        exc_factory=BootloaderInvocationError,
    )


def _parse_limine_entries(text: str, path: Path) -> list[_LimineEntry]:
    _assert_limine_markers(text, path)
    lines = text.splitlines(keepends=True)
    entries: list[_LimineEntry] = []
    current: _LimineEntry | None = None
    in_recovery = False
    path_stack: list[tuple[int, str]] = []

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped == _RECOVERY_BEGIN:
            if current is not None:
                current.end_idx = idx
                current = None
            in_recovery = True
            path_stack.clear()
            continue
        if stripped == _RECOVERY_END:
            if current is not None:
                current.end_idx = idx
                current = None
            in_recovery = False
            path_stack.clear()
            continue
        if stripped in (_MENU_BEGIN, _MENU_END) or not stripped or stripped.startswith("#"):
            continue
        if line.lstrip().startswith("/"):
            if current is not None:
                current.end_idx = idx
            stripped_left = line.lstrip().rstrip("\r\n")
            depth = len(stripped_left) - len(stripped_left.lstrip("/"))
            raw_title = stripped_left[depth:]
            is_group = raw_title.startswith("+")
            if is_group:
                raw_title = raw_title[1:]
            name = raw_title.strip()
            while path_stack and path_stack[-1][0] >= depth:
                path_stack.pop()
            menu_path = tuple(part for _, part in path_stack) + (name,)
            path_stack.append((depth, name))
            current = _LimineEntry(
                name=name,
                header_idx=idx,
                end_idx=len(lines),
                in_recovery=in_recovery,
                depth=depth,
                is_group=is_group,
                menu_path=menu_path,
            )
            entries.append(current)
            continue
        if current is None:
            continue
        match = _LIMINE_KV_RE.match(line)
        if not match:
            continue
        ws, key, sep, val, eol = match.groups()
        key_lower = key.lower()
        if ws and not current.indent:
            current.indent = ws
        if key_lower == "protocol":
            current.protocol = val.split("#", 1)[0].strip().lower()
        elif key_lower in ("path", "kernel_path"):
            current.kernel_paths.append(val.strip())
        elif key_lower == "module_path":
            current.module_paths.append(val.strip())
        elif key_lower in ("cmdline", "kernel_cmdline"):
            current.cmdline_lines.append((idx, ws + key + sep, val, eol or ""))

    if current is not None:
        current.end_idx = len(lines)
    return entries


def _limine_needs_visible_timeout(bare_text: str) -> bool:
    """Return True when global Limine `timeout:` is omitted, invalid, or `< 10` (leaves `no` untouched)."""
    effective: str | None = None
    for line in bare_text.splitlines():
        stripped = line.strip()
        if stripped == _RECOVERY_BEGIN or line.lstrip().startswith("/"):
            break
        code = line.split("#", 1)[0].strip()
        if not code:
            continue
        match = _LIMINE_KV_RE.match(code)
        if match and match[2].lower() == "timeout":
            effective = match[4].strip().lower()
    if effective is None:
        return True
    if effective == "no":
        return False
    try:
        return int(effective) < 10
    except ValueError:
        return True


def _rewrite_limine_menu_block(text: str, path: Path, *, active: bool) -> str:
    _assert_limine_markers(text, path)
    bare = _marker_block.rewrite_block(text, begin=_MENU_BEGIN, end=_MENU_END, body="")
    body = _LIMINE_MENU_BODY if (active and _limine_needs_visible_timeout(bare)) else ""
    if not body:
        return bare
    if any(line.strip() == _MENU_BEGIN for line in text.splitlines()):
        return _marker_block.rewrite_block(text, begin=_MENU_BEGIN, end=_MENU_END, body=body)
    lines = text.splitlines(keepends=True)
    first_entry = next(
        (
            i
            for i, line in enumerate(lines)
            if line.strip() == _RECOVERY_BEGIN or line.lstrip().startswith("/")
        ),
        len(lines),
    )
    insert_at = first_entry
    while insert_at > 0 and not lines[insert_at - 1].strip():
        insert_at -= 1
    prefix = "".join(lines[:insert_at])
    suffix = "".join(lines[insert_at:])
    updated_prefix = _marker_block.rewrite_block(prefix, begin=_MENU_BEGIN, end=_MENU_END, body=body)
    if "\r\n" in text and "\r\n" not in prefix:
        updated_prefix = updated_prefix.replace("\n", "\r\n")
    return updated_prefix + suffix


def _split_limine_entry_path(raw: str) -> tuple[tuple[str, ...], int | None]:
    """Split a Limine v8+ slash-separated `default_entry:` path and optional `#N` duplicate suffix."""
    text = raw.strip()
    dup_idx: int | None = None
    parts: list[str] = []
    buf: list[str] = []
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if ch == "\\" and i + 1 < length:
            buf.append(text[i + 1])
            i += 2
            continue
        if ch == "/":
            part = "".join(buf).strip()
            if part:
                parts.append(part)
            buf = []
            i += 1
            continue
        if ch == "#" and i + 1 < length and text[i + 1 :].isdigit():
            dup_idx = int(text[i + 1 :])
            break
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return tuple(parts), dup_idx


def _limine_visible_entries(non_recovery: list[_LimineEntry]) -> tuple[list[_LimineEntry], set[int]]:
    """Return Limine v8+ visible entries in menu order plus header indices that are directories."""
    dir_headers: set[int] = set()
    for idx, entry in enumerate(non_recovery):
        if entry.is_group or (idx + 1 < len(non_recovery) and non_recovery[idx + 1].depth > entry.depth):
            dir_headers.add(entry.header_idx)
    visible: list[_LimineEntry] = []
    stack: list[tuple[int, bool]] = []
    for entry in non_recovery:
        while stack and stack[-1][0] >= entry.depth:
            stack.pop()
        if all(expanded for _, expanded in stack):
            visible.append(entry)
        if entry.header_idx in dir_headers:
            stack.append((entry.depth, entry.is_group))
    return visible, dir_headers


def _parse_limine_default_entry(text: str, path: Path) -> int | str | None:
    """Parse top-level `default_entry:` (1-based index or v8+ path) before the first `/` entry."""
    raw_value: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == _RECOVERY_BEGIN or line.lstrip().startswith("/"):
            break
        code = line.split("#", 1)[0].strip()
        if not code:
            continue
        match = _LIMINE_KV_RE.match(code)
        if match and match[2].lower() == "default_entry":
            raw_value = match[4].strip()
    if raw_value is None:
        return None
    if re.fullmatch(r"-?\d+", raw_value):
        index = int(raw_value)
        if index < 1:
            raise BootloaderInvocationError(f"Out-of-range default_entry {index} in {path} (must be >= 1)")
        return index
    if "/" in raw_value:
        return raw_value
    raise BootloaderInvocationError(
        f"Invalid default_entry value {raw_value!r} in {path}; "
        "expected a 1-based integer index or slash-separated entry path"
    )


def _limine_cmdline_identity(rows: list[str]) -> tuple[str, str]:
    """Extract normalized `(root, subvol)` identity tokens from kernel cmdline rows."""
    root = ""
    subvol = ""
    subvol_id = ""
    for _, _, word in _bb._kernel_tokens(rows):
        if word.startswith("root="):
            root = "root=" + word.partition("=")[2].strip('"')
        elif word.startswith("rootflags="):
            for flag in word.partition("=")[2].strip('"').split(","):
                if flag.startswith("subvol="):
                    val = flag.partition("=")[2].strip('"').strip("/")
                    subvol = f"subvol=/{val}" if val else "subvol=/"
                elif flag.startswith("subvolid="):
                    subvol_id = flag
        elif word.startswith("subvol="):
            val = word.partition("=")[2].strip('"').strip("/")
            subvol = f"subvol=/{val}" if val else "subvol=/"
        elif word.startswith("subvolid="):
            subvol_id = word
    subvol_key = f"{subvol},{subvol_id}" if (subvol and subvol_id) else (subvol or subvol_id)
    return root, subvol_key


def _split_limine_uri_hash(raw: str) -> tuple[str, str | None]:
    """Split an optional Limine `#<128-hex-blake2b>` integrity hash suffix from a URI."""
    token = raw.strip().split()[0] if raw.strip() else ""
    if "#" not in token:
        return token, None
    match = _LIMINE_HASH_RE.search(token)
    if not match:
        raise BootloaderInvocationError(
            f"Invalid Limine URI integrity hash in {raw!r}; "
            "expected <uri>#<128-hex-blake2b> (e.g. boot():/vmlinuz-linux#<blake2b>)"
        )
    return token[: match.start()], match[1].lower()


def _resolve_limine_uri(boot_root: Path, raw: str) -> str:
    token, _ = _split_limine_uri_hash(raw)
    match = _LIMINE_LOCAL_URI_RE.fullmatch(token)
    if not match:
        if _LIMINE_FOREIGN_URI_RE.fullmatch(token):
            raise BootloaderInvocationError(
                f"Refusing Limine URI with foreign volume prefix {raw!r}; "
                "only local boot():/... or /... paths (with optional #<blake2b>) are supported"
            )
        raise BootloaderInvocationError(
            f"Cannot resolve Limine image URI {raw!r}; expected boot():/<path> or /<path>"
        )
    rel = "/" + match[1].lstrip("/")
    if rel.startswith("/boot/") and boot_root.name == "boot" and not (boot_root / rel.lstrip("/")).exists():
        rel = rel.removeprefix("/boot")
    return rel


class LimineBackend(_bb._BootAdapter):
    """Bootloader adapter for Limine v8+ `limine.conf` installations."""

    supports_recovery_entry: bool = True

    def __init__(
        self,
        config_path: str | None = None,
        boot_root: str | None = None,
        efivars_root: str = "/sys/firmware/efi/efivars",
        proc_cmdline_path: str = "/proc/cmdline",
    ) -> None:
        self._config_path_override = config_path
        self._boot_root_override = Path(boot_root) if boot_root is not None else None
        self._efivars_root = efivars_root
        self._proc_cmdline_path = Path(proc_cmdline_path)

    @classmethod
    def probe(cls, *, efivars_root: str = "/sys/firmware/efi/efivars") -> bool:
        product = _active_loader_product(efivars_root)
        if product and "limine" in product.casefold():
            return True
        if _is_competing_loader_for_limine(product):
            return False
        perm_error: PermissionError | None = None
        for candidate in LIMINE_CONF_CANDIDATES:
            try:
                if _is_readable_regular_file(Path(candidate), propagate_permission=True):
                    return True
            except PermissionError as exc:
                perm_error = perm_error or exc
        if perm_error is not None:
            raise perm_error
        return False

    def _resolve_config_path(self) -> Path:
        if self._config_path_override is not None:
            return Path(self._config_path_override)
        perm_error: PermissionError | None = None
        for candidate in LIMINE_CONF_CANDIDATES:
            path = Path(candidate)
            try:
                if _is_readable_regular_file(path, propagate_permission=True):
                    return path
            except PermissionError as exc:
                perm_error = perm_error or exc
        if perm_error is not None:
            raise perm_error
        for candidate in LIMINE_CONF_CANDIDATES:
            path = Path(candidate)
            if path.is_symlink():
                raise BootloaderInvocationError(f"Refusing to operate on symlink Limine config: {path}")
        raise BootloaderInvocationError(
            "No readable Limine configuration file found "
            f"(searched: {', '.join(LIMINE_CONF_CANDIDATES)})"
        )

    def _resolve_boot_root(self, config_path: Path | None = None) -> Path:
        if self._boot_root_override is not None:
            return self._boot_root_override
        cfg = config_path if config_path is not None else self._resolve_config_path()
        if cfg.parent.name.lower() == "limine":
            return cfg.parent.parent
        return cfg.parent

    @property
    def config_path(self) -> Path:
        return self._resolve_config_path()

    def _select_linux_entries(self, all_entries: list[_LimineEntry], path: Path) -> list[_LimineEntry]:
        entries = [e for e in all_entries if not e.in_recovery and e.protocol == "linux"]
        if not entries:
            raise BootloaderInvocationError(f"No editable Linux entries found in {path}")
        for entry in entries:
            if len(entry.cmdline_lines) > 1:
                raise BootloaderInvocationError(
                    f"Ambiguous duplicate cmdline/kernel_cmdline keys in Limine entry {entry.name!r}"
                )
        identities = [_limine_cmdline_identity([val for _, _, val, _ in e.cmdline_lines]) for e in entries]
        if len(set(identities)) <= 1:
            return entries
        try:
            proc_cmdline = self._proc_cmdline_path.read_bytes().decode("utf-8", errors="replace").strip()
        except PermissionError:
            raise
        except OSError as exc:
            raise BootloaderInvocationError(
                f"Limine config {path} contains entries for multiple OS roots or Btrfs snapshots "
                f"and {self._proc_cmdline_path} could not be read: {exc}"
            ) from exc
        live_identity = _limine_cmdline_identity([proc_cmdline])
        if not any(live_identity):
            raise BootloaderInvocationError(
                f"Limine config {path} contains entries for multiple OS roots or Btrfs snapshots, "
                f"and {self._proc_cmdline_path} ({proc_cmdline!r}) has no root=/subvol= identity."
            )
        matched = [e for e, ident in zip(entries, identities, strict=True) if ident == live_identity]
        if not matched:
            raise BootloaderInvocationError(
                f"Limine config {path} contains entries for multiple OS roots or Btrfs snapshots "
                f"({sorted(set(identities))!r}) that do not match the running system ({live_identity!r})."
            )
        return matched

    def _linux_entries(self, text: str, path: Path) -> list[_LimineEntry]:
        return self._select_linux_entries(_parse_limine_entries(text, path), path)

    def _primary_linux_entry(self, text: str, path: Path) -> _LimineEntry:
        all_entries = _parse_limine_entries(text, path)
        linux_entries = self._select_linux_entries(all_entries, path)
        default_sel = _parse_limine_default_entry(text, path)
        if default_sel is None:
            return linux_entries[0]
        non_recovery = [e for e in all_entries if not e.in_recovery]
        visible, dir_headers = _limine_visible_entries(non_recovery)
        if isinstance(default_sel, int):
            if default_sel > len(visible):
                raise BootloaderInvocationError(
                    f"Limine default_entry {default_sel} is out of range for {path} "
                    f"(found {len(visible)} visible entries)"
                )
            selected = visible[default_sel - 1]
            label = str(default_sel)
        else:
            target_path, dup_idx = _split_limine_entry_path(default_sel)
            matches = [e for e in non_recovery if e.menu_path == target_path]
            if dup_idx is not None:
                if dup_idx < 1 or dup_idx > len(matches):
                    raise BootloaderInvocationError(
                        f"Limine default_entry {default_sel!r} is out of range for {path} "
                        f"(matched {len(matches)} entries)"
                    )
                selected = matches[dup_idx - 1]
            elif len(matches) == 1:
                selected = matches[0]
            elif not matches:
                raise BootloaderInvocationError(
                    f"Limine default_entry {default_sel!r} was not found in {path}"
                )
            else:
                raise BootloaderInvocationError(
                    f"Limine default_entry {default_sel!r} matches {len(matches)} entries in {path}; "
                    "append #<N> to disambiguate"
                )
            label = repr(default_sel)
        if selected.header_idx in dir_headers and selected.protocol is None:
            raise BootloaderInvocationError(
                f"Limine default_entry {label} ({selected.name!r}) points to a directory/group header, "
                f"not a Linux entry (use a child entry index or path such as '{'/'.join(selected.menu_path)}/<entry>')"
            )
        if selected.protocol != "linux":
            raise BootloaderInvocationError(
                f"Limine default_entry {label} ({selected.name!r}) is not a Linux entry "
                f"(protocol={selected.protocol!r})"
            )
        if selected not in linux_entries:
            raise BootloaderInvocationError(
                f"Limine default_entry {label} ({selected.name!r}) does not match the running system"
            )
        return selected

    def _plan_edit(self, text: str, path: Path, arg: str, *, remove: bool, preflight: bool = False) -> str:
        if not _bb._ARG.fullmatch(arg):
            raise BootloaderInvocationError(f"Unsupported kernel argument {arg!r}")
        linux_entries = self._linux_entries(text, path)
        lines = text.splitlines(keepends=True)
        eol = "\r\n" if "\r\n" in text else "\n"
        insertions: list[tuple[int, str]] = []
        any_edid = False

        for entry in linux_entries:
            if not entry.kernel_paths:
                raise BootloaderInvocationError(f"Limine Linux entry {entry.name!r} has no kernel path")
            rows = [val for _, _, val, _ in entry.cmdline_lines]
            if not remove:
                _bb._check_firmware_options(rows)
                if preflight or any(_bb._WIZARD_MAPPING.fullmatch(m) for m in _bb._mappings(arg)):
                    _check_no_conflicting_mapping(rows, arg)
            if not entry.cmdline_lines:
                if remove:
                    continue
                edited = _bb._edit_options([""], arg, remove=False)[0]
                insert_at = entry.end_idx
                while insert_at > entry.header_idx + 1 and not lines[insert_at - 1].strip():
                    insert_at -= 1
                indent = entry.indent or "    "
                if insert_at > 0 and not lines[insert_at - 1].endswith("\n"):
                    lines[insert_at - 1] += eol
                insertions.append((insert_at, f"{indent}cmdline: {edited}{eol}"))
                any_edid = any_edid or _has_wizard_mapping([edited])
            else:
                values = _bb._edit_options(rows, arg, remove=remove)
                for (line_idx, prefix, old_val, line_eol), new_val in zip(entry.cmdline_lines, values, strict=True):
                    if new_val != old_val:
                        lines[line_idx] = (prefix + new_val + line_eol) if new_val else ""
                if remove and _bb._effective_mappings(values):
                    _bb._check_firmware_options(values)
                any_edid = any_edid or _has_wizard_mapping(values)

        for insert_at, new_line in reversed(insertions):
            lines.insert(insert_at, new_line)

        updated = "".join(lines)
        return _rewrite_limine_menu_block(updated, path, active=any_edid)

    def preflight(self, arg: str) -> None:
        cfg = self._resolve_config_path()
        text = _read_regular_text(cfg, "Limine config")
        self._plan_edit(text, cfg, arg, remove=False, preflight=True)
        for entry in self._linux_entries(text, cfg):
            for mod in entry.module_paths:
                _, digest = _split_limine_uri_hash(mod)
                if digest is not None:
                    raise BootloaderInvocationError(
                        f"Limine entry {entry.name!r} in {cfg} has a BLAKE2b integrity hash on "
                        f"module_path {mod!r}. Rebuilding the initramfs invalidates that hash and "
                        "would prevent booting; update hashes with your Limine hook or remove the "
                        "#<blake2b> suffix before installing firmware."
                    )
        self._primary_linux_entry(text, cfg)

    def add_kernel_arg(self, arg: str) -> None:
        cfg = self._resolve_config_path()
        text = _read_regular_text(cfg, "Limine config")
        updated = self._plan_edit(text, cfg, arg, remove=False)
        if updated == text:
            return
        try:
            with self._changes() as files:
                files.write(cfg, updated)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot write Limine config {cfg}: {exc}") from exc

    def remove_kernel_arg(self, arg: str) -> None:
        cfg = self._resolve_config_path()
        text = _read_regular_text(cfg, "Limine config")
        updated = self._plan_edit(text, cfg, arg, remove=True)
        if updated == text:
            return
        try:
            with self._changes() as files:
                files.write(cfg, updated)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot write Limine config {cfg}: {exc}") from exc

    def install_recovery_entry(self, kernel_arg_to_strip: str) -> None:
        cfg = self._resolve_config_path()
        text = _read_regular_text(cfg, "Limine config")
        primary = self._primary_linux_entry(text, cfg)
        lines = text.splitlines(keepends=True)
        rows = [val for _, _, val, _ in primary.cmdline_lines]
        _bb._check_init_edid(rows)
        cleaned = _bb._strip_kernel_args(rows, kernel_arg_to_strip)
        cleaned_by_line = {
            line_idx: (prefix, new_val)
            for (line_idx, prefix, _, _), new_val in zip(primary.cmdline_lines, cleaned, strict=True)
        }
        body_end = primary.end_idx
        while body_end > primary.header_idx + 1 and not lines[body_end - 1].strip():
            body_end -= 1
        stanza_lines = [f"/EDID Wizard Recovery ({primary.name})"]
        for idx in range(primary.header_idx + 1, body_end):
            if idx in cleaned_by_line:
                prefix, new_val = cleaned_by_line[idx]
                if new_val:
                    stanza_lines.append(prefix + new_val)
            else:
                stanza_lines.append(lines[idx].rstrip("\r\n"))
        recovery_body = "\n".join(stanza_lines)
        updated = _marker_block.rewrite_block(
            text,
            begin=_RECOVERY_BEGIN,
            end=_RECOVERY_END,
            body=recovery_body,
        )
        try:
            with self._changes() as files:
                files.write(cfg, updated)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot write Limine recovery entry to {cfg}: {exc}") from exc

    def remove_recovery_entry(self) -> None:
        cfg = self._resolve_config_path()
        if not cfg.exists() and not cfg.is_symlink():
            return
        text = _read_regular_text(cfg, "Limine config")
        _assert_limine_markers(text, cfg)
        updated = _marker_block.rewrite_block(
            text,
            begin=_RECOVERY_BEGIN,
            end=_RECOVERY_END,
            body="",
        )
        if updated == text:
            return
        try:
            with self._changes() as files:
                files.write(cfg, updated)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot remove Limine recovery entry from {cfg}: {exc}") from exc

    def has_kernel_arg(self, arg: str, *, for_removal: bool = False) -> bool | None:
        try:
            cfg = self._resolve_config_path()
            text = _read_regular_text(cfg, "Limine config")
            entries = self._linux_entries(text, cfg)
            present = {
                _bb._entry_has_arg(
                    " ".join(val for _, _, val, _ in entry.cmdline_lines),
                    arg,
                    for_removal=for_removal,
                )
                for entry in entries
            }
            if len(present) != 1:
                return None
            return True in present
        except (BootloaderInvocationError, OSError, UnicodeError):
            return None

    def has_recovery_entry(self) -> bool:
        try:
            cfg = self._resolve_config_path()
            text = _read_regular_text(cfg, "Limine config")
            all_entries = _parse_limine_entries(text, cfg)
            recovery = [e for e in all_entries if e.in_recovery and e.protocol == "linux"]
            if len(recovery) != 1:
                return False
            primary = self._primary_linux_entry(text, cfg)
            rec = recovery[0]
            if rec.kernel_paths != primary.kernel_paths or rec.module_paths != primary.module_paths:
                return False
            rec_rows = [val for _, _, val, _ in rec.cmdline_lines]
            _bb._check_init_edid(rec_rows)
            rec_tokens = [word for _, _, word in _bb._kernel_tokens(rec_rows)]
            if any(word.startswith(_bb._EDID) for word in rec_tokens):
                return False
            pri_rows = [val for _, _, val, _ in primary.cmdline_lines]
            expected_tokens = [
                word for _, _, word in _bb._kernel_tokens(pri_rows) if not word.startswith(_bb._EDID)
            ]
            return rec_tokens == expected_tokens and _bb._init_tail(rec_rows) == _bb._init_tail(pri_rows)
        except (BootloaderInvocationError, OSError, UnicodeError):
            return False

    def boot_targets(self) -> tuple[BootTarget, ...]:
        cfg = self._resolve_config_path()
        boot_root = self._resolve_boot_root(cfg)
        text = _read_regular_text(cfg, "Limine config")
        targets: list[BootTarget] = []
        for entry in self._linux_entries(text, cfg):
            if len(entry.kernel_paths) != 1:
                raise BootloaderInvocationError(f"Ambiguous kernel path in Limine entry {entry.name!r}")
            kernel_rel = _resolve_limine_uri(boot_root, entry.kernel_paths[0])
            initrd_rels = [_resolve_limine_uri(boot_root, mod) for mod in entry.module_paths]
            rows = [val for _, _, val, _ in entry.cmdline_lines]
            first = _bb._firmware_directory(rows) == "/lib/firmware"
            targets.append(_bb._boot_target(boot_root, kernel_rel, initrd_rels, canonical_first=first))
        return tuple(targets)


# ---------------------------------------------------------------------------
# rEFInd backend
# ---------------------------------------------------------------------------


@dataclass
class _RefindStanza:
    line_idx: int
    indent: str
    label: str
    sep: str
    options: str
    tail: str
    eol: str
    in_recovery: bool


def _assert_refind_linux_markers(text: str, path: Path) -> None:
    _marker_block.assert_paired_markers(
        text,
        begin=_RECOVERY_BEGIN,
        end=_RECOVERY_END,
        context=str(path),
        exc_factory=BootloaderInvocationError,
    )


def _parse_refind_stanzas(text: str, path: Path) -> list[_RefindStanza]:
    _assert_refind_linux_markers(text, path)
    stanzas: list[_RefindStanza] = []
    in_recovery = False
    for idx, line in enumerate(text.splitlines(keepends=True)):
        stripped = line.strip()
        if stripped == _RECOVERY_BEGIN:
            in_recovery = True
            continue
        if stripped == _RECOVERY_END:
            in_recovery = False
            continue
        if not stripped or stripped.startswith("#"):
            continue
        match = _REFIND_STANZA_RE.match(line)
        if not match:
            raise BootloaderInvocationError(
                f"Malformed stanza line {idx + 1} in {path}: {stripped!r}; "
                'expected \'<label>\' \'<kernel options>\' using double quotes ("Label" "options")'
            )
        indent, label, sep, options, tail, eol = match.groups()
        stanzas.append(
            _RefindStanza(
                line_idx=idx,
                indent=indent,
                label=label,
                sep=sep,
                options=options,
                tail=tail,
                eol=eol or "",
                in_recovery=in_recovery,
            )
        )
    return stanzas


def _refind_needs_visible_timeout(bare_text: str) -> bool:
    """Return True when `refind.conf` sets an immediate (`< 0`), invalid, or short (`1`-`9` s) timeout.

    In rEFInd, `timeout 0` waits indefinitely and omitted `timeout` defaults to 20 seconds; both stay untouched.
    """
    effective: int | None = None
    for line in bare_text.splitlines():
        code = line.split("#", 1)[0].strip()
        if not code:
            continue
        parts = code.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "timeout":
            try:
                effective = int(parts[1].strip())
            except ValueError:
                effective = -1
    return effective is not None and effective != 0 and effective < 10


def _resolve_refind_initrd_rel(boot_root: Path, raw_value: str) -> str:
    cleaned = raw_value.replace("\\", "/")
    rel = "/" + cleaned.lstrip("/")
    if rel.startswith("/boot/") and boot_root.name == "boot" and not (boot_root / rel.lstrip("/")).exists():
        rel = rel.removeprefix("/boot")
    return rel


def _guess_refind_kernel_rel(boot_root: Path, initrd_rels: list[str]) -> str:
    main = Path(initrd_rels[-1]).name
    candidates: list[str] = []
    m_initramfs = re.fullmatch(r"initramfs-(.+?)(?:-fallback)?\.img", main)
    m_initrd = re.fullmatch(r"initrd\.img-(.+)", main)
    if m_initramfs:
        candidates.append(f"/vmlinuz-{m_initramfs[1]}")
    elif m_initrd:
        candidates.append(f"/vmlinuz-{m_initrd[1]}")
    for rel in candidates:
        if _is_regular_file(boot_root / rel.lstrip("/")):
            return rel
    if boot_root.is_dir():
        kernels = sorted(
            p.name for p in boot_root.iterdir() if p.name.startswith("vmlinuz") and _is_regular_file(p)
        )
        if len(kernels) == 1:
            return "/" + kernels[0]
    return candidates[0] if candidates else "/vmlinuz"


class RefindBackend(_bb._BootAdapter):
    """Bootloader adapter for rEFInd `/boot/refind_linux.conf` installations."""

    supports_recovery_entry: bool = True

    def __init__(
        self,
        linux_conf_path: str = REFIND_LINUX_CONF_PATH,
        refind_conf_path: str | None = None,
        boot_root: str = "/boot",
        efivars_root: str = "/sys/firmware/efi/efivars",
    ) -> None:
        self._linux_conf_path = Path(linux_conf_path)
        self._refind_conf_override = refind_conf_path
        self._boot_root = Path(boot_root)
        self._efivars_root = efivars_root

    @classmethod
    def probe(cls, *, efivars_root: str = "/sys/firmware/efi/efivars") -> bool:
        product = _active_loader_product(efivars_root)
        return bool(product and "refind" in product.casefold()) and _is_readable_regular_file(
            Path(REFIND_LINUX_CONF_PATH), propagate_permission=True,
        )

    def _resolve_refind_conf_path(self) -> Path | None:
        if self._refind_conf_override is not None:
            path = Path(self._refind_conf_override)
            if path.is_symlink():
                raise BootloaderInvocationError(f"Refusing to operate on symlink rEFInd config: {path}")
            return path if path.exists() else None
        if str(self._linux_conf_path) != REFIND_LINUX_CONF_PATH:
            return None
        for candidate in REFIND_CONF_CANDIDATES:
            path = Path(candidate)
            if path.is_symlink():
                raise BootloaderInvocationError(f"Refusing to operate on symlink rEFInd config: {path}")
            if _is_regular_file(path):
                return path
        return None

    def _normal_stanzas(self, text: str) -> list[_RefindStanza]:
        stanzas = [s for s in _parse_refind_stanzas(text, self._linux_conf_path) if not s.in_recovery]
        if not stanzas:
            raise BootloaderInvocationError(f"No editable stanzas found in {self._linux_conf_path}")
        return stanzas

    def _sync_refind_timeout(self, files: BootFiles, *, active: bool) -> None:
        refind_conf = self._resolve_refind_conf_path()
        if refind_conf is None:
            return
        text = _read_regular_text(refind_conf, "rEFInd config")
        _marker_block.assert_paired_markers(
            text,
            begin=_MENU_BEGIN,
            end=_MENU_END,
            context=str(refind_conf),
            exc_factory=BootloaderInvocationError,
        )
        bare = _marker_block.rewrite_block(text, begin=_MENU_BEGIN, end=_MENU_END, body="")
        body = _REFIND_MENU_BODY if (active and _refind_needs_visible_timeout(bare)) else ""
        updated = _marker_block.rewrite_block(text, begin=_MENU_BEGIN, end=_MENU_END, body=body)
        if updated != text:
            files.write(refind_conf, updated)

    def _plan_edit(self, text: str, arg: str, *, remove: bool, preflight: bool = False) -> tuple[str, bool]:
        if not _bb._ARG.fullmatch(arg):
            raise BootloaderInvocationError(f"Unsupported kernel argument {arg!r}")
        stanzas = self._normal_stanzas(text)
        lines = text.splitlines(keepends=True)
        any_edid = False
        for stanza in stanzas:
            rows = [stanza.options]
            if not remove:
                _bb._check_firmware_options(rows)
                if preflight or any(_bb._WIZARD_MAPPING.fullmatch(m) for m in _bb._mappings(arg)):
                    _check_no_conflicting_mapping(rows, arg)
            edited = _bb._edit_options(rows, arg, remove=remove)[0]
            if remove and _bb._effective_mappings([edited]):
                _bb._check_firmware_options([edited])
            any_edid = any_edid or _has_wizard_mapping([edited])
            if edited != stanza.options:
                lines[stanza.line_idx] = (
                    f'{stanza.indent}"{stanza.label}"{stanza.sep}"{edited}"{stanza.tail}{stanza.eol}'
                )
        return "".join(lines), any_edid

    def preflight(self, arg: str) -> None:
        text = _read_regular_text(self._linux_conf_path, "rEFInd linux config")
        self._plan_edit(text, arg, remove=False, preflight=True)
        refind_conf = self._resolve_refind_conf_path()
        if refind_conf is not None:
            conf_text = _read_regular_text(refind_conf, "rEFInd config")
            _marker_block.assert_paired_markers(
                conf_text,
                begin=_MENU_BEGIN,
                end=_MENU_END,
                context=str(refind_conf),
                exc_factory=BootloaderInvocationError,
            )
        self._resolve_boot_targets(text)

    def add_kernel_arg(self, arg: str) -> None:
        text = _read_regular_text(self._linux_conf_path, "rEFInd linux config")
        updated, any_edid = self._plan_edit(text, arg, remove=False)
        try:
            with self._changes() as files:
                if updated != text:
                    files.write(self._linux_conf_path, updated)
                self._sync_refind_timeout(files, active=any_edid)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot update rEFInd configuration: {exc}") from exc

    def remove_kernel_arg(self, arg: str) -> None:
        text = _read_regular_text(self._linux_conf_path, "rEFInd linux config")
        updated, any_edid = self._plan_edit(text, arg, remove=True)
        try:
            with self._changes() as files:
                if updated != text:
                    files.write(self._linux_conf_path, updated)
                self._sync_refind_timeout(files, active=any_edid)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot update rEFInd configuration: {exc}") from exc

    def install_recovery_entry(self, kernel_arg_to_strip: str) -> None:
        text = _read_regular_text(self._linux_conf_path, "rEFInd linux config")
        first = self._normal_stanzas(text)[0]
        _bb._check_init_edid([first.options])
        stripped_opts = _bb._strip_kernel_arg_token(first.options, kernel_arg_to_strip)
        recovery_body = f'"EDID Wizard Recovery" "{stripped_opts}"'
        updated = _marker_block.rewrite_block(
            text,
            begin=_RECOVERY_BEGIN,
            end=_RECOVERY_END,
            body=recovery_body,
        )
        try:
            with self._changes() as files:
                files.write(self._linux_conf_path, updated)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot write rEFInd recovery stanza: {exc}") from exc

    def remove_recovery_entry(self) -> None:
        if not self._linux_conf_path.exists() and not self._linux_conf_path.is_symlink():
            return
        text = _read_regular_text(self._linux_conf_path, "rEFInd linux config")
        _assert_refind_linux_markers(text, self._linux_conf_path)
        updated = _marker_block.rewrite_block(
            text,
            begin=_RECOVERY_BEGIN,
            end=_RECOVERY_END,
            body="",
        )
        if updated == text:
            return
        try:
            with self._changes() as files:
                files.write(self._linux_conf_path, updated)
        except OSError as exc:
            raise BootloaderInvocationError(f"Cannot remove rEFInd recovery stanza: {exc}") from exc

    def has_kernel_arg(self, arg: str, *, for_removal: bool = False) -> bool | None:
        try:
            text = _read_regular_text(self._linux_conf_path, "rEFInd linux config")
            stanzas = self._normal_stanzas(text)
            present = {
                _bb._entry_has_arg(stanza.options, arg, for_removal=for_removal)
                for stanza in stanzas
            }
            if len(present) != 1:
                return None
            return True in present
        except (BootloaderInvocationError, OSError, UnicodeError):
            return None

    def has_recovery_entry(self) -> bool:
        try:
            text = _read_regular_text(self._linux_conf_path, "rEFInd linux config")
            all_stanzas = _parse_refind_stanzas(text, self._linux_conf_path)
            normal = [s for s in all_stanzas if not s.in_recovery]
            recovery = [s for s in all_stanzas if s.in_recovery]
            if not normal or len(recovery) != 1:
                return False
            first = normal[0]
            rec = recovery[0]
            _bb._check_init_edid([rec.options])
            rec_tokens = [word for _, _, word in _bb._kernel_tokens([rec.options])]
            if any(word.startswith(_bb._EDID) for word in rec_tokens):
                return False
            expected_tokens = [
                word for _, _, word in _bb._kernel_tokens([first.options]) if not word.startswith(_bb._EDID)
            ]
            return rec_tokens == expected_tokens and _bb._init_tail([rec.options]) == _bb._init_tail([first.options])
        except (BootloaderInvocationError, OSError, UnicodeError):
            return False

    def _resolve_boot_targets(self, text: str) -> tuple[BootTarget, ...]:
        stanzas = self._normal_stanzas(text)
        targets: list[BootTarget] = []
        seen: set[BootTarget] = set()
        for stanza in stanzas:
            if "%v" in stanza.options:
                raise BootloaderInvocationError(
                    f"rEFInd stanza {stanza.label!r} in {self._linux_conf_path} "
                    "uses unsupported dynamic %v macro; replace %v with an explicit kernel version "
                    "in initrd= (e.g. initrd=\\initramfs-<kver>.img)"
                )
            initrd_rels: list[str] = []
            for _, _, word in _bb._kernel_tokens([stanza.options]):
                if word.lower().startswith("initrd="):
                    val = word.partition("=")[2]
                    if not val:
                        raise BootloaderInvocationError(
                            f"rEFInd stanza {stanza.label!r} in {self._linux_conf_path} "
                            "has an empty initrd= option; set initrd=\\initramfs-<kver>.img"
                        )
                    initrd_rels.append(_resolve_refind_initrd_rel(self._boot_root, val))
            if not initrd_rels:
                raise BootloaderInvocationError(
                    f"rEFInd stanza {stanza.label!r} in {self._linux_conf_path} "
                    "omits an explicit initrd= option; add initrd=\\initramfs-<kver>.img "
                    "(and any microcode image) so the embedded EDID loads at boot"
                )
            kernel_rel = _guess_refind_kernel_rel(self._boot_root, initrd_rels)
            first = _bb._firmware_directory([stanza.options]) == "/lib/firmware"
            target = _bb._boot_target(self._boot_root, kernel_rel, initrd_rels, canonical_first=first)
            if target not in seen:
                seen.add(target)
                targets.append(target)
        if self._boot_root.is_dir():
            covered_kernels: set[Path] = set()
            for target in targets:
                covered_kernels.add(target.kernel)
                with suppress(OSError):
                    covered_kernels.add(target.kernel.resolve())
            uncovered: list[str] = []
            for entry in sorted(self._boot_root.iterdir()):
                if not entry.name.startswith("vmlinuz") or not _is_regular_file(entry):
                    continue
                try:
                    entry_resolved = entry.resolve()
                except OSError:
                    entry_resolved = entry
                if entry not in covered_kernels and entry_resolved not in covered_kernels:
                    uncovered.append(entry.name)
            if uncovered:
                raise BootloaderInvocationError(
                    f"Found additional kernel(s) in {self._boot_root} ({', '.join(uncovered)}) "
                    f"not covered by explicit initrd= stanzas in {self._linux_conf_path.name}; "
                    "add a stanza with initrd= for each kernel or remove unused kernels."
                )
        return tuple(targets)

    def boot_targets(self) -> tuple[BootTarget, ...]:
        text = _read_regular_text(self._linux_conf_path, "rEFInd linux config")
        return self._resolve_boot_targets(text)


__all__ = [
    "LIMINE_CONF_CANDIDATES",
    "REFIND_CONF_CANDIDATES",
    "REFIND_LINUX_CONF_PATH",
    "SECURE_BOOT_GUID",
    "SecureBootState",
    "detect_secure_boot",
    "detect_uki_signer",
    "assess_uki_safety",
    "LimineBackend",
    "RefindBackend",
]
