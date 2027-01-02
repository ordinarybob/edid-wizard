"""Root-side entrypoint for scoped Polkit (pkexec) live and persist helpers.

Invoked by root-owned wrapper scripts as:
    python -I -m edid_wizard._polkit_helper <live|persist>

Communicates strictly via newline-delimited JSON over stdin/stdout with stdlib only.
"""

from __future__ import annotations

import hmac
import inspect
import io
import json
import math
import os
import re
import select
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Literal, TextIO

from . import persist, system
from ._errors import (
    BootloaderInvocationError,
    ConfirmGateError,
    InitramfsRegenerateError,
    LockdownActiveError,
    NoSupportedBootloaderError,
    NoSupportedInitramfsError,
    PersistenceRollbackError,
    PersistError,
    format_empty_edid_error,
)
from ._lockdown import is_lockdown_permission_error
from ._naming import validate_connector
from ._polkit_contract import (
    LIVE_OPERATIONS,
    MAX_HELPER_REQUEST_BYTES,
    PERSIST_OPERATIONS,
    PolkitScope,
    validate_record_mode_switch_command,
)
from ._relight import (
    SESSION_ENV_ALLOWLIST,
    resolve_authoritative_invoker_uid,
    valid_session_env_value,
)
from ._signal_contract import SignalDiff, SignalReading
from .layout import MAX_EDID
from .persist._state import digest, validate_delivery
from .persist.reset import ResetReport

__all__ = [
    "handle_live_session",
    "handle_persist_request",
    "main",
]

_MAX_DECISION_LINE_BYTES = 4096
_MAX_ERROR_DETAIL_CHARS = 360
_MAX_SESSION_ENV_VALUE_CHARS = 4096
_DECISION_GRACE_SECONDS = 1.5
_REFRESH_MIN_REMAINING_SECONDS = 1.0
_REFRESH_COOLDOWN_SECONDS = 0.5
_MAX_REFRESHES_PER_TRIAL = 64
_SIGNAL_WRITE_WAIT_SECONDS = 0.25
_FINAL_EVENT_WRITE_TIMEOUT_SECONDS = 0.5
_CANONICAL_BACKUP_DIR = "/var/lib/edid-wizard/backups"
_HEX_32_RE = re.compile(r"\A[0-9a-f]{32}\Z")
_HEX_64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_HEX_BYTES_RE = re.compile(r"\A[0-9a-fA-F]+\Z")
_ALLOWED_SESSION_ENV: frozenset[str] = frozenset(SESSION_ENV_ALLOWLIST)


