"""Shared command output and failure handling."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from functools import wraps
from pathlib import Path
from typing import Any

from ._errors import ConfirmGateError, LockdownActiveError, PersistError, format_empty_edid_error
from ._immutable import detect_host_environment
from ._lockdown import detect_lockdown_mode, is_lockdown_permission_error, lockdown_diagnostic_text
from ._logging import get_logger
from ._platform_contract import HostEnvironment
from .persist._io import encode_json
from .persist._state import admin_cli, digest

logger = get_logger("edid_wizard.cli")

EX_OK = 0
EX_GENERIC = 1
EX_USAGE = 64
EX_DATAERR = 65
EX_IOERR = 74
EX_NOPERM = 77


class UsageError(ValueError):
    """An inconsistent command or missing confirmation."""


def json_requested(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False) or getattr(args, "format", None) == "json")


def emit(value: Any) -> None:
    """Never produce parser-specific NaN or Infinity sentinels."""
    print(json.dumps(value, allow_nan=False, indent=2))


def _safe_host_environment() -> HostEnvironment | None:
    try:
        return detect_host_environment()
    except (OSError, ValueError):
        return None


def _format_lockdown_diagnostic(
    args: argparse.Namespace,
    *,
    host_env: HostEnvironment | None,
    explicit: bool,
) -> str:
    if host_env is not None and not host_env.firmware_supported:
        mode = detect_lockdown_mode()
        if mode is None and not explicit:
            return ""
        if mode == "unknown":
            header = "Cannot verify kernel lockdown."
        elif mode is not None:
            header = f"Kernel lockdown is active (mode: '{mode}')."
        else:
            header = "Kernel lockdown blocks this override method."
        if host_env.kind == "steamos":
            fw_note = (
                "Firmware persistence is not supported on SteamOS because OS updates "
                "replace /lib/firmware and GRUB."
            )
        else:
            fw_note = (
                "Firmware persistence is not supported on this read-only host "
                "because /usr or /lib/firmware is mounted read-only."
            )
        return "\n".join((
            header,
            "Direct, systemd, and udev overrides all require access to debugfs.",
            fw_note,
            "No persistent override method is available while kernel lockdown blocks debugfs.",
        ))
    hint = None
    source = getattr(args, "input", None) or getattr(args, "edid_file", None)
    connector = getattr(args, "connector", None)
    if source and connector:
        encoding = getattr(args, "input_format", "auto")
        hint = shlex.join([
            "sudo", admin_cli(), "persist", connector, str(Path(source).absolute()),
            *([] if encoding == "auto" else ["--input-format", encoding]),
            "--method", "firmware", "--dry-run",
        ])
    return lockdown_diagnostic_text(hint)


def read_drm_edid(connector: str, *, raw: bool = False, drm_base: str | None = None) -> bytes:
    """Read a connector's EDID via DRM, formatting empty-EDID errors in plain English."""
    from . import system

    try:
        if drm_base is not None:
            return (
                system.read_edid_from_drm(connector, drm_base=drm_base, raw=True)
                if raw
                else system.read_edid_from_drm(connector, drm_base=drm_base)
            )
        return system.read_edid_from_drm(connector, raw=True) if raw else system.read_edid_from_drm(connector)
    except system._EmptyEdid as exc:
        if "EDID file is empty" not in str(exc):
            raise
        connected: bool | None = None
        try:
            connected = (
                system.connector_connected(connector, drm_base=drm_base)
                if drm_base is not None
                else system.connector_connected(connector)
            )
        except (OSError, ValueError):
            connected = None
        driver: str | None = None
        try:
            driver = (
                system.inspect_connector_driver(connector, drm_base=drm_base).driver
                if drm_base is not None
                else system.inspect_connector_driver(connector).driver
            )
        except (OSError, ValueError):
            driver = None
        raise system._EmptyEdid(format_empty_edid_error(connector, connected=connected, driver=driver)) from exc


def _debug_enabled(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "debug", False) or os.environ.get("EDID_WIZARD_DEBUG") == "1")


def _use_log_format_error(args: argparse.Namespace) -> bool:
    if _debug_enabled(args) or getattr(args, "verbose", False):
        return True
    log_fmt = getattr(args, "log_format", None)
    if log_fmt is not None:
        return bool(log_fmt == "json")
    return os.environ.get("EDID_WIZARD_LOG_FORMAT", "").strip().lower() == "json"


def _emit_cli_error(args: argparse.Namespace, detail: str, *, exc_info: bool = False) -> None:
    """Emit CLI errors concisely in default text mode while keeping logger records for caplog."""
    if json_requested(args):
        logger.error("Error: %s", detail, exc_info=exc_info, extra={"_suppress_stderr": True})
        emit({"error": detail})
        return
    if _use_log_format_error(args):
        logger.error("Error: %s", detail, exc_info=exc_info)
        return
    if sys.stderr is not None:
        print(f"edid-wizard: {detail}", file=sys.stderr)
    logger.error("Error: %s", detail, exc_info=exc_info, extra={"_suppress_stderr": True})


