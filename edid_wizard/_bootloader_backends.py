"""Boot configuration adapters for EDID firmware installation and removal."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path, PurePosixPath
from typing import NamedTuple, Protocol, runtime_checkable

from . import _marker_block
from . import _subprocess as _subproc
from ._boot_files import BootFiles, Reversible
from ._errors import BootloaderInvocationError
from ._logging import get_logger

logger = get_logger(__name__)

_SUBPROCESS_TIMEOUT: float = 30.0

# systemd-boot's vendor GUID — stable in current systemd. The probe
# reads /sys/firmware/efi/efivars/LoaderInfo-<this guid> to identify the
# active boot loader (efivarfs file format prepends a 4-byte attributes
# header before the UTF-16-LE value).
_SYSTEMD_BOOT_GUID = "4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
_EFIVAR_ATTR_PREFIX_LEN = 4

# Marked-block boundaries for idempotent /etc/default/grub edits used by
# UpdateGrubBackend and GrubMkconfigBackend. Both tools source the file
# as a shell script during grub config regeneration.
_GRUB_DEFAULT_BEGIN = "# BEGIN edid-wizard managed args"
_GRUB_DEFAULT_END = "# END edid-wizard managed args"
_GRUB_MENU_BEGIN = "# BEGIN edid-wizard managed recovery menu"
_GRUB_MENU_END = "# END edid-wizard managed recovery menu"
_GRUB_MENU_BODY = "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu"
_LOADER_MENU_BEGIN = "# BEGIN edid-wizard managed recovery menu"
_LOADER_MENU_END = "# END edid-wizard managed recovery menu"
_LOADER_MENU_BODY = "timeout 10"
_GRUBENV_PATH = "/boot/grub2/grubenv"
_GRUBENV_SAVED_KEY = "edid_wizard_saved_menu_auto_hide"

# Recovery-entry filename suffix for BLS backends. Sibling of the
# regular entry, e.g. <machine-id>-<kver>.conf gets a paired
# <machine-id>-<kver>-edid-recovery.conf.
_BLS_RECOVERY_SUFFIX = "-edid-recovery.conf"
_BLS_RESCUE = re.compile(r"-0-rescue(?:[-.+]|$)")
_BLS_COUNTER = re.compile(r"\+\d+(?:-\d+)?$")

# kernel-install.d plugin filename for BLS recovery-entry persistence
# across kernel updates. Drops a script that emits a recovery entry
# every time the kernel-install machinery writes a new BLS entry.
_KERNEL_INSTALL_PLUGIN_NAME = "95-edid-wizard-recovery.install"
_KERNEL_INSTALL_DIR = "/usr/lib/kernel/install.d"


def _run(cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Run a backend subprocess with the project-wide timeout discipline.

    Thin wrapper over `_subprocess.run` that pins the bootloader-side
    30s timeout. Kept as a module-local symbol so test patches that
    target `_bootloader_backends._run` continue to work.
    """
    return _subproc.run(cmd, timeout=_SUBPROCESS_TIMEOUT)


def _read_efi_loader_info(
    efivars_root: str = "/sys/firmware/efi/efivars",
) -> str | None:
    """Return the decoded `LoaderInfo` EFI variable value, or None.

    The efivarfs file format prepends a 4-byte little-endian UEFI
    variable-attributes header to the raw value bytes. The function
    skips the prefix before decoding the remainder as UTF-16-LE.

    Returns None when the variable is absent, read-protected, or
    structurally malformed (too short to contain the attributes prefix).
    """
    path = Path(efivars_root) / f"LoaderInfo-{_SYSTEMD_BOOT_GUID}"
    try:
        blob = path.read_bytes()
    except OSError:
        return None
    if len(blob) <= _EFIVAR_ATTR_PREFIX_LEN:
        return None
    value_bytes = blob[_EFIVAR_ATTR_PREFIX_LEN:]
    try:
        return value_bytes.decode("utf-16-le").rstrip("\x00")
    except UnicodeDecodeError:
        return None


def _loader_choice(product: str) -> bool | None:
    """True selects systemd-boot, False permits GRUB discovery, None vetoes both."""
    product = product.strip().casefold()
    if product.startswith("systemd-boot "):
        return True
    if product in ("", "n/a", "unknown") or re.match(r"^(?:gnu )?grub2?(?:\s|$)", product):
        # BIOS installs often have no loader metadata. The actual GRUB menu
        # and selected local kernel still have to pass the adapter's checks.
        return False
    return None


def _bootctl_status_loader_section_says_systemd_boot() -> bool | None:
    """Only the active loader's Product line can identify a competing loader."""
    try:
        result = _run(["bootctl", "status"])
    except FileNotFoundError:
        return False
    except subprocess.TimeoutExpired as exc:
        output, complete = exc.stdout or b"", False
    else:
        output, complete = result.stdout, result.returncode == 0
    text = output.decode("utf-8", errors="replace") if isinstance(output, bytes) else output
    lines = text.splitlines()
    in_loader_section = False
    section_re = re.compile(r"^\s*(Current Boot Loader|Boot Loader)\s*:", re.I)
    for line in lines:
        if section_re.match(line):
            in_loader_section = True
            continue
        if in_loader_section:
            stripped = line.strip()
            if not stripped:
                # Blank line ends the section.
                in_loader_section = False
                continue
            if stripped.startswith(("Product:", "product:")):
                # bootctl prints the active product before later checks can fail.
                # Partial output can veto GRUB but cannot select systemd-boot.
                choice = _loader_choice(stripped.split(":", 1)[1])
                return None if choice is True and not complete else choice
            # New section without finding Product → fail-safe False.
            if re.match(r"^[A-Z][A-Za-z ]+:", line):
                in_loader_section = False
    return False


def _active_loader_is_systemd_boot(
    efivars_root: str = "/sys/firmware/efi/efivars",
) -> bool | None:
    """Prefer EFI identity. A named third-party loader vetoes stale GRUB tools."""
    loader_info = _read_efi_loader_info(efivars_root)
    if loader_info and loader_info.strip().casefold() not in ("", "n/a", "unknown"):
        return _loader_choice(loader_info)
    return _bootctl_status_loader_section_says_systemd_boot()


class BootTarget(NamedTuple):
    """One Linux command with its main initramfs and any preceding microcode."""

    kernel: Path
    initrd: Path
    microcode: tuple[Path, ...]
    # Explicit firmware_class.path=/lib/firmware moves this directory ahead of updates.
    canonical_first: bool = False


@runtime_checkable
class BootloaderBackend(Protocol):
    """Protocol: a backend that edits the kernel cmdline + optionally
    installs a recovery menu entry.

    `supports_recovery_entry` is a class-level attribute (not a method).
    Capability is intrinsic to the backend; avoids surprise
    NotImplementedError at install time.
    """

    supports_recovery_entry: bool

    @classmethod
    def probe(cls) -> bool:
        """True iff this backend's gate conditions hold on this system."""
        ...

    def add_kernel_arg(self, arg: str) -> None:
        """Add `arg` to the kernel cmdline for all installed kernels.

        Raises BootloaderInvocationError on subprocess non-zero or timeout.
        """
        ...

    def remove_kernel_arg(self, arg: str) -> None:
        """Remove `arg` from the kernel cmdline for all installed kernels.

        Raises BootloaderInvocationError on subprocess non-zero or timeout.
        """
        ...

    def install_recovery_entry(self, kernel_arg_to_strip: str) -> None:
        """Install a boot menu recovery entry per installed kernel.

        Each recovery entry boots the same kernel + initramfs as the
        regular entry but with `kernel_arg_to_strip` removed from the
        cmdline. Backends with `supports_recovery_entry=False` raise
        NotImplementedError.
        """
        ...

    def remove_recovery_entry(self) -> None:
        """Remove all recovery entries previously installed by us."""
        ...

    # R-S25-2 status-query surface: the persist-status path needs to ask
    # the same backend that installed the cmdline arg / recovery entry
    # whether those changes are still on disk, rather than guessing
    # via distro-specific globs (which silently misreport on the wrong
    # distro — D.3 audit finding).

    def transaction(self) -> AbstractContextManager[None]: ...

    def preflight(self, arg: str) -> None: ...

    def boot_targets(self) -> tuple[BootTarget, ...]: ...

    def initrd_paths(self) -> tuple[Path, ...]: ...

    def has_kernel_arg(self, arg: str) -> bool | None:
        """Return whether the backend's persisted config carries `arg`.

        Semantics:
          - True: the backend's source-of-truth (grubby info, BLS
            entries, /etc/default/grub) currently lists `arg`.
          - False: the backend's source-of-truth is readable and does
            NOT contain `arg`.
          - None: the backend cannot determine (degraded — e.g. grubby
            missing on a host even though GrubbyBackend was selected).

        The cmdline arg is the persistent next-boot one, NOT
        /proc/cmdline (which the caller queries directly for the
        current-boot signal).
        """
        ...

    def has_recovery_entry(self) -> bool:
        """Return whether the backend's recovery entry is present on disk.

        BLS backends look for sibling `<entry>-edid-recovery.conf`
        files; non-BLS backends look for `/etc/grub.d/99_edid_wizard_recovery`.
        """
        ...


_EDID = "drm.edid_firmware="
_OWNED = "# Generated by edid-wizard"
_TOKEN = re.compile(r'(?:[^"\s]|"[^"]*")+|"')
_GRUB_TOKEN = re.compile(r"""(?:[^'"\s\\]|\\.|"(?:[^"\\]|\\.)*"|'[^']*')+|['"\\]""")
_OPTION = re.compile(r"^([ \t]*options[ \t]+)([^\r\n]*)(\r?\n)?$", re.I)
_ARG = re.compile(r"[A-Za-z0-9_.-]+=[A-Za-z0-9_,.:/+-]+")
_WIZARD_MAPPING = re.compile(r"([\w.-]+):edid/card\d+-\1\.bin")
_EDID_ALIAS = "drm.edid-firmware="
_FIRMWARE_PATH_KEYS = ("firmware_class.path=", "firmware-class.path=")
_FIRMWARE_PATH_ERROR = (
    "Cannot verify a custom firmware_class.path in both the boot image and the root filesystem. "
    "Remove the custom path from the boot entry before installing firmware."
)
_INIT_EDID = (
    "An EDID option after -- can replace the entire firmware list when DRM loads as a module. "
    "Resolve the EDID option in the init arguments before installing firmware."
)


def _kernel_tokens(
    rows: list[str], *, grub: bool = False, kmod: bool = False,
) -> Iterator[tuple[int, re.Match[str], str]]:
    """Built-in options stop at --. libkmod reads the entire command line."""
    tokens = _GRUB_TOKEN if grub else _TOKEN
    for index, row in enumerate(rows):
        for match in tokens.finditer(row):
            word = match[0]
            if grub:
                # GRUB removes its own single and double quotes before Linux
                # sees a word. BLS and /proc/cmdline use Linux quoting alone.
                try:
                    word = shlex.split(word)[0]
                except ValueError as exc:
                    raise BootloaderInvocationError("Unclosed quote in GRUB options") from exc
            elif word == '"':
                raise BootloaderInvocationError("Unclosed quote in kernel options")
            elif word.startswith('"') and word.endswith('"'):
                word = word[1:-1]
            # Linux treats hyphens and underscores alike in parameter names.
            if word.startswith(_EDID_ALIAS):
                word = _EDID + word[len(_EDID_ALIAS) :]
            yield index, match, word
            if word == "--" and not kmod:
                return


def _mappings(arg: str) -> list[str]:
    value = arg[len(_EDID) :].strip('"')
    return value.split(",") if value else []


def _effective_mappings(rows: list[str], *, grub: bool = False, kmod: bool = False) -> list[str]:
    effective: list[str] = []
    for _, _, word in _kernel_tokens(rows, grub=grub, kmod=kmod):
        if word.startswith(_EDID):
            effective = _mappings(word)
    return effective