class _HelperStatusError(Exception):
    """Structured error carrying an explicit status code and error code."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.data = data or {}


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def _finite_number(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("Expected a finite JSON number")
    return value


def _strict_json(text: str, *, max_bytes: int = MAX_HELPER_REQUEST_BYTES) -> Any:
    if not isinstance(text, str) or len(text.encode("utf-8")) > max_bytes:
        raise _HelperStatusError(413, "payload_too_large", "Polkit helper request exceeds the maximum payload size.")
    try:
        return json.loads(
            text,
            parse_constant=_finite_number,
            parse_float=_finite_number,
            object_pairs_hook=_unique_keys,
        )
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep.") from exc
    except json.JSONDecodeError as exc:
        raise ValueError("Malformed JSON request.") from exc


def _fields(
    value: Any,
    required: tuple[str, ...],
    optional: tuple[str, ...] = (),
) -> dict[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError("Expected a JSON object.")
    unknown = set(value).difference(required, optional)
    if unknown:
        raise ValueError(f"Unexpected field {min(unknown)!r}")
    missing = [key for key in required if key not in value]
    if missing:
        raise ValueError(f"Missing {', '.join(missing)}")
    return value


def _flag(data: dict[str, Any], key: str, default: bool = False) -> bool:
    if key not in data:
        return default
    value = data[key]
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _decode_edid_hex(data: dict[str, Any], field: str) -> bytes:
    value = data.get(field)
    if (
        not isinstance(value, str)
        or not 0 < len(value) <= 2 * MAX_EDID
        or len(value) % 2 != 0
        or not _HEX_BYTES_RE.match(value)
    ):
        raise ValueError(f"Invalid hex string in {field}. Expected a complete EDID.")
    return bytes.fromhex(value)


def _decode_candidate_hex(data: dict[str, Any]) -> bytes:
    has_candidate = "candidate_hex" in data
    has_edid = "edid_hex" in data
    if has_candidate and has_edid:
        raise ValueError("Specify either candidate_hex or edid_hex, not both.")
    if has_candidate:
        return _decode_edid_hex(data, "candidate_hex")
    if has_edid:
        return _decode_edid_hex(data, "edid_hex")
    raise ValueError("Missing candidate_hex")


def _installation_id(value: Any, *, field: str = "installation_id") -> str:
    if not isinstance(value, str) or not _HEX_32_RE.match(value):
        raise ValueError(f"Expected a valid {field}")
    return value


def _sha256_hex(value: Any, *, field: str = "review_sha256") -> str:
    if not isinstance(value, str) or not _HEX_64_RE.match(value):
        raise ValueError(f"Expected a valid {field}")
    return value


def _optional_sha256(data: dict[str, Any], field: str) -> str | None:
    if field not in data or data[field] is None:
        return None
    return _sha256_hex(data[field], field=field)


def _optional_sha256_or_empty(data: dict[str, Any], field: str) -> str | None:
    if field not in data or data[field] is None:
        return None
    value = data[field]
    if value == "":
        return ""
    return _sha256_hex(value, field=field)


def _clean_error_detail(exc: BaseException, *, max_chars: int = _MAX_ERROR_DETAIL_CHARS) -> str:
    text = str(exc)
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def _serialize_install_result(result: persist.InstallResult) -> dict[str, Any]:
    return {
        "success": result.success,
        "path": str(result.path),
        "paths": [str(p) for p in result.paths],
        "action": result.action,
        "rolled_back": result.rolled_back,
        "errors": list(result.errors),
        "trigger_fired": result.trigger_fired,
        "installation_id": result.installation_id,
        "activation": result.activation,
        "apply_verified": result.apply_verified,
        "backup_path": str(result.backup_path) if result.backup_path else None,
    }


def _serialize_snapshot(snapshot: system.OverrideSnapshot) -> dict[str, Any]:
    return {
        "connector": snapshot.connector,
        "original_sha256": digest(snapshot.original),
        "applied_sha256": digest(snapshot.applied),
        "previous_sha256": digest(snapshot.previous) if snapshot.previous is not None else None,
        "backup_path": str(snapshot.backup_path),
        "metadata_sha256": snapshot.metadata_sha256,
        "activate": snapshot.activate,
    }


_HELPER_PATH_RE = re.compile(
    r"/(?:home|root|tmp|var/tmp|var/lib|private|mnt|media|opt|srv|run)/[^\s'\",;:)\]]+"
)
_HELPER_SECRET_RE = re.compile(
    r"(?i)\b(?:password|passwd|passphrase|secret|token|cookie|authorization|api[_-]?key|private[_-]?key|csrf)\b"
)


def _sanitize_helper_text(text: str | None, exc: BaseException | None = None) -> str | None:
    if not text:
        return None
    line = text.splitlines()[0].strip()
    if not line or _HELPER_SECRET_RE.search(line):
        return None
    if exc is not None:
        for attr in ("filename", "filename2"):
            raw_fn = getattr(exc, attr, None)
            if isinstance(raw_fn, (str, bytes)):
                fn_text = os.fsdecode(raw_fn)
                if fn_text:
                    line = line.replace(fn_text, "<path>")
    return _HELPER_PATH_RE.sub("<path>", line)


def _failure_detail(exc: BaseException) -> str | None:
    return _sanitize_helper_text(_clean_error_detail(exc), exc)


def _failure_details(exc: BaseException) -> tuple[int, str, str, dict[str, Any]]:
    """Map application and system exceptions to structured helper errors without Flask."""
    if isinstance(exc, _HelperStatusError):
        return exc.status_code, exc.code, str(exc), dict(exc.data)
    if isinstance(exc, system.RecoveryUnverified):
        details = exc.details()
        extra = {k: v for k, v in details.items() if k not in ("error", "code")}
        return 500, "recovery_unverified", str(exc), extra
    if isinstance(exc, system.OverrideRollbackError):
        extra = {"rollback_failed": True}
        if exc.snapshots:
            extra["snapshots"] = [_serialize_snapshot(snap) for snap in exc.snapshots]
            extra["restored_connectors"] = sorted(exc.restored_connectors)
        return 500, "rollback_failed", str(exc), extra
    if isinstance(exc, PersistenceRollbackError):
        return 500, "rollback_failed", str(exc), {"rollback_failed": True}
    if isinstance(exc, LockdownActiveError):
        return 403, "kernel_lockdown", str(exc), {}
    if isinstance(exc, PermissionError) and is_lockdown_permission_error(exc, exc.filename):
        return (
            403,
            "kernel_lockdown",
            "Kernel lockdown blocks direct overrides. Preview a firmware installation to check support.",
            {},
        )
    if isinstance(exc, ConfirmGateError):
        return 409, "confirmation_refused", str(exc), {}
    if isinstance(exc, (NoSupportedBootloaderError, NoSupportedInitramfsError)):
        return 409, "unsupported_backend", str(exc), {}
    if isinstance(exc, PermissionError):
        return (
            403,
            "permission_denied",
            str(exc) or "Access denied. Check permissions and inspect the current state before retrying.",
            {},
        )
    if isinstance(exc, FileNotFoundError):
        return 404, "not_found", "The selected display or required system file is unavailable.", {}
    if isinstance(exc, (BlockingIOError, TimeoutError)):
        return 409, "busy", "This operation is busy or timed out. Check its status.", {}
    if isinstance(exc, BootloaderInvocationError):
        detail = _failure_detail(exc)
        msg = (
            f"The bootloader operation failed: {detail}"
            if detail
            else "The bootloader operation failed. Check installation and recovery status."
        )
        return 500, "bootloader_error", msg, {}
    if isinstance(exc, InitramfsRegenerateError):
        detail = _failure_detail(exc)
        msg = (
            f"The boot image operation failed: {detail}"
            if detail
            else "The boot image operation failed. Check installation and recovery status."
        )
        return 500, "initramfs_error", msg, {}
    if isinstance(exc, subprocess.TimeoutExpired):
        return 504, "backend_timeout", "A system command timed out. Check the current state before retrying.", {}
    if isinstance(exc, subprocess.SubprocessError):
        extra = {"exit_code": exc.returncode} if isinstance(exc, subprocess.CalledProcessError) else {}
        return 500, "backend_failed", "A system command failed. Check installation and recovery status.", extra
    if isinstance(exc, OSError):
        detail = _failure_detail(exc)
        msg = (
            f"A system operation failed: {detail}"
            if detail
            else "A system operation failed. Check the current display state."
        )
        return 500, "system_error", msg, {}
    if isinstance(exc, ValueError):
        return 400, "invalid_request", str(exc), {}
    if isinstance(exc, PersistError):
        return 500, "persistence_error", str(exc), {}
    return 500, "internal_error", "The request failed. Check the current display state.", {}


def _emit(stream: TextIO, message: dict[str, Any]) -> None:
    stream.write(json.dumps(message, separators=(",", ":"), allow_nan=False) + "\n")
    stream.flush()


def _emit_error(stream: TextIO, exc: BaseException) -> None:
    status_code, code, message, extra = _failure_details(exc)
    _emit(
        stream,
        {
            "ok": False,
            "event": "error",
            "status_code": status_code,
            "code": code,
            "error": message,
            "data": extra,
        },
    )


def _removal_entries(rows: Any, *, minimum: int = 2) -> list[tuple[str, str]]:
    if not isinstance(rows, list) or not minimum <= len(rows) <= 16:
        raise ValueError(f"Choose {minimum} to 16 managed systemd installations")
    installations: list[tuple[str, str]] = []
    for row in rows:
        if isinstance(row, dict):
            item = _fields(row, ("connector", "installation_id"))
            connector = item["connector"]
            identifier = _installation_id(item["installation_id"])
        elif isinstance(row, list) and len(row) == 2:
            connector = row[0]
            identifier = _installation_id(row[1])
        else:
            raise ValueError("Each removal entry must provide connector and installation_id")
        validate_connector(connector)
        installations.append((connector, identifier))
    if (
        len({connector for connector, _ in installations}) != len(rows)
        or len({identifier for _, identifier in installations}) != len(rows)
    ):
        raise ValueError("Choose distinct connectors and installation IDs")
    return installations


def _read_connector_edid(connector: str) -> bytes:
    try:
        return system.read_edid_from_drm(connector)
    except system._EmptyEdid as exc:
        try:
            connected: bool | None = system.connector_connected(connector)
        except (OSError, ValueError):
            connected = None
        raise ValueError(format_empty_edid_error(connector, connected=connected)) from exc


def _check_helper_mode(resolved: str, *, explicit_mode: bool) -> None:
    if not explicit_mode and resolved == "udev" and not persist._paths.uses_systemd_udev():
        raise ValueError(
            "Next-boot trial recovery requires systemd, which is not active on this host. "
            "Choose an explicit one-shot udev trial (immediate, no countdown) or permanent installation."
        )


def _preflight_install(connector: str, method: str, *, grace: bool = False) -> tuple[str, Any, Any, bool]:
    pf_params = inspect.signature(persist.preflight_install).parameters
    if "grace" in pf_params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in pf_params.values()):
        return persist.preflight_install(connector, method, grace=grace)
    return persist.preflight_install(connector, method)


def _persist_single(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(
        payload,
        ("connector", "original_hex"),
        (
            "edid_hex",
            "candidate_hex",
            "method",
            "grace",
            "oneshot",
            "previous_installation_id",
            "review_sha256",
            "allow_untested",
            "allow_single_display_unsupervised",
            "allow_experimental",
        ),
    )
    connector = data["connector"]
    validate_connector(connector)
    original = _decode_edid_hex(data, "original_hex")
    candidate = _decode_candidate_hex(data)

    method = data.get("method", "auto")
    if not isinstance(method, str) or method not in ("auto", "systemd", "udev", "firmware"):
        raise ValueError("method must be auto, systemd, udev or firmware")

    grace = _flag(data, "grace")
    once = _flag(data, "oneshot")
    explicit_mode = "grace" in data or once
    if once and (grace or method not in ("auto", "udev")):
        raise ValueError("One-shot requires udev and cannot be combined with grace")

    allow_untested = _flag(data, "allow_untested")
    allow_single = _flag(data, "allow_single_display_unsupervised")
    allow_experimental = _flag(data, "allow_experimental")

    expected = ""
    if "previous_installation_id" in data:
        prior = data["previous_installation_id"]
        if prior is not None and prior != "":
            expected = _installation_id(prior, field="previous_installation_id")

    supplied: str | None = None
    if "review_sha256" in data and data["review_sha256"] is not None:
        supplied = _sha256_hex(data["review_sha256"])

    owner = (
        validate_delivery(connector, original, candidate, allow_experimental=True)
        if allow_experimental
        else validate_delivery(connector, original, candidate)
    )
    if owner and expected != owner:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "Review the active installation again before replacing it.",
        )

    if _read_connector_edid(connector) != original:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The display changed since preview. Read the connector again.",
        )

    resolved, loader, image, recovery = _preflight_install(connector, method, grace=grace)
    if not explicit_mode:
        _check_helper_mode(resolved, explicit_mode=False)
        grace, once = True, False

    if not grace and not once:
        persist.require_permanent_persist_safety(
            connector,
            original,
            candidate,
            allow_untested=allow_untested,
            allow_single_display_unsupervised=allow_single,
        )

    previous = expected or None
    plan = persist.installation_review(
        connector,
        original,
        candidate,
        previous=previous,
        method=resolved,
        grace=grace,
        oneshot=once,
        loader=loader,
        image=image,
        recovery=recovery,
    )
    if supplied is not None and plan.sha256 != supplied:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The installation plan changed. Check the current display and review the plan again.",
        )

    exp_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
    if resolved == "firmware":
        result = persist.install_firmware_edid(
            connector,
            candidate,
            confirm=True,
            install_grace=grace,
            expected_original=original,
            bootloader=loader,
            initramfs=image,
            expected_previous_installation_id=expected,
            review_sha256=supplied,
            **exp_kw,
        )
    elif resolved == "systemd":
        result = persist.install_systemd_override(
            connector,
            candidate,
            confirm=True,
            install_grace=grace,
            expected_original=original,
            expected_previous_installation_id=expected,
            **exp_kw,
        )
    elif resolved == "udev":
        result = persist.install_udev_override(
            connector,
            candidate,
            confirm=True,
            install_grace=grace,
            oneshot=once,
            expected_original=original,
            expected_previous_installation_id=expected,
            **exp_kw,
        )
    else:
        raise ValueError("No supported installation method was found")

    details: dict[str, Any] = {
        "connector": connector,
        "dry_run": False,
        "method": resolved,
        "grace": grace,
        "oneshot": once,
        "planned_paths": list(plan.paths),
        "recovery_entry": recovery,
        "boot_targets": list(plan.boot_targets),
        "review_sha256": plan.sha256,
        **_serialize_install_result(result),
        "pending_confirmation": result.success and (once or grace),
    }
    if not result.success:
        summary = "; ".join(
            " ".join("".join(ch if ch.isprintable() else " " for ch in str(err)).split())
            for err in result.errors[:2]
            if str(err).strip()
        )
        if len(summary) > _MAX_ERROR_DETAIL_CHARS:
            summary = summary[: _MAX_ERROR_DETAIL_CHARS - 3].rstrip() + "..."
        message = (
            f"Installation failed: {summary}. Check installation and recovery status."
            if summary
            else "Installation failed. Check its status and recovery details."
        )
        raise _HelperStatusError(500, "install_failed", message, details)
    return details


def _persist_group(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(
        payload,
        (),
        ("edits", "displays", "previous_ids", "removals", "review_sha256", "allow_experimental"),
    )
    allow_experimental = _flag(data, "allow_experimental")
    has_edits = "edits" in data
    has_displays = "displays" in data
    if has_edits == has_displays:
        raise ValueError("Provide either edits or displays for persist_group.")
    raw_entries = data["edits"] if has_edits else data["displays"]
    removals = _removal_entries(data["removals"], minimum=1) if "removals" in data and data["removals"] else []
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError("Choose at least one edited display for persist_group.")
    if removals:
        if not 2 <= len(raw_entries) + len(removals) <= 16:
            raise ValueError("Choose 2 to 16 connectors including at least one edited display.")
    elif not 2 <= len(raw_entries) <= 16:
        raise ValueError("A display group requires 2 to 16 reviewed connectors.")

    edits: list[system.DisplayEdit] = []
    for entry in raw_entries:
        item = _fields(entry, ("connector", "original_hex"), ("candidate_hex", "edid_hex"))
        connector = item["connector"]
        validate_connector(connector)
        original = _decode_edid_hex(item, "original_hex")
        candidate = _decode_candidate_hex(item)
        edits.append(system.DisplayEdit(connector, original, candidate))

    raw_previous = data.get("previous_ids") or {}
    if not isinstance(raw_previous, dict) or not all(isinstance(k, str) for k in raw_previous):
        raise ValueError("previous_ids must map selected connectors to installation IDs")
    edit_connectors = {edit.connector for edit in edits}
    if set(raw_previous) - edit_connectors:
        raise ValueError("previous_ids must map selected connectors to installation IDs")
    previous_ids = {name: _installation_id(value) for name, value in raw_previous.items()}
    if len(set(previous_ids.values())) != len(previous_ids):
        raise ValueError("Choose distinct prior installation IDs")

    connectors = [edit.connector for edit in edits] + [name for name, _ in removals]
    if len(set(connectors)) != len(connectors):
        raise ValueError("Choose distinct connectors for installation and removal")
    if set(previous_ids.values()).intersection(identifier for _, identifier in removals):
        raise ValueError("Each replacement and removal needs a distinct installation ID")

    review_sha256: str | None = None
    if "review_sha256" in data and data["review_sha256"] is not None:
        review_sha256 = _sha256_hex(data["review_sha256"])

    for edit in edits:
        if _read_connector_edid(edit.connector) != edit.original:
            raise _HelperStatusError(
                409,
                "confirmation_refused",
                f"The display on {edit.connector} changed. Read it again.",
            )

    group_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
    results = persist.install_group(
        edits,
        previous_ids=previous_ids,
        removals=removals,
        review_sha256=review_sha256,
        confirm=True,
        **group_kw,
    )
    if len(results) != len(edits) or any(
        not item.success or not item.backup_path or not _HEX_32_RE.match(item.installation_id)
        for item in results
    ):
        raise PersistError("Cannot verify all installations. Check each connector's status.")

    response: dict[str, Any] = {
        "displays": [
            {"connector": edit.connector, **_serialize_install_result(item)}
            for edit, item in zip(edits, results, strict=True)
        ],
    }
    if removals:
        response["removals"] = [{"connector": name, "installation_id": ident} for name, ident in removals]
    return response


def _unpersist_single(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("connector",), ("installation_id", "method"))
    connector = data["connector"]
    validate_connector(connector)

    identifier: str | None = None
    if "installation_id" in data and data["installation_id"] is not None:
        identifier = _installation_id(data["installation_id"])

    requested_method: str | None = None
    if "method" in data and data["method"] is not None:
        raw_method = data["method"]
        if not isinstance(raw_method, str) or raw_method not in ("systemd", "udev", "firmware"):
            raise ValueError("method must be systemd, udev or firmware")
        requested_method = raw_method

    current = persist.get_persistence_status(connector)
    installed_method = current.get("installed_method")
    if identifier is not None:
        if identifier != current.get("installation_id") or installed_method not in ("systemd", "udev", "firmware"):
            raise _HelperStatusError(
                409,
                "confirmation_refused",
                "This installation changed or is missing. Refresh its status.",
            )
        if requested_method is not None and requested_method != installed_method:
            raise _HelperStatusError(
                409,
                "confirmation_refused",
                "This installation changed or is missing. Refresh its status.",
            )
        method = str(installed_method)
    else:
        resolved = requested_method or (installed_method if isinstance(installed_method, str) else None)
        if resolved not in ("systemd", "udev", "firmware"):
            raise _HelperStatusError(
                409,
                "confirmation_refused",
                "This installation changed or is missing. Refresh its status.",
            )
        method = resolved

    removers: dict[str, Callable[..., bool]] = {
        "systemd": persist.remove_systemd_override,
        "udev": persist.remove_udev_override,
        "firmware": persist.remove_firmware_edid,
    }
    changed = removers[method](connector, confirm=True, expected_installation_id=identifier)
    if not changed:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The installation was not changed. Refresh its status.",
        )
    return {
        "success": True,
        "connector": connector,
        "method": method,
        "installation_id": identifier if identifier is not None else current.get("installation_id"),
        "action": "removed",
    }


def _unpersist_group(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("installations", "review_sha256"))
    installations = _removal_entries(data["installations"], minimum=2)
    review_sha256 = _sha256_hex(data["review_sha256"])
    persist.remove_group(installations, confirm=True, review_sha256=review_sha256)
    return {
        "installations": [{"connector": name, "installation_id": ident} for name, ident in installations],
        "success": True,
    }


def _confirm_installation(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("connector",), ("installation_id", "oneshot"))
    connector = data["connector"]
    validate_connector(connector)

    identifier: str | None = None
    if "installation_id" in data and data["installation_id"] is not None:
        identifier = _installation_id(data["installation_id"])

    requested_oneshot: bool | None = None
    if "oneshot" in data and data["oneshot"] is not None:
        if not isinstance(data["oneshot"], bool):
            raise ValueError("oneshot must be a boolean")
        requested_oneshot = data["oneshot"]

    current = persist.get_persistence_status(connector)
    method = current.get("installed_method")
    if (
        (identifier is not None and identifier != current.get("installation_id"))
        or method not in ("systemd", "udev", "firmware")
    ):
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "This installation changed or is missing. Refresh its status.",
        )
    if not current.get("pending_confirmation"):
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "This installation is not awaiting confirmation.",
        )
    is_oneshot = method == "udev" and bool(current.get("udev_oneshot"))
    if requested_oneshot is not None and requested_oneshot != is_oneshot:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "Confirmation mode does not match the pending installation.",
        )
    check = persist.confirm_oneshot if is_oneshot else persist.confirm_grace
    changed = check(connector, confirm=True, expected_installation_id=identifier)
    if not changed:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The installation was not changed. Refresh its status.",
        )
    return {
        "success": True,
        "connector": connector,
        "method": str(method),
        "installation_id": identifier if identifier is not None else current.get("installation_id"),
        "action": "confirmed",
    }


def _retry_service_reload(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("connector", "recovery_id"))
    connector = data["connector"]
    validate_connector(connector)
    recovery_id = _sha256_hex(data["recovery_id"], field="recovery_id")
    persist.retry_service_reload(connector, expected_recovery_id=recovery_id, confirm=True)
    return {
        "success": True,
        "connector": connector,
        "action": "service_reloaded",
    }


def _serialize_reset_report(report: ResetReport, *, dry_run: bool) -> dict[str, Any]:
    installations = [
        {
            "connector": item.connector,
            "outcome": item.outcome,
            "method": item.method,
            "installation_id": item.installation_id,
            "mode": item.mode,
            "backups": list(item.backups),
            "issue": _sanitize_helper_text(item.issue),
            "recovery_record": item.recovery_record,
            "kernel_parameter": item.kernel_parameter,
            "boot_targets": list(item.boot_targets),
            "plan_sha256": item.plan_sha256,
        }
        for item in report.installations
    ]
    removed = sum(1 for item in report.installations if item.outcome == "removed")
    return {
        "installations": installations,
        "review_sha256": report.review_sha256,
        "issue": _sanitize_helper_text(report.issue),
        "ok": report.ok,
        "dry_run": dry_run,
        "removed": removed,
    }


def _handle_reset_all(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("confirm", "review_sha256"))
    if not _flag(data, "confirm", default=False):
        raise ConfirmGateError("Reset requires explicit confirmation and the digest from reset-all --dry-run")
    review_sha256 = _sha256_hex(data["review_sha256"])
    report = persist.reset_all(confirm=True, review_sha256=review_sha256)
    return _serialize_reset_report(report, dry_run=False)


def handle_persist_request(op: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and dispatch one persistence operation in the root persist helper."""
    if op not in PERSIST_OPERATIONS:
        raise _HelperStatusError(
            403,
            "scope_violation",
            f"Operation {op!r} is not permitted in the 'persist' helper scope.",
        )
    if op == "persist":
        return _persist_single(payload)
    if op == "persist_group":
        return _persist_group(payload)
    if op == "unpersist":
        return _unpersist_single(payload)
    if op == "unpersist_group":
        return _unpersist_group(payload)
    if op == "confirm":
        return _confirm_installation(payload)
    if op == "retry_service_reload":
        return _retry_service_reload(payload)
    if op == "reset_all":
        return _handle_reset_all(payload)
    raise _HelperStatusError(403, "scope_violation", f"Unsupported persist operation: {op!r}")