def _exit_code_for_error(error: BaseException, *, is_lockdown: bool) -> int:
    if isinstance(error, UsageError):
        return EX_USAGE
    if isinstance(error, (PermissionError, LockdownActiveError)) or is_lockdown:
        return EX_NOPERM
    if isinstance(error, OSError):
        return EX_IOERR
    if isinstance(error, (ConfirmGateError, PersistError, subprocess.SubprocessError, OverflowError)):
        return EX_GENERIC
    if isinstance(error, ValueError):
        return EX_DATAERR
    return EX_GENERIC


def command(fn: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    """Contain input and system failures, including when a handler is invoked directly."""

    @wraps(fn)
    def run(args: argparse.Namespace) -> int:
        try:
            return fn(args)
        except (ValueError, OSError, PersistError, subprocess.SubprocessError, OverflowError) as error:
            detail = str(error)
            is_lockdown = isinstance(error, LockdownActiveError) or (
                isinstance(error, OSError) and is_lockdown_permission_error(error, error.filename)
            )
            status = _exit_code_for_error(error, is_lockdown=is_lockdown)
            if is_lockdown:
                host_env = _safe_host_environment()
                if host_env is not None and not host_env.firmware_supported and "--method=firmware" in detail:
                    detail = (
                        "This override method is blocked by kernel lockdown on this host. "
                        "See the platform limitation below."
                    )
                diagnostic = _format_lockdown_diagnostic(
                    args, host_env=host_env, explicit=isinstance(error, LockdownActiveError),
                )
                if diagnostic:
                    detail += "\n" + diagnostic
            if getattr(error, "rollback_failed", False):
                detail = "Recovery incomplete. " + detail
            _emit_cli_error(args, detail, exc_info=_debug_enabled(args))
            return status

    return run


def require_action_mode(args: argparse.Namespace) -> bool:
    """Require exactly one of --dry-run (True) or --confirm (False)."""
    dry_run = bool(getattr(args, "dry_run", False))
    confirm = bool(getattr(args, "confirm", False))
    if dry_run and confirm:
        raise UsageError("--dry-run and --confirm are mutually exclusive")
    if not dry_run and not confirm:
        raise UsageError("Specify --dry-run to preview or --confirm to apply.")
    return dry_run


def is_interactive_tty(args: argparse.Namespace) -> bool:
    return bool(sys.stdin is not None and sys.stdin.isatty() and not json_requested(args))


def confirm_interactive(
    summary_lines: Sequence[str],
    *,
    prompt_word: str = "CONFIRM",
    action_label: str = "proceed",
) -> bool:
    """Print summary lines to stderr and require an exact interactive confirmation word."""
    if sys.stderr is None or sys.stdin is None:
        return False
    for line in summary_lines:
        print(line, file=sys.stderr)
    print(f"Type {prompt_word} to {action_label}: ", end="", file=sys.stderr, flush=True)
    try:
        line = sys.stdin.readline()
    except (EOFError, KeyboardInterrupt):
        print("", file=sys.stderr)
        return False
    if not line:
        print("", file=sys.stderr)
        return False
    return line.strip() == prompt_word


def preview(args: argparse.Namespace) -> bool:
    if getattr(args, "dry_run", False) and getattr(args, "confirm", False):
        raise UsageError("--dry-run and --confirm are mutually exclusive")
    return not getattr(args, "confirm", False)


def review_request(
    args: argparse.Namespace,
    *,
    required: bool = False,
    interactive_allowed: bool = True,
) -> tuple[bool, str | None]:
    """Validate review arguments before privilege checks or input reads."""
    dry = require_action_mode(args)
    key = getattr(args, "review_sha256", None)
    if key is not None:
        if dry:
            raise UsageError("Use --review-sha256 only with --confirm after a dry run")
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
            raise UsageError("Supply the 64 lowercase hexadecimal digits shown after --review-sha256")
    elif required and not dry and not (interactive_allowed and is_interactive_tty(args)):
        raise UsageError("Supply the --review-sha256 from the group dry run")
    return dry, key


def check_review(
    supplied: str | None,
    operation: str,
    displays: list[tuple[str, str, str]],
    *,
    hint_details: str = "",
    **options: object,
) -> str:
    """Bind ordered display hashes and effective options. Ownership checks still run under lock."""
    current = digest(encode_json(["cli-review-v1", operation, displays, options]))
    if supplied is not None and supplied != current:
        message = "The reviewed EDIDs or delivery options changed. Repeat the dry run and check the result."
        if hint_details:
            message = f"{message} ({hint_details})"
        raise UsageError(message)
    return current


def review_hint(review: str) -> str:
    return f"To require these EDIDs and options, replace --dry-run with --review-sha256 {review} --confirm"


def preview_exit(args: argparse.Namespace) -> int:
    if getattr(args, "dry_run", False):
        return EX_OK
    message = (
        "Use --confirm to make this change or --dry-run to preview it."
        if hasattr(args, "dry_run")
        else "Use --confirm to make this change."
    )
    _emit_cli_error(args, message)
    return EX_USAGE
