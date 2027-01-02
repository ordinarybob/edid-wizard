"""Scoped Polkit (pkexec) policy management and privileged helper RPC client."""

from __future__ import annotations

import io
import json
import math
import os
import re
import select
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from types import TracebackType
from typing import Any, Literal
from xml.sax.saxutils import escape as _xml_escape

from . import system
from ._atomic import atomic_write, sync_directory
from ._errors import ConfirmGateError, PersistError
from ._naming import validate_connector
from ._polkit_contract import (
    ACTION_LIVE,
    ACTION_PERSIST,
    DEFAULT_POLICY_DIR,
    LIVE_HELPER_NAME,
    LIVE_OPERATIONS,
    MAX_HELPER_REQUEST_BYTES,
    PERSIST_HELPER_NAME,
    PERSIST_OPERATIONS,
    PKEXEC_CANCELLED_EXIT_CODES,
    POLICY_FILENAME,
    PolkitCancelledError,
    PolkitHelperError,
    PolkitInstallResult,
    PolkitRequest,
    PolkitResponse,
    PolkitScope,
    PolkitStatus,
    validate_record_mode_switch_command,
)
from .persist._state import _trusted_paths, boot_python, checked_path

__all__ = [
    "ACTION_LIVE",
    "ACTION_PERSIST",
    "DEFAULT_POLICY_DIR",
    "LIVE_HELPER_NAME",
    "LIVE_OPERATIONS",
    "MAX_HELPER_REQUEST_BYTES",
    "PERSIST_HELPER_NAME",
    "PERSIST_OPERATIONS",
    "PKEXEC_CANCELLED_EXIT_CODES",
    "POLICY_FILENAME",
    "PolkitCancelledError",
    "PolkitHelperError",
    "PolkitInstallResult",
    "PolkitLiveTrialSession",
    "PolkitRequest",
    "PolkitResponse",
    "PolkitScope",
    "PolkitStatus",
    "default_libexec_dir",
    "describe_polkit_reason",
    "install_polkit",
    "invoke_installation_original_helper",
    "invoke_list_installations_helper",
    "invoke_live_recovery_helper",
    "invoke_override_status_helper",
    "invoke_persist_helper",
    "invoke_persist_status_helper",
    "invoke_preflight_removal_helper",
    "invoke_preflight_reset_all_helper",
    "invoke_reset_all_helper",
    "invoke_signal_helper",
    "invoke_validate_delivery_helper",
    "is_polkit_available",
    "polkit_status",
    "render_helper_script",
    "render_polkit_policy",
    "uninstall_polkit",
]

_MAX_POLICY_BYTES = 64 * 1024
_LIVE_RECOVERY_OPERATIONS: frozenset[str] = frozenset({
    "restore_override",
    "bypass_override",
    "review_recovery",
    "preflight_persist",
    "preflight_group",
    "signal_read",
    "persist_status",
    "list_installations",
    "installation_original",
    "override_status",
    "validate_delivery",
    "preflight_removal",
    "preflight_reset_all",
})
_EXPECTED_POLICY_DEFAULTS: dict[str, tuple[str, str, str]] = {
    ACTION_LIVE: ("no", "no", "auth_admin_keep"),
    ACTION_PERSIST: ("no", "no", "auth_admin"),
}
_UNTRUSTED_PREFIXES = ("/home/", "/root/", "/run/", "/tmp/", "/var/tmp/", "/media/")
_SYSTEM_LIBEXEC_DIR = Path("/usr/libexec/edid-wizard")
_HEX_32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_HEX_64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_MAX_STDERR_SNIPPET = 240
_SECRET_STDERR_RE = re.compile(
    r"(?i)\b(password|passwd|passphrase|secret|token|cookie|authorization|api[_-]?key|private[_-]?key|csrf)"
    r"\s*([:=])\s*(?:(?:Bearer|Basic|Digest)\s+)?(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_CANCELLED_MESSAGE = "Authentication was cancelled. No changes were made."
_AUTH_FAILED_HINT = (
    "Polkit authentication failed or the helper could not be executed (exit 127). "
    "Ensure a Polkit authentication agent is running and the helper is installed "
    "(sudo edid-wizard install-polkit --dry-run), or run the command with sudo in a terminal."
)
_POLKIT_REASON_MESSAGES: dict[str, str] = {
    "ready": "Polkit desktop authentication is configured and ready.",
    "pkexec_missing": (
        "pkexec is not installed on this system. Install the polkit/pkexec package "
        "or run the command with sudo in a terminal."
    ),
    "pkexec_not_setuid": (
        "pkexec is missing the setuid permission required for desktop authentication. "
        "Reinstall the polkit package or run the command with sudo in a terminal."
    ),
    "policy_missing": (
        "The EDID Wizard Polkit policy is not installed. Run "
        "`sudo edid-wizard install-polkit --dry-run` to inspect and install it."
    ),
    "policy_unreadable": (
        "The EDID Wizard Polkit policy could not be read. Check file permissions or run "
        "`sudo edid-wizard install-polkit --dry-run`."
    ),
    "policy_mismatch": (
        "The installed Polkit policy does not match this EDID Wizard installation. Run "
        "`sudo edid-wizard install-polkit --dry-run` to update it."
    ),
    "policy_untrusted": (
        "The installed Polkit policy is not safely owned by root with restricted write permissions. "
        "Reinstall it with `sudo edid-wizard install-polkit --dry-run`."
    ),
    "helpers_missing": (
        "The EDID Wizard Polkit helper scripts are missing. Run "
        "`sudo edid-wizard install-polkit --dry-run` to install them."
    ),
    "helpers_unreadable": (
        "The EDID Wizard Polkit helper scripts could not be read. Check permissions or run "
        "`sudo edid-wizard install-polkit --dry-run`."
    ),
    "helpers_untrusted": (
        "The EDID Wizard Polkit helper scripts are not safely owned by root with restricted write permissions. "
        "Reinstall them with `sudo edid-wizard install-polkit --dry-run`."
    ),
    "helpers_not_executable": (
        "The EDID Wizard Polkit helper scripts are not executable. Run "
        "`sudo edid-wizard install-polkit --dry-run` to repair permissions."
    ),
    "helpers_in_system_prefix": (
        "Polkit helpers were found in the system prefix rather than this Python environment. "
        "Launch the system-installed EDID Wizard or run `sudo edid-wizard install-polkit --dry-run`."
    ),
    "already_root": "Already running with administrator privileges; Polkit elevation is not needed.",
    "unsupported_platform": "Desktop Polkit authentication is only supported on Linux/POSIX hosts.",
    "invalid_paths": (
        "The Polkit policy or helper paths could not be resolved safely. "
        "Check installation settings or run the command with sudo in a terminal."
    ),
}
_VENDOR_URL = "https://github.com/ordinarybob/edid-wizard"


def describe_polkit_reason(reason: str) -> str:
    """Return a clear, path-free human explanation for any polkit_status() reason code."""
    return _POLKIT_REASON_MESSAGES.get(
        reason,
        "Polkit desktop authentication is unavailable for this installation. "
        "Check `sudo edid-wizard install-polkit --dry-run` or run the command with sudo in a terminal.",
    )


def default_libexec_dir(python_path: str | None = None) -> Path:
    """Resolve the root-owned libexec directory for Polkit helper wrappers."""
    raw = python_path if python_path is not None else sys.executable
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Expected a valid Python interpreter path.")
    executable = Path(os.path.abspath(raw))
    if executable.parent.name == "bin":
        prefix = executable.parent.parent
        if prefix not in (Path("/"), Path("/usr"), Path("/usr/local")):
            return prefix / "libexec"
    return Path("/usr/libexec/edid-wizard")


def _resolve_helper_paths(
    libexec_dir: str | None = None,
    *,
    python_path: str | None = None,
) -> tuple[Path, Path]:
    base = Path(os.path.abspath(libexec_dir)) if libexec_dir is not None else default_libexec_dir(python_path)
    return base / LIVE_HELPER_NAME, base / PERSIST_HELPER_NAME


def _validate_policy_target(path: str, label: str) -> str:
    if not isinstance(path, str) or not os.path.isabs(path) or any(ch in path for ch in ("\x00", "\n", "\r")):
        raise ValueError(f"Unsupported {label}: {path!r}")
    return path


def render_helper_script(python_path: str, scope: PolkitScope) -> str:
    """Render a minimal POSIX wrapper that pins the interpreter and scope with zero arg forwarding."""
    if scope not in ("live", "persist"):
        raise ValueError(f"Unsupported Polkit helper scope: {scope!r}")
    if not isinstance(python_path, str):
        raise ValueError(f"Unsupported Python interpreter path: {python_path!r}")
    interpreter = checked_path(python_path)
    return (
        "#!/bin/sh\n"
        "# Managed by EDID Wizard. Do not edit by hand.\n"
        f"exec {shlex.quote(interpreter)} -I -m edid_wizard._polkit_helper {scope}\n"
    )


def render_polkit_policy(live_helper_path: str, persist_helper_path: str) -> str:
    """Render the Freedesktop PolicyKit policy XML defining live and persist actions."""
    live = _validate_policy_target(live_helper_path, "live helper path")
    persist = _validate_policy_target(persist_helper_path, "persist helper path")
    if live == persist:
        raise ValueError("Live and persist Polkit helpers must use distinct paths.")
    live_xml = _xml_escape(live)
    persist_xml = _xml_escape(persist)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!DOCTYPE policyconfig PUBLIC\n"
        ' "-//freedesktop//DTD PolicyKit Policy Configuration 1.0//EN"\n'
        ' "http://www.freedesktop.org/standards/PolicyKit/1/policyconfig.dtd">\n'
        "<policyconfig>\n"
        "  <vendor>EDID Wizard</vendor>\n"
        f"  <vendor_url>{_VENDOR_URL}</vendor_url>\n"
        f'  <action id="{ACTION_LIVE}">\n'
        "    <description>Inspect protected display state, preflight changes, "
        "or run a temporary EDID trial</description>\n"
        "    <message>Authentication is required to inspect protected display or installation state, "
        "run preflight checks, or test and recover a temporary display EDID override.</message>\n"
        "    <defaults>\n"
        "      <allow_any>no</allow_any>\n"
        "      <allow_inactive>no</allow_inactive>\n"
        "      <allow_active>auth_admin_keep</allow_active>\n"
        "    </defaults>\n"
        f'    <annotate key="org.freedesktop.policykit.exec.path">{live_xml}</annotate>\n'
        "  </action>\n"
        f'  <action id="{ACTION_PERSIST}">\n'
        "    <description>Install, confirm, or remove a startup display EDID override</description>\n"
        "    <message>Authentication is required to change startup display EDID overrides.</message>\n"
        "    <defaults>\n"
        "      <allow_any>no</allow_any>\n"
        "      <allow_inactive>no</allow_inactive>\n"
        "      <allow_active>auth_admin</allow_active>\n"
        "    </defaults>\n"
        f'    <annotate key="org.freedesktop.policykit.exec.path">{persist_xml}</annotate>\n'
        "  </action>\n"
        "</policyconfig>\n"
    )