def _read_live_signal(connector: str) -> SignalReading:
    from . import _signal

    return _signal.read_live_signal(connector, allow_debugfs=True, allow_compositor=False)


def _diff_signals(before: SignalReading, after: SignalReading) -> SignalDiff:
    from . import _signal

    return _signal.diff_signals(before, after)


def _safe_read_live_signal(connector: str) -> SignalReading | None:
    try:
        return _read_live_signal(connector)
    except Exception:
        return None


def _safe_diff_signals(before: SignalReading, after: SignalReading) -> SignalDiff | None:
    try:
        return _diff_signals(before, after)
    except Exception:
        return None


def _check_confined_backup_paths(backup_path: Any) -> Path:
    if not isinstance(backup_path, str) or not os.path.isabs(backup_path) or "\x00" in backup_path:
        raise ValueError("Invalid or unreadable trial backup.")
    candidate = Path(backup_path)
    if ".." in candidate.parts or candidate.suffix != ".bin":
        raise ValueError("Invalid or unreadable trial backup.")

    configured_dir = os.path.abspath(system._DEFAULT_BACKUP_DIR)
    enforce_root_uid = os.name == "posix" and configured_dir == _CANONICAL_BACKUP_DIR
    backup_dir = Path(configured_dir)
    try:
        dir_info = backup_dir.lstat()
        if stat.S_ISLNK(dir_info.st_mode) or not stat.S_ISDIR(dir_info.st_mode):
            raise ValueError("Invalid or unreadable trial backup.")
        backup_root = backup_dir.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Invalid or unreadable trial backup.") from exc

    if os.name == "posix" and ((enforce_root_uid and dir_info.st_uid != 0) or (dir_info.st_mode & 0o022)):
        raise ValueError("Invalid or unreadable trial backup.")

    raw_abs = Path(os.path.abspath(backup_path))
    try:
        rel = raw_abs.relative_to(backup_dir)
    except ValueError:
        try:
            rel = raw_abs.relative_to(backup_root)
        except ValueError as exc:
            raise ValueError("Invalid or unreadable trial backup.") from exc
    if not rel.parts:
        raise ValueError("Invalid or unreadable trial backup.")

    cursor = backup_root
    for part in rel.parts[:-1]:
        cursor = cursor / part
        try:
            anc_info = cursor.lstat()
        except OSError as exc:
            raise ValueError("Invalid or unreadable trial backup.") from exc
        if stat.S_ISLNK(anc_info.st_mode) or not stat.S_ISDIR(anc_info.st_mode):
            raise ValueError("Invalid or unreadable trial backup.")
        if os.name == "posix" and ((enforce_root_uid and anc_info.st_uid != 0) or (anc_info.st_mode & 0o022)):
            raise ValueError("Invalid or unreadable trial backup.")

    bin_path = cursor / rel.parts[-1]
    sidecar_path = bin_path.with_suffix(".override.json")
    for target in (bin_path, sidecar_path):
        try:
            info = target.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise ValueError("Invalid or unreadable trial backup.")
            resolved = target.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError("Invalid or unreadable trial backup.") from exc
        if not resolved.is_relative_to(backup_root):
            raise ValueError("Invalid or unreadable trial backup.")
        if os.name == "posix" and ((enforce_root_uid and info.st_uid != 0) or (info.st_mode & 0o022)):
            raise ValueError("Invalid or unreadable trial backup.")
    return bin_path


