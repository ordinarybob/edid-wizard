"""Shared command output and failure handling."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any

from ._errors import ConfirmGateError, PersistError
from ._lockdown import is_lockdown_permission_error, lockdown_diagnostic_text
from ._logging import get_logger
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


def command(fn: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    """Contain input and system failures, including when a handler is invoked directly."""

    @wraps(fn)
    def run(args: argparse.Namespace) -> int:
        try:
            return fn(args)
        except (ValueError, OSError, PersistError, subprocess.SubprocessError, OverflowError) as error:
            status = EX_USAGE if isinstance(error, (UsageError, ConfirmGateError)) else EX_GENERIC
            detail = str(error)
            if isinstance(error, OSError) and is_lockdown_permission_error(error, error.filename):
                hint = None
                if hasattr(args, "input") and hasattr(args, "connector"):
                    encoding = getattr(args, "input_format", "auto")
                    hint = shlex.join([
                        "sudo", admin_cli(), "persist", args.connector, str(Path(args.input).absolute()),
                        *([] if encoding == "auto" else ["--input-format", encoding]),
                        "--method", "firmware", "--dry-run",
                    ])
                detail += "\n" + lockdown_diagnostic_text(hint)
            if getattr(error, "rollback_failed", False):
                detail = "Recovery incomplete. " + detail
            debug = getattr(args, "debug", False) or os.environ.get("EDID_WIZARD_DEBUG") == "1"
            logger.error("Error: %s", detail, exc_info=debug)
            if json_requested(args):
                emit({"error": detail})
            return status

    return run


def preview(args: argparse.Namespace) -> bool:
    if getattr(args, "dry_run", False) and getattr(args, "confirm", False):
        raise UsageError("--dry-run and --confirm are mutually exclusive")
    return not getattr(args, "confirm", False)


def review_request(args: argparse.Namespace, *, required: bool = False) -> tuple[bool, str | None]:
    """Validate review arguments before privilege checks or input reads."""
    dry = preview(args)
    key = getattr(args, "review_sha256", None)
    if key is not None:
        if dry:
            raise UsageError("Use --review-sha256 only with --confirm after a dry run")
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
            raise UsageError("Supply the 64 lowercase hexadecimal digits shown after --review-sha256")
    elif required and not dry:
        raise UsageError("Supply the --review-sha256 from the group dry run")
    return dry, key


def check_review(
    supplied: str | None, operation: str, displays: list[tuple[str, str, str]], **options: object,
) -> str:
    """Bind ordered display hashes and effective options. Ownership checks still run under lock."""
    current = digest(encode_json(["cli-review-v1", operation, displays, options]))
    if supplied is not None and supplied != current:
        raise UsageError("The reviewed EDIDs or delivery options changed. Repeat the dry run and check the result.")
    return current


def review_hint(review: str) -> str:
    return f"To require these EDIDs and options, replace --dry-run with --review-sha256 {review} --confirm"


def preview_exit(args: argparse.Namespace) -> int:
    if getattr(args, "dry_run", False):
        return EX_OK
    if hasattr(args, "dry_run"):
        logger.error("Use --confirm to make this change or --dry-run to preview it.")
    else:
        logger.error("Use --confirm to make this change.")
    return EX_GENERIC