def _init_tail(rows: list[str], *, grub: bool = False) -> tuple[str, ...]:
    for i, token, word in _kernel_tokens(rows, grub=grub):
        if word == "--":
            return (rows[i][token.start() :], *rows[i + 1 :])
    return ()


def _check_init_edid(rows: list[str], *, grub: bool = False) -> None:
    """Init arguments must survive untouched, including during a recovery boot."""
    tail = _init_tail(rows, grub=grub)
    if not tail or (not grub and not any(_EDID in row or _EDID_ALIAS in row for row in tail)):
        return
    if any(word.startswith(_EDID) for _, _, word in _kernel_tokens(list(tail), grub=grub, kmod=True)):
        raise BootloaderInvocationError(_INIT_EDID)


def _firmware_directory(rows: list[str], *, grub: bool = False) -> str:
    """The last assignment before -- determines the additional firmware search directory."""
    directory = ""
    for _, _, word in _kernel_tokens(rows, grub=grub):
        if word.startswith(_FIRMWARE_PATH_KEYS):
            directory = word.partition("=")[2].removeprefix('"').removesuffix('"')
    return (directory.rstrip("/") or "/") if directory else ""


def _check_firmware_options(rows: list[str], *, grub: bool = False) -> None:
    """The live firmware_class parameter cannot establish a future entry's search order."""
    _check_init_edid(rows, grub=grub)
    if _firmware_directory(rows, grub=grub) not in ("", "/lib/firmware"):
        raise BootloaderInvocationError(_FIRMWARE_PATH_ERROR)


def _selected_mapping(values: list[str], selector: str | None) -> str | None:
    """Return DRM's first matching prefix or the last nonempty fallback."""
    fallback = None
    for value in values:
        prefix, colon, _ = value.partition(":")
        if colon:
            if selector is not None and selector.startswith(prefix):
                return value
        elif value:
            fallback = value
    return fallback


def _mapping_effective(values: list[str], item: str) -> bool:
    selector, colon, _ = item.partition(":")
    return _selected_mapping(values, selector if colon else None) == item


def _firmware_peer_paths(values: list[str], requested: list[str]) -> set[str]:
    """Only the requested mappings own their files. A live peer may use the same file."""
    def filename(mapping: str) -> str:
        return str(PurePosixPath(mapping.split(":", 1)[-1].lstrip("/")))

    targets = {filename(item) for item in requested}
    peers = set()
    for item in values:
        if item in requested or not _mapping_effective(values, item):
            continue
        relative = filename(item)
        if relative in targets:
            raise BootloaderInvocationError(
                f"Another active EDID mapping ({item}) uses {relative}. Give it a separate file before proceeding."
            )
        if re.fullmatch(r"edid/[A-Za-z0-9._-]+\.bin", relative):
            peers.add("/lib/firmware/" + relative)
    return peers


def _check_selectors(values: list[str]) -> None:
    for item in values:
        if ":" in item and not _mapping_effective(values, item):
            raise BootloaderInvocationError(f"Ambiguous EDID selector for {item}")


def kernel_arg_present(options: str, arg: str, *, grub: bool = False) -> bool:
    """Check the effective assignment, including the DRM first-prefix rule.

    Linux drivers/gpu/drm/drm_edid_load.c consumes one string and compares
    only the selector length. A second assignment replaces the first.
    """
    if not arg.startswith((_EDID, _EDID_ALIAS)):
        return any(value == arg and value != "--" for _, _, value in _kernel_tokens([options], grub=grub))
    effective = _effective_mappings([options], grub=grub)
    requested = _mappings(arg)
    return bool(requested) and all(_mapping_effective(effective, item) for item in requested)


def _entry_has_arg(options: str, arg: str, *, grub: bool = False, for_removal: bool = False) -> bool:
    # Only removal asks about the editable token independently of module loading.
    if not for_removal and arg.startswith((_EDID, _EDID_ALIAS)):
        _check_firmware_options([options], grub=grub)
    return kernel_arg_present(options, arg, grub=grub)


def _splice(opts: str, edits: list[tuple[int, int, str]]) -> str:
    for start, stop, replacement in reversed(edits):
        if not replacement:
            if opts.startswith((" --", ' "--"'), stop):
                # Undo the separator inserted immediately before init.
                stop += 1
            elif start and opts[start - 1] in " \t":
                start -= 1
            elif stop < len(opts) and opts[stop] in " \t":
                stop += 1
        opts = opts[:start] + replacement + opts[stop:]
    return opts


def _strip_kernel_arg_token(opts: str, token_prefix: str) -> str:
    return _strip_kernel_args([opts], token_prefix)[0]


def _strip_kernel_args(rows: list[str], token_prefix: str) -> list[str]:
    prefix = token_prefix.rstrip("=") + "="
    edits: list[list[tuple[int, int, str]]] = [[] for _ in rows]
    for i, match, word in _kernel_tokens(rows):
        if word.startswith(prefix):
            edits[i].append((*match.span(), ""))
    return [_splice(row, changes) for row, changes in zip(rows, edits, strict=True)]


def _rewrite_assignment(token: str, values: list[str]) -> str:
    """Keep the spelling and quoting of the original assignment."""
    prefix, _, value = token.partition("=")
    quoted = value.startswith('"')
    return prefix + "=" + ('"' if quoted else "") + ",".join(values) + ('"' if token.endswith('"') else "")


def _edit_options(rows: list[str], arg: str, *, remove: bool) -> list[str]:
    """Combine repeated options lines into a single effective EDID value."""
    if not _ARG.fullmatch(arg):
        raise BootloaderInvocationError(f"Unsupported kernel argument {arg!r}")
    if not rows:
        raise BootloaderInvocationError("No editable kernel options")
    edid = arg.startswith((_EDID, _EDID_ALIAS))
    if edid:
        _check_selectors(_mappings(arg))
    occurrences: list[tuple[int, re.Match[str], list[str]]] = []
    before_init: tuple[int, int] | None = None
    for i, m, word in _kernel_tokens(rows):
        if word == "--":
            before_init = (i, m.start())
            break
        if edid and word.startswith(_EDID):
            values = _mappings(word)
            if not values:
                # An explicit reset also cancels legacy wizard assignments.
                # Leave it intact and put any new mapping after it.
                occurrences.clear()
            else:
                occurrences.append((i, m, values))
        elif word == arg:
            occurrences.append((i, m, []))
    if not occurrences:
        if remove:
            return rows
        result = rows.copy()
        if before_init is not None:
            i, j = before_init
            result[i] = rows[i][:j] + arg + " " + rows[i][j:]
        else:
            result[-1] += (" " if result[-1] else "") + arg
        return result
    edits: list[list[tuple[int, int, str]]] = [[] for _ in rows]
    if edid:
        # A previous wizard emitted one assignment per display. Migrate only
        # those owned mappings. Older manual assignments must stay shadowed.
        i, m, latest = occurrences[-1]
        if any(v and not _ARG.fullmatch(_EDID + v) for v in latest):
            raise BootloaderInvocationError("Unsupported existing EDID mapping")
        current = latest.copy()
        shadowed = False
        for row_index, match, values in occurrences[:-1]:
            manual = []
            for value in values:
                if _WIZARD_MAPPING.fullmatch(value):
                    if value not in current:
                        current.append(value)
                else:
                    manual.append(value)
            if manual != values:
                replacement = _rewrite_assignment(match[0], manual) if manual else ""
                edits[row_index].append((*match.span(), replacement))
            shadowed |= bool(manual)
        requested = _mappings(arg)
        if remove:
            merged = [v for v in current if v not in requested]
            if merged == current:
                return rows
        else:
            selectors = {v.split(":", 1)[0] for v in requested if ":" in v}
            merged = [v for v in current if v.split(":", 1)[0] not in selectors or v in requested]
            merged.extend(v for v in requested if v not in merged)
        # An explicit empty string clears DRM's parameter. Dropping the
        # final assignment here would activate an earlier manual override.
        # Checking only the result misses a manual selector hidden behind
        # a prefix that is about to be removed (e.g. DP-1 before DP-10).
        _check_selectors(latest)
        _check_selectors(merged)
        # Preflight must refuse a shared payload before its replacement is published.
        if any(_WIZARD_MAPPING.fullmatch(item) for item in requested):
            _firmware_peer_paths(merged, requested)
        replacement = _rewrite_assignment(m[0], merged) if merged or shadowed else ""
        edits[i].append((*m.span(), replacement))
    else:
        for n, (i, m, _) in enumerate(occurrences):
            edits[i].append((*m.span(), "" if remove or n else arg))
    return [_splice(row, changes) for row, changes in zip(rows, edits, strict=True)]


def _check_call(cmd: list[str], context: str) -> bytes:
    try:
        result = _run(cmd)
    except subprocess.TimeoutExpired as exc:
        raise BootloaderInvocationError(f"{context}: timed out after {_SUBPROCESS_TIMEOUT}s") from exc
    except OSError as exc:
        raise BootloaderInvocationError(f"{context}: cannot run {cmd[0]}: {exc}") from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise BootloaderInvocationError(f"{context}: exit {result.returncode}: {stderr}")
    return result.stdout


def _text(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return ""


def _check_owned(path: Path, marker: str = _OWNED) -> None:
    if path.is_symlink() or (path.exists() and marker not in _text(path).splitlines()[:2]):
        raise BootloaderInvocationError(f"Refusing to overwrite unowned recovery file {path}")


def _image_path(root: Path, value: str) -> Path:
    if not value.startswith("/") or ".." in value.split("/") or any(c in value for c in ("$", "\\", "\0")):
        raise BootloaderInvocationError(f"Cannot resolve boot image path {value!r}")
    result = root / value.lstrip("/")
    try:
        inside = result.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError) as exc:
        raise BootloaderInvocationError(f"Cannot resolve boot image {value}: {exc}") from exc
    if not inside:
        raise BootloaderInvocationError(f"Image outside boot root: {value}")
    return result


_MICROCODE = {
    "amd-ucode.img", "intel-ucode.img", "early_ucode.cpio", "microcode.cpio",
    "microcode.img", "ucode.img", "amd-uc.img", "intel-uc.img",
}


def _boot_target(root: Path, kernel: str, initrds: list[str], *, canonical_first: bool = False) -> BootTarget:
    # Only an identified early image can be excluded from regeneration. A
    # substring in a directory or release name does not identify microcode.
    paths = tuple(_image_path(root, value) for value in initrds)
    if not paths or paths[-1].name in _MICROCODE or any(p.name not in _MICROCODE for p in paths[:-1]):
        raise BootloaderInvocationError(f"Ambiguous or missing initrd for {kernel}")
    return BootTarget(_image_path(root, kernel), paths[-1], paths[:-1], canonical_first)


def _grubby_matches(value: str, rows: list[str], *, initrd: bool = False) -> bool:
    """grubby can prefix a BLS path with the host mount point /boot."""
    def paths(lines: list[str]) -> list[str]:
        return [v for line in lines for v in line.split() if not (initrd and v == "$tuned_initrd")]

    reported = [Path(v.removeprefix("/boot/").lstrip("/")) for v in paths([value])]
    return reported == [Path(v.lstrip("/")) for v in paths(rows)]


def _fields(text: str, name: str) -> list[str]:
    return re.findall(rf"(?im)^[ \t]*{name}[ \t]+([^\r\n]+)", text)


def _entry_identity(text: str) -> tuple[str, str, str]:
    machines = {value.strip() for value in _fields(text, "machine-id")}
    roots: set[str] = set()
    subvolumes: set[str] = set()
    for _, _, word in _kernel_tokens(_fields(text, "options")):
        if word.startswith("root="):
            roots.add(word)
        elif word.startswith("rootflags="):
            subvolumes.add(word)
    if any(len(values) > 1 for values in (machines, roots, subvolumes)):
        raise BootloaderInvocationError("Conflicting machine or root parameters in boot entry")
    return next(iter(machines), ""), next(iter(roots), ""), next(iter(subvolumes), "")