def _check_policy_file(policy_path: Path, live_helper: Path, persist_helper: Path) -> tuple[bool, str]:
    try:
        info = policy_path.lstat()
    except FileNotFoundError:
        return False, "policy_missing"
    except OSError:
        return False, "policy_unreadable"
    if not stat.S_ISREG(info.st_mode):
        return False, "policy_untrusted"
    if os.name == "posix" and (info.st_mode & 0o6022):
        return False, "policy_untrusted"
    if info.st_size > _MAX_POLICY_BYTES:
        return False, "policy_mismatch"
    try:
        raw = policy_path.read_bytes()
    except OSError:
        return False, "policy_unreadable"
    if len(raw) > _MAX_POLICY_BYTES:
        return False, "policy_mismatch"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return False, "policy_mismatch"
    if "<!ENTITY" in text.upper():
        return False, "policy_mismatch"
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return False, "policy_mismatch"
    if root.tag != "policyconfig":
        return False, "policy_mismatch"

    found: dict[str, str] = {}
    for action in root.findall("action"):
        action_id = action.attrib.get("id")
        if action_id not in _EXPECTED_POLICY_DEFAULTS or action_id in found:
            return False, "policy_mismatch"
        defaults_elems = action.findall("defaults")
        if len(defaults_elems) != 1:
            return False, "policy_mismatch"
        defaults_el = defaults_elems[0]
        allow_any = defaults_el.findall("allow_any")
        allow_inactive = defaults_el.findall("allow_inactive")
        allow_active = defaults_el.findall("allow_active")
        if len(allow_any) != 1 or len(allow_inactive) != 1 or len(allow_active) != 1:
            return False, "policy_mismatch"
        actual_defaults = (
            (allow_any[0].text or "").strip(),
            (allow_inactive[0].text or "").strip(),
            (allow_active[0].text or "").strip(),
        )
        if actual_defaults != _EXPECTED_POLICY_DEFAULTS[action_id]:
            return False, "policy_mismatch"
        annotations = action.findall("annotate")
        if len(annotations) != 1 or annotations[0].attrib.get("key") != "org.freedesktop.policykit.exec.path":
            return False, "policy_mismatch"
        found[action_id] = (annotations[0].text or "").strip()
    if found.get(ACTION_LIVE) != str(live_helper) or found.get(ACTION_PERSIST) != str(persist_helper):
        return False, "policy_mismatch"
    return True, "ok"


def _check_helper_file(helper_path: Path) -> tuple[bool, str]:
    try:
        info = helper_path.lstat()
    except FileNotFoundError:
        return False, "helpers_missing"
    except OSError:
        return False, "helpers_unreadable"
    if not stat.S_ISREG(info.st_mode):
        return False, "helpers_untrusted"
    if os.name == "posix":
        mode = stat.S_IMODE(info.st_mode)
        if mode & 0o6022:
            return False, "helpers_untrusted"
        if (mode & 0o555) != 0o555:
            return False, "helpers_not_executable"
    return True, "ok"


def _paths_root_trusted(*locations: Path) -> bool:
    try:
        expanded: list[Path] = []
        for location in locations:
            expanded.append(location)
            expanded.append(location.resolve())
        _trusted_paths(*expanded)
    except (OSError, PersistError, RuntimeError):
        return False
    return True


def polkit_status(
    *,
    policy_dir: str = DEFAULT_POLICY_DIR,
    libexec_dir: str | None = None,
    pkexec_path: str | None = None,
    check_root_trust: bool = True,
) -> PolkitStatus:
    """Inspect whether narrow Polkit privilege elevation is installed and trustworthy."""
    try:
        policy_path = Path(os.path.abspath(policy_dir)) / POLICY_FILENAME
        live_helper, persist_helper = _resolve_helper_paths(libexec_dir)
    except (OSError, ValueError):
        return PolkitStatus(available=False, reason="invalid_paths")

    resolved_pkexec = pkexec_path if pkexec_path is not None else shutil.which("pkexec")
    pkexec_ok = False
    pkexec_not_setuid = False
    if resolved_pkexec:
        try:
            pk_path = Path(resolved_pkexec)
            pkexec_ok = pk_path.is_file() and os.access(pk_path, os.X_OK)
            if pkexec_ok and check_root_trust and os.name == "posix":
                pk_stat = pk_path.stat()
                if not (pk_stat.st_mode & stat.S_ISUID):
                    pkexec_not_setuid = True
        except OSError:
            pkexec_ok = False
    verified_pkexec = resolved_pkexec if (pkexec_ok and not pkexec_not_setuid) else None

    policy_installed, policy_reason = _check_policy_file(policy_path, live_helper, persist_helper)
    live_ok, live_reason = _check_helper_file(live_helper)
    persist_ok, persist_reason = _check_helper_file(persist_helper)
    helpers_ok = live_ok and persist_ok
    helper_reason = live_reason if not live_ok else persist_reason

    helpers_in_system_prefix = False
    if (
        libexec_dir is None
        and not helpers_ok
        and helper_reason == "helpers_missing"
        and live_helper.parent != _SYSTEM_LIBEXEC_DIR
    ):
        sys_live_ok, _ = _check_helper_file(_SYSTEM_LIBEXEC_DIR / LIVE_HELPER_NAME)
        sys_persist_ok, _ = _check_helper_file(_SYSTEM_LIBEXEC_DIR / PERSIST_HELPER_NAME)
        helpers_in_system_prefix = sys_live_ok and sys_persist_ok

    policy_trust_ok = True
    helpers_trusted = helpers_ok
    if check_root_trust:
        if helpers_ok and not _paths_root_trusted(live_helper, persist_helper):
            helpers_trusted = False
            helper_reason = "helpers_untrusted"
        if policy_installed and not _paths_root_trusted(policy_path):
            policy_trust_ok = False

    if not hasattr(os, "geteuid"):
        return PolkitStatus(
            available=False,
            reason="unsupported_platform",
            pkexec_path=verified_pkexec,
            policy_path=str(policy_path),
            policy_installed=policy_installed,
            live_helper_path=str(live_helper),
            persist_helper_path=str(persist_helper),
            helpers_trusted=helpers_trusted,
        )

    if os.geteuid() == 0:
        return PolkitStatus(
            available=False,
            reason="already_root",
            pkexec_path=verified_pkexec,
            policy_path=str(policy_path),
            policy_installed=policy_installed,
            live_helper_path=str(live_helper),
            persist_helper_path=str(persist_helper),
            helpers_trusted=helpers_trusted,
        )

    if not pkexec_ok:
        reason = "pkexec_missing"
    elif pkexec_not_setuid:
        reason = "pkexec_not_setuid"
    elif helpers_in_system_prefix and policy_reason in ("ok", "policy_missing", "policy_mismatch"):
        reason = "helpers_in_system_prefix"
    elif not policy_installed:
        reason = policy_reason
    elif not helpers_trusted:
        reason = helper_reason
    elif check_root_trust and not policy_trust_ok:
        reason = "policy_untrusted"
    else:
        reason = "ready"

    return PolkitStatus(
        available=reason == "ready",
        reason=reason,
        pkexec_path=verified_pkexec,
        policy_path=str(policy_path),
        policy_installed=policy_installed,
        live_helper_path=str(live_helper),
        persist_helper_path=str(persist_helper),
        helpers_trusted=helpers_trusted,
    )