def _load_verified_snapshot(connector: str, backup_path: Any, metadata_sha256: Any) -> system.OverrideSnapshot:
    validate_connector(connector)
    expected_meta = _sha256_hex(metadata_sha256, field="metadata_sha256")
    confined = _check_confined_backup_paths(backup_path)
    try:
        saved = system.load_override_snapshot(confined)
    except (ValueError, OSError) as exc:
        raise ValueError("Invalid or unreadable trial backup.") from exc
    if saved.connector != connector or not hmac.compare_digest(saved.metadata_sha256, expected_meta):
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The original trial backup changed or does not match the expected metadata.",
        )
    return saved


def _handle_review_recovery(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(
        payload,
        ("connector", "action", "backup_path", "metadata_sha256", "expected_candidate_sha256"),
    )
    connector = data["connector"]
    action = data["action"]
    if action not in ("restore", "bypass"):
        raise ValueError("action must be 'restore' or 'bypass'.")
    expected_candidate = _sha256_hex(data["expected_candidate_sha256"], field="expected_candidate_sha256")
    saved = _load_verified_snapshot(connector, data["backup_path"], data["metadata_sha256"])
    if not saved.activate or not hmac.compare_digest(digest(saved.applied), expected_candidate):
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The original trial backup changed. Check the recorded backup files.",
        )
    bypass = system.review_bypass(connector) if action == "bypass" else None
    current = bypass.current if bypass else system.review_restore_override(saved)
    if bypass and bypass.endpoint != saved.endpoint:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The trial connector changed. Review the display again.",
        )
    prior_slot = not bypass and current.override == saved.previous
    retry = prior_slot and current.original == saved.applied
    returned = prior_slot and current.original == saved.original
    if returned and current.activation_issue:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The previous display settings could not be verified.",
        )
    if (current.override != saved.applied and not retry and not returned) or current.original not in (
        saved.original,
        saved.applied,
        b"",
    ):
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The current display or override no longer matches this trial.",
        )
    plan: dict[str, Any] = {
        **current.summary(connector),
        "action": action,
        "backup_path": str(saved.backup_path),
        "metadata_sha256": saved.metadata_sha256,
        "restore_edid_sha256": None if bypass else digest(saved.original),
        "restore_override_sha256": digest(saved.previous) if not bypass and saved.previous else None,
        "snapshot_ready": bypass.snapshot_ready if bypass else True,
        "verify_returned": returned,
    }
    return {
        "plan": plan,
        "status_endpoint": list(bypass.status_endpoint) if bypass else None,
    }


def _handle_preflight_persist(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(
        payload,
        ("connector", "original_hex"),
        (
            "candidate_hex",
            "edid_hex",
            "method",
            "explicit_mode",
            "grace",
            "oneshot",
            "allow_untested",
            "allow_single_display_unsupervised",
            "expected_owner",
            "allow_experimental",
        ),
    )
    connector = data["connector"]
    validate_connector(connector)
    original = _decode_edid_hex(data, "original_hex")
    candidate = _decode_candidate_hex(data)

    method = data.get("method", "auto")
    if not isinstance(method, str) or method not in ("auto", "systemd", "udev", "firmware"):
        raise ValueError("method must be auto, systemd, udev or firmware")

    grace = _flag(data, "grace")
    once = _flag(data, "oneshot")
    explicit_mode = _flag(data, "explicit_mode", default=("grace" in data or once))
    if once and (grace or method not in ("auto", "udev")):
        raise ValueError("One-shot requires udev and cannot be combined with grace")

    allow_untested = _flag(data, "allow_untested")
    allow_single = _flag(data, "allow_single_display_unsupervised")
    allow_experimental = _flag(data, "allow_experimental")

    expected_owner: str | None = None
    if "expected_owner" in data and data["expected_owner"] is not None:
        raw_owner = data["expected_owner"]
        if raw_owner != "":
            expected_owner = _installation_id(raw_owner, field="expected_owner")

    owner = (
        validate_delivery(connector, original, candidate, allow_experimental=True)
        if allow_experimental
        else validate_delivery(connector, original, candidate)
    )
    if expected_owner is not None and owner is not None and owner != expected_owner:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The active installation changed. Read the connector again.",
        )

    if _read_connector_edid(connector) != original:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The display changed since preview. Read the connector again.",
        )

    resolved, loader, image, recovery = _preflight_install(connector, method, grace=grace)
    if not explicit_mode:
        _check_helper_mode(resolved, explicit_mode=False)
        grace, once = True, False

    if not grace and not once:
        persist.require_permanent_persist_safety(
            connector,
            original,
            candidate,
            allow_untested=allow_untested,
            allow_single_display_unsupervised=allow_single,
        )

    exp_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
    previous = persist.preflight_candidate(
        connector,
        candidate,
        resolved,
        grace=grace,
        oneshot=once,
        expected_original=original,
        bootloader=loader,
        initramfs=image,
        **exp_kw,
    )
    effective_owner = expected_owner or owner
    if effective_owner and previous != effective_owner:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The active installation changed. Read the connector again.",
        )

    plan = persist.installation_review(
        connector,
        original,
        candidate,
        previous=previous,
        method=resolved,
        grace=grace,
        oneshot=once,
        loader=loader,
        image=image,
        recovery=recovery,
    )
    return {
        "connector": connector,
        "dry_run": True,
        "method": resolved,
        "grace": grace,
        "oneshot": once,
        "planned_paths": list(plan.paths),
        "recovery_entry": recovery,
        "boot_targets": list(plan.boot_targets),
        "review_sha256": plan.sha256,
        "previous_installation_id": previous,
    }


def _handle_preflight_group(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("edits",), ("previous_ids", "removals", "allow_experimental"))
    allow_experimental = _flag(data, "allow_experimental")
    raw_entries = data["edits"]
    removals = _removal_entries(data["removals"], minimum=1) if "removals" in data and data["removals"] else []
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError("Choose at least one edited display for preflight_group.")
    if removals:
        if not 2 <= len(raw_entries) + len(removals) <= 16:
            raise ValueError("Choose 2 to 16 connectors including at least one edited display.")
    elif not 2 <= len(raw_entries) <= 16:
        raise ValueError("A display group requires 2 to 16 reviewed connectors.")

    edits: list[system.DisplayEdit] = []
    for entry in raw_entries:
        item = _fields(entry, ("connector", "original_hex"), ("candidate_hex", "edid_hex"))
        connector = item["connector"]
        validate_connector(connector)
        original = _decode_edid_hex(item, "original_hex")
        candidate = _decode_candidate_hex(item)
        edits.append(system.DisplayEdit(connector, original, candidate))

    raw_previous = data.get("previous_ids") or {}
    if not isinstance(raw_previous, dict) or not all(isinstance(k, str) for k in raw_previous):
        raise ValueError("previous_ids must map selected connectors to installation IDs")
    edit_connectors = {edit.connector for edit in edits}
    if set(raw_previous) - edit_connectors:
        raise ValueError("previous_ids must map selected connectors to installation IDs")
    previous_ids = {name: _installation_id(value) for name, value in raw_previous.items()}
    if len(set(previous_ids.values())) != len(previous_ids):
        raise ValueError("Choose distinct prior installation IDs")

    connectors = [edit.connector for edit in edits] + [name for name, _ in removals]
    if len(set(connectors)) != len(connectors):
        raise ValueError("Choose distinct connectors for installation and removal")
    if set(previous_ids.values()).intersection(identifier for _, identifier in removals):
        raise ValueError("Each replacement and removal needs a distinct installation ID")

    for edit in edits:
        if _read_connector_edid(edit.connector) != edit.original:
            raise _HelperStatusError(
                409,
                "confirmation_refused",
                f"The display on {edit.connector} changed. Read it again.",
            )

    options: dict[str, Any] = {"removals": removals} if removals else {}
    if allow_experimental:
        options["allow_experimental"] = True
    plan = persist.preflight_group(edits, previous_ids=previous_ids, **options)
    planned = [
        {
            "connector": edit.connector,
            "paths": [str(p) for p in persist.planned_paths(edit.connector, "systemd", grace=True)],
            **(
                {"previous_installation_id": previous_ids[edit.connector]}
                if edit.connector in previous_ids
                else {}
            ),
        }
        for edit in edits
    ]
    return {
        "plan_sha256": plan,
        "displays": planned,
    }


def _handle_persist_status(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("connector",), ("loaded_hex", "include_pre_install"))
    connector = data["connector"]
    validate_connector(connector)
    loaded_hex: str | None = None
    if "loaded_hex" in data and data["loaded_hex"] is not None:
        loaded_hex = _decode_edid_hex(data, "loaded_hex").hex()
    include_pre_install = _flag(data, "include_pre_install", default=False)
    status = persist.get_persistence_status(
        connector,
        loaded_hex=loaded_hex,
        include_pre_install=include_pre_install,
    )
    return {"connector": connector, **status}


def _handle_list_installations(payload: dict[str, Any]) -> dict[str, Any]:
    _fields(payload, ())
    return {"connectors": persist.list_installations()}


def _handle_installation_original(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("connector", "installation_id", "sha256"))
    connector = data["connector"]
    validate_connector(connector)
    installation_id = _installation_id(data["installation_id"])
    expected_sha256 = _sha256_hex(data["sha256"], field="sha256")
    state = persist.get_persistence_status(connector, include_pre_install=True)
    if (
        not state.get("pre_install_hex")
        or state.get("installation_id") != installation_id
        or state.get("pre_install_sha256") != expected_sha256
    ):
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The installation changed or its backup is unavailable. Refresh the installation status.",
        )
    return {
        "connector": connector,
        "installation_id": state["installation_id"],
        "sha256": state["pre_install_sha256"],
        "edid_hex": state["pre_install_hex"],
    }


def _handle_override_status(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("connector",), ("sha256",))
    connector = data["connector"]
    validate_connector(connector)
    expected_sha256 = _optional_sha256(data, "sha256")
    current = system.override_status(connector, allow_empty=True)
    result: dict[str, Any] = current.summary(connector)
    if expected_sha256 is not None:
        if current.override is None or result["override_sha256"] != expected_sha256:
            raise _HelperStatusError(
                409,
                "confirmation_refused",
                "The temporary override changed or was cleared. Check the display sources again.",
            )
        from .parser import parse_edid

        parse_edid(current.override)
        result["override_hex"] = current.override.hex()
    return result