def _edit_entry(text: str, arg: str, *, remove: bool) -> str:
    lines = text.splitlines(keepends=True)
    options = [(n, m) for n, line in enumerate(lines) if (m := _OPTION.match(line))]
    if not options:
        if remove:
            return text
        if not _ARG.fullmatch(arg):
            raise BootloaderInvocationError(f"Unsupported kernel argument {arg!r}")
        eol = "\r\n" if "\r\n" in text else "\n"
        return text + ("" if text.endswith("\n") else eol) + "options " + arg + eol
    values = _edit_options([m[2] for _, m in options], arg, remove=remove)
    for (idx, m), value in zip(options, values, strict=True):
        if value != m[2]:
            lines[idx] = m[1] + value + (m[3] or "") if value else ""
    return "".join(lines)


_GRUB_D_RECOVERY_NAME = "99_edid_wizard_recovery"
_GRUB_D_DIR = "/etc/grub.d"

# Both hooks run under the system interpreter without the application.
# Use the same token grammar and handle all input rows in kernel order.
def _hook_options(*, grub: bool) -> str:
    tokens = _GRUB_TOKEN if grub else _TOKEN
    return (
        f"key = {_EDID!r}\nalias = {_EDID_ALIAS!r}\ntokens = re.compile({tokens.pattern!r})\ngrub = {grub}\n"
        f"init_error = {_INIT_EDID!r}\n"
        + r"""
import shlex

def clean(rows):
    cleaned = list(rows)
    latest = None
    reset = None
    in_init = False
    for i, row in enumerate(rows):
        spans = []
        for match in tokens.finditer(row):
            word = match[0]
            if grub:
                try:
                    word = shlex.split(word)[0]
                except ValueError:
                    sys.exit("Unclosed quote in GRUB options")
            elif word == '"' and not in_init:
                sys.exit("Unclosed quote in kernel options")
            elif word.startswith('"') and word.endswith('"'):
                word = word[1:-1]
            if word == "--":
                in_init = True
            if word.startswith((key, alias)):
                if in_init:
                    if grub:
                        # Omit this entire recovery section, allowing removal of old mappings.
                        print(init_error, file=sys.stderr)
                        sys.exit(0)
                    sys.exit(init_error)
                latest = word[len(key):].strip('"')
                if not latest:
                    reset = (i, match.end())
                spans.append(match.span())
        for start, end in reversed(spans):
            if start and row[start - 1] in " \t":
                start -= 1
            elif end < len(row) and row[end] in " \t":
                end += 1
            row = row[:start] + row[end:]
        cleaned[i] = row
    return cleaned, latest, reset
"""
    )


def _render_grub_d_recovery_script(kernel_arg_prefix: str) -> str:
    """Use this installation's own Linux generator, preserving its root and initrd logic."""
    prefix = kernel_arg_prefix.rstrip("=") + "="
    if prefix != _EDID:
        raise BootloaderInvocationError("Only EDID recovery is supported")
    return (
        r"""#!/usr/bin/python3
# Generated by edid-wizard
import os
import re
import subprocess
import sys
"""
        + _hook_options(grub=True)
        + r'''
# Let 10_linux derive rootflags, cryptodisk, microcode and platform commands.
env = dict(os.environ, GRUB_DISABLE_SUBMENU="y", GRUB_DISABLE_RECOVERY="true")
names = ("GRUB_CMDLINE_LINUX", "GRUB_CMDLINE_LINUX_DEFAULT")
cleaned, _, _ = clean([env.get(name, "") for name in names])
env.update(zip(names, cleaned))
generator = os.path.join(os.path.dirname(__file__), "10_linux")
menu = subprocess.run([generator], env=env, check=True, stdout=subprocess.PIPE).stdout.decode()
count = 0
output = []
for line in menu.splitlines():
    if re.match(r'^\s*menuentry\s', line):
        line = re.sub(r"""^(\s*menuentry\s+['"])""", r"\1Recovery without EDID: ", line, count=1)
        line = line.replace("gnulinux-", "edid-wizard-gnulinux-")
        count += 1
    elif re.match(r"^\s*linux(?:efi|16)?\s", line) and clean([line])[1] is not None:
        sys.exit("EDID remains in generated recovery options")
    output.append(line)
if not count:
    sys.exit("10_linux did not produce any recovery entries")
print("\n".join(output))
'''
    )