def is_polkit_available(
    *,
    policy_dir: str = DEFAULT_POLICY_DIR,
    libexec_dir: str | None = None,
    pkexec_path: str | None = None,
    check_root_trust: bool = True,
) -> bool:
    """Return True when narrow Polkit elevation is ready for this unprivileged user."""
    return polkit_status(
        policy_dir=policy_dir,
        libexec_dir=libexec_dir,
        pkexec_path=pkexec_path,
        check_root_trust=check_root_trust,
    ).available


def _check_gate(*, confirm: bool, dry_run: bool, operation: str) -> None:
    if not isinstance(confirm, bool) or not isinstance(dry_run, bool):
        raise ConfirmGateError(f"{operation} requires boolean confirm and dry_run flags.")
    if confirm and dry_run:
        raise ConfirmGateError(f"Choose either dry_run=True or confirm=True for {operation}, not both.")
    if not confirm and not dry_run:
        raise ConfirmGateError(f"Pass dry_run=True to preview or confirm=True to run {operation}.")


def _check_target_directory(directory: Path, *, check_root_trust: bool) -> None:
    text = str(directory)
    if check_root_trust and text.startswith(_UNTRUSTED_PREFIXES):
        raise PersistError(f"Polkit target directory must be root-owned and boot-available: {directory}")
    # Inspect the target and every existing ancestor without following symlinks on the target.
    existing: Path | None = None
    for candidate in (directory, *directory.parents):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if candidate == directory and stat.S_ISLNK(info.st_mode):
            raise PersistError(f"Refusing symlinked Polkit target directory: {directory}")
        if not stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            raise PersistError(f"Expected a directory for Polkit target: {candidate}")
        if existing is None:
            existing = candidate
    if check_root_trust and existing is not None:
        try:
            resolved = existing.resolve()
        except (OSError, RuntimeError) as exc:
            raise PersistError(f"Cannot resolve Polkit target directory: {existing}") from exc
        _trusted_paths(existing, resolved)


def _check_existing_regular(path: Path, *, check_root_trust: bool) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise PersistError(f"Refusing non-regular file or symlink at {path}")
    if check_root_trust:
        _trusted_paths(path)
    return info


def _matches_existing(path: Path, expected_data: bytes, expected_mode: int, *, check_root_trust: bool) -> bool:
    info = _check_existing_regular(path, check_root_trust=check_root_trust)
    if info is None:
        return False
    if os.name == "posix" and stat.S_IMODE(info.st_mode) != expected_mode:
        return False
    try:
        return path.read_bytes() == expected_data
    except OSError:
        return False


def _write_managed_file(path: Path, data: bytes, *, mode: int) -> None:
    atomic_write(path, data, mode=mode)
    if os.name == "posix":
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise PersistError(f"Managed file is not regular after write: {path}")
            if stat.S_IMODE(info.st_mode) != mode:
                os.fchmod(fd, mode)
        finally:
            os.close(fd)
        sync_directory(path.parent)


def _ensure_directory(directory: Path) -> None:
    missing: list[Path] = []
    cursor = directory
    while not cursor.exists():
        missing.append(cursor)
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        for created in reversed(missing):
            with suppress(OSError):
                os.chmod(created, 0o755)


def install_polkit(
    *,
    confirm: bool = False,
    dry_run: bool = False,
    policy_dir: str = DEFAULT_POLICY_DIR,
    libexec_dir: str | None = None,
    python_path: str | None = None,
    check_root_trust: bool = True,
) -> PolkitInstallResult:
    """Install the root-owned Polkit helper wrappers and Freedesktop policy XML."""
    _check_gate(confirm=confirm, dry_run=dry_run, operation="install_polkit")

    if python_path is None:
        resolved_python = boot_python() if check_root_trust else checked_path(os.path.abspath(sys.executable))
    else:
        if not isinstance(python_path, str):
            raise ValueError(f"Unsupported Python interpreter path: {python_path!r}")
        resolved_python = checked_path(os.path.abspath(python_path))
        if check_root_trust:
            _trusted_paths(Path(resolved_python), Path(resolved_python).resolve())

    policy_root = Path(os.path.abspath(policy_dir))
    live_helper, persist_helper = _resolve_helper_paths(libexec_dir, python_path=resolved_python)
    libexec_root = live_helper.parent
    policy_path = policy_root / POLICY_FILENAME

    _check_target_directory(libexec_root, check_root_trust=check_root_trust)
    _check_target_directory(policy_root, check_root_trust=check_root_trust)

    live_bytes = render_helper_script(resolved_python, "live").encode("utf-8")
    persist_bytes = render_helper_script(resolved_python, "persist").encode("utf-8")
    policy_bytes = render_polkit_policy(str(live_helper), str(persist_helper)).encode("utf-8")

    targets: tuple[tuple[Path, bytes, int], ...] = (
        (live_helper, live_bytes, 0o755),
        (persist_helper, persist_bytes, 0o755),
        (policy_path, policy_bytes, 0o644),
    )
    changed = any(
        not _matches_existing(path, content, mode, check_root_trust=check_root_trust)
        for path, content, mode in targets
    )
    managed_paths = (str(live_helper), str(persist_helper), str(policy_path))

    if dry_run:
        return PolkitInstallResult(
            action="install",
            dry_run=True,
            policy_path=str(policy_path),
            live_helper_path=str(live_helper),
            persist_helper_path=str(persist_helper),
            python_path=resolved_python,
            changed=changed,
            paths=managed_paths,
        )

    system.require_root("install_polkit")
    _check_target_directory(libexec_root, check_root_trust=check_root_trust)
    _check_target_directory(policy_root, check_root_trust=check_root_trust)
    _ensure_directory(libexec_root)
    _ensure_directory(policy_root)

    newly_created: list[Path] = []
    try:
        for path, content, mode in targets:
            existed = _check_existing_regular(path, check_root_trust=check_root_trust) is not None
            _write_managed_file(path, content, mode=mode)
            if not existed:
                newly_created.append(path)
        if check_root_trust:
            _trusted_paths(policy_path, live_helper, persist_helper)
    except BaseException:
        for created in reversed(newly_created):
            with suppress(OSError):
                info = created.lstat()
                if stat.S_ISREG(info.st_mode):
                    created.unlink()
                    sync_directory(created.parent)
        raise

    return PolkitInstallResult(
        action="install",
        dry_run=False,
        policy_path=str(policy_path),
        live_helper_path=str(live_helper),
        persist_helper_path=str(persist_helper),
        python_path=resolved_python,
        changed=changed,
        paths=managed_paths,
    )