def _handle_validate_delivery(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("connector", "active_hex", "candidate_hex"), ("allow_experimental",))
    connector = data["connector"]
    validate_connector(connector)
    active = _decode_edid_hex(data, "active_hex")
    candidate = _decode_edid_hex(data, "candidate_hex")
    if _flag(data, "allow_experimental"):
        return {"replacement_id": validate_delivery(connector, active, candidate, allow_experimental=True)}
    return {"replacement_id": validate_delivery(connector, active, candidate)}


def _handle_signal_read(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("connector",))
    connector = data["connector"]
    validate_connector(connector)
    return _read_live_signal(connector).to_dict()


def _handle_preflight_removal(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(payload, ("removals",))
    entries = _removal_entries(data["removals"], minimum=2)
    review_sha256 = persist.preflight_removal(entries)
    return {
        "review_sha256": review_sha256,
        "removals": [{"connector": name, "installation_id": ident} for name, ident in entries],
    }


def _handle_preflight_reset_all(payload: dict[str, Any]) -> dict[str, Any]:
    _fields(payload, ())
    report = persist.preflight_reset_all()
    return _serialize_reset_report(report, dry_run=True)


def _verify_recovery_hashes(
    saved: system.OverrideSnapshot,
    current: system.OverrideStatus,
    *,
    expected_candidate: str | None,
    expected_original: str | None,
    expected_override: str | None,
) -> None:
    if expected_candidate is not None and (
        not saved.activate or not hmac.compare_digest(digest(saved.applied), expected_candidate)
    ):
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The original trial backup changed. Check the recorded backup files.",
        )
    if expected_original is not None:
        actual_original = digest(current.original) if current.original else ""
        if not hmac.compare_digest(actual_original, expected_original):
            raise _HelperStatusError(
                409,
                "confirmation_refused",
                "The current display changed since review. Review recovery again.",
            )
    if expected_override is not None:
        actual_override = digest(current.override) if current.override is not None else ""
        if not hmac.compare_digest(actual_override, expected_override):
            raise _HelperStatusError(
                409,
                "confirmation_refused",
                "The current override changed since review. Review recovery again.",
            )