def _render_kernel_install_plugin(
    kernel_arg_prefix: str, mappings: tuple[str, ...] = (), *, identity: tuple[str, str, str] | None = None,
) -> str:
    """A standalone hook also works when the UI was installed in a virtualenv."""
    prefix = kernel_arg_prefix.rstrip("=") + "="
    if prefix != _EDID or any(not _ARG.fullmatch(_EDID + item) for item in mappings):
        raise ValueError("Invalid EDID plugin mapping or prefix")
    _check_selectors(list(mappings))
    return (
        """#!/usr/bin/python3
# Generated by edid-wizard
"""
        + f"MAPPINGS = {mappings!r}\n"
        + f"IDENTITY = {identity!r}\nRESCUE = {_BLS_RESCUE.pattern!r}\n"
        + f"COUNTER = {_BLS_COUNTER.pattern!r}\n"
        + f"OWNED = {_WIZARD_MAPPING.pattern!r}\nARG = {_ARG.pattern!r}\n"
        + f"OPTION = {_OPTION.pattern!r}\n"
        + f"PATH_KEYS = {_FIRMWARE_PATH_KEYS!r}\nPATH_ERROR = {_FIRMWARE_PATH_ERROR!r}\n"
        + r"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
"""
        + _hook_options(grub=False)
        + r"""
event, version = sys.argv[1:3]
if event not in ("add", "remove") or os.getenv("KERNEL_INSTALL_LAYOUT", "bls") != "bls":
    sys.exit(0)
token = os.getenv("KERNEL_INSTALL_ENTRY_TOKEN") or os.getenv("KERNEL_INSTALL_MACHINE_ID")
name = os.getenv("KERNEL_INSTALL_ENTRY_NAME") or (token and token + "-" + version)
if name:
    name = re.sub(COUNTER, "", name)
if not name or Path(name).name != name or name in (".", ".."):
    sys.exit("Cannot resolve kernel-install entry token")
if (name.startswith(".") or name.endswith("-edid-recovery")
        or re.search(RESCUE, name) or re.search(RESCUE, "-" + version)):
    sys.exit(0)
boot = os.getenv("KERNEL_INSTALL_BOOT_ROOT")
if not boot:
    boot = subprocess.check_output(["bootctl", "--print-boot-path"], text=True).strip()
if not Path(boot).is_absolute():
    sys.exit("Cannot resolve kernel-install boot root")
directory = Path(boot) / "loader" / "entries"

def check_owner(text, *, installing=False):
    if IDENTITY is None and not installing:
        return
    machines = {s.strip() for s in re.findall(r"(?im)^[ \t]*machine-id[ \t]+([^\r\n]+)", text)}
    roots, flags = set(), set()
    directory_option = ""
    rows = re.findall(r"(?im)^[ \t]*options[ \t]+([^\r\n]+)", text)
    for match in tokens.finditer(" ".join(rows)):
        word = match[0]
        if word.startswith('"') and word.endswith('"'):
            word = word[1:-1]
        if word == "--":
            break
        if word.startswith("root="):
            roots.add(word)
        if word.startswith("rootflags="):
            flags.add(word)
        if word.startswith(PATH_KEYS):
            directory_option = word.partition("=")[2].removeprefix('"').removesuffix('"')
    if installing and directory_option and directory_option.rstrip("/") != "/lib/firmware":
        sys.exit(PATH_ERROR)
    if IDENTITY is not None and (machines, roots, flags) != tuple({value} if value else set() for value in IDENTITY):
        sys.exit("BLS entry does not belong to this installation: " + name)

# A systemd boot counter changes after each attempt. The sibling name is stable.
recovery = directory / (name + "-edid-recovery.conf")
marker = "# Generated by edid-wizard"
if recovery.is_symlink():
    sys.exit("Unowned recovery entry " + str(recovery))
previous = recovery.read_bytes() if recovery.exists() else None
if previous is not None and not previous.startswith((marker.encode() + b"\n", marker.encode() + b"\r\n")):
    sys.exit("Unowned recovery entry " + str(recovery))
if previous is not None:
    check_owner(previous.decode("utf-8"))
elif event == "remove":
    sys.exit(0)
pattern = re.compile(re.escape(name) + r"(?:\+\d+(?:-\d+)?)?\.conf")
entries = [p for p in directory.iterdir() if pattern.fullmatch(p.name)]
if len(entries) > 1 or (entries and entries[0].is_symlink()):
    sys.exit("Cannot identify new BLS entry " + name)
if event == "remove":
    if entries:
        check_owner(entries[0].read_bytes().decode("utf-8"))
    recovery.unlink(missing_ok=True)
    sys.exit(0)
if not entries:
    sys.exit("Cannot identify new BLS entry " + name)
regular = entries[0]
original = regular.read_bytes().decode("utf-8")
check_owner(original, installing=True)
kernels = re.findall(r"(?im)^[ \t]*linux[ \t]+([^\r\n]+)", original)
if (len(kernels) != 1 or len(kernels[0].split()) != 1
        or re.search(r"(?im)^[ \t]*(?:efi|uki|uki-url)[ \t]+", original)
        or ".." in kernels[0].split("/") or any(c in kernels[0] for c in ("$", "\\", "\0"))):
    sys.exit("Cannot identify a single Linux kernel in " + str(regular))
lines = original.splitlines(keepends=True)
options = [(i, m) for i, line in enumerate(lines) if (m := re.match(OPTION, line, re.I))]
rows = [m[2] for _, m in options]
def render(values):
    result = lines.copy()
    for (i, m), value in zip(options, values):
        if value != m[2]:
            result[i] = m[1] + value + (m[3] or "") if value else ""
    return "".join(result)
cleaned, latest, reset = clean(rows)
base = render(cleaned)
safe = re.sub(r"(?im)^([ \t]*title[ \t]+)([^\r\n]+)",
              r"\1Recovery: \2 (no EDID override)", base)
if safe == base:
    safe = "title Recovery: " + name + " (no EDID override)\n" + base
safe = re.sub(r"(?im)^[ \t]*sort-key[ \t]+[^\r\n]*\r?\n?", "", safe)
# Inherited /proc/cmdline can still carry a previous managed mapping.
inherited = latest.split(",") if latest else []
external = [m for m in inherited if not re.fullmatch(OWNED, m)]
if any(m and not re.fullmatch(ARG, key + m) for m in external):
    sys.exit("Unsupported existing EDID mapping")
merged = external + [item for item in MAPPINGS if item not in external]
mapping = ",".join(merged)
if not mapping:
    sys.exit("No EDID mappings for new kernel")
for values in (inherited, merged):
    for index, item in enumerate(values):
        selector = item.partition(":")[0]
        if ":" in item and any(":" in old and old != item and selector.startswith(old.partition(":")[0])
                               for old in values[:index]):
            sys.exit("An EDID mapping conflicts with " + selector)
if reset is not None:
    # Keep the original reset and everything it superseded verbatim.
    i, end = reset
    suffix, _, _ = clean([rows[i][end:], *rows[i + 1:]])
    suffix[0] = rows[i][:end] + " " + key + mapping + suffix[0]
    updated = render(rows[:i] + suffix)
elif options:
    cleaned[0] = key + mapping + (" " + cleaned[0] if cleaned[0] else "")
    updated = render(cleaned)
else:
    eol = "\r\n" if "\r\n" in base else "\n"
    updated = base + ("" if base.endswith("\n") else eol) + "options " + key + mapping + eol
def stage(target, data, *, backup=False):
    prefix = ".edid-rollback-" if backup else ".edid-stage-"
    fd, temp = tempfile.mkstemp(prefix=prefix, dir=directory)
    try:
        with os.fdopen(fd, "w+b") as f:
            if f.write(data) != len(data):
                raise OSError("Short write staging " + str(target))
            f.flush()
            f.seek(0)
            if f.read(len(data) + 1) != data:
                raise OSError("Staged BLS contents did not verify for " + str(target))
            if backup:
                if hasattr(os, "fchown"):
                    src, dst = target.stat(), os.fstat(f.fileno())
                    if (src.st_uid, src.st_gid) != (dst.st_uid, dst.st_gid):
                        os.fchown(f.fileno(), src.st_uid, src.st_gid)
                shutil.copystat(target, temp)
            else:
                os.fchmod(f.fileno(), target.stat().st_mode & 0o777 if target.exists() else 0o644)
            os.fsync(f.fileno())
        return Path(temp)
    except BaseException:
        os.unlink(temp)
        raise

def sync_directory():
    if os.name == "posix":
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

before = {recovery: previous, regular: original.encode()}
after = {recovery: (marker + "\n" + safe).encode(), regular: updated.encode()}
staged = {}
saved = {}
attempted = []
try:
    for path, data in after.items():
        if data != before[path]:
            staged[path] = stage(path, data)
    # Save both originals before publishing either file. A full boot volume
    # must not prevent restoration after the first successful rename.
    for path in staged:
        if before[path] is not None:
            saved[path] = stage(path, before[path], backup=True)
    for path, source in staged.items():
        attempted.append(path)
        os.replace(source, path)
    if staged:
        sync_directory()
except BaseException as failure:
    errors = []
    for path in reversed(attempted):
        # The rename may have completed even when the caller saw an error.
        if staged[path].exists():
            continue
        # A failed restore must leave its independent copy for recovery.
        backup = saved.pop(path, None)
        try:
            if backup is None:
                path.unlink(missing_ok=True)
            else:
                os.replace(backup, path)
        except Exception as error:
            if backup is not None and backup.exists():
                errors.append(f"{path} ({error}). Original saved at {backup}")
            elif backup is None and path.exists():
                errors.append(f"{path} ({error})")
    if attempted:
        try:
            sync_directory()
        except OSError as error:
            errors.append(f"{directory} ({error})")
    if errors:
        raise OSError(f"{failure}. Incomplete BLS rollback. " + ". ".join(errors)) from failure
    raise
finally:
    for path in (*staged.values(), *saved.values()):
        path.unlink(missing_ok=True)
"""
    )


class _BootAdapter(Reversible):
    supports_recovery_entry = True

    def boot_targets(self) -> tuple[BootTarget, ...]:
        raise NotImplementedError

    def initrd_paths(self) -> tuple[Path, ...]:
        return tuple(dict.fromkeys(target.initrd for target in self.boot_targets()))

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._changes():
            yield


class _BLSRecoveryMixin(_BootAdapter):
    """Edit only local Type #1 entries derived from the selected installation."""

    def __init__(
        self,
        *,
        entries_dir: str | None = None,
        kernel_install_dir: str | None = None,
        selected_entry: str | None = None,
        efivars_root: str = "/sys/firmware/efi/efivars",
    ) -> None:
        self._entries_dir_override = entries_dir
        # Do not let a custom BLS tree silently install its plugin on the host.
        self._kernel_install_dir = (
            kernel_install_dir if entries_dir is not None else (kernel_install_dir or _KERNEL_INSTALL_DIR)
        )
        self._selected_entry = selected_entry
        self._efivars_root = efivars_root

    @property
    def _plugin(self) -> Path:
        if self._kernel_install_dir is None:
            raise BootloaderInvocationError("An explicit BLS tree requires its kernel-install plugin directory")
        return Path(self._kernel_install_dir) / _KERNEL_INSTALL_PLUGIN_NAME

    def _resolve_entries_dir(self) -> Path:
        if self._entries_dir_override is not None:
            return Path(self._entries_dir_override)
        if isinstance(self, GrubbyBackend):
            return Path("/boot/loader/entries")
        root = _check_call(["bootctl", "--print-boot-path"], "Resolve BLS root").decode().strip()
        if not root or not Path(root).is_absolute():
            raise BootloaderInvocationError("Cannot identify absolute boot root")
        return Path(root) / "loader" / "entries"

    def _default_entry(self, entries: dict[Path, str], *, check_options: bool = False) -> Path:
        directory = next(iter(entries)).parent
        if self._selected_entry is not None:
            return directory / self._selected_entry
        if self._entries_dir_override is not None:
            # An explicitly supplied root has no relationship with the host's bootctl.
            if len({_entry_identity(text) for text in entries.values()}) > 1:
                raise BootloaderInvocationError("Multiple installations. Specify selected_entry")
            return next(iter(entries))
        if isinstance(self, GrubbyBackend):
            fields = self._grubby_default()
            name = fields.get("id", "")
            kernel = fields.get("kernel", "")
            if name:
                selected = directory / (name if name.endswith(".conf") else name + ".conf")
            else:
                matches = [
                    p for p, text in entries.items() if kernel and _grubby_matches(kernel, _fields(text, "linux"))
                ]
                if len(matches) != 1:
                    raise BootloaderInvocationError("Cannot identify the default grubby BLS entry")
                selected = matches[0]
            if selected in entries:
                if "kernel" in fields and not _grubby_matches(kernel, _fields(entries[selected], "linux")):
                    raise BootloaderInvocationError("The grubby default and its BLS entry disagree on the kernel")
                if "initrd" in fields and not _grubby_matches(
                    fields["initrd"], _fields(entries[selected], "initrd"), initrd=True
                ):
                    raise BootloaderInvocationError("The grubby default and its BLS entry disagree on initrd paths")
                options = fields.get("args")
                actual = _effective_mappings(_fields(entries[selected], "options"))
                if options is None or _effective_mappings([options]) != actual:
                    raise BootloaderInvocationError("The grubby default and its BLS entry disagree on EDID mappings")
                if check_options:
                    # grubby can report an expanded value absent from the literal BLS rows.
                    _check_firmware_options([options])
                    if _firmware_directory([options]) != _firmware_directory(_fields(entries[selected], "options")):
                        raise BootloaderInvocationError("grubby and its BLS entry disagree on firmware_class.path")
            return selected
        raw = _check_call(["bootctl", "list", "--json=short"], "Resolve default boot entry")
        try:
            listing = json.loads(raw)
        except ValueError as exc:
            raise BootloaderInvocationError("Unreadable bootctl entry list") from exc
        if not isinstance(listing, list):
            raise BootloaderInvocationError("Malformed bootctl entry list")
        defaults = [row for row in listing if isinstance(row, dict) and row.get("isDefault") is True]
        if len(defaults) != 1 or defaults[0].get("type") != "type1":
            raise BootloaderInvocationError("Expected a single default Type #1 Linux boot entry")
        default = defaults[0]
        path = default.get("path") or default.get("id")
        if not isinstance(path, str) or not path:
            raise BootloaderInvocationError("Missing bootctl entry identity")
        return directory / path

    def _entries(self, *, required: bool = True, check_options: bool = False) -> dict[Path, str]:
        directory = self._resolve_entries_dir()
        if not directory.is_dir():
            if not required:
                return {}
            raise BootloaderInvocationError(f"BLS entries dir does not exist: {directory}")
        entries = {}
        for path in sorted(directory.glob("*.conf")):
            if path.name.startswith(".") or path.name.endswith(_BLS_RECOVERY_SUFFIX) or path.is_symlink():
                continue
            text = _text(path)
            if _fields(text, "linux"):
                entries[path] = text
        if not entries:
            if not required:
                return {}
            raise BootloaderInvocationError(f"No editable Linux boot entry in {directory}")
        selected = self._default_entry(entries, check_options=check_options)
        if selected not in entries:
            raise BootloaderInvocationError(f"Default entry {selected} is not an editable Linux entry")
        if _BLS_RESCUE.search(selected.name):
            raise BootloaderInvocationError("Refusing to change the distribution's rescue kernel")
        identity = _entry_identity(entries[selected])
        machine, root, subvol = identity
        if self._entries_dir_override is None:
            local = _text(Path("/etc/machine-id")).strip()
            _, live_root, live_subvol = _entry_identity("options " + _text(Path("/proc/cmdline")))
            if (
                (machine and machine != local)
                or (root and live_root and root != live_root)
                or (subvol and live_subvol and subvol != live_subvol)
                or (subvol != live_subvol and any(key in (subvol or live_subvol) for key in ("subvol=", "subvolid=")))
                or (not machine and not (root and root == live_root))
            ):
                raise BootloaderInvocationError(
                    f"Cannot tie default boot entry {selected.name} to the current installation"
                )
        # Keep the default first so switching to another local kernel changes
        # the bound selection even if the set of editable entries is unchanged.
        local_entries = {selected: entries[selected]}
        for path, text in entries.items():
            if _BLS_RESCUE.search(path.name):
                continue
            candidate = _entry_identity(text)
            if candidate == identity:
                local_entries[path] = text
                continue
            # A changed default can split a previously managed set. A
            # distinct installation on a shared boot partition has its own hook.
            other_machine, other_root, _ = candidate
            if (machine and other_machine and machine != other_machine) or (root and other_root and root != other_root):
                continue
            sibling = self._sibling(path)
            if self._managed({path: text}) and not sibling.is_symlink() and _text(sibling).startswith(_OWNED + "\n"):
                raise BootloaderInvocationError(
                    f"Managed boot entry {path.name} is outside the selected installation. Check the boot default."
                )
        # A counted and an uncounted entry can alias the same stable sibling.
        # Never let one kernel overwrite another kernel's recovery options.
        siblings = {self._sibling(path) for path in local_entries}
        if len(siblings) != len(local_entries) or any(
            self._sibling(p) in siblings for p in entries.keys() - local_entries.keys()
        ):
            raise BootloaderInvocationError("Multiple BLS entries share a recovery file")
        return local_entries

    def boot_targets(self) -> tuple[BootTarget, ...]:
        targets = []
        for path, text in self._entries().items():
            root = path.parent.parent.parent
            kernels = _fields(text, "linux")
            if len(kernels) != 1 or len(kernels[0].split()) != 1 or any(
                _fields(text, key) for key in ("efi", "uki", "uki-url")
            ):
                raise BootloaderInvocationError(f"Ambiguous Linux kernel for {path.name}")
            # Type #1 paths are relative to the boot partition with or without
            # the leading slash. Fedora's grubby can append $tuned_initrd.
            kernel = "/" + kernels[0].strip().lstrip("/")
            initrds = [
                "/" + value.lstrip("/")
                for line in _fields(text, "initrd") for value in line.split()
                if not (isinstance(self, GrubbyBackend) and value == "$tuned_initrd")
            ]
            first = _firmware_directory(_fields(text, "options")) == "/lib/firmware"
            targets.append(_boot_target(root, kernel, initrds, canonical_first=first))
        return tuple(targets)

    @staticmethod
    def _sibling(path: Path) -> Path:
        stem = _BLS_COUNTER.sub("", path.stem)
        return path.with_name(stem + _BLS_RECOVERY_SUFFIX)

    @staticmethod
    def _render_recovery_entry(regular_text: str, kernel_arg_prefix: str) -> str | None:
        source = regular_text.splitlines(keepends=True)
        rows = [m[2] for line in source if (m := _OPTION.match(line))]
        if not rows:
            return None
        _check_init_edid(rows)
        clean = iter(_strip_kernel_args(rows, kernel_arg_prefix))
        lines = [_OWNED + "\n"]
        if not _fields(regular_text, "title"):
            lines.append("title Recovery: Linux (no EDID override)\n")
        for line in source:
            if re.match(r"(?i)^[ \t]*sort-key[ \t]", line):
                # Keep a recovery sibling behind the sorted normal entries.
                continue
            if m := _OPTION.match(line):
                value = next(clean)
                if value or not m[2]:
                    lines.append(m[1] + value + (m[3] or ""))
            elif m := re.match(r"(?i)^([ \t]*title[ \t]+)([^\r\n]*)(\r?\n)?$", line):
                lines.append(m[1] + "Recovery: " + m[2] + " (no EDID override)" + (m[3] or ""))
            else:
                lines.append(line)
        return "".join(lines)

    @staticmethod
    def _managed(entries: dict[Path, str]) -> tuple[str, ...]:
        # One hook feeds every future kernel. A union could silently adopt a
        # mapping from a single old kernel or publish two owners of a selector.
        versions = {
            tuple(dict.fromkeys(
                v for v in _effective_mappings(_fields(text, "options")) if _WIZARD_MAPPING.fullmatch(v)
            ))
            for text in entries.values()
        }
        if len({frozenset(version) for version in versions}) > 1:
            raise BootloaderInvocationError("Local BLS entries disagree on managed EDID mappings")
        return min(versions, default=())

    def _hook(self, entries: dict[Path, str]) -> str:
        identity = _entry_identity(next(iter(entries.values())))
        return _render_kernel_install_plugin(_EDID, self._managed(entries), identity=identity)

    def _check_sibling(self, path: Path, text: str) -> Path:
        sibling = self._sibling(path)
        _check_owned(sibling)
        if sibling.exists() and _entry_identity(_text(sibling)) != _entry_identity(text):
            raise BootloaderInvocationError(f"Recovery entry {sibling.name} belongs to another installation")
        return sibling

    def _plan(self, arg: str, *, remove: bool, preflight: bool = False) -> dict[Path, str]:
        entries = self._entries(check_options=not remove and arg.startswith((_EDID, _EDID_ALIAS)))
        managed = self._managed(entries)
        if preflight or self._kernel_install_dir is not None:
            _check_owned(self._plugin)
            if self._plugin.exists():
                # Compare the pre-edit generation, including when removing the
                # last visible mapping. Older hooks predate the identity field.
                header = _text(self._plugin).splitlines()
                identity = _entry_identity(next(iter(entries.values())))
                if header[2:3] != [f"MAPPINGS = {managed!r}"] or header[3:4] not in (
                    [f"IDENTITY = {identity!r}"], [f"OWNED = {_WIZARD_MAPPING.pattern!r}"],
                ):
                    raise BootloaderInvocationError("The kernel-install hook and current BLS entries disagree")
        requested = _mappings(arg) if arg.startswith((_EDID, _EDID_ALIAS)) else []
        if not remove and (preflight or any(_WIZARD_MAPPING.fullmatch(item) for item in requested)):
            selectors = {v.split(":", 1)[0] for v in requested if ":" in v}
            for text in entries.values():
                rows = _fields(text, "options")
                _check_firmware_options(rows)
                for item in _effective_mappings(rows):
                    if item.split(":", 1)[0] in selectors and item not in requested:
                        raise BootloaderInvocationError(f"Conflicting existing mapping {item}")
        plan = {p: _edit_entry(t, arg, remove=remove) for p, t in entries.items()}
        if self._managed(plan) and remove:
            for text in plan.values():
                _check_firmware_options(_fields(text, "options"))
        return plan

    def preflight(self, arg: str) -> None:
        plan = self._plan(arg, remove=False, preflight=True)
        if self._entries_dir_override is None and not os.access("/usr/bin/python3", os.X_OK):
            raise BootloaderInvocationError("Kernel update hook requires /usr/bin/python3")
        self._hook(plan)
        for path, text in plan.items():
            self._check_sibling(path, text)
            if self._render_recovery_entry(text, _EDID) is None:
                raise BootloaderInvocationError(f"No recovery options for {path}")

    def _edit(self, arg: str, *, remove: bool) -> None:
        try:
            with self._changes() as files:
                for path, text in self._plan(arg, remove=remove).items():
                    files.write(path, text)
        except (OSError, UnicodeError) as exc:
            raise BootloaderInvocationError(f"Cannot edit BLS entry: {exc}") from exc

    def add_kernel_arg(self, arg: str) -> None:
        self._edit(arg, remove=False)

    def remove_kernel_arg(self, arg: str) -> None:
        self._edit(arg, remove=True)

    def _write_plugin(self, files: BootFiles, entries: dict[Path, str]) -> None:
        _check_owned(self._plugin)
        files.write(self._plugin, self._hook(entries), executable=True)

    def install_recovery_entry(self, kernel_arg_to_strip: str) -> None:
        try:
            entries = self._entries()
            plan = {}
            for path, text in entries.items():
                sibling = self._check_sibling(path, text)
                rendered = self._render_recovery_entry(text, kernel_arg_to_strip)
                if rendered is None:
                    raise BootloaderInvocationError(f"BLS entry {path} has no 'options' line")
                plan[sibling] = rendered
            with self._changes() as files:
                for path, text in plan.items():
                    files.write(path, text)
                self._write_plugin(files, entries)
        except (OSError, UnicodeError) as exc:
            raise BootloaderInvocationError(f"Cannot install BLS recovery: {exc}") from exc

    def remove_recovery_entry(self) -> None:
        entries = self._entries(required=False)
        if not entries:
            return
        managed = self._managed(entries)
        with self._changes() as files:
            if managed:
                if not self._plugin.exists():
                    raise BootloaderInvocationError("The remaining installation has no recovery hook")
                self._write_plugin(files, entries)
                if not self.has_recovery_entry(for_removal=True):
                    raise BootloaderInvocationError("Remaining BLS recovery entries did not verify")
                return
            for path in [*(self._check_sibling(p, t) for p, t in entries.items()), self._plugin]:
                if path.exists():
                    _check_owned(path)
                    files.remove(path)

    def has_kernel_arg(self, arg: str, *, for_removal: bool = False) -> bool | None:
        try:
            entries = self._entries(
                required=self._entries_dir_override is None,
                check_options=not for_removal and arg.startswith((_EDID, _EDID_ALIAS)),
            )
            present = {
                _entry_has_arg(" ".join(_fields(text, "options")), arg, for_removal=for_removal)
                for text in entries.values()
            }
            if len(present) > 1:
                return None
            return True in present
        except (BootloaderInvocationError, OSError, UnicodeError):
            return None

    def has_recovery_entry(self, *, for_removal: bool = False) -> bool:
        try:
            entries = self._entries(required=False)
            if not entries or not self._plugin.is_file() or self._plugin.is_symlink():
                return False
            if os.name == "posix" and not os.access(self._plugin, os.X_OK):
                return False
            if _text(self._plugin) != self._hook(entries):
                return False
            for path, regular in entries.items():
                sibling = self._sibling(path)
                if sibling.is_symlink() or not sibling.is_file():
                    return False
                safe = _text(sibling)
                if not safe.startswith(_OWNED + "\n") or any(_fields(safe, key) for key in ("efi", "uki", "uki-url")):
                    return False
                expected = [
                    word for _, _, word in _kernel_tokens(_fields(regular, "options")) if not word.startswith(_EDID)
                ]
                if [word for _, _, word in _kernel_tokens(_fields(safe, "options"))] != expected:
                    return False
                if _init_tail(_fields(regular, "options")) != _init_tail(_fields(safe, "options")):
                    return False
                if not for_removal:
                    _check_init_edid(_fields(safe, "options"))
                for field in ("linux", "initrd"):
                    if _fields(regular, field) != _fields(safe, field):
                        return False
                if _entry_identity(regular) != _entry_identity(safe):
                    return False
            return True
        except (OSError, BootloaderInvocationError, UnicodeError):
            return False


class GrubbyBackend(_BLSRecoveryMixin):
    """Use grubby for discovery and verification, never update unrelated kernels."""

    def __init__(
        self,
        *,
        entries_dir: str | None = None,
        kernel_install_dir: str | None = None,
        selected_entry: str | None = None,
        efivars_root: str = "/sys/firmware/efi/efivars",
        grub_default_path: str | None = None,
        grub_cfg_path: str | None = None,
        grubenv_path: str | None = None,
        editenv_bin: str | None = None,
        mkconfig_bin: str | None = None,
    ) -> None:
        super().__init__(
            entries_dir=entries_dir,
            kernel_install_dir=kernel_install_dir,
            selected_entry=selected_entry,
            efivars_root=efivars_root,
        )
        self._grub_default_override = grub_default_path
        self._grub_cfg_override = grub_cfg_path
        self._grubenv_override = grubenv_path
        self._editenv_bin = editenv_bin
        self._mkconfig_bin = mkconfig_bin

    @classmethod
    def probe(cls) -> bool:
        return shutil.which("grubby") is not None and _active_loader_is_systemd_boot() is False

    def _resolved_grubenv_path(self) -> Path | None:
        if self._grubenv_override is not None:
            return Path(self._grubenv_override)
        return Path(_GRUBENV_PATH) if self._entries_dir_override is None else None

    def _resolved_grub_default_path(self) -> Path | None:
        if self._grub_default_override is not None:
            return Path(self._grub_default_override)
        return Path("/etc/default/grub") if self._entries_dir_override is None else None

    def _resolved_grub_cfg_path(self) -> Path | None:
        if self._grub_cfg_override is not None:
            return Path(self._grub_cfg_override)
        if self._entries_dir_override is not None:
            return None
        for candidate in ("/boot/grub2/grub.cfg", "/boot/grub/grub.cfg"):
            path = Path(candidate)
            if path.is_symlink() or path.is_file():
                return path
        return None

    def _sync_grub_menu(self, files: BootFiles, *, active: bool) -> None:
        hidden_by_env = False
        if (grubenv := self._resolved_grubenv_path()) is not None:
            hidden_by_env = _sync_grubenv_menu(
                files,
                active=active,
                grubenv_path=grubenv,
                editenv_bin=self._editenv_bin,
            )
        grub_default = self._resolved_grub_default_path()
        if grub_default is None:
            return
        if grub_default.is_symlink():
            raise BootloaderInvocationError(f"Refusing to operate on symlink GRUB defaults: {grub_default}")
        if not grub_default.is_file():
            return
        text = _text(grub_default)
        updated = _rewrite_grub_menu_block(text, active=active, force_visible=hidden_by_env)
        if updated == text:
            return
        mkconfig = self._mkconfig_bin if self._mkconfig_bin is not None else shutil.which("grub2-mkconfig")
        grub_cfg = self._resolved_grub_cfg_path()
        if not mkconfig or grub_cfg is None:
            return
        if grub_cfg.is_symlink():
            raise BootloaderInvocationError(f"Refusing to operate on symlink GRUB config: {grub_cfg}")
        files.write(grub_default, updated)
        files.remember(grub_cfg)
        _check_call(
            [mkconfig, "-o", str(grub_cfg)],
            "Regenerate GRUB config for visible recovery menu",
        )

    def install_recovery_entry(self, kernel_arg_to_strip: str) -> None:
        with self._changes() as files:
            super().install_recovery_entry(kernel_arg_to_strip)
            self._sync_grub_menu(files, active=True)

    def remove_recovery_entry(self) -> None:
        entries = self._entries(required=False)
        managed = bool(entries and self._managed(entries))
        with self._changes() as files:
            super().remove_recovery_entry()
            self._sync_grub_menu(files, active=managed)

    @staticmethod
    def _grubby_default() -> dict[str, str]:
        raw = _check_call(["grubby", "--info=DEFAULT"], "grubby default entry").decode()
        fields = {}
        lines = iter(raw.splitlines())
        for line in lines:
            key, sep, value = line.partition("=")
            if not sep:
                continue
            if key in ("id", "kernel", "args", "initrd") and key in fields:
                raise BootloaderInvocationError("Ambiguous grubby default entry")
            # Repeated BLS initrd rows can share a single quoted value in grubby.
            if key == "initrd" and value.startswith('"') and not value[1:].endswith('"'):
                for continuation in lines:
                    value += " " + continuation
                    if continuation.endswith('"'):
                        break
                else:
                    raise BootloaderInvocationError("Unterminated grubby initrd list")
            fields[key] = value[1:-1] if value.startswith('"') and value.endswith('"') else value
        return fields

    def has_kernel_arg(self, arg: str, *, for_removal: bool = False) -> bool | None:
        if self._entries_dir_override is None and shutil.which("grubby") is None:
            return None
        return super().has_kernel_arg(arg, for_removal=for_removal)


class SystemdBootBackend(_BLSRecoveryMixin):
    """Discover the default BLS entry with bootctl before editing its system."""

    @classmethod
    def probe(cls) -> bool:
        return _active_loader_is_systemd_boot() is True

    def supports_oneshot_entry(self) -> bool:
        return shutil.which("bootctl") is not None

    def arm_oneshot_recovery(self, entry_id: str) -> bool:
        if not entry_id or not self.supports_oneshot_entry():
            return False
        res = _run(["bootctl", "set-oneshot", entry_id])
        return res.returncode == 0

    def _loader_conf_path(self) -> Path:
        return self._resolve_entries_dir().parent / "loader.conf"

    def _sync_loader_timeout(self, files: BootFiles, *, active: bool) -> None:
        loader_conf = self._loader_conf_path()
        if loader_conf.is_symlink() or not loader_conf.is_file():
            return
        text = _text(loader_conf)
        _marker_block.assert_paired_markers(
            text,
            begin=_LOADER_MENU_BEGIN,
            end=_LOADER_MENU_END,
            context=str(loader_conf),
            exc_factory=BootloaderInvocationError,
        )
        bare = _marker_block.rewrite_block(text, begin=_LOADER_MENU_BEGIN, end=_LOADER_MENU_END, body="")
        body = _LOADER_MENU_BODY if (active and _loader_needs_visible_menu(bare)) else ""
        updated = _marker_block.rewrite_block(text, begin=_LOADER_MENU_BEGIN, end=_LOADER_MENU_END, body=body)
        if updated != text:
            files.write(loader_conf, updated)

    def install_recovery_entry(self, kernel_arg_to_strip: str) -> None:
        with self._changes() as files:
            super().install_recovery_entry(kernel_arg_to_strip)
            self._sync_loader_timeout(files, active=True)

    def remove_recovery_entry(self) -> None:
        entries = self._entries(required=False)
        managed = bool(entries and self._managed(entries))
        with self._changes() as files:
            super().remove_recovery_entry()
            self._sync_loader_timeout(files, active=managed)


def _loader_needs_visible_menu(bare_text: str) -> bool:
    """Return True when systemd-boot loader.conf hides or skips the boot menu."""
    effective: str | None = None
    for line in bare_text.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped:
            continue
        parts = stripped.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "timeout":
            effective = parts[1].strip().lower()
    if effective is None or effective in {"0", "menu-hidden", "menu-disabled"}:
        return True
    if effective == "menu-force":
        return False
    try:
        return int(effective) <= 0
    except ValueError:
        return True


def _grub_needs_visible_menu(bare_text: str, *, min_timeout: int = 1) -> bool:
    """Return True when /etc/default/grub hides the menu or sets too short a timeout."""
    timeout: str | None = None
    style: str | None = None
    hidden: str | None = None
    for m in re.finditer(
        r"(?m)^[ \t]*(?:export[ \t]+)?(GRUB_TIMEOUT|GRUB_TIMEOUT_STYLE|GRUB_HIDDEN_TIMEOUT)=(.*)$",
        bare_text,
    ):
        name, val = m[1], _grub_literal(m[1], m[2]).strip()
        if name == "GRUB_TIMEOUT":
            timeout = val
        elif name == "GRUB_TIMEOUT_STYLE":
            style = val.lower()
        elif name == "GRUB_HIDDEN_TIMEOUT":
            hidden = val
    if hidden:
        return True
    if style in {"hidden", "countdown"}:
        return True
    if timeout is None:
        return min_timeout > 1
    try:
        parsed = int(timeout)
    except ValueError:
        return True
    return 0 <= parsed < min_timeout


def _parse_grubenv_output(text: str) -> dict[str, str]:
    """Parse `key=value` lines returned by `grub2-editenv <path> list`."""
    env: dict[str, str] = {}
    for line in text.splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key:
            env[key] = value
    return env


def _sync_grubenv_menu(
    files: BootFiles,
    *,
    active: bool,
    grubenv_path: Path,
    editenv_bin: str | None = None,
) -> bool:
    """Unhide or restore Fedora/RHEL GRUB `menu_auto_hide` in `grubenv`."""
    tool = editenv_bin if editenv_bin is not None else shutil.which("grub2-editenv")
    if not tool:
        return False
    if grubenv_path.is_symlink():
        raise BootloaderInvocationError(f"Refusing to operate on symlink GRUB environment block: {grubenv_path}")
    if not grubenv_path.is_file():
        return False
    raw = _check_call([tool, str(grubenv_path), "list"], "Read GRUB environment block")
    env = _parse_grubenv_output(raw.decode("utf-8", errors="replace"))
    saved = env.get(_GRUBENV_SAVED_KEY)
    if active:
        current = env.get("menu_auto_hide", "").strip()
        if current in {"1", "2"}:
            files.remember(grubenv_path)
            cmd = [tool, str(grubenv_path), "set", "menu_auto_hide=0"]
            if saved is None:
                cmd.append(f"{_GRUBENV_SAVED_KEY}={current}")
            _check_call(cmd, "Unhide GRUB recovery menu in grubenv")
            return True
        return saved in {"1", "2"}
    if saved is None:
        return False
    files.remember(grubenv_path)
    if saved in {"1", "2"}:
        _check_call(
            [tool, str(grubenv_path), "set", f"menu_auto_hide={saved}"],
            "Restore GRUB menu_auto_hide in grubenv",
        )
    _check_call(
        [tool, str(grubenv_path), "unset", _GRUBENV_SAVED_KEY],
        "Clear saved GRUB menu marker in grubenv",
    )
    return False


def _rewrite_grub_menu_block(text: str, *, active: bool, force_visible: bool = False) -> str:
    _marker_block.assert_paired_markers(
        text,
        begin=_GRUB_MENU_BEGIN,
        end=_GRUB_MENU_END,
        context="/etc/default/grub",
        exc_factory=BootloaderInvocationError,
    )
    bare = _marker_block.rewrite_block(text, begin=_GRUB_MENU_BEGIN, end=_GRUB_MENU_END, body="")
    bare_no_args = _marker_block.rewrite_block(bare, begin=_GRUB_DEFAULT_BEGIN, end=_GRUB_DEFAULT_END, body="")
    min_timeout = 10 if force_visible else 1
    body = _GRUB_MENU_BODY if (active and _grub_needs_visible_menu(bare_no_args, min_timeout=min_timeout)) else ""
    return _marker_block.rewrite_block(text, begin=_GRUB_MENU_BEGIN, end=_GRUB_MENU_END, body=body)


def _grub_default_block_body(args: list[str]) -> str:
    """Prepend managed arguments so an existing -- still starts init's arguments."""
    if not args:
        return ""
    return 'GRUB_CMDLINE_LINUX_DEFAULT="' + " ".join(args) + ' $GRUB_CMDLINE_LINUX_DEFAULT"'


def _parse_managed_args_line(line: str) -> list[str]:
    """Accept both the current prefix and the old appended arguments."""
    if not line.strip():
        return []
    if not line.startswith('GRUB_CMDLINE_LINUX_DEFAULT="') or not line.endswith('"'):
        raise BootloaderInvocationError("Unexpected data in managed GRUB arguments")
    tokens = line.split("=", 1)[1][1:-1].split()
    if tokens and tokens[-1] == "$GRUB_CMDLINE_LINUX_DEFAULT":
        return tokens[:-1]
    if tokens and tokens[0] == "$GRUB_CMDLINE_LINUX_DEFAULT":
        return tokens[1:]
    raise BootloaderInvocationError("Unexpected data in managed GRUB arguments")


def _extract_managed_args(text: str) -> list[str]:
    """R-S25-NARROW-DISC B.3: refuse rewrite on malformed pairing, then
    extract managed args via the canonical marker-block walker."""
    _marker_block.assert_paired_markers(
        text,
        begin=_GRUB_DEFAULT_BEGIN,
        end=_GRUB_DEFAULT_END,
        context="/etc/default/grub",
        exc_factory=BootloaderInvocationError,
    )
    return _marker_block.extract_managed(
        text,
        begin=_GRUB_DEFAULT_BEGIN,
        end=_GRUB_DEFAULT_END,
        parser=_parse_managed_args_line,
    )


def _grub_literal(name: str, value: str) -> str:
    try:
        parts = shlex.split(value, comments=True)
    except ValueError as exc:
        raise BootloaderInvocationError(f"Cannot parse {name} safely") from exc
    if len(parts) > 1:
        raise BootloaderInvocationError(f"Cannot parse {name} safely")
    return parts[0] if parts else ""


def _grub_source_options(text: str) -> list[str]:
    """Read literal defaults in generator order without sourcing user shell code."""
    values: dict[str, str] = {}
    for m in re.finditer(r"(?m)^[ \t]*(?:export[ \t]+)?(GRUB_CMDLINE_LINUX(?:_DEFAULT)?)=(.*)$", text):
        values[m[1]] = _grub_literal(m[1], m[2])
    return [values.get(name, "") for name in ("GRUB_CMDLINE_LINUX", "GRUB_CMDLINE_LINUX_DEFAULT")]


def _rewrite_managed_block(text: str, args: list[str]) -> str:
    return _marker_block.rewrite_block(
        text,
        begin=_GRUB_DEFAULT_BEGIN,
        end=_GRUB_DEFAULT_END,
        body=_grub_default_block_body(args),
    )


def _grub_section(text: str, generator: str) -> re.Match[str]:
    sections = list(re.finditer(
        rf"(?ms)^### BEGIN [^\n]*/{re.escape(generator)} ###\s*$"
        rf"(.*?)^### END [^\n]*/{re.escape(generator)} ###\s*$",
        text,
    ))
    if len(sections) != 1:
        raise BootloaderInvocationError(f"Expected one {generator} section of generated grub.cfg")
    return sections[0]


def _menu_entries(section: str) -> list[tuple[str, str, str]]:
    """Return each regular menu entry's header, kernel line and initrd list."""
    entries: list[tuple[str, str, str]] = []
    for m in re.finditer(r"(?ms)^[ \t]*(menuentry[^\n]*)\n(.*?)^[ \t]*\}", section):
        header, body = m.groups()
        if "-recovery-" in header or "(recovery mode)" in header:
            continue
        linux = list(re.finditer(r"(?m)^[ \t]*linux(?:efi|16)?[ \t]+([^\r\n]+)", body))
        initrd = list(re.finditer(r"(?m)^[ \t]*initrd(?:efi|16)?[ \t]+([^\r\n]+)", body))
        if len(linux) != 1 or len(initrd) != 1 or linux[0].start() > initrd[0].start():
            raise BootloaderInvocationError(f"Cannot verify kernel or initrd for {header}")
        entries.append((header.rstrip("\r"), linux[0][1].strip(), initrd[0][1].strip()))
    if not entries:
        raise BootloaderInvocationError("No regular Linux entries in generated GRUB menu")
    return entries


def _grub_default(menu: str, source: str, env: str) -> str:
    """Use the generated choice, including any distro overrides applied after /etc/default/grub."""
    if re.search(r"(?m)^### BEGIN [^\n]*/00_header ###", menu):
        header = _grub_section(menu, "00_header")[1]
        assignments = re.findall(r"(?m)^[ \t]*set[ \t]+default=(.*)$", header)
        choices = {_grub_literal("GRUB default", value) for value in assignments}
        dynamic = {"$next_entry", "${next_entry}"}
        once = bool(choices & dynamic)
        choices -= dynamic
        if len(choices) != 1:
            raise BootloaderInvocationError("Cannot verify the default in the generated GRUB header")
        wanted = choices.pop()
        saved = wanted in ("$saved_entry", "${saved_entry}")
    else:
        defaults = re.findall(r"(?m)^[ \t]*(?:export[ \t]+)?GRUB_DEFAULT=(.*)$", source)
        wanted = _grub_literal("GRUB_DEFAULT", defaults[-1]) if defaults else "0"
        saved, once = wanted == "saved", True

    if once and (entry := re.search(r"(?m)^next_entry=([^\r\n]+)", env)):
        return entry[1]
    if saved:
        entry = re.search(r"(?m)^saved_entry=([^\r\n]+)", env)
        return entry[1] if entry else "0"
    return wanted


def _grub_names(header: str) -> set[str]:
    """A GRUB name is the title or menu ID, not e.g. a quoted --class."""
    try:
        parts = shlex.split(header, comments=True)
    except ValueError as exc:
        raise BootloaderInvocationError("Cannot parse GRUB menu header") from exc
    if len(parts) < 2:
        raise BootloaderInvocationError("GRUB menu entry has no title")
    names = {parts[1]}
    for i, word in enumerate(parts[2:], 2):
        if word in ("--id", "$menuentry_id_option", "${menuentry_id_option}") and i + 1 < len(parts):
            names.add(parts[i + 1])
        elif word.startswith("--id="):
            names.add(word[5:])
    return names


def _selected_grub_entry(menu: str, wanted: str, local: re.Match[str]) -> str:
    """Resolve GRUB's title, ID or zero-based index at each level of a generated menu."""
    # Keep positions, not just titles. Other generators can use the same names,
    # and the distribution's recovery entries count in GRUB's numbering.
    children: dict[int, list[tuple[int, str]]] = {}
    parents = [-1]
    for row in re.finditer(r"(?m)^[ \t]*((?:menuentry|submenu)[ \t]+[^\r\n]*|\})", menu):
        header = row[1]
        if header == "}":
            if len(parents) > 1:
                parents.pop()
            continue
        children.setdefault(parents[-1], []).append((row.start(1), header))
        if re.search(r"\{[ \t]*(?:#.*)?$", header):
            parents.append(row.start(1))
    if len(parents) != 1:
        raise BootloaderInvocationError("Incomplete GRUB menu")
    parent = -1
    # GRUB escapes a literal '>' in a title by doubling it.
    for component in wanted.replace(">>", "\0").split(">"):
        value = component.replace("\0", ">")
        siblings = children.get(parent, [])
        if value.isascii() and value.isdecimal():
            index = value.lstrip("0") or "0"
            matches = [row for i, row in enumerate(siblings) if str(i) == index]
        else:
            matches = [row for row in siblings if value and value in _grub_names(row[1])]
        if len(matches) != 1:
            raise BootloaderInvocationError(f"Cannot identify selected GRUB entry {wanted}")
        parent, header = matches[0]
    if not local.start(1) <= parent < local.end(1) or not header.startswith("menuentry"):
        raise BootloaderInvocationError("GRUB default is not a local Linux boot entry")
    return header


class _DefaultGrubMixin(_BootAdapter):
    """Use the generated local GRUB menu as the authority for boot status."""

    def __init__(
        self,
        *,
        grub_default_path: str | None = None,
        grub_d_dir: str | None = None,
        grub_cfg_path: str | None = None,
    ) -> None:
        self.grub_default_path = grub_default_path or "/etc/default/grub"
        self._grub_d_dir = grub_d_dir or (str(Path(grub_default_path).with_name("grub.d"))
                                          if grub_default_path else _GRUB_D_DIR)
        self._grub_cfg_path_override = grub_cfg_path
        if grub_default_path and not grub_cfg_path:
            self._grub_cfg_path_override = str(Path(grub_default_path).with_name("grub.cfg"))
        self._grub_cfg_path_cached: str | None = None

    @property
    def grub_cfg_path(self) -> str:
        if self._grub_cfg_path_override is not None:
            return self._grub_cfg_path_override
        if self._grub_cfg_path_cached is None:
            self._grub_cfg_path_cached = self._discover_grub_cfg()
        return self._grub_cfg_path_cached

    @staticmethod
    def _discover_grub_cfg() -> str:
        paths = [p for p in ("/boot/grub/grub.cfg", "/boot/grub2/grub.cfg") if Path(p).is_file()]
        if len(paths) != 1:
            raise BootloaderInvocationError("Cannot determine a single installed grub.cfg")
        return paths[0]

    def _regen_cmd(self) -> list[str]:
        raise NotImplementedError

    def _grub_d_recovery_path(self) -> Path:
        return Path(self._grub_d_dir) / _GRUB_D_RECOVERY_NAME

    def _read_default(self) -> str:
        return _text(Path(self.grub_default_path))

    def _normal_menu(self) -> list[tuple[str, str, str]]:
        cfg = Path(self.grub_cfg_path)
        menu = _text(cfg)
        section = _grub_section(menu, "10_linux")
        entries = _menu_entries(section[1])
        env = _text(cfg.with_name("grubenv"))
        wanted = _grub_default(menu, self._read_default(), env)
        selected = _selected_grub_entry(menu, wanted, section)
        if sum(header == selected for header, _, _ in entries) != 1:
            raise BootloaderInvocationError("GRUB default is not a unique regular Linux boot entry")
        return sorted(entries, key=lambda row: row[0] != selected)

    def boot_targets(self) -> tuple[BootTarget, ...]:
        root = Path(self.grub_cfg_path).parent.parent
        targets = []
        for header, linux, initrd in self._normal_menu():
            words = (word for _, _, word in _kernel_tokens([linux], grub=True))
            try:
                paths = [next(words), *shlex.split(initrd)]
            except (StopIteration, ValueError) as exc:
                raise BootloaderInvocationError(f"Cannot parse GRUB image paths for {header}") from exc
            # 10_linux uses /file on a separate boot partition, /boot/file
            # on the root filesystem and /<subvolume>/boot/file on Btrfs.
            prefixes = ["/boot"]
            for option in words:
                if not option.startswith("rootflags="):
                    continue
                for flag in option.removeprefix("rootflags=").split(","):
                    subvol = flag.removeprefix("subvol=").strip("/")
                    if flag.startswith("subvol=") and subvol and ".." not in subvol.split("/"):
                        prefixes.insert(0, f"/{subvol}/boot")
            for i, value in enumerate(paths):
                for prefix in prefixes:
                    if value.startswith(prefix + "/"):
                        paths[i] = value.removeprefix(prefix)
                        break
            first = _firmware_directory([linux], grub=True) == "/lib/firmware"
            targets.append(_boot_target(root, paths[0], paths[1:], canonical_first=first))
        return tuple(targets)

    def preflight(self, arg: str) -> None:
        self._render_default(arg, remove=False, require_menu=True)
        path = self._grub_d_recovery_path()
        _check_owned(path)
        if not os.access(path.with_name("10_linux"), os.X_OK):
            raise BootloaderInvocationError("An executable local GRUB 10_linux generator is required")
        if self._grub_d_dir == _GRUB_D_DIR and not os.access("/usr/bin/python3", os.X_OK):
            raise BootloaderInvocationError("GRUB recovery generator requires /usr/bin/python3")

    @contextmanager
    def _regenerating(self) -> Iterator[BootFiles]:
        # Verify the complete mapping set while the enclosing firmware
        # transaction can still roll back both boot and initramfs changes.
        verify = self._files is not None
        with self._changes() as files:
            yield files
            expected = _extract_managed_args(self._read_default()) if verify else None
            files.remember(Path(self.grub_cfg_path))
            cmd = self._regen_cmd()
            _check_call(cmd, f"{cmd[0]} regeneration")
            if expected is not None:
                self._check_mappings(expected, check_options=bool(_effective_mappings(expected)))

    def _check_mappings(self, managed: list[str], *, check_options: bool = False) -> None:
        # Regeneration replaces every local entry, including other displays'
        # mappings. Compare the ordered, effective assignments, not just arg.
        expected = _effective_mappings(managed)
        for _, linux, _ in self._normal_menu():
            if _effective_mappings([linux], grub=True) != expected:
                raise BootloaderInvocationError(
                    "Managed EDID mappings in /etc/default/grub disagree with the generated GRUB menu. "
                    "Reconcile the mappings before retrying."
                )
            if check_options:
                _check_firmware_options([linux], grub=True)

    def supports_oneshot_entry(self) -> bool:
        if shutil.which("grub-reboot") is None:
            return False
        try:
            defaults = re.findall(r"(?m)^[ \t]*(?:export[ \t]+)?GRUB_DEFAULT=(.*)$", self._read_default())
            return bool(defaults and _grub_literal("GRUB_DEFAULT", defaults[-1]) == "saved")
        except (OSError, BootloaderInvocationError):
            return False

    def arm_oneshot_recovery(self, entry_id: str) -> bool:
        if not entry_id or not self.supports_oneshot_entry():
            return False
        res = _run(["grub-reboot", entry_id])
        return res.returncode == 0

    def _render_default(self, arg: str, *, remove: bool, require_menu: bool = False) -> tuple[str, str]:
        text = self._read_default()
        current = _extract_managed_args(text)
        if any(not _ARG.fullmatch(word) for word in current):
            raise BootloaderInvocationError("Invalid managed GRUB option")
        original = " ".join(current)
        result = _edit_options([original], arg, remove=remove)[0]
        # An unsupported directory in the old menu may conceal the peer's
        # original payload. Only the last removal can safely ignore it.
        if require_menu or self._files is not None or Path(self.grub_cfg_path).exists():
            self._check_mappings(current, check_options=not remove or bool(_effective_mappings([result])))
        bare = _rewrite_managed_block(text, [])
        if not remove and arg.startswith((_EDID, _EDID_ALIAS)):
            rows = _grub_source_options(bare)
            _check_firmware_options(rows, grub=True)
            for i, _, word in _kernel_tokens(rows, grub=True):
                if i == 0 and word == "--":
                    raise BootloaderInvocationError(
                        "GRUB_CMDLINE_LINUX passes all normal-entry options to init. "
                        "Move -- and its init arguments to GRUB_CMDLINE_LINUX_DEFAULT."
                    )
                if word.startswith(_EDID):
                    raise BootloaderInvocationError(
                        "Found a manually configured EDID value outside the managed GRUB options"
                    )
        if not remove and set(_effective_mappings(current)).difference(_effective_mappings([result])):
            raise BootloaderInvocationError("Conflicting existing EDID mapping in managed GRUB options")
        if remove and result == original:
            return text, text
        updated = _rewrite_managed_block(text, result.split())
        updated = _rewrite_grub_menu_block(updated, active=bool(_effective_mappings([result])))
        return text, updated

    def _edit(self, arg: str, *, remove: bool) -> None:
        before, after = self._render_default(arg, remove=remove)
        if before == after:
            return
        with self._regenerating() as files:
            files.write(Path(self.grub_default_path), after)

    def add_kernel_arg(self, arg: str) -> None:
        self._edit(arg, remove=False)

    def remove_kernel_arg(self, arg: str) -> None:
        self._edit(arg, remove=True)

    def install_recovery_entry(self, kernel_arg_to_strip: str) -> None:
        path = self._grub_d_recovery_path()
        _check_owned(path)
        with self._regenerating() as files:
            files.write(path, _render_grub_d_recovery_script(kernel_arg_to_strip), executable=True)

    def remove_recovery_entry(self) -> None:
        managed = _extract_managed_args(self._read_default())
        if _effective_mappings(managed):
            self._check_mappings(managed, check_options=True)
            if not self.has_recovery_entry():
                raise BootloaderInvocationError("Remaining GRUB recovery entries did not verify")
            return
        path = self._grub_d_recovery_path()
        if not path.exists():
            return
        _check_owned(path)
        with self._regenerating() as files:
            files.remove(path)

    def has_kernel_arg(self, arg: str, *, for_removal: bool = False) -> bool | None:
        try:
            present = {
                _entry_has_arg(linux, arg, grub=True, for_removal=for_removal)
                for _, linux, _ in self._normal_menu()
            }
            if len(present) != 1:
                return None
            return True in present
        except (BootloaderInvocationError, OSError, UnicodeError):
            return None

    def has_recovery_entry(self) -> bool:
        try:
            path = self._grub_d_recovery_path()
            if path.is_symlink() or _text(path) != _render_grub_d_recovery_script(_EDID):
                return False
            if os.name == "posix" and not os.access(path, os.X_OK):
                return False
            regular = self._normal_menu()
            recovery = _menu_entries(_grub_section(_text(Path(self.grub_cfg_path)), _GRUB_D_RECOVERY_NAME)[1])

            # Keep argument order and duplicates, including unlock and storage options.
            def identity(linux: str, initrd: str) -> tuple[tuple[str, ...], str, tuple[str, ...]]:
                _check_init_edid([linux], grub=True)
                words = [word for _, _, word in _kernel_tokens([linux], grub=True)]
                if not words or not words[0]:
                    raise BootloaderInvocationError("Missing GRUB kernel path")
                return (
                    (words[0], *(word for word in words[1:] if not word.startswith(_EDID))),
                    initrd,
                    _init_tail([linux], grub=True),
                )

            if any(
                word.startswith(_EDID) for _, linux, _ in recovery for _, _, word in _kernel_tokens([linux], grub=True)
            ):
                return False
            safe = {identity(k, image) for _, k, image in recovery}
            return all(identity(k, image) in safe for _, k, image in regular)
        except (BootloaderInvocationError, OSError, UnicodeError):
            return False


class UpdateGrubBackend(_DefaultGrubMixin):
    @classmethod
    def probe(cls) -> bool:
        return shutil.which("update-grub") is not None and _active_loader_is_systemd_boot() is False

    @staticmethod
    def _discover_grub_cfg() -> str:
        return "/boot/grub/grub.cfg"

    def _regen_cmd(self) -> list[str]:
        return ["update-grub"]


class GrubMkconfigBackend(_DefaultGrubMixin):
    @classmethod
    def probe(cls) -> bool:
        return (
            shutil.which("grub-mkconfig") is not None
            and shutil.which("update-grub") is None
            and _active_loader_is_systemd_boot() is False
        )

    def _regen_cmd(self) -> list[str]:
        return ["grub-mkconfig", "-o", self.grub_cfg_path]


class FirmwareMappings(NamedTuple):
    """Effective ordered assignments expected after the requested edit, before rebuilding images."""

    entries: tuple[tuple[Path, tuple[str, ...]], ...]
    peer_paths: tuple[str, ...]


def _bls_mappings(entries: dict[Path, str]) -> tuple[tuple[Path, tuple[str, ...]], ...]:
    return tuple((path, tuple(_effective_mappings(_fields(text, "options")))) for path, text in entries.items())


def _has_managed_mappings(entries: tuple[tuple[Path, tuple[str, ...]], ...]) -> bool:
    return any(_WIZARD_MAPPING.fullmatch(value) for _, values in entries for value in values)


def expected_firmware_mappings(
    loader: BootloaderBackend, arg: str, *, remove: bool,
) -> FirmwareMappings | None:
    """Plan the edit before a generator can change its own inputs or another display's recovery."""
    from ._extra_bootloaders import LimineBackend, RefindBackend, _read_regular_text
    from ._ostree_backends import RpmOstreeBootBackend
    from ._uki_backends import UkiBootBackend, _decode_uki_cmdline

    if isinstance(loader, _BLSRecoveryMixin):
        plan = loader._plan(arg, remove=remove)
        entries = _bls_mappings(plan)
        if loader._files is not None:
            for path in plan:
                loader._files.remember(path)
                loader._files.remember(loader._sibling(path))
            loader._files.remember(loader._plugin)
            if isinstance(loader, GrubbyBackend):
                for path in (
                    loader._resolved_grubenv_path(),
                    loader._resolved_grub_default_path(),
                    loader._resolved_grub_cfg_path(),
                ):
                    if path is not None and not path.is_symlink() and path.is_file():
                        loader._files.remember(path)
    elif isinstance(loader, _DefaultGrubMixin):
        _, planned = loader._render_default(arg, remove=remove, require_menu=True)
        defaults = Path(loader.grub_default_path)
        entries = ((defaults, tuple(_effective_mappings(_extract_managed_args(planned)))),)
        if loader._files is not None:
            for path in (defaults, Path(loader.grub_cfg_path), loader._grub_d_recovery_path()):
                loader._files.remember(path)
    elif isinstance(loader, RpmOstreeBootBackend):
        current = loader.current_mappings()
        planned_rows = _edit_options([f"{_EDID}{','.join(current)}" if current else ""], arg, remove=remove)
        entries = ((Path(loader.ostree_marker), tuple(_effective_mappings(planned_rows))),)
    elif isinstance(loader, LimineBackend):
        path = loader.config_path
        text = _read_regular_text(path, "Limine config")
        planned_text = loader._plan_edit(text, path, arg, remove=remove)
        entries = tuple(
            (path, tuple(_effective_mappings([val for _, _, val, _ in entry.cmdline_lines])))
            for entry in loader._linux_entries(planned_text, path)
        )
        if loader._files is not None:
            loader._files.remember(path)
    elif isinstance(loader, RefindBackend):
        path = loader._linux_conf_path
        text = _read_regular_text(path, "rEFInd linux config")
        planned_text, _ = loader._plan_edit(text, arg, remove=remove)
        entries = tuple(
            (path, tuple(_effective_mappings([stanza.options])))
            for stanza in loader._normal_stanzas(planned_text)
        )
        if loader._files is not None:
            loader._files.remember(path)
            refind_conf = loader._resolve_refind_conf_path()
            if refind_conf is not None:
                loader._files.remember(refind_conf)
    elif isinstance(loader, UkiBootBackend):
        efi = loader.uki_path
        sections = loader._inspect_efi(efi)
        try:
            uki_cmdline = _decode_uki_cmdline(sections[".cmdline"])
        except (ValueError, UnicodeError) as exc:
            raise BootloaderInvocationError(f"Unreadable .cmdline section in {efi}: {exc}") from exc
        dropin_text = loader._read_dropin_text().strip()
        if not remove:
            _check_firmware_options([uki_cmdline])
            if dropin_text:
                _check_firmware_options([dropin_text])
        source = dropin_text if dropin_text and _effective_mappings([dropin_text]) else uki_cmdline
        planned_rows = _edit_options([source], arg, remove=remove)
        entries = ((efi, tuple(_effective_mappings(planned_rows))),)
        if loader._files is not None:
            for path in (efi, loader.recovery_uki_path(), loader._cmdline_dropin_path()):
                loader._files.remember(path)
            loader_conf = loader._resolve_loader_conf_path()
            if loader_conf is not None and not loader_conf.is_symlink() and loader_conf.is_file():
                loader._files.remember(loader_conf)
    else:
        return None

    # A manual mapping can still use an EDID under the firmware tree. Preserve
    # that file even if the builder does not have a separate registration for it.
    requested = _mappings(arg)
    peers: set[str] = set()
    for _, values in entries:
        peers.update(_firmware_peer_paths(list(values), requested))
    return FirmwareMappings(entries, tuple(sorted(peers)))


def verify_firmware_mappings(loader: BootloaderBackend, expected: FirmwareMappings | None) -> bool:
    """Reject late generator drift and report whether a managed recovery entry must survive."""
    if expected is None:
        return False
    from ._extra_bootloaders import LimineBackend, RefindBackend, _read_regular_text
    from ._ostree_backends import RpmOstreeBootBackend
    from ._uki_backends import UkiBootBackend, _decode_uki_cmdline

    check_options = any(values for _, values in expected.entries)
    if isinstance(loader, _BLSRecoveryMixin):
        entries = loader._entries(check_options=check_options)
        actual = _bls_mappings(entries)
        if check_options:
            for text in entries.values():
                _check_firmware_options(_fields(text, "options"))
        managed = bool(loader._managed(entries))
    elif isinstance(loader, _DefaultGrubMixin):
        args = _extract_managed_args(loader._read_default())
        loader._check_mappings(args, check_options=check_options)
        values = tuple(_effective_mappings(args))
        actual = ((Path(loader.grub_default_path), values),)
        managed = bool(values)
    elif isinstance(loader, RpmOstreeBootBackend):
        values = loader.current_mappings()
        actual = ((Path(loader.ostree_marker), values),)
        managed = _has_managed_mappings(actual)
    elif isinstance(loader, LimineBackend):
        path = loader.config_path
        text = _read_regular_text(path, "Limine config")
        linux_entries = loader._linux_entries(text, path)
        if check_options:
            for entry in linux_entries:
                _check_firmware_options([val for _, _, val, _ in entry.cmdline_lines])
        actual = tuple(
            (path, tuple(_effective_mappings([val for _, _, val, _ in entry.cmdline_lines])))
            for entry in linux_entries
        )
        managed = _has_managed_mappings(actual)
    elif isinstance(loader, RefindBackend):
        path = loader._linux_conf_path
        text = _read_regular_text(path, "rEFInd linux config")
        stanzas = loader._normal_stanzas(text)
        if check_options:
            for stanza in stanzas:
                _check_firmware_options([stanza.options])
        actual = tuple(
            (path, tuple(_effective_mappings([stanza.options])))
            for stanza in stanzas
        )
        managed = _has_managed_mappings(actual)
    elif isinstance(loader, UkiBootBackend):
        efi = loader.uki_path
        sections = loader._inspect_efi(efi)
        try:
            uki_cmdline = _decode_uki_cmdline(sections[".cmdline"])
        except (ValueError, UnicodeError) as exc:
            raise BootloaderInvocationError(f"Unreadable .cmdline section in {efi}: {exc}") from exc
        if check_options:
            _check_firmware_options([uki_cmdline])
        values = tuple(_effective_mappings([uki_cmdline]))
        actual = ((efi, values),)
        managed = _has_managed_mappings(actual)
    else:
        raise BootloaderInvocationError("Bootloader changed during firmware regeneration")
    if actual != expected.entries:
        raise BootloaderInvocationError("Boot entries or EDID mappings changed during firmware regeneration")
    return managed


def has_stored_kernel_arg(loader: BootloaderBackend, arg: str) -> bool | None:
    """Verify the exact managed option before or after removing a recorded installation."""
    from ._extra_bootloaders import LimineBackend, RefindBackend
    from ._uki_backends import UkiBootBackend

    if isinstance(
        loader,
        (_BLSRecoveryMixin, _DefaultGrubMixin, LimineBackend, RefindBackend, UkiBootBackend),
    ):
        return loader.has_kernel_arg(arg, for_removal=True)
    return loader.has_kernel_arg(arg)


__all__ = [
    "BootloaderBackend",
    "BootTarget",
    "GrubbyBackend",
    "SystemdBootBackend",
    "UpdateGrubBackend",
    "GrubMkconfigBackend",
    "kernel_arg_present",
    "has_stored_kernel_arg",
    "FirmwareMappings",
    "expected_firmware_mappings",
    "verify_firmware_mappings",
]