def _open_dir_nofollow(directory: Path) -> int | None:
    flags = (
        os.O_RDONLY
        | int(getattr(os, "O_DIRECTORY", 0))
        | int(getattr(os, "O_NOFOLLOW", 0))
    )
    try:
        return os.open(str(directory), flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PersistError(f"Refusing non-directory or symlinked Polkit directory: {directory}") from exc


def _check_existing_directories(directories: tuple[Path, ...], *, check_root_trust: bool) -> None:
    for directory in dict.fromkeys(directories):
        try:
            directory.lstat()
        except FileNotFoundError:
            continue
        _check_target_directory(directory, check_root_trust=check_root_trust)


def uninstall_polkit(
    *,
    confirm: bool = False,
    dry_run: bool = False,
    policy_dir: str = DEFAULT_POLICY_DIR,
    libexec_dir: str | None = None,
    check_root_trust: bool = True,
) -> PolkitInstallResult:
    """Remove only the managed Polkit policy XML and helper wrappers if present."""
    _check_gate(confirm=confirm, dry_run=dry_run, operation="uninstall_polkit")

    policy_root = Path(os.path.abspath(policy_dir))
    policy_path = policy_root / POLICY_FILENAME
    live_helper, persist_helper = _resolve_helper_paths(libexec_dir)
    libexec_root = live_helper.parent

    _check_existing_directories((policy_root, libexec_root), check_root_trust=check_root_trust)

    # Remove policy first so polkitd stops authorizing before helpers disappear.
    ordered = (policy_path, live_helper, persist_helper)
    present: list[Path] = []
    if os.name == "posix":
        for path in ordered:
            dfd = _open_dir_nofollow(path.parent)
            if dfd is None:
                continue
            try:
                try:
                    info = os.lstat(path.name, dir_fd=dfd)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise PersistError(f"Refusing to remove non-regular file or symlink: {path}")
                present.append(path)
            finally:
                os.close(dfd)
    else:
        for path in ordered:
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                raise PersistError(f"Refusing to remove non-regular file or symlink: {path}")
            present.append(path)

    if dry_run:
        return PolkitInstallResult(
            action="uninstall",
            dry_run=True,
            policy_path=str(policy_path),
            live_helper_path=str(live_helper),
            persist_helper_path=str(persist_helper),
            python_path=None,
            changed=bool(present),
            paths=tuple(str(p) for p in present),
        )

    system.require_root("uninstall_polkit")
    _check_existing_directories((policy_root, libexec_root), check_root_trust=check_root_trust)
    removed: list[str] = []
    if os.name == "posix":
        for path in ordered:
            dfd = _open_dir_nofollow(path.parent)
            if dfd is None:
                continue
            try:
                try:
                    info = os.lstat(path.name, dir_fd=dfd)
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise PersistError(f"Refusing to remove non-regular file or symlink: {path}")
                try:
                    os.unlink(path.name, dir_fd=dfd)
                except FileNotFoundError:
                    continue
                os.fsync(dfd)
                removed.append(str(path))
            finally:
                os.close(dfd)
    else:
        for path in ordered:
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                raise PersistError(f"Refusing to remove non-regular file or symlink: {path}")
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            sync_directory(path.parent)
            removed.append(str(path))

    return PolkitInstallResult(
        action="uninstall",
        dry_run=False,
        policy_path=str(policy_path),
        live_helper_path=str(live_helper),
        persist_helper_path=str(persist_helper),
        python_path=None,
        changed=bool(removed),
        paths=tuple(removed),
    )


def _validate_timeout(timeout: float) -> float:
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Polkit helper timeout must be a positive finite number.")
    return float(timeout)


def _encode_request(op: str, payload: dict[str, Any]) -> bytes:
    if not isinstance(payload, dict):
        raise ValueError("Polkit helper payload must be a JSON object.")
    body = json.dumps({"op": op, "payload": payload}, separators=(",", ":"), allow_nan=False) + "\n"
    encoded = body.encode("utf-8")
    if len(encoded) > MAX_HELPER_REQUEST_BYTES:
        raise ValueError(f"Polkit helper request exceeds the {MAX_HELPER_REQUEST_BYTES}-byte limit.")
    return encoded


def _sanitize_stderr(raw: bytes | str | None, *, max_chars: int = _MAX_STDERR_SNIPPET) -> str:
    if raw is None:
        return ""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    cleaned = _SECRET_STDERR_RE.sub(r"\1\2[redacted]", cleaned)
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def _auth_failed_error(
    helper: str,
    stderr_detail: str,
    *,
    after_pending: bool = False,
) -> PolkitHelperError:
    helper_ok = True
    helper_reason = "ok"
    if helper:
        helper_ok, helper_reason = _check_helper_file(Path(helper))
    if after_pending:
        base = (
            "Polkit helper exited with status 127 after the live trial started. "
            "The display may have changed; check override-status before retrying."
        )
        code = "polkit_helper_failed"
    else:
        base = _AUTH_FAILED_HINT
        if not helper_ok:
            base = f"{base} Helper check: {describe_polkit_reason(helper_reason)}"
        code = "polkit_auth_failed"
    message = f"{base} Details: {stderr_detail}" if stderr_detail else base
    payload_err: dict[str, Any] = {"exit_code": 127}
    if stderr_detail:
        payload_err["stderr"] = stderr_detail
    return PolkitHelperError(message, status_code=500, code=code, payload=payload_err)


def _resolve_pkexec(pkexec_path: str | None) -> str:
    resolved = pkexec_path if pkexec_path is not None else shutil.which("pkexec")
    if not resolved:
        raise PolkitHelperError(
            "pkexec is not available on this host. "
            "Install the pkexec package, or run the command with sudo in a terminal.",
            status_code=503,
            code="polkit_unavailable",
            payload={"launched": False},
        )
    return resolved


def _parse_response_line(line: str) -> dict[str, Any]:
    try:
        parsed = json.loads(line)
    except ValueError as exc:
        raise PolkitHelperError(
            "Polkit helper returned malformed JSON.",
            status_code=502,
            code="polkit_protocol_error",
        ) from exc
    if not isinstance(parsed, dict) or not all(isinstance(key, str) for key in parsed):
        raise PolkitHelperError(
            "Polkit helper returned a non-object response.",
            status_code=502,
            code="polkit_protocol_error",
        )
    return parsed


def _raise_for_helper_error(response: dict[str, Any]) -> None:
    message = str(response.get("error") or "The privileged helper reported an error.")
    raw_status = response.get("status_code", 500)
    status_code = raw_status if type(raw_status) is int and 400 <= raw_status <= 599 else 500
    code = str(response.get("code") or "polkit_helper_error")
    data = response.get("data")
    extra: dict[str, Any] = dict(data) if isinstance(data, dict) else {}
    raise PolkitHelperError(message, status_code=status_code, code=code, payload=extra)


def _invoke_oneshot_helper(
    op: str,
    payload: dict[str, Any],
    *,
    allowed_ops: frozenset[str],
    default_helper_name: str,
    timeout: float,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    if op not in allowed_ops:
        raise ValueError(f"Unsupported Polkit helper operation: {op!r}")
    limit = _validate_timeout(timeout)
    encoded = _encode_request(op, payload)
    pkexec = _resolve_pkexec(pkexec_path)
    helper = helper_path if helper_path is not None else str(default_libexec_dir() / default_helper_name)

    try:
        proc = subprocess.Popen(
            [pkexec, helper],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise PolkitHelperError(
            "Could not launch the privileged Polkit helper. "
            "Verify pkexec and Polkit helpers (sudo edid-wizard install-polkit --dry-run), "
            "or run the command with sudo in a terminal.",
            status_code=503,
            code="polkit_unavailable",
            payload={"launched": False},
        ) from exc

    stderr_raw: bytes | str | None = None
    try:
        stdout_raw: bytes | str
        stdout_raw, stderr_raw = proc.communicate(encoded, timeout=limit)
    except subprocess.TimeoutExpired as exc:
        kill_denied = False
        try:
            proc.kill()
        except PermissionError:
            kill_denied = True
        except OSError:
            pass
        with suppress(subprocess.TimeoutExpired, OSError):
            proc.wait(timeout=5.0)
        message = (
            "The privileged request timed out before finishing. "
            "Check the current display or installation status (override-status / persist-status) before retrying."
        )
        if kill_denied:
            message += (
                " The OS authentication prompt may still be open; cancel or dismiss it before retrying "
                "so a late password entry cannot run a stale request."
            )
        raise PolkitHelperError(
            message,
            status_code=504,
            code="polkit_timeout",
            payload={"auth_prompt_may_be_open": True} if kill_denied else {},
        ) from exc
    except OSError as exc:
        with suppress(OSError):
            proc.kill()
        with suppress(subprocess.TimeoutExpired, OSError):
            proc.wait(timeout=5.0)
        raise PolkitHelperError(
            "Could not communicate with the privileged Polkit helper. "
            "Check the current display or installation status (override-status / persist-status) before retrying.",
            status_code=503,
            code="polkit_unavailable",
        ) from exc
    finally:
        for pipe in (proc.stdin, proc.stdout, getattr(proc, "stderr", None)):
            if pipe is not None and not pipe.closed:
                with suppress(OSError):
                    pipe.close()

    returncode = proc.returncode
    if returncode in PKEXEC_CANCELLED_EXIT_CODES:
        raise PolkitCancelledError(_CANCELLED_MESSAGE)

    stderr_detail = _sanitize_stderr(stderr_raw)
    stdout_text = stdout_raw.decode("utf-8", errors="replace") if isinstance(stdout_raw, bytes) else str(stdout_raw)
    lines = [line.strip() for line in stdout_text.splitlines() if line.strip()]
    if not lines:
        if returncode == 127:
            raise _auth_failed_error(helper, stderr_detail)
        if returncode != 0:
            message = (
                f"Polkit helper exited with status {returncode}. "
                "Check Polkit setup (sudo edid-wizard install-polkit --dry-run) and "
                "inspect the current state (override-status / persist-status) before retrying."
            )
            payload_err: dict[str, Any] = {"exit_code": returncode}
            if stderr_detail:
                message = f"{message} Details: {stderr_detail}"
                payload_err["stderr"] = stderr_detail
            raise PolkitHelperError(
                message,
                status_code=500,
                code="polkit_helper_failed",
                payload=payload_err,
            )
        raise PolkitHelperError(
            "Polkit helper exited without returning a response.",
            status_code=502,
            code="polkit_protocol_error",
        )

    response = _parse_response_line(lines[-1])
    if response.get("ok") is False:
        _raise_for_helper_error(response)
    if response.get("ok") is not True:
        raise PolkitHelperError(
            "Polkit helper returned an unexpected status.",
            status_code=502,
            code="polkit_protocol_error",
        )
    if returncode == 127:
        raise _auth_failed_error(helper, stderr_detail)
    if returncode != 0:
        message = (
            f"Polkit helper exited with status {returncode}. "
            "Check Polkit setup (sudo edid-wizard install-polkit --dry-run) and "
            "inspect the current state (override-status / persist-status) before retrying."
        )
        payload_err = {"exit_code": returncode}
        if stderr_detail:
            message = f"{message} Details: {stderr_detail}"
            payload_err["stderr"] = stderr_detail
        raise PolkitHelperError(
            message,
            status_code=500,
            code="polkit_helper_failed",
            payload=payload_err,
        )
    data = response.get("data")
    if not isinstance(data, dict):
        raise PolkitHelperError(
            "Polkit helper response is missing its data payload.",
            status_code=502,
            code="polkit_protocol_error",
        )
    return data


def invoke_persist_helper(
    op: str,
    payload: dict[str, Any],
    *,
    timeout: float = 180.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Invoke the persistent-installation Polkit helper for a single allowlisted operation."""
    return _invoke_oneshot_helper(
        op,
        payload,
        allowed_ops=PERSIST_OPERATIONS,
        default_helper_name=PERSIST_HELPER_NAME,
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_live_recovery_helper(
    op: str,
    payload: dict[str, Any],
    *,
    timeout: float = 90.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Invoke the live Polkit helper for recovery, preflight, or protected inspection."""
    return _invoke_oneshot_helper(
        op,
        payload,
        allowed_ops=_LIVE_RECOVERY_OPERATIONS,
        default_helper_name=LIVE_HELPER_NAME,
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_signal_helper(
    connector: str,
    *,
    timeout: float = 15.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Read debugfs-enriched live signal telemetry via the live Polkit helper."""
    validate_connector(connector)
    return invoke_live_recovery_helper(
        "signal_read",
        {"connector": connector},
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_persist_status_helper(
    connector: str,
    *,
    loaded_hex: str | None = None,
    include_pre_install: bool = False,
    timeout: float = 30.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Inspect verified persistence status (and optional pre-install EDID) via the live Polkit helper."""
    validate_connector(connector)
    if not isinstance(include_pre_install, bool):
        raise ValueError("include_pre_install must be a boolean.")
    if loaded_hex is not None and not isinstance(loaded_hex, str):
        raise ValueError("loaded_hex must be a hex string when provided.")
    payload: dict[str, Any] = {"connector": connector, "include_pre_install": include_pre_install}
    if loaded_hex is not None:
        payload["loaded_hex"] = loaded_hex
    return invoke_live_recovery_helper(
        "persist_status",
        payload,
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_list_installations_helper(
    *,
    timeout: float = 30.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """List managed or interrupted installation connectors via the live Polkit helper."""
    return invoke_live_recovery_helper(
        "list_installations",
        {},
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_installation_original_helper(
    connector: str,
    installation_id: str,
    sha256: str,
    *,
    timeout: float = 30.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Read a verified pre-install backup EDID via the live Polkit helper."""
    validate_connector(connector)
    if not isinstance(installation_id, str) or not _HEX_32_RE.match(installation_id):
        raise ValueError("Expected a valid installation_id.")
    if not isinstance(sha256, str) or not _HEX_64_RE.match(sha256):
        raise ValueError("Expected a valid sha256 digest.")
    return invoke_live_recovery_helper(
        "installation_original",
        {"connector": connector, "installation_id": installation_id, "sha256": sha256},
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_override_status_helper(
    connector: str,
    *,
    sha256: str | None = None,
    timeout: float = 30.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Inspect temporary override status (and optional verified bytes) via the live Polkit helper."""
    validate_connector(connector)
    payload: dict[str, Any] = {"connector": connector}
    if sha256 is not None:
        if not isinstance(sha256, str) or not _HEX_64_RE.match(sha256):
            raise ValueError("Expected a valid sha256 digest.")
        payload["sha256"] = sha256
    return invoke_live_recovery_helper(
        "override_status",
        payload,
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_validate_delivery_helper(
    connector: str,
    active_hex: str,
    candidate_hex: str,
    *,
    allow_experimental: bool = False,
    timeout: float = 30.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Validate a persistence candidate against protected backup state via the live Polkit helper."""
    validate_connector(connector)
    if not isinstance(active_hex, str) or not isinstance(candidate_hex, str):
        raise ValueError("active_hex and candidate_hex must be hex strings.")
    payload: dict[str, Any] = {
        "connector": connector, "active_hex": active_hex, "candidate_hex": candidate_hex,
    }
    if allow_experimental:
        payload["allow_experimental"] = True
    return invoke_live_recovery_helper(
        "validate_delivery",
        payload,
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_preflight_removal_helper(
    removals: list[dict[str, str]],
    *,
    timeout: float = 30.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Preflight a group removal via the live Polkit helper."""
    if not isinstance(removals, list):
        raise ValueError("removals must be a list of connector and installation_id mappings.")
    return invoke_live_recovery_helper(
        "preflight_removal",
        {"removals": removals},
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_preflight_reset_all_helper(
    *,
    timeout: float = 30.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Review all saved installations for removal via the live Polkit helper."""
    return invoke_live_recovery_helper(
        "preflight_reset_all",
        {},
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


def invoke_reset_all_helper(
    review_sha256: str,
    *,
    timeout: float = 180.0,
    helper_path: str | None = None,
    pkexec_path: str | None = None,
) -> dict[str, Any]:
    """Remove all reviewed installations via the persist Polkit helper."""
    if not isinstance(review_sha256, str) or not _HEX_64_RE.match(review_sha256):
        raise ValueError("Expected a valid 64-character lowercase hex review_sha256 digest.")
    return invoke_persist_helper(
        "reset_all",
        {"review_sha256": review_sha256, "confirm": True},
        timeout=timeout,
        helper_path=helper_path,
        pkexec_path=pkexec_path,
    )


class _SessionWakeupAbort(Exception):
    """Internal control-flow signal raised when begin_decide() or close() preempts _pump_line()."""


class PolkitLiveTrialSession:
    """Interactive pkexec session keeping a single root helper alive across a timed display trial."""

    def __init__(
        self,
        *,
        helper_path: str | None = None,
        pkexec_path: str | None = None,
        start_timeout: float = 120.0,
        decide_timeout: float = 60.0,
        close_timeout: float = 15.0,
        on_helper_exit: Callable[[], None] | None = None,
    ) -> None:
        self._helper_path = helper_path
        self._pkexec_path = pkexec_path
        self._start_timeout = _validate_timeout(start_timeout)
        self._decide_timeout = _validate_timeout(decide_timeout)
        self._close_timeout = _validate_timeout(close_timeout)
        self._on_helper_exit = on_helper_exit
        self._proc: subprocess.Popen[bytes] | None = None
        self._stdout_buf = bytearray()
        self._write_buf = bytearray()
        self._unread_lines: list[str] = []
        self._pending = False
        self._refresh_disabled = False
        self._deciding = False
        self._closing = False
        self._helper_exited = False
        self._started = False
        self._refresh_req_seq = 0
        self._auth_prompt_may_be_open = False
        self._helper_path_resolved: str | None = None
        self._io_lock = threading.RLock()
        self._wakeup_lock = threading.Lock()
        self._wakeup_r: int | None = None
        self._wakeup_w: int | None = None

    @property
    def refresh_supported(self) -> bool:
        """Return True while live signal refreshes remain permitted on this session."""
        return (
            self._pending
            and not self._deciding
            and not self._refresh_disabled
            and not self._helper_exited
            and not self._closing
        )

    @property
    def helper_exited(self) -> bool:
        """Return True once EOF or an early terminal event from the helper was observed."""
        return self._helper_exited

    def set_exit_callback(self, callback: Callable[[], None] | None) -> None:
        """Register or clear a callback invoked once if the helper exits early during polling."""
        self._on_helper_exit = callback

    def _fire_exit_callback(self) -> None:
        callback = self._on_helper_exit
        if callback is not None:
            with suppress(Exception):
                callback()

    def _ensure_wakeup_pipe_locked(self) -> int | None:
        if os.name != "posix" or self._closing:
            return None
        with self._wakeup_lock:
            if self._wakeup_r is not None:
                return self._wakeup_r
            try:
                r_fd, w_fd = os.pipe()
            except OSError:
                return None
            try:
                os.set_blocking(r_fd, False)
                os.set_blocking(w_fd, False)
            except OSError:
                with suppress(OSError):
                    os.close(r_fd)
                with suppress(OSError):
                    os.close(w_fd)
                return None
            self._wakeup_r = r_fd
            self._wakeup_w = w_fd
            return r_fd

    def _signal_wakeup(self) -> None:
        with self._wakeup_lock:
            w_fd = self._wakeup_w
            if w_fd is not None:
                with suppress(OSError):
                    os.write(w_fd, b"\x01")

    def _drain_wakeup_locked(self) -> None:
        with self._wakeup_lock:
            r_fd = self._wakeup_r
        if r_fd is None:
            return
        while True:
            try:
                chunk = os.read(r_fd, 64)
            except InterruptedError:
                continue
            except OSError:
                break
            if not chunk:
                break

    def _close_wakeup_pipes_locked(self) -> None:
        with self._wakeup_lock:
            r_fd, w_fd = self._wakeup_r, self._wakeup_w
            self._wakeup_r = None
            self._wakeup_w = None
            if r_fd is not None:
                with suppress(OSError):
                    os.close(r_fd)
            if w_fd is not None:
                with suppress(OSError):
                    os.close(w_fd)

    def begin_decide(self) -> None:
        """Disable live refreshes and preempt any blocked poll before acquiring _io_lock."""
        self._deciding = True
        self._refresh_disabled = True
        self._signal_wakeup()

    def __enter__(self) -> PolkitLiveTrialSession:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _fd_or_none(self, stream: Any) -> int | None:
        if stream is None or os.name != "posix":
            return None
        try:
            fd = stream.fileno()
        except (AttributeError, io.UnsupportedOperation, OSError, ValueError):
            return None
        return fd if isinstance(fd, int) else None

    def _rollback_unsent_command_locked(self, prior_len: int, bytes_written: int) -> None:
        if bytes_written <= prior_len:
            keep_len = prior_len - bytes_written
            del self._write_buf[keep_len:]

    def _pump_line(
        self,
        write_buf: bytearray,
        *,
        deadline: float,
        close_stdin_after_write: bool,
        timeout_message: str,
        abort_on_deciding: bool = False,
        written_ref: list[int] | None = None,
    ) -> str | None:
        if self._closing or (abort_on_deciding and self._deciding):
            raise _SessionWakeupAbort()
        if self._unread_lines:
            return self._unread_lines.pop(0)
        proc = self._proc
        if proc is None or proc.stdout is None:
            return None
        stdout_stream = proc.stdout
        stdin_stream = proc.stdin
        stdout_fd = self._fd_or_none(stdout_stream)
        stdin_fd = self._fd_or_none(stdin_stream)

        if stdout_fd is None:
            if write_buf and stdin_stream is not None and not stdin_stream.closed:
                payload = bytes(write_buf)
                with suppress(BrokenPipeError, OSError):
                    stdin_stream.write(payload)
                    stdin_stream.flush()
                    if written_ref is not None:
                        written_ref[0] += len(payload)
                write_buf.clear()
                if close_stdin_after_write:
                    with suppress(OSError):
                        stdin_stream.close()
            raw_line: bytes | str = stdout_stream.readline(MAX_HELPER_REQUEST_BYTES + 1)
            if self._closing or (abort_on_deciding and self._deciding):
                if raw_line:
                    text = (
                        raw_line.decode("utf-8", errors="replace").strip()
                        if isinstance(raw_line, bytes)
                        else raw_line.strip()
                    )
                    if text:
                        self._unread_lines.append(text)
                raise _SessionWakeupAbort()
            if not raw_line:
                return None
            if isinstance(raw_line, bytes):
                if len(raw_line) > MAX_HELPER_REQUEST_BYTES:
                    raise PolkitHelperError(
                        "Polkit helper response line exceeded size limit.",
                        status_code=502,
                        code="polkit_protocol_error",
                    )
                return raw_line.decode("utf-8", errors="replace").strip()
            if len(raw_line.encode("utf-8")) > MAX_HELPER_REQUEST_BYTES:
                raise PolkitHelperError(
                    "Polkit helper response line exceeded size limit.",
                    status_code=502,
                    code="polkit_protocol_error",
                )
            return raw_line.strip()

        wakeup_fd = self._ensure_wakeup_pipe_locked()
        orig_stdin_fd = stdin_fd
        stdin_was_blocking = False
        if stdin_fd is not None and write_buf:
            with suppress(OSError):
                stdin_was_blocking = os.get_blocking(stdin_fd)
                if stdin_was_blocking:
                    os.set_blocking(stdin_fd, False)
        try:
            while True:
                if self._closing or (abort_on_deciding and self._deciding):
                    raise _SessionWakeupAbort()
                newline_idx = self._stdout_buf.find(b"\n")
                if newline_idx != -1:
                    line_bytes = bytes(self._stdout_buf[:newline_idx])
                    del self._stdout_buf[: newline_idx + 1]
                    return line_bytes.decode("utf-8", errors="replace").strip()
                if len(self._stdout_buf) > MAX_HELPER_REQUEST_BYTES:
                    raise PolkitHelperError(
                        "Polkit helper response line exceeded size limit.",
                        status_code=502,
                        code="polkit_protocol_error",
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PolkitHelperError(timeout_message, status_code=504, code="polkit_timeout")
                r_watch = [stdout_fd, wakeup_fd] if wakeup_fd is not None else [stdout_fd]
                wlist = [stdin_fd] if (stdin_fd is not None and write_buf) else []
                try:
                    rlist, ready_w, _ = select.select(r_watch, wlist, [], remaining)
                except InterruptedError:
                    continue
                except (OSError, ValueError) as exc:
                    if self._closing or (abort_on_deciding and self._deciding):
                        raise _SessionWakeupAbort() from None
                    raise PolkitHelperError(
                        "Lost communication with the live Polkit helper.",
                        status_code=502,
                        code="polkit_protocol_error",
                    ) from exc
                if not rlist and not ready_w:
                    raise PolkitHelperError(timeout_message, status_code=504, code="polkit_timeout")
                if wakeup_fd is not None and wakeup_fd in rlist:
                    self._drain_wakeup_locked()
                    if self._closing or (abort_on_deciding and self._deciding):
                        raise _SessionWakeupAbort()
                if ready_w and stdin_fd is not None and write_buf:
                    try:
                        written = os.write(stdin_fd, write_buf)
                    except (BlockingIOError, InterruptedError):
                        written = 0
                    except OSError:
                        write_buf.clear()
                        stdin_fd = None
                        written = 0
                    if written > 0:
                        del write_buf[:written]
                        if written_ref is not None:
                            written_ref[0] += written
                    if not write_buf and close_stdin_after_write:
                        if stdin_stream is not None and not stdin_stream.closed:
                            with suppress(OSError):
                                stdin_stream.close()
                        stdin_fd = None
                if stdout_fd in rlist:
                    try:
                        chunk = os.read(stdout_fd, 4096)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError as exc:
                        raise PolkitHelperError(
                            "Lost communication with the live Polkit helper.",
                            status_code=502,
                            code="polkit_protocol_error",
                        ) from exc
                    if not chunk:
                        write_buf.clear()
                        if self._stdout_buf:
                            tail = bytes(self._stdout_buf)
                            self._stdout_buf.clear()
                            return tail.decode("utf-8", errors="replace").strip()
                        return None
                    self._stdout_buf.extend(chunk)
        finally:
            if (
                stdin_was_blocking
                and orig_stdin_fd is not None
                and stdin_stream is not None
                and not stdin_stream.closed
            ):
                with suppress(OSError):
                    os.set_blocking(orig_stdin_fd, True)

    def _close_locked(self) -> tuple[subprocess.Popen[bytes] | None, bool]:
        proc = self._proc
        self._proc = None
        was_pending = self._pending
        self._pending = False
        self._closing = True
        self._refresh_disabled = True
        self._deciding = True
        self._stdout_buf.clear()
        self._write_buf.clear()
        self._unread_lines.clear()
        self._close_wakeup_pipes_locked()
        if proc is not None:
            # Close stdout/stderr before waiting so a full signal pipe cannot deadlock pkexec.
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None and not pipe.closed:
                    with suppress(OSError):
                        pipe.close()
        return proc, was_pending

    def _reap_proc(self, proc: subprocess.Popen[bytes] | None, *, was_pending: bool) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                wait_limit = self._close_timeout if was_pending else min(5.0, self._close_timeout)
                try:
                    proc.wait(timeout=wait_limit)
                except subprocess.TimeoutExpired:
                    kill_denied = False
                    try:
                        proc.terminate()
                    except PermissionError:
                        kill_denied = True
                    except OSError:
                        pass
                    if not kill_denied:
                        try:
                            proc.wait(timeout=5.0)
                        except subprocess.TimeoutExpired:
                            try:
                                proc.kill()
                            except PermissionError:
                                kill_denied = True
                            except OSError:
                                pass
                            if not kill_denied:
                                with suppress(subprocess.TimeoutExpired, OSError):
                                    proc.wait(timeout=5.0)
                    if kill_denied:
                        self._auth_prompt_may_be_open = True
        finally:
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None and not pipe.closed:
                    with suppress(OSError):
                        pipe.close()

    def _wait_and_check_exit(
        self,
        proc: subprocess.Popen[bytes] | None,
        *,
        was_pending: bool,
        expect_zero: bool,
        after_pending: bool = False,
    ) -> int | None:
        if proc is None:
            return None
        try:
            returncode = proc.wait(timeout=min(5.0, self._close_timeout))
        except subprocess.TimeoutExpired:
            self._reap_proc(proc, was_pending=was_pending)
            raise PolkitHelperError(
                "Live Polkit helper did not exit cleanly.",
                status_code=504,
                code="polkit_timeout",
            ) from None
        if returncode in PKEXEC_CANCELLED_EXIT_CODES:
            if after_pending:
                raise PolkitHelperError(
                    f"Live Polkit helper exited with status {returncode} after the trial started. "
                    "Check override-status before retrying.",
                    status_code=500,
                    code="polkit_helper_failed",
                    payload={"exit_code": returncode},
                )
            raise PolkitCancelledError(_CANCELLED_MESSAGE)
        if expect_zero and returncode == 127:
            raise _auth_failed_error(self._helper_path_resolved or "", "", after_pending=after_pending)
        if expect_zero and returncode != 0:
            raise PolkitHelperError(
                f"Live Polkit helper exited with status {returncode}. "
                "Check override-status before retrying.",
                status_code=500,
                code="polkit_helper_failed",
                payload={"exit_code": returncode},
            )
        return returncode

    def start(
        self,
        edits: list[dict[str, Any]],
        timeout_seconds: int,
        *,
        session_uid: int | None = None,
        session_env: dict[str, str] | None = None,
        allow_experimental: bool = False,
    ) -> dict[str, Any]:
        """Start a live trial in the root helper and wait until the display change is pending."""
        if self._started:
            raise PolkitHelperError(
                "This Polkit live trial session has already been started.",
                status_code=409,
                code="session_already_started",
            )
        if not isinstance(edits, list) or not edits:
            raise ValueError("At least one display edit is required to start a trial.")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 120:
            raise ValueError("timeout_seconds must be an integer from 1 through 120.")

        payload: dict[str, Any] = {"edits": edits, "timeout_seconds": timeout_seconds}
        if allow_experimental:
            payload["allow_experimental"] = True
        if session_uid is not None:
            if type(session_uid) is not int or session_uid <= 0:
                raise ValueError("session_uid must be a positive integer.")
            payload["session_uid"] = session_uid
        if session_env is not None:
            if not isinstance(session_env, dict) or not all(
                isinstance(key, str) and isinstance(value, str) and "\x00" not in value
                for key, value in session_env.items()
            ):
                raise ValueError("session_env must map strings to NUL-free strings.")
            payload["session_env"] = dict(session_env)

        op = "write_trial" if len(edits) == 1 else "write_group_trial"
        encoded = _encode_request(op, payload)
        pkexec = _resolve_pkexec(self._pkexec_path)
        helper = self._helper_path if self._helper_path is not None else str(default_libexec_dir() / LIVE_HELPER_NAME)

        eof_proc: subprocess.Popen[bytes] | None = None
        error_event: dict[str, Any] | None = None
        finished_early_proc: subprocess.Popen[bytes] | None = None
        proc_to_reap: subprocess.Popen[bytes] | None = None
        was_pending = False

        try:
            with self._io_lock:
                if self._started:
                    raise PolkitHelperError(
                        "This Polkit live trial session has already been started.",
                        status_code=409,
                        code="session_already_started",
                    )
                if self._closing:
                    raise PolkitHelperError(
                        "Polkit live trial session was closed before entering confirmation state.",
                        status_code=502,
                        code="polkit_protocol_error",
                    )
                self._helper_path_resolved = helper
                self._started = True
                try:
                    self._proc = subprocess.Popen(
                        [pkexec, helper],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        bufsize=0,
                    )
                except OSError as exc:
                    self._proc = None
                    raise PolkitHelperError(
                        "Could not launch the live Polkit helper. "
                        "Verify pkexec and Polkit helpers (sudo edid-wizard install-polkit --dry-run), "
                        "or run the command with sudo in a terminal.",
                        status_code=503,
                        code="polkit_unavailable",
                        payload={"launched": False},
                    ) from exc

                self._ensure_wakeup_pipe_locked()
                write_buf = bytearray(encoded)
                deadline = time.monotonic() + self._start_timeout
                try:
                    while True:
                        line = self._pump_line(
                            write_buf,
                            deadline=deadline,
                            close_stdin_after_write=False,
                            timeout_message=(
                                "Timed out waiting for authentication or for the live trial to apply. "
                                "Cancel any open authentication prompt and check override-status before retrying."
                            ),
                            abort_on_deciding=False,
                        )
                        if line is None:
                            eof_proc, _ = self._close_locked()
                            break
                        if not line:
                            continue
                        event = _parse_response_line(line)
                        if event.get("ok") is False:
                            proc_to_reap, was_pending = self._close_locked()
                            error_event = event
                            break
                        if event.get("ok") is True and event.get("event") == "pending":
                            data = event.get("data")
                            if not isinstance(data, dict):
                                raise PolkitHelperError(
                                    "Live Polkit helper pending event is missing data.",
                                    status_code=502,
                                    code="polkit_protocol_error",
                                )
                            if self._proc is None or self._closing:
                                raise PolkitHelperError(
                                    "Polkit live trial session was closed before entering confirmation state.",
                                    status_code=502,
                                    code="polkit_protocol_error",
                                )
                            self._pending = True
                            return data
                        if event.get("event") == "finished":
                            finished_early_proc, _ = self._close_locked()
                            break
                except _SessionWakeupAbort:
                    proc_to_reap, was_pending = self._close_locked()
                    raise PolkitHelperError(
                        "Polkit live trial session was closed before entering confirmation state.",
                        status_code=502,
                        code="polkit_protocol_error",
                    ) from None
                except BaseException:
                    proc_to_reap, was_pending = self._close_locked()
                    raise
        except PolkitHelperError as exc:
            self._reap_proc(proc_to_reap, was_pending=was_pending)
            if exc.code == "polkit_timeout" and self._auth_prompt_may_be_open:
                raise PolkitHelperError(
                    str(exc),
                    status_code=exc.status_code,
                    code=exc.code,
                    payload={**exc.payload, "auth_prompt_may_be_open": True},
                ) from exc
            raise
        except BaseException:
            self._reap_proc(proc_to_reap, was_pending=was_pending)
            raise

        if error_event is not None:
            self._reap_proc(proc_to_reap, was_pending=was_pending)
            _raise_for_helper_error(error_event)
        if finished_early_proc is not None:
            self._wait_and_check_exit(finished_early_proc, was_pending=False, expect_zero=False)
            raise PolkitHelperError(
                "Live Polkit helper finished before entering confirmation state.",
                status_code=502,
                code="polkit_protocol_error",
            )
        returncode = self._wait_and_check_exit(eof_proc, was_pending=False, expect_zero=False)
        if returncode == 127:
            raise _auth_failed_error(helper, "")
        raise PolkitHelperError(
            f"Live Polkit helper exited before entering trial state (exit {returncode}). "
            "Check Polkit setup (sudo edid-wizard install-polkit --dry-run) and "
            "override-status before retrying.",
            status_code=500,
            code="polkit_helper_failed",
            payload={"exit_code": returncode},
        )

    def refresh_signals(self, *, timeout: float = 5.0) -> dict[str, Any]:
        """Request fresh live signal telemetry from the pending helper without extending the deadline."""
        if self._deciding or self._refresh_disabled or self._helper_exited or self._closing:
            return {}
        limit = min(_validate_timeout(timeout), 15.0)
        if not self._io_lock.acquire(blocking=False):
            return {}
        notify_exit = False
        try:
            if (
                self._proc is None
                or not self._pending
                or self._deciding
                or self._refresh_disabled
                or self._helper_exited
                or self._closing
                or self._unread_lines
            ):
                return {}
            self._refresh_req_seq += 1
            req_id = self._refresh_req_seq
            command_bytes = (
                json.dumps({"command": "refresh_signal", "req_id": req_id}, separators=(",", ":")) + "\n"
            ).encode("utf-8")
            prior_len = len(self._write_buf)
            self._write_buf.extend(command_bytes)
            written_ref = [0]
            deadline = time.monotonic() + limit
            while True:
                try:
                    line = self._pump_line(
                        self._write_buf,
                        deadline=deadline,
                        close_stdin_after_write=False,
                        timeout_message="Timed out waiting for refreshed live signal telemetry.",
                        abort_on_deciding=True,
                        written_ref=written_ref,
                    )
                except _SessionWakeupAbort:
                    self._rollback_unsent_command_locked(prior_len, written_ref[0])
                    return {}
                except PolkitHelperError as exc:
                    self._rollback_unsent_command_locked(prior_len, written_ref[0])
                    if exc.code != "polkit_timeout":
                        self._refresh_disabled = True
                        if exc.code == "polkit_protocol_error" and not self._helper_exited:
                            self._helper_exited = True
                            notify_exit = True
                    return {}
                except (OSError, ValueError):
                    self._rollback_unsent_command_locked(prior_len, written_ref[0])
                    self._refresh_disabled = True
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return {}
                if line is None:
                    self._refresh_disabled = True
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return {}
                if not line:
                    continue
                try:
                    event = _parse_response_line(line)
                except PolkitHelperError:
                    self._refresh_disabled = True
                    self._unread_lines.append(line)
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return {}
                event_name = event.get("event")
                if event_name == "mode_switch_recorded":
                    continue
                if event_name == "finished" or event.get("ok") is False:
                    self._refresh_disabled = True
                    self._unread_lines.append(line)
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return {}
                if event.get("ok") is True and event_name == "signal":
                    data = event.get("data")
                    if not isinstance(data, dict):
                        return {}
                    resp_req_id = data.get("req_id")
                    if resp_req_id is not None and resp_req_id != req_id:
                        continue
                    signals = data.get("signals")
                    return signals if isinstance(signals, dict) else {}
        finally:
            self._io_lock.release()
            if notify_exit:
                self._fire_exit_callback()

    def record_mode_switch(
        self,
        connector: str,
        mode_switch: Mapping[str, Any],
        *,
        timeout: float = 1.5,
    ) -> bool:
        """Persist validated mode-switch rollback metadata in the pending helper and watchdog."""
        limit = min(_validate_timeout(timeout), 15.0)
        if not isinstance(connector, str) or not isinstance(mode_switch, Mapping):
            raise ValueError("record_mode_switch requires a connector string and mode_switch mapping.")
        envelope = validate_record_mode_switch_command({
            "command": "record_mode_switch",
            "connector": connector,
            "mode_switch": dict(mode_switch),
        })
        command_bytes = (json.dumps(envelope, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
        if self._deciding or self._helper_exited or self._closing:
            return False
        deadline = time.monotonic() + limit
        if not self._io_lock.acquire(timeout=limit):
            return False
        notify_exit = False
        try:
            if (
                self._proc is None
                or not self._pending
                or self._deciding
                or self._helper_exited
                or self._closing
                or self._unread_lines
                or time.monotonic() >= deadline
            ):
                return False
            prior_len = len(self._write_buf)
            self._write_buf.extend(command_bytes)
            written_ref = [0]
            while True:
                try:
                    line = self._pump_line(
                        self._write_buf,
                        deadline=deadline,
                        close_stdin_after_write=False,
                        timeout_message="Timed out waiting for mode switch registration.",
                        abort_on_deciding=True,
                        written_ref=written_ref,
                    )
                except _SessionWakeupAbort:
                    self._rollback_unsent_command_locked(prior_len, written_ref[0])
                    return False
                except PolkitHelperError as exc:
                    self._rollback_unsent_command_locked(prior_len, written_ref[0])
                    if exc.code != "polkit_timeout":
                        self._refresh_disabled = True
                        if exc.code == "polkit_protocol_error" and not self._helper_exited:
                            self._helper_exited = True
                            notify_exit = True
                    return False
                except (OSError, ValueError):
                    self._rollback_unsent_command_locked(prior_len, written_ref[0])
                    self._refresh_disabled = True
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return False
                if line is None:
                    self._refresh_disabled = True
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return False
                if not line:
                    continue
                try:
                    event = _parse_response_line(line)
                except PolkitHelperError:
                    self._refresh_disabled = True
                    self._unread_lines.append(line)
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return False
                event_name = event.get("event")
                if event_name == "mode_switch_recorded":
                    return event.get("ok") is True
                if event_name == "signal":
                    continue
                if event_name == "finished" or event.get("ok") is False:
                    self._refresh_disabled = True
                    self._unread_lines.append(line)
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return False
        finally:
            self._io_lock.release()
            if notify_exit:
                self._fire_exit_callback()

    def clear_mode_switch(
        self,
        connector: str,
        *,
        timeout: float = 1.0,
    ) -> bool:
        """Clear pre-recorded mode-switch rollback metadata after a clean non-timeout switch failure."""
        limit = min(_validate_timeout(timeout), 15.0)
        if not isinstance(connector, str):
            raise ValueError("clear_mode_switch requires a connector string.")
        validate_connector(connector)
        command_bytes = (
            json.dumps({"command": "clear_mode_switch", "connector": connector}, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        if self._deciding or self._helper_exited or self._closing:
            return False
        deadline = time.monotonic() + limit
        if not self._io_lock.acquire(timeout=limit):
            return False
        notify_exit = False
        try:
            if (
                self._proc is None
                or not self._pending
                or self._deciding
                or self._helper_exited
                or self._closing
                or self._unread_lines
                or time.monotonic() >= deadline
            ):
                return False
            prior_len = len(self._write_buf)
            self._write_buf.extend(command_bytes)
            written_ref = [0]
            while True:
                try:
                    line = self._pump_line(
                        self._write_buf,
                        deadline=deadline,
                        close_stdin_after_write=False,
                        timeout_message="Timed out waiting for mode switch clear.",
                        abort_on_deciding=True,
                        written_ref=written_ref,
                    )
                except _SessionWakeupAbort:
                    self._rollback_unsent_command_locked(prior_len, written_ref[0])
                    return False
                except PolkitHelperError as exc:
                    self._rollback_unsent_command_locked(prior_len, written_ref[0])
                    if exc.code != "polkit_timeout":
                        self._refresh_disabled = True
                        if exc.code == "polkit_protocol_error" and not self._helper_exited:
                            self._helper_exited = True
                            notify_exit = True
                    return False
                except (OSError, ValueError):
                    self._rollback_unsent_command_locked(prior_len, written_ref[0])
                    self._refresh_disabled = True
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return False
                if line is None:
                    self._refresh_disabled = True
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return False
                if not line:
                    continue
                try:
                    event = _parse_response_line(line)
                except PolkitHelperError:
                    self._refresh_disabled = True
                    self._unread_lines.append(line)
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return False
                event_name = event.get("event")
                if event_name == "mode_switch_cleared":
                    return event.get("ok") is True
                if event_name == "signal":
                    continue
                if event_name == "finished" or event.get("ok") is False:
                    self._refresh_disabled = True
                    self._unread_lines.append(line)
                    if not self._helper_exited:
                        self._helper_exited = True
                        notify_exit = True
                    return False
        finally:
            self._io_lock.release()
            if notify_exit:
                self._fire_exit_callback()

    def decide(self, decision: Literal["keep", "undo"]) -> dict[str, Any]:
        """Send 'keep' or 'undo' to the pending helper and wait for final verification."""
        if decision not in ("keep", "undo"):
            raise ValueError(f"Decision must be 'keep' or 'undo', got {decision!r}")
        command_bytes = (json.dumps({"command": decision}, separators=(",", ":")) + "\n").encode("utf-8")
        self.begin_decide()

        finished_data: dict[str, Any] | None = None
        error_event: dict[str, Any] | None = None
        eof_reached = False
        proc_to_reap: subprocess.Popen[bytes] | None = None
        was_pending = False

        try:
            with self._io_lock:
                if self._proc is None or not self._pending:
                    raise PolkitHelperError(
                        "No pending Polkit trial is awaiting a decision.",
                        status_code=409,
                        code="trial_not_pending",
                    )
                if not self._closing:
                    self._drain_wakeup_locked()
                try:
                    self._write_buf.extend(command_bytes)
                    deadline = time.monotonic() + self._decide_timeout
                    while True:
                        line = self._pump_line(
                            self._write_buf,
                            deadline=deadline,
                            close_stdin_after_write=True,
                            timeout_message="Timed out waiting for the live trial decision to complete.",
                            abort_on_deciding=False,
                        )
                        if line is None:
                            eof_reached = True
                            break
                        if not line:
                            continue
                        event = _parse_response_line(line)
                        event_name = event.get("event")
                        if event_name in ("signal", "mode_switch_recorded"):
                            continue
                        if event.get("ok") is False:
                            error_event = event
                            break
                        if event.get("ok") is True and event_name == "finished":
                            data = event.get("data")
                            if not isinstance(data, dict):
                                raise PolkitHelperError(
                                    "Live Polkit helper finished event is missing data.",
                                    status_code=502,
                                    code="polkit_protocol_error",
                                )
                            finished_data = data
                            break
                except _SessionWakeupAbort:
                    raise PolkitHelperError(
                        "Polkit live trial session was closed before the decision completed.",
                        status_code=502,
                        code="polkit_protocol_error",
                    ) from None
                finally:
                    proc_to_reap, was_pending = self._close_locked()
        except BaseException:
            self._reap_proc(proc_to_reap, was_pending=was_pending)
            raise

        if error_event is not None:
            self._reap_proc(proc_to_reap, was_pending=was_pending)
            _raise_for_helper_error(error_event)
        if eof_reached:
            returncode = self._wait_and_check_exit(
                proc_to_reap,
                was_pending=was_pending,
                expect_zero=False,
                after_pending=True,
            )
            raise PolkitHelperError(
                f"Live Polkit helper exited without confirming outcome (exit {returncode}). "
                "Check override-status before retrying.",
                status_code=500,
                code="polkit_helper_failed",
                payload={"exit_code": returncode},
            )
        assert finished_data is not None
        self._wait_and_check_exit(
            proc_to_reap,
            was_pending=was_pending,
            expect_zero=True,
            after_pending=True,
        )
        return finished_data

    def close(self) -> None:
        """Close pipes (triggering rollback if still pending) and reap the subprocess cleanly."""
        self._closing = True
        self._deciding = True
        self._refresh_disabled = True
        self._signal_wakeup()
        with self._io_lock:
            proc, was_pending = self._close_locked()
        self._reap_proc(proc, was_pending=was_pending)