def _handle_restore_override(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(
        payload,
        ("connector", "backup_path", "metadata_sha256"),
        (
            "verify_returned",
            "activate",
            "expected_override_sha256",
            "expected_original_sha256",
            "expected_candidate_sha256",
        ),
    )
    connector = data["connector"]
    saved = _load_verified_snapshot(connector, data["backup_path"], data["metadata_sha256"])
    activate = _flag(data, "activate", default=False)
    expected_candidate = _optional_sha256(data, "expected_candidate_sha256")
    expected_original = _optional_sha256_or_empty(data, "expected_original_sha256")
    expected_override = _optional_sha256_or_empty(data, "expected_override_sha256")
    current = system.review_restore_override(saved, activate=activate)
    _verify_recovery_hashes(
        saved,
        current,
        expected_candidate=expected_candidate,
        expected_original=expected_original,
        expected_override=expected_override,
    )
    prior_slot = current.override == saved.previous
    returned = prior_slot and current.original == saved.original
    if "verify_returned" in data:
        requested_returned = _flag(data, "verify_returned")
        if requested_returned and not (returned and saved.activate):
            raise _HelperStatusError(
                409,
                "confirmation_refused",
                "The previous display settings could not be verified as returned.",
            )
        verify_returned = requested_returned
    else:
        verify_returned = returned and saved.activate

    system.restore_override(
        saved,
        confirm=True,
        activate=activate,
        reviewed=current,
        verify_returned=verify_returned,
    )
    return {
        "connector": connector,
        "action": "restore",
        "dry_run": False,
        "recovery_verified": True,
        "backup_path": str(saved.backup_path),
        "edid_sha256": digest(saved.original),
        "override_sha256": digest(saved.previous) if saved.previous else None,
    }


def _handle_bypass_override(payload: dict[str, Any]) -> dict[str, Any]:
    data = _fields(
        payload,
        ("connector", "backup_path", "metadata_sha256"),
        ("expected_override_sha256", "expected_original_sha256", "expected_candidate_sha256"),
    )
    connector = data["connector"]
    saved = _load_verified_snapshot(connector, data["backup_path"], data["metadata_sha256"])
    expected_candidate = _optional_sha256(data, "expected_candidate_sha256")
    expected_original = _optional_sha256_or_empty(data, "expected_original_sha256")
    expected_override = _optional_sha256_or_empty(data, "expected_override_sha256")
    bypass = system.review_bypass(connector)
    if bypass.endpoint != saved.endpoint:
        raise _HelperStatusError(
            409,
            "confirmation_refused",
            "The trial connector changed. Review the display again.",
        )
    _verify_recovery_hashes(
        saved,
        bypass.current,
        expected_candidate=expected_candidate,
        expected_original=expected_original,
        expected_override=expected_override,
    )
    observed, backup = system.bypass_override(bypass, confirm=True, retained=saved)
    return {
        "connector": connector,
        "action": "bypass",
        "dry_run": False,
        "recovery_verified": True,
        "backup_path": str(backup),
        "edid_sha256": digest(observed.original),
        "override_sha256": None,
    }


def _authoritative_invoker_uid() -> int | None:
    uid, _ = resolve_authoritative_invoker_uid()
    return uid


def _parse_trial_options(data: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    auth_uid, pkexec_blocked = resolve_authoritative_invoker_uid()
    clear_quarantine = _flag(data, "clear_quarantine", default=False)

    raw_session_uid: int | None = None
    if "session_uid" in data and data["session_uid"] is not None:
        raw_uid = data["session_uid"]
        if type(raw_uid) is not int or raw_uid <= 0:
            raise ValueError("session_uid must be a positive integer.")
        raw_session_uid = raw_uid

    filtered_env: dict[str, str] | None = None
    if "session_env" in data and data["session_env"] is not None:
        raw_env = data["session_env"]
        if not isinstance(raw_env, dict):
            raise ValueError("session_env must be a JSON object mapping strings to strings.")
        filtered_env = {}
        for key, value in raw_env.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("session_env keys and values must be strings.")
            if "\x00" in value or len(value) > _MAX_SESSION_ENV_VALUE_CHARS:
                raise ValueError(f"Invalid value for session_env key {key!r}.")
            if key in _ALLOWED_SESSION_ENV and valid_session_env_value(key, value):
                filtered_env[key] = value

    if pkexec_blocked:
        return None, clear_quarantine

    session_uid: int | None = raw_session_uid
    if auth_uid is not None:
        if raw_session_uid is not None and raw_session_uid != auth_uid:
            raise ValueError("session_uid must match the invoking user.")
        session_uid = auth_uid

    session_context: dict[str, Any] | None = None
    if session_uid is not None or filtered_env is not None:
        session_context = {}
        if session_uid is not None:
            session_context["session_uid"] = session_uid
        if filtered_env is not None:
            session_context["session_env"] = filtered_env

    return session_context, clear_quarantine


def _parse_trial_edits(op: str, payload: dict[str, Any]) -> tuple[list[system.DisplayEdit], int]:
    data = _fields(
        payload,
        ("edits",),
        ("timeout_seconds", "session_uid", "session_env", "clear_quarantine", "allow_experimental"),
    )
    allow_experimental = _flag(data, "allow_experimental")
    raw_edits = data["edits"]
    if not isinstance(raw_edits, list):
        raise ValueError("edits must be a list of display edits.")
    if op == "write_trial" and len(raw_edits) != 1:
        raise ValueError("write_trial requires exactly one display edit.")
    if op == "write_group_trial" and not 2 <= len(raw_edits) <= 16:
        raise ValueError("write_group_trial requires 2 to 16 display edits.")

    default_timeout = 15 if op == "write_trial" else 30
    timeout_seconds = data.get("timeout_seconds", default_timeout)
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 120:
        raise ValueError("timeout_seconds must be an integer from 1 through 120.")

    edits: list[system.DisplayEdit] = []
    seen: set[str] = set()
    for entry in raw_edits:
        item = _fields(
            entry,
            ("connector", "original_hex"),
            ("candidate_hex", "edid_hex", "expected_override_hex"),
        )
        connector = item["connector"]
        validate_connector(connector)
        if connector in seen:
            raise ValueError("A display trial requires distinct connectors.")
        seen.add(connector)
        original = _decode_edid_hex(item, "original_hex")
        candidate = _decode_candidate_hex(item)

        expected_override: bytes | None = None
        if "expected_override_hex" in item and item["expected_override_hex"] is not None:
            raw_override = item["expected_override_hex"]
            expected_override = b"" if raw_override == "" else _decode_edid_hex(item, "expected_override_hex")

        if allow_experimental:
            system.validate_connector_candidate(connector, original, candidate, allow_experimental=True)
        else:
            system.validate_connector_candidate(connector, original, candidate)
        edits.append(system.DisplayEdit(connector, original, candidate, expected_override))
    return edits, timeout_seconds


@contextmanager
def _enter_live_trial(
    op: str,
    edits: list[system.DisplayEdit],
    timeout_seconds: int,
    *,
    session_context: dict[str, Any] | None = None,
    clear_quarantine: bool = False,
    allow_experimental: bool = False,
) -> Iterator[tuple[list[system.OverrideSnapshot], Callable[[], None]]]:
    watchdog_timeout = float(timeout_seconds)
    if op == "write_trial":
        edit = edits[0]
        params = inspect.signature(system.write_trial).parameters
        extra: dict[str, Any] = {}
        if "trial_timeout" in params:
            extra["trial_timeout"] = watchdog_timeout
        if session_context is not None and "session_context" in params:
            extra["session_context"] = session_context
        if clear_quarantine and "clear_quarantine" in params:
            extra["clear_quarantine"] = True
        if allow_experimental and "allow_experimental" in params:
            extra["allow_experimental"] = True
        with system.write_trial(
            edit.connector,
            edit.candidate,
            confirm=True,
            activate=True,
            expected_original=edit.original,
            expected_override=edit.expected_override,
            **extra,
        ) as (snapshot, keep):
            yield [snapshot], keep
    else:
        params = inspect.signature(system.write_group_trial).parameters
        extra = {}
        if "trial_timeout" in params:
            extra["trial_timeout"] = watchdog_timeout
        if session_context is not None and "session_context" in params:
            extra["session_context"] = session_context
        if clear_quarantine and "clear_quarantine" in params:
            extra["clear_quarantine"] = True
        if allow_experimental and "allow_experimental" in params:
            extra["allow_experimental"] = True
        with system.write_group_trial(edits, confirm=True, **extra) as result:
            yield result


def _read_fd_line(fd: int, *, max_bytes: int, deadline: float | None = None) -> bytes | None:
    """Read one exact newline-terminated line from a POSIX fd without buffering past newline."""
    buf = bytearray()
    blocking: bool | None = None
    if deadline is not None:
        with suppress(OSError):
            blocking = os.get_blocking(fd)
            if blocking:
                os.set_blocking(fd, False)
    try:
        while len(buf) <= max_bytes:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                ready, _, _ = select.select([fd], [], [], remaining)
                if not ready:
                    return None
            try:
                chunk = os.read(fd, 1)
            except (BlockingIOError, InterruptedError):
                continue
            if not chunk:
                return bytes(buf) if buf else None
            if chunk == b"\n":
                return bytes(buf)
            buf.extend(chunk)
        raise _HelperStatusError(
            413,
            "payload_too_large",
            "Polkit helper request exceeds the maximum payload size.",
        )
    finally:
        if blocking:
            with suppress(OSError):
                os.set_blocking(fd, True)


def _decision_grace_seconds(timeout_seconds: int) -> float:
    return min(_DECISION_GRACE_SECONDS, float(timeout_seconds) * 0.2)


def _stream_fd_or_none(stream: TextIO | None) -> int | None:
    if stream is None or os.name != "posix":
        return None
    try:
        fd = stream.fileno()
    except (AttributeError, io.UnsupportedOperation, OSError, ValueError):
        return None
    return fd if isinstance(fd, int) else None


def _emit_bounded(
    stream: TextIO,
    message: dict[str, Any],
    *,
    deadline: float,
    allow_drop: bool = False,
    stdin_fd: int | None = None,
) -> Literal["ok", "dropped", "broken"]:
    """Emit one JSON line without blocking past deadline on a full POSIX pipe."""
    out_fd = _stream_fd_or_none(stream)
    if out_fd is None:
        try:
            _emit(stream, message)
        except OSError:
            return "broken"
        return "ok"

    raw = (json.dumps(message, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    view = memoryview(raw)
    sent = 0
    orig_blocking: bool | None = None
    with suppress(OSError):
        orig_blocking = os.get_blocking(out_fd)
        if orig_blocking:
            os.set_blocking(out_fd, False)
    drop_deadline = min(deadline, time.monotonic() + _SIGNAL_WRITE_WAIT_SECONDS) if allow_drop else deadline
    try:
        while sent < len(raw):
            try:
                written = os.write(out_fd, view[sent:])
            except BlockingIOError:
                written = 0
            except InterruptedError:
                continue
            except OSError:
                return "broken"
            if written > 0:
                sent += written
                continue
            now = time.monotonic()
            limit = drop_deadline if (allow_drop and sent == 0) else deadline
            remaining = limit - now
            if remaining <= 0:
                return "dropped" if (allow_drop and sent == 0) else "broken"
            r_watch = [stdin_fd] if (allow_drop and sent == 0 and stdin_fd is not None) else []
            try:
                ready_r, ready_w, _ = select.select(r_watch, [out_fd], [], remaining)
            except InterruptedError:
                continue
            except (OSError, ValueError):
                return "broken"
            if ready_r and allow_drop and sent == 0:
                return "dropped"
            if not ready_w:
                return "dropped" if (allow_drop and sent == 0) else "broken"
        return "ok"
    finally:
        if orig_blocking:
            with suppress(OSError):
                os.set_blocking(out_fd, True)


def _invoke_refresh_callback(
    callback: Callable[..., dict[str, Any]],
    stop_at: float,
    should_stop: Callable[[], bool],
) -> dict[str, Any]:
    sig = inspect.signature(callback)
    positional = [
        param
        for param in sig.parameters.values()
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(param.kind is inspect.Parameter.VAR_POSITIONAL for param in sig.parameters.values())
    if has_varargs or len(positional) >= 2:
        result = callback(stop_at, should_stop)
    elif len(positional) == 1:
        result = callback(stop_at)
    else:
        result = callback()
    return result if isinstance(result, dict) else {}


def _build_signal_event(refreshed: dict[str, Any], req_id: int | None) -> dict[str, Any]:
    data: dict[str, Any] = {"signals": refreshed}
    if req_id is not None:
        data["req_id"] = req_id
    return {"ok": True, "event": "signal", "data": data}


def _drain_fd(fd: int) -> None:
    while True:
        try:
            chunk = os.read(fd, 64)
        except InterruptedError:
            continue
        except OSError:
            break
        if not chunk:
            break


def _wait_for_trial_decision(
    stdin_stream: TextIO,
    timeout_seconds: int,
    *,
    grace_seconds: float = 0.0,
    emitted_monotonic: float | None = None,
    on_refresh_signal: Callable[..., dict[str, Any]] | None = None,
    on_record_mode_switch: Callable[[str, dict[str, Any]], tuple[bool, str | None]] | None = None,
    on_clear_mode_switch: Callable[[str], tuple[bool, str | None]] | None = None,
    stdout_stream: TextIO | None = None,
) -> str:
    """Wait until deadline for keep/undo (serving optional refresh/mode-switch); else revert."""
    base_monotonic = time.monotonic() if emitted_monotonic is None else float(emitted_monotonic)
    deadline = base_monotonic + float(timeout_seconds) + grace_seconds
    min_rem = min(_REFRESH_MIN_REMAINING_SECONDS, float(timeout_seconds) * 0.25)
    fd = _stream_fd_or_none(stdin_stream)

    last_refresh_started: float | None = None
    refresh_count = 0

    def _handle_mode_switch(parsed: dict[str, Any]) -> bool:
        if stdout_stream is None or time.monotonic() >= deadline:
            return False
        if on_record_mode_switch is None:
            status = _emit_bounded(
                stdout_stream,
                {
                    "ok": False,
                    "event": "mode_switch_recorded",
                    "error": "Mode switch recording is not supported for this session.",
                },
                deadline=deadline,
            )
            return status == "ok"
        try:
            validated = validate_record_mode_switch_command(parsed)
        except ValueError as exc:
            status = _emit_bounded(
                stdout_stream,
                {
                    "ok": False,
                    "event": "mode_switch_recorded",
                    "error": _clean_error_detail(exc),
                },
                deadline=deadline,
            )
            return status == "ok"
        try:
            ok, err_msg = on_record_mode_switch(validated["connector"], validated["mode_switch"])
        except Exception as exc:
            ok = False
            err_msg = _clean_error_detail(exc)
        reply: dict[str, Any] = {"ok": True, "event": "mode_switch_recorded"} if ok else {
            "ok": False,
            "event": "mode_switch_recorded",
            "error": err_msg or "Failed to record mode switch.",
        }
        return _emit_bounded(stdout_stream, reply, deadline=deadline) == "ok"

    def _handle_clear_mode_switch(parsed: dict[str, Any]) -> bool:
        if stdout_stream is None or time.monotonic() >= deadline:
            return False
        if on_clear_mode_switch is None:
            status = _emit_bounded(
                stdout_stream,
                {
                    "ok": False,
                    "event": "mode_switch_cleared",
                    "error": "Mode switch clear is not supported for this session.",
                },
                deadline=deadline,
            )
            return status == "ok"
        try:
            cmd_obj = _fields(parsed, ("command", "connector"))
            conn = cmd_obj["connector"]
            if not isinstance(conn, str):
                raise ValueError("connector must be a string")
            validate_connector(conn)
        except ValueError as exc:
            status = _emit_bounded(
                stdout_stream,
                {
                    "ok": False,
                    "event": "mode_switch_cleared",
                    "error": _clean_error_detail(exc),
                },
                deadline=deadline,
            )
            return status == "ok"
        try:
            ok, err_msg = on_clear_mode_switch(conn)
        except Exception as exc:
            ok = False
            err_msg = _clean_error_detail(exc)
        reply: dict[str, Any] = {"ok": True, "event": "mode_switch_cleared"} if ok else {
            "ok": False,
            "event": "mode_switch_cleared",
            "error": err_msg or "Failed to clear mode switch.",
        }
        return _emit_bounded(stdout_stream, reply, deadline=deadline) == "ok"

    def _parse_refresh_req_id(parsed: dict[str, Any]) -> tuple[bool, int | None]:
        try:
            cmd_obj = _fields(parsed, ("command",), ("req_id",))
        except ValueError:
            return False, None
        if "req_id" not in cmd_obj or cmd_obj["req_id"] is None:
            return True, None
        raw_id = cmd_obj["req_id"]
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or not 0 < raw_id <= 1_000_000_000:
            return False, None
        return True, raw_id

    if fd is None:
        while True:
            if time.monotonic() >= deadline:
                return "undo"
            try:
                line = stdin_stream.readline(_MAX_DECISION_LINE_BYTES + 1)
            except OSError:
                return "undo"
            if not line or len(line.encode("utf-8")) > _MAX_DECISION_LINE_BYTES or time.monotonic() >= deadline:
                return "undo"
            try:
                parsed = _strict_json(line, max_bytes=_MAX_DECISION_LINE_BYTES)
            except (ValueError, _HelperStatusError):
                return "undo"
            if not isinstance(parsed, dict) or not all(isinstance(k, str) for k in parsed):
                return "undo"
            command = parsed.get("command")
            if command == "record_mode_switch":
                if not _handle_mode_switch(parsed):
                    return "undo"
                continue
            if command == "clear_mode_switch":
                if not _handle_clear_mode_switch(parsed):
                    return "undo"
                continue
            if command in ("keep", "undo"):
                try:
                    _fields(parsed, ("command",))
                except ValueError:
                    return "undo"
                if command == "keep":
                    return "keep" if time.monotonic() < deadline else "undo"
                return "undo"
            if command == "refresh_signal" and on_refresh_signal is not None and stdout_stream is not None:
                valid_req, req_id = _parse_refresh_req_id(parsed)
                if not valid_req:
                    return "undo"
                now = time.monotonic()
                in_cooldown = (
                    last_refresh_started is not None
                    and (now - last_refresh_started) < _REFRESH_COOLDOWN_SECONDS
                )
                if deadline - now <= min_rem or refresh_count >= _MAX_REFRESHES_PER_TRIAL or in_cooldown:
                    refreshed: dict[str, Any] = {}
                else:
                    last_refresh_started = now
                    refresh_count += 1
                    stop_at = deadline - min_rem
                    try:
                        refreshed = _invoke_refresh_callback(on_refresh_signal, stop_at, lambda: False)
                    except Exception:
                        refreshed = {}
                if _emit_bounded(stdout_stream, _build_signal_event(refreshed, req_id), deadline=deadline) == "broken":
                    return "undo"
                continue
            return "undo"

    # POSIX path: run debugfs refreshes in a bounded background worker so stdin keep/undo
    # and the fixed rollback deadline are never delayed by slow kernel debugfs reads.
    notify_r: int | None = None
    notify_w: int | None = None
    try:
        notify_r, notify_w = os.pipe()
        os.set_blocking(notify_r, False)
        os.set_blocking(notify_w, False)
    except OSError:
        if notify_r is not None:
            with suppress(OSError):
                os.close(notify_r)
            notify_r = None
        if notify_w is not None:
            with suppress(OSError):
                os.close(notify_w)
            notify_w = None

    refresh_lock = threading.Lock()
    refresh_busy = False
    active_token = 0
    active_cancel: threading.Event | None = None
    pending_refresh: tuple[int, int | None, float] | None = None
    completed_result: tuple[int, int | None, dict[str, Any]] | None = None
    notify_w_box: list[int | None] = [notify_w]
    stdin_fd_box: list[int | None] = [fd]

    orig_stdin_blocking: bool | None = None
    with suppress(OSError):
        orig_stdin_blocking = os.get_blocking(fd)
        if orig_stdin_blocking:
            os.set_blocking(fd, False)

    stdin_buf = bytearray()
    stdin_eof = False

    def _emit_signal_reply(refreshed: dict[str, Any], req_id: int | None) -> bool:
        if stdout_stream is None:
            return False
        status = _emit_bounded(
            stdout_stream,
            _build_signal_event(refreshed, req_id),
            deadline=deadline,
            allow_drop=True,
            stdin_fd=fd,
        )
        return status != "broken"

    def _cancel_active_refresh() -> None:
        nonlocal active_cancel, pending_refresh, completed_result
        if active_cancel is not None:
            active_cancel.set()
            active_cancel = None
        with refresh_lock:
            pending_refresh = None
            completed_result = None

    def _flush_completed_refresh() -> bool:
        nonlocal pending_refresh, completed_result
        with refresh_lock:
            result_item = completed_result
            completed_result = None
            if result_item is not None and pending_refresh is not None and result_item[0] == pending_refresh[0]:
                pending_refresh = None
            else:
                result_item = None
        if result_item is None:
            return True
        if time.monotonic() >= deadline:
            return False
        return _emit_signal_reply(result_item[2], result_item[1])

    def _spawn_refresh(callback: Callable[..., dict[str, Any]], req_id: int | None, stop_at: float) -> None:
        nonlocal refresh_busy, active_token, active_cancel, pending_refresh, completed_result
        cancel_ev = threading.Event()
        with refresh_lock:
            active_token += 1
            my_token = active_token
            refresh_busy = True
            active_cancel = cancel_ev
            pending_refresh = (my_token, req_id, stop_at)
            completed_result = None

        def _should_stop() -> bool:
            if cancel_ev.is_set():
                return True
            with refresh_lock:
                sfd = stdin_fd_box[0]
                if sfd is None:
                    return True
                try:
                    ready, _, _ = select.select([sfd], [], [], 0)
                    return bool(ready)
                except (OSError, ValueError):
                    return True

        def _worker() -> None:
            nonlocal refresh_busy, completed_result
            try:
                refreshed = _invoke_refresh_callback(callback, stop_at, _should_stop)
            except Exception:
                refreshed = {}
            with refresh_lock:
                refresh_busy = False
                if pending_refresh is not None and pending_refresh[0] == my_token and not cancel_ev.is_set():
                    completed_result = (my_token, req_id, refreshed)
                wfd = notify_w_box[0]
                if wfd is not None:
                    with suppress(OSError):
                        os.write(wfd, b"\x01")

        thread = threading.Thread(target=_worker, name="edid-polkit-signal-refresh", daemon=True)
        thread.start()

    try:
        while True:
            now = time.monotonic()
            if now >= deadline:
                return "undo"

            newline_idx = stdin_buf.find(b"\n")
            has_line = newline_idx != -1 or (stdin_eof and bool(stdin_buf))

            if not has_line:
                if not _flush_completed_refresh():
                    return "undo"
                if pending_refresh is not None and time.monotonic() >= pending_refresh[2]:
                    expired_req_id = pending_refresh[1]
                    _cancel_active_refresh()
                    if time.monotonic() >= deadline or not _emit_signal_reply({}, expired_req_id):
                        return "undo"
                    continue
                if stdin_eof:
                    return "undo"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return "undo"
                wait_timeout = (
                    max(0.0, min(remaining, pending_refresh[2] - time.monotonic()))
                    if pending_refresh is not None
                    else remaining
                )
                r_watch = [fd, notify_r] if notify_r is not None else [fd]
                try:
                    ready_r, _, _ = select.select(r_watch, [], [], wait_timeout)
                except InterruptedError:
                    continue
                except (OSError, ValueError):
                    return "undo"
                if not ready_r:
                    had_pending = pending_refresh is not None
                    if not _flush_completed_refresh():
                        return "undo"
                    if pending_refresh is not None and time.monotonic() < deadline:
                        expired_req_id = pending_refresh[1]
                        _cancel_active_refresh()
                        if not _emit_signal_reply({}, expired_req_id):
                            return "undo"
                        continue
                    if had_pending and time.monotonic() < deadline:
                        continue
                    return "undo"
                if notify_r is not None and notify_r in ready_r:
                    _drain_fd(notify_r)
                if fd in ready_r:
                    try:
                        chunk = os.read(fd, 4096)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError:
                        return "undo"
                    if not chunk:
                        stdin_eof = True
                        if not stdin_buf:
                            return "undo"
                    else:
                        stdin_buf.extend(chunk)
                        if b"\n" not in stdin_buf and len(stdin_buf) > _MAX_DECISION_LINE_BYTES:
                            return "undo"
                continue

            if newline_idx != -1:
                if newline_idx > _MAX_DECISION_LINE_BYTES:
                    return "undo"
                raw_bytes = bytes(stdin_buf[:newline_idx])
                del stdin_buf[: newline_idx + 1]
            else:
                if len(stdin_buf) > _MAX_DECISION_LINE_BYTES:
                    return "undo"
                raw_bytes = bytes(stdin_buf)
                stdin_buf.clear()

            try:
                raw_text = raw_bytes.decode("utf-8")
                parsed = _strict_json(raw_text, max_bytes=_MAX_DECISION_LINE_BYTES)
            except (UnicodeDecodeError, ValueError, _HelperStatusError):
                return "undo"
            if not isinstance(parsed, dict) or not all(isinstance(k, str) for k in parsed):
                return "undo"
            command = parsed.get("command")
            if command in ("keep", "undo"):
                try:
                    _fields(parsed, ("command",))
                except ValueError:
                    return "undo"
                _cancel_active_refresh()
                if command == "keep":
                    return "keep" if time.monotonic() < deadline else "undo"
                return "undo"
            if command == "record_mode_switch":
                if not _handle_mode_switch(parsed):
                    return "undo"
                continue
            if command == "clear_mode_switch":
                if not _handle_clear_mode_switch(parsed):
                    return "undo"
                continue
            if command == "refresh_signal" and on_refresh_signal is not None and stdout_stream is not None:
                valid_req, req_id = _parse_refresh_req_id(parsed)
                if not valid_req:
                    return "undo"
                if not _flush_completed_refresh():
                    return "undo"
                now = time.monotonic()
                with refresh_lock:
                    busy = refresh_busy
                in_cooldown = (
                    last_refresh_started is not None
                    and (now - last_refresh_started) < _REFRESH_COOLDOWN_SECONDS
                )
                if (
                    busy
                    or notify_r is None
                    or deadline - now <= min_rem
                    or refresh_count >= _MAX_REFRESHES_PER_TRIAL
                    or in_cooldown
                ):
                    if not _emit_signal_reply({}, req_id):
                        return "undo"
                else:
                    last_refresh_started = now
                    refresh_count += 1
                    _spawn_refresh(on_refresh_signal, req_id, deadline - min_rem)
                continue
            return "undo"
    finally:
        if active_cancel is not None:
            active_cancel.set()
        with refresh_lock:
            stdin_fd_box[0] = None
            wfd = notify_w_box[0]
            notify_w_box[0] = None
            if wfd is not None:
                with suppress(OSError):
                    os.close(wfd)
        if notify_r is not None:
            with suppress(OSError):
                os.close(notify_r)
        if orig_stdin_blocking:
            with suppress(OSError):
                os.set_blocking(fd, True)


def handle_live_session(
    op: str,
    payload: dict[str, Any],
    *,
    stdin_stream: TextIO,
    stdout_stream: TextIO,
) -> int:
    """Validate and execute one operation in the root live helper scope."""
    if op not in LIVE_OPERATIONS:
        _emit_error(
            stdout_stream,
            _HelperStatusError(
                403,
                "scope_violation",
                f"Operation {op!r} is not permitted in the 'live' helper scope.",
            ),
        )
        return 1

    try:
        if op == "signal_read":
            result = _handle_signal_read(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "restore_override":
            result = _handle_restore_override(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "bypass_override":
            result = _handle_bypass_override(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "review_recovery":
            result = _handle_review_recovery(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "preflight_persist":
            result = _handle_preflight_persist(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "preflight_group":
            result = _handle_preflight_group(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "persist_status":
            result = _handle_persist_status(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "list_installations":
            result = _handle_list_installations(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "installation_original":
            result = _handle_installation_original(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "override_status":
            result = _handle_override_status(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "validate_delivery":
            result = _handle_validate_delivery(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "preflight_removal":
            result = _handle_preflight_removal(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        if op == "preflight_reset_all":
            result = _handle_preflight_reset_all(payload)
            _emit(stdout_stream, {"ok": True, "event": "result", "data": result})
            return 0

        edits, timeout_seconds = _parse_trial_edits(op, payload)
        session_context, clear_quarantine = _parse_trial_options(payload)
        allow_experimental = _flag(payload, "allow_experimental")
        signals_before = {edit.connector: _safe_read_live_signal(edit.connector) for edit in edits}
        retain = False

        trial_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
        with _enter_live_trial(
            op,
            edits,
            timeout_seconds,
            session_context=session_context,
            clear_quarantine=clear_quarantine,
            **trial_kw,
        ) as (snapshots, keep):
            active_connectors = frozenset(edit.connector for edit in edits)

            def _initial_signals() -> dict[str, Any]:
                initial: dict[str, Any] = {}
                for edit in edits:
                    before = signals_before.get(edit.connector)
                    after = _safe_read_live_signal(edit.connector)
                    diff = _safe_diff_signals(before, after) if before is not None and after is not None else None
                    initial[edit.connector] = {
                        "before": before.to_dict(include_kernel_modes=False) if before is not None else None,
                        "after": after.to_dict(include_kernel_modes=False) if after is not None else None,
                        "diff": diff.to_dict() if diff is not None else None,
                    }
                return initial

            def refresh_signals(
                stop_at: float,
                should_stop: Callable[[], bool] | None = None,
            ) -> dict[str, Any]:
                refreshed: dict[str, Any] = {}
                for edit in edits:
                    if time.monotonic() >= stop_at or (should_stop is not None and should_stop()):
                        break
                    before = signals_before.get(edit.connector)
                    after = _safe_read_live_signal(edit.connector)
                    diff = _safe_diff_signals(before, after) if before is not None and after is not None else None
                    refreshed[edit.connector] = {
                        "after": after.to_dict(include_kernel_modes=False) if after is not None else None,
                        "diff": diff.to_dict() if diff is not None else None,
                    }
                    if time.monotonic() >= stop_at or (should_stop is not None and should_stop()):
                        break
                return refreshed

            def record_mode_switch(connector: str, mode_switch: dict[str, Any]) -> tuple[bool, str | None]:
                if connector not in active_connectors:
                    return False, f"Connector {connector!r} is not part of this active trial."
                if not system.record_trial_mode_switch(keep, mode_switch):
                    return False, f"Could not record mode switch for {connector}."
                return True, None

            def clear_mode_switch(connector: str) -> tuple[bool, str | None]:
                if connector not in active_connectors:
                    return False, f"Connector {connector!r} is not part of this active trial."
                system.clear_trial_mode_switch(keep, connector)
                return True, None

            signals_payload = _initial_signals()
            grace_seconds = _decision_grace_seconds(timeout_seconds)
            emitted_monotonic = time.monotonic()
            pending_deadline = emitted_monotonic + float(timeout_seconds) + grace_seconds
            pending_status = _emit_bounded(
                stdout_stream,
                {
                    "ok": True,
                    "event": "pending",
                    "data": {
                        "snapshots": [_serialize_snapshot(snap) for snap in snapshots],
                        "signals": signals_payload,
                        "timeout_seconds": timeout_seconds,
                        "decision_grace_seconds": grace_seconds,
                        "emitted_monotonic": emitted_monotonic,
                        "deadline_monotonic": emitted_monotonic + float(timeout_seconds),
                    },
                },
                deadline=pending_deadline,
            )
            if pending_status == "ok" and (
                _wait_for_trial_decision(
                    stdin_stream,
                    timeout_seconds,
                    grace_seconds=grace_seconds,
                    emitted_monotonic=emitted_monotonic,
                    on_refresh_signal=refresh_signals,
                    on_record_mode_switch=record_mode_switch,
                    on_clear_mode_switch=clear_mode_switch,
                    stdout_stream=stdout_stream,
                )
                == "keep"
            ):
                keep()
                retain = True

        if retain:
            for edit in edits:
                if edit.original is not None:
                    persist.record_live_trial_witness(edit.connector, edit.original, edit.candidate)
            _emit_bounded(
                stdout_stream,
                {"ok": True, "event": "finished", "data": {"state": "kept"}},
                deadline=time.monotonic() + _FINAL_EVENT_WRITE_TIMEOUT_SECONDS,
            )
        else:
            replayed = [snap.connector for snap in snapshots if getattr(snap, "emergency_baseline_replayed", False)]
            finished_data: dict[str, Any] = {"state": "reverted"}
            reverted_ms = sorted(
                conn for conn in getattr(keep, "reverted_mode_switches", ()) if isinstance(conn, str)
            )
            if reverted_ms:
                finished_data["reverted_mode_switches"] = reverted_ms
            if replayed:
                finished_data["emergency_baseline_replayed"] = replayed
                finished_data["warning"] = system.format_baseline_replay_warning(replayed)
            _emit_bounded(
                stdout_stream,
                {"ok": True, "event": "finished", "data": finished_data},
                deadline=time.monotonic() + _FINAL_EVENT_WRITE_TIMEOUT_SECONDS,
            )
        return 0
    except BaseException as exc:
        status_code, code, message, extra = _failure_details(exc)
        _emit_bounded(
            stdout_stream,
            {
                "ok": False,
                "event": "error",
                "status_code": status_code,
                "code": code,
                "error": message,
                "data": extra,
            },
            deadline=time.monotonic() + _FINAL_EVENT_WRITE_TIMEOUT_SECONDS,
        )
        return 1


def _read_request_line(scope: PolkitScope, stdin_stream: TextIO) -> str:
    """Read the initial JSON request line without over-buffering live interactive stdin."""
    if scope == "live" and os.name == "posix":
        try:
            fd: int | None = stdin_stream.fileno()
        except (AttributeError, io.UnsupportedOperation, OSError, ValueError):
            fd = None
        if fd is not None:
            raw_bytes = _read_fd_line(fd, max_bytes=MAX_HELPER_REQUEST_BYTES)
            if raw_bytes is None:
                raise ValueError("Empty helper request.")
            try:
                return raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError("Expected UTF-8 JSON request.") from exc

    line = stdin_stream.readline(MAX_HELPER_REQUEST_BYTES + 1)
    if not line:
        raise ValueError("Empty helper request.")
    if len(line.encode("utf-8")) > MAX_HELPER_REQUEST_BYTES:
        raise _HelperStatusError(
            413,
            "payload_too_large",
            "Polkit helper request exceeds the maximum payload size.",
        )
    return line


@contextmanager
def _isolated_protocol_stdout(stdout_stream: TextIO | None) -> Iterator[TextIO]:
    """Keep protocol JSON on the original fd 1 while silencing stray prints to stdout."""
    if stdout_stream is not None:
        yield stdout_stream
        return
    saved_sys_stdout = sys.stdout
    with suppress(Exception):
        sys.stdout.flush()
    try:
        proto_fd = os.dup(1)
    except OSError:
        yield sys.stdout
        return
    restore_fd: int | None = None
    devnull_fd: int | None = None
    proto_stream: TextIO | None = None
    try:
        restore_fd = os.dup(1)
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull_fd, 1)
        os.close(devnull_fd)
        devnull_fd = None
        with open(os.devnull, "w", encoding="utf-8") as devnull_stream:
            sys.stdout = devnull_stream
            try:
                proto_stream = os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)
                proto_fd = -1
                yield proto_stream
            finally:
                sys.stdout = saved_sys_stdout
    finally:
        if proto_stream is not None:
            with suppress(OSError):
                proto_stream.flush()
            with suppress(OSError):
                proto_stream.close()
        elif proto_fd >= 0:
            with suppress(OSError):
                os.close(proto_fd)
        if devnull_fd is not None:
            with suppress(OSError):
                os.close(devnull_fd)
        if restore_fd is not None:
            with suppress(OSError):
                os.dup2(restore_fd, 1)
            with suppress(OSError):
                os.close(restore_fd)
        sys.stdout = saved_sys_stdout


def main(
    argv: list[str] | None = None,
    *,
    stdin_stream: TextIO | None = None,
    stdout_stream: TextIO | None = None,
) -> int:
    """Entry point for the scoped root Polkit helper."""
    inp = sys.stdin if stdin_stream is None else stdin_stream
    args = sys.argv[1:] if argv is None else list(argv)

    with _isolated_protocol_stdout(stdout_stream) as out:
        if len(args) != 1 or args[0] not in ("live", "persist"):
            _emit_error(
                out,
                _HelperStatusError(
                    400,
                    "invalid_scope",
                    "Expected a single Polkit helper scope: 'live' or 'persist'.",
                ),
            )
            return 1
        scope: PolkitScope = "live" if args[0] == "live" else "persist"

        if hasattr(os, "geteuid") and os.geteuid() != 0:
            _emit_error(
                out,
                _HelperStatusError(
                    403,
                    "permission_denied",
                    "Polkit helper must run with root privileges.",
                ),
            )
            return 1

        try:
            raw_line = _read_request_line(scope, inp)
            parsed = _strict_json(raw_line, max_bytes=MAX_HELPER_REQUEST_BYTES)
            request = _fields(parsed, ("op", "payload"))
            op = request["op"]
            payload = request["payload"]
            if not isinstance(op, str) or not op:
                raise ValueError("Request op must be a non-empty string.")
            if not isinstance(payload, dict) or not all(isinstance(k, str) for k in payload):
                raise ValueError("Request payload must be a JSON object.")
        except BaseException as exc:
            with suppress(BrokenPipeError):
                _emit_error(out, exc)
            return 1

        allowed = LIVE_OPERATIONS if scope == "live" else PERSIST_OPERATIONS
        if op not in allowed:
            with suppress(BrokenPipeError):
                _emit_error(
                    out,
                    _HelperStatusError(
                        403,
                        "scope_violation",
                        f"Operation {op!r} is not permitted in the {scope!r} helper scope.",
                    ),
                )
            return 1

        if scope == "live":
            return handle_live_session(op, payload, stdin_stream=inp, stdout_stream=out)

        try:
            result = handle_persist_request(op, payload)
        except BaseException as exc:
            with suppress(BrokenPipeError):
                _emit_error(out, exc)
            return 1

        with suppress(BrokenPipeError):
            _emit(out, {"ok": True, "event": "result", "data": result})
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
