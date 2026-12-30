"""Kernel lockdown detection.

Linux's kernel_lockdown LSM (enabled by Secure Boot on most distros)
blocks debugfs writes regardless of euid. Symptom: writing to
/sys/kernel/debug/dri/*/HDMI-*/edid_override fails with EPERM even
as root, with no useful error from the kernel itself.

This helper reads /sys/kernel/security/lockdown to identify the
active mode and produces an actionable diagnostic the CLI + web API
can surface when a write fails.
"""

from __future__ import annotations

import os
import re

from ._errors import LockdownActiveError

_LOCKDOWN_PATH = "/sys/kernel/security/lockdown"
_ACTIVE_RE = re.compile(r"(?<!\S)\[(\w+)\](?!\S)")


def detect_lockdown_mode() -> str | None:
    """Return the active mode, None for disabled/absent, or "unknown" on a failed probe.

    Lockdown file format: "none [integrity] confidentiality" — the
    bracketed entry is active. Returns 'integrity', 'confidentiality',
    or None (when 'none' is active or the file doesn't exist).
    """
    try:
        with open(_LOCKDOWN_PATH, encoding="ascii") as fh:
            content = fh.read().strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        return "unknown"
    modes = _ACTIVE_RE.findall(content)
    if len(modes) != 1 or modes[0] not in ("none", "integrity", "confidentiality"):
        return "unknown"
    return None if modes[0] == "none" else modes[0]


def require_debugfs_unlocked(mode: str | None, method: str) -> None:
    """Never recommend a live override on the strength of a failed status read."""
    if mode == "unknown":
        raise LockdownActiveError(
            f"Cannot verify whether kernel lockdown is active for {method}. "
            "Check system security settings, or preview a firmware installation to check boot-time support."
        )
    if mode is not None:
        raise LockdownActiveError(
            f"{method} is blocked because kernel lockdown is active (mode: {mode}). "
            "Preview a firmware installation to check boot-time support."
        )


def probe_debugfs_writable(debugfs_path: str) -> bool:
    """Capability probe: is a debugfs write at `debugfs_path` permitted?

    Used by W9 method selection (`auto_select_method`) to decide whether
    udev/systemd backends can apply via debugfs, or whether the firmware
    backend is required.

    Returns False when lockdown is active — the LSM blocks debugfs writes
    at write-time regardless of POSIX permissions, so the lockdown check
    is the real arbiter of writability. Returns False when the path
    doesn't exist.

    Does NOT call `os.access(W_OK)`: under root that returns True even
    when lockdown will EPERM the actual write, making it misleading.
    """
    if detect_lockdown_mode() is not None:
        return False
    # An inaccessible debugfs directory says nothing about which endpoints exist.
    # Auto selection must not turn a failed check into a firmware recommendation.
    try:
        os.stat(debugfs_path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except PermissionError as exc:
        raise PermissionError(
            "Cannot inspect the debugfs override endpoint. Ask an administrator to check this method."
        ) from exc
    return True


def lockdown_diagnostic_text(persist_cmd_hint: str | None = None) -> str:
    """Return a multi-line diagnostic explaining lockdown + alternatives.

    Caller supplies an already-formatted `persist` command line they can
    suggest; if None, a generic hint is included.
    """
    mode = detect_lockdown_mode()
    if mode is None:
        return ""
    lines = [
        "Cannot verify kernel lockdown." if mode == "unknown" else f"Kernel lockdown is active (mode: '{mode}').",
        "Direct, systemd and udev overrides all require access to debugfs.",
        "Preview a firmware installation to check support in the target kernel and boot image.",
    ]
    if persist_cmd_hint:
        lines.append(f"  {persist_cmd_hint}")
    return "\n".join(lines)


def is_lockdown_permission_error(err: BaseException, path: str | None) -> bool:
    """Heuristic: is this PermissionError attributable to lockdown?

    True when:
    - err is OSError-like with errno == EPERM (1), AND
    - path/err.filename/err message contains '/sys/kernel/debug/', AND
    - the read confirmed an active lockdown mode.

    The message-string fallback covers wrapped OSErrors that don't
    surface a .filename attribute (e.g. constructed by persist
    helpers that re-raise after capturing context).
    """
    import errno as _errno
    err_errno = getattr(err, "errno", None)
    if err_errno != _errno.EPERM:
        return False
    # Check path arg → err.filename → err message string (fallback for
    # wrapped OSErrors that don't surface .filename).
    target = path or getattr(err, "filename", None)
    in_debugfs = str(target).startswith("/sys/kernel/debug/") if target else "/sys/kernel/debug/" in str(err)
    if not in_debugfs:
        return False
    return detect_lockdown_mode() not in (None, "unknown")
