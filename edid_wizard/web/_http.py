"""Authentication and strict request boundaries for the loopback-only editor."""

from __future__ import annotations

import errno
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from threading import Lock
from typing import Any, NoReturn, TypeVar

from flask import Flask, Response, abort, g, has_app_context, jsonify, request, session
from werkzeug.exceptions import HTTPException
from werkzeug.serving import WSGIRequestHandler

from .. import _polkit, system
from .._errors import (
    BootloaderInvocationError,
    ConfirmGateError,
    InitramfsRegenerateError,
    LockdownActiveError,
    NoSupportedBootloaderError,
    NoSupportedInitramfsError,
    PersistenceRollbackError,
    PersistError,
)
from .._lockdown import is_lockdown_permission_error
from .._logging import get_logger
from .._naming import validate_connector
from ..editor import MAX_PLAN_BYTES, strict_json
from ..interchange import MAX_INPUT_BYTES
from ..layout import MAX_EDID
from ..persist._io import encode_json
from ..persist._state import admin_cli
from ..system import OverrideRollbackError
from . import listener_config

logger = get_logger(__name__)
_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
    "Cache-Control": "no-store, max-age=0",
    "Cross-Origin-Resource-Policy": "same-origin",
}
DELIVERY = ("original_hex", "edid_hex", "origin", "review_token")
_SAFE_POLKIT_ERROR_KEYS: frozenset[str] = frozenset({
    "action",
    "activation",
    "apply_verified",
    "backup_path",
    "boot_targets",
    "cleared",
    "connector",
    "dry_run",
    "errno",
    "errors",
    "exit_code",
    "grace",
    "hint",
    "installation_id",
    "launched",
    "method",
    "oneshot",
    "path",
    "paths",
    "pending_confirmation",
    "planned_paths",
    "polkit_reason",
    "recovery_command",
    "recovery_entry",
    "recovery_preview_command",
    "recovery_verified",
    "review_sha256",
    "rollback_failed",
    "rolled_back",
    "trigger_fired",
})
_EXIT_CODE_RE = re.compile(r":\s*exit\s+(\d+)\b")
_REDACT_PATH_RE = re.compile(
    r"/(?:home|root|tmp|var/tmp|var/lib|private|mnt|media|opt|srv|run)/[^\s'\",;:)\]]+"
)
_SECRET_TERM_RE = re.compile(
    r"\b(?:password|passwd|passphrase|secret|token|cookie|authorization|csrf|api[_-]?key|private[_-]?key)\b",
    re.IGNORECASE,
)
_DIAGNOSTIC_TERM_RE = re.compile(
    r"(?:link[_ -]status|drm\.edid_firmware|\bdrm\b|\bedid\b|override|reprobe|baseline|readback|"
    r"\bforce\b|rollback|recovery|watchdog|symlink|bootloader|initramfs|\buki\b|sbctl|\bbls\b|"
    r"grub(?:by|2)?|systemd-boot|limine|refind|dracut|mkinitcpio|booster|update-initramfs|"
    r"rpm-ostree|ostree|steamos|immutable|read-only|cmdline|preset|rescue|firmware|\besp\b|\befi\b|"
    r"/boot|/etc/|/lib/firmware|/usr/lib/firmware|/sys/|exit\s+\d+|timed\s+out|executable\s+not\s+found|"
    r"permission|no\s+space|disk\s+full|kernel|unsigned|disagree|multiple|conflict|not\s+found|"
    r"unavailable|unsupported|refus|invalid|mismatch|missing|changed|connected|disconnected|empty|"
    r"lockdown|secure\s+boot)",
    re.IGNORECASE,
)
_PERMISSION_DIAGNOSTIC_RE = re.compile(
    r"(?:lockdown|debugfs|administrator|backup|install-polkit|sudo)",
    re.IGNORECASE,
)
_REFUSAL_TERM_RE = re.compile(
    r"\b(?:immutable|read-only|steamos|ostree|rpm-ostree|unsupported|refus\w*|unsigned|multiple|"
    r"disagree\w*|rescue|overrides\s+/etc/cmdline\.d|manual\s+drm\.edid_firmware|no\s+preset|"
    r"dynamic\s+preset|already\s+exists|conflict\w*)\b",
    re.IGNORECASE,
)
_ERRNO_MESSAGES: dict[int, str] = {
    errno.ENOSPC: "Not enough disk space to complete the operation (ENOSPC). Free space and check status.",
    errno.EROFS: "The target filesystem is read-only (EROFS). Check mount options or host immutability.",
    errno.EACCES: "Permission was denied by the operating system (EACCES). Check permissions before retrying.",
    errno.EPERM: "The operating system did not permit this operation (EPERM). Check lockdown or privileges.",
    errno.ELOOP: "Refused a symbolic link while accessing a system path (ELOOP).",
    errno.ESTALE: "A file changed during the operation (ESTALE). Refresh status and try again.",
    errno.EBUSY: "The target device or file is busy (EBUSY). Retry after other operations finish.",
    errno.ENOENT: "A required display or system file was not found (ENOENT).",
    errno.ENODEV: "The target display device is unavailable (ENODEV). Check the cable connection.",
    errno.ETIMEDOUT: "The system operation timed out (ETIMEDOUT). Check the current display state.",
    errno.ENAMETOOLONG: "A target path exceeded the operating system limit (ENAMETOOLONG).",
}
_T = TypeVar("_T")
_MAX_DIAGNOSTIC_LEN = 400
_MAX_ROLLBACK_DIAGNOSTIC_LEN = 2048
_RECOVERY_PATH_PREFIX = "/var/lib/edid-wizard/"


def is_permission_error(exc: BaseException) -> bool:
    """Return True for direct PermissionError or PersistError wrapping one."""
    return isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError)


def is_unlaunched_polkit_error(exc: BaseException) -> bool:
    """Return True only when Polkit definitely did not launch the privileged helper."""
    if isinstance(exc, _polkit.PolkitCancelledError):
        return True
    if isinstance(exc, _polkit.PolkitHelperError):
        return exc.code == "polkit_not_launched" or (
            exc.code == "polkit_unavailable" and exc.payload.get("launched") is False
        )
    return False


def is_pre_write_polkit_error(exc: BaseException) -> bool:
    """Return True only when a Polkit error explicitly proves no write or mutation started."""
    if is_unlaunched_polkit_error(exc):
        return True
    if isinstance(exc, _polkit.PolkitHelperError) and exc.status_code in (400, 403, 409):
        payload = exc.payload if isinstance(exc.payload, dict) else {}
        explicit_pre_write = (
            payload.get("launched") is False
            or payload.get("mutated") is False
            or payload.get("pre_write") is True
        )
        return (
            explicit_pre_write
            and payload.get("mutated") is not True
            and not payload.get("backup_path")
            and not payload.get("rollback_failed")
        )
    return False


def conflict(reason: str, message: str) -> NoReturn:
    """Abort with HTTP 409 and attach a structured conflict reason code."""
    if has_app_context():
        extra = dict(getattr(g, "error_extra", None) or {})
        extra["reason"] = reason
        g.error_extra = extra
    abort(409, message)


_FALLBACK_POLKIT_DETAILS: dict[str, str] = {
    "ready": "Desktop authentication (Polkit) is configured and ready.",
    "pkexec_missing": "The pkexec program is not installed on this system.",
    "policy_missing": "The EDID Wizard Polkit policy is not installed yet.",
    "policy_mismatch": "The installed EDID Wizard Polkit policy does not match this version.",
    "policy_unreadable": "The EDID Wizard Polkit policy could not be read.",
    "policy_untrusted": "The EDID Wizard Polkit policy has unsafe ownership or permissions.",
    "helpers_missing": "The EDID Wizard Polkit helper scripts are not installed yet.",
    "helpers_unreadable": "The EDID Wizard Polkit helper scripts could not be read.",
    "helpers_untrusted": "The EDID Wizard Polkit helper scripts have unsafe ownership or permissions.",
    "helpers_not_executable": "The EDID Wizard Polkit helper scripts are not executable.",
}
_POLKIT_REPAIR_REASONS: frozenset[str] = frozenset({
    "policy_missing",
    "policy_mismatch",
    "policy_unreadable",
    "policy_untrusted",
    "helpers_missing",
    "helpers_unreadable",
    "helpers_untrusted",
    "helpers_not_executable",
})
_READ_ONLY_SUDO_ENDPOINTS: frozenset[str] = frozenset({
    "api_installations",
    "api_persist_status",
    "api_read",
})
_MULTIPART_CSRF_ENDPOINTS: frozenset[str] = frozenset({
    "api_import",
    "api_import_complete",
    "api_import_defaults",
    "api_import_copy_extensions",
    "api_import_replace_extensions",
    "api_import_inf_extension",
    "api_import_cru_file_copy",
    "api_import_cru_extension_copy",
    "api_import_cru_indexed_copy",
    "api_session_leave",
})


def describe_polkit_reason_safe(reason: str | None) -> str | None:
    """Return plain-English guidance for a Polkit status reason without leaking private paths."""
    if not reason:
        return None
    describer = getattr(_polkit, "describe_polkit_reason", None)
    if callable(describer):
        try:
            detail = describer(reason)
        except Exception:
            detail = None
        if isinstance(detail, str) and detail.strip():
            return detail.strip()
    return _FALLBACK_POLKIT_DETAILS.get(
        reason,
        "Desktop authentication (Polkit) is not ready for this installation.",
    )


def _polkit_reason_info() -> tuple[str | None, str | None]:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return None, None
    try:
        reason = _polkit.polkit_status().reason
    except Exception:
        return None, None
    if not reason:
        return None, None
    return reason, describe_polkit_reason_safe(reason)


def _safe_polkit_reason() -> str | None:
    return _polkit_reason_info()[0]


def _default_sudo_command(cli: str) -> str:
    endpoint = request.endpoint or ""
    connector = (request.view_args or {}).get("connector") if request.view_args else None
    conn_arg = connector if isinstance(connector, str) and connector else "<connector>"
    commands: dict[str, str] = {
        "api_write": f"sudo {cli} write {conn_arg} <file> --dry-run",
        "api_write_group": f"sudo {cli} write-group <connector>=<file> ... --dry-run",
        "api_trial_recovery": f"sudo {cli} restore-override <backup> --dry-run",
        "api_persist": f"sudo {cli} persist {conn_arg} <file> --dry-run",
        "api_persist_group": f"sudo {cli} persist-group <connector>=<file> ... --dry-run",
        "api_unpersist": f"sudo {cli} unpersist {conn_arg} --dry-run",
        "api_unpersist_group": f"sudo {cli} unpersist-group <connector> ... --dry-run",
        "change_installation": (
            f"sudo {cli} unpersist {conn_arg} --dry-run"
            if request.path == "/api/unpersist"
            else f"sudo {cli} confirm {conn_arg} --dry-run"
        ),
        "retry_service_reload": f"sudo {cli} retry-service-reload {conn_arg} --dry-run",
        "api_reset_all": f"sudo {cli} reset-all --dry-run",
        "api_installations": f"sudo {cli} persist-status",
        "api_installations_verify": f"sudo {cli} persist-status",
        "api_persist_status": f"sudo {cli} persist-status {conn_arg}",
        "api_override_status": f"sudo {cli} override-status {conn_arg}",
        "api_installation_original": f"sudo {cli} persist-status {conn_arg}",
        "api_read": f"sudo {cli} read {conn_arg}",
        "api_signal_hardware": f"sudo {cli} status {conn_arg}",
    }
    return commands.get(endpoint, f"sudo {cli} persist-status")


def sudo_remediation(command: str | None = None) -> dict[str, Any]:
    """Build structured needs_sudo metadata with Polkit reason and runnable sudo command."""
    cli = admin_cli()
    cmd = command or getattr(g, "sudo_command", None) or _default_sudo_command(cli)
    reason, detail = _polkit_reason_info()
    out: dict[str, Any] = {"needs_sudo": True, "command": cmd}
    if reason is not None:
        out["polkit_reason"] = reason
    if detail is not None:
        out["polkit_detail"] = detail
    read_only = (request.endpoint or "") in _READ_ONLY_SUDO_ENDPOINTS
    ro_note = " Read-only status checks do not trigger a desktop Polkit prompt." if read_only else ""
    if reason in _POLKIT_REPAIR_REASONS:
        out["hint"] = (
            f"Check desktop authentication with `sudo {cli} install-polkit --dry-run`, "
            f"or run `{cmd}` in a terminal.{ro_note}"
        )
    elif reason == "pkexec_missing":
        out["hint"] = f"Install pkexec for desktop authentication, or run `{cmd}` in a terminal.{ro_note}"
    else:
        out["hint"] = f"Run `{cmd}` in a terminal with administrator access.{ro_note}"
    return out


def _redact_non_recovery_path(match: re.Match[str]) -> str:
    value = match.group(0)
    return value if value.startswith(_RECOVERY_PATH_PREFIX) else "<path>"


def _sanitize_public_text(
    text: str,
    exc: BaseException | None = None,
    *,
    default: str,
    preserve_recovery_paths: bool = False,
    max_len: int = _MAX_DIAGNOSTIC_LEN,
) -> str:
    """Redact private paths, exception filenames, and secret-bearing lines from public messages."""
    first_line = text.splitlines()[0].strip() if text else ""
    if not first_line or _SECRET_TERM_RE.search(first_line):
        return default
    if exc is not None:
        for attr in ("filename", "filename2"):
            filename = getattr(exc, attr, None)
            if isinstance(filename, (str, bytes)):
                fn_text = os.fsdecode(filename)
                if fn_text and not (preserve_recovery_paths and fn_text.startswith(_RECOVERY_PATH_PREFIX)):
                    first_line = first_line.replace(fn_text, "<path>")
    if preserve_recovery_paths:
        cleaned = _REDACT_PATH_RE.sub(_redact_non_recovery_path, first_line)
    else:
        cleaned = _REDACT_PATH_RE.sub("<path>", first_line)
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


def _plain_lockdown_message(exc: BaseException) -> str:
    """Translate raw kernel lockdown and CLI wording into plain browser-safe text."""
    default = (
        "Kernel lockdown blocks direct overrides. "
        "Choose Firmware at boot in Review installation to check support."
    )
    cleaned = _sanitize_public_text(str(exc), exc, default=default)
    cleaned = re.sub(r"\bkernel_lockdown\b", "kernel lockdown", cleaned)
    cleaned = re.sub(r"/sys/kernel/security/lockdown", "the system lockdown setting", cleaned)
    cleaned = re.sub(
        r"\b[Pp]review\s+--method[= ]firmware(?:\s+instead)?\.?",
        "Choose Firmware at boot in Review installation to check support.",
        cleaned,
    )
    cleaned = re.sub(
        r"--method[= ]firmware",
        "Firmware at boot in Review installation",
        cleaned,
    )
    return cleaned


def _safe_diagnostic_message(
    exc: BaseException,
    *,
    default: str,
    pattern: re.Pattern[str] = _DIAGNOSTIC_TERM_RE,
) -> str:
    """Preserve curated domain diagnostics while stripping raw stderr and private paths."""
    raw = str(exc)
    if not raw:
        return default
    first_line = raw.splitlines()[0].strip()
    if not first_line or _SECRET_TERM_RE.search(first_line):
        return default
    trusted = bool(getattr(exc, "public", False) or getattr(exc, "user_safe", False))
    if not trusted and not pattern.search(first_line):
        return default
    for attr in ("filename", "filename2"):
        filename = getattr(exc, attr, None)
        if isinstance(filename, (str, bytes)):
            fn_text = os.fsdecode(filename)
            if fn_text:
                first_line = first_line.replace(fn_text, "<path>")
    cleaned = _REDACT_PATH_RE.sub("<path>", first_line)
    if len(cleaned) > _MAX_DIAGNOSTIC_LEN:
        cleaned = cleaned[: _MAX_DIAGNOSTIC_LEN - 3].rstrip() + "..."
    return cleaned


def _extract_exit_code(exc: BaseException) -> int | None:
    raw_code = getattr(exc, "returncode", None)
    if isinstance(raw_code, int) and not isinstance(raw_code, bool):
        return raw_code
    first_line = str(exc).splitlines()[0] if str(exc) else ""
    match = _EXIT_CODE_RE.search(first_line)
    return int(match.group(1)) if match else None


class LocalRequestHandler(WSGIRequestHandler):
    """The app logs route names. Never log request targets or query strings."""

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        pass


def fields(value: Any, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    unknown = set(value).difference(required, optional)
    if unknown:
        logger.debug("Rejected unexpected request field: %s", min(unknown))
        raise ValueError("The request contained an unrecognized setting. Reload the page and try again.")
    missing = [key for key in required if key not in value]
    if missing:
        logger.debug("Rejected request missing fields: %s", ", ".join(missing))
        raise ValueError("A required field is missing from the request. Reload the page and try again.")
    return value


def body(*required: str, optional: tuple[str, ...] = ()) -> dict[str, Any]:
    if not request.is_json:
        raise ValueError("Request body must be JSON")
    if request.content_length and request.content_length > MAX_PLAN_BYTES:
        abort(413)
    try:
        text = request.get_data(cache=False).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Expected UTF-8 JSON") from exc
    return fields(strict_json(text), required, optional)


def group_entries(value: Any, *, removal_count: int = 0) -> list[dict[str, Any]]:
    if removal_count:
        if not isinstance(value, list) or not value or not 2 <= len(value) + removal_count <= 16:
            raise ValueError("Choose 2 to 16 connectors including at least one edited display")
    elif not isinstance(value, list) or len(value) < 2:
        raise ValueError("A display group requires at least two reviewed connectors")
    return [fields(item, (*DELIVERY, "connector")) for item in value]


def hex_data(data: dict[str, Any], field: str) -> bytes:
    value = data.get(field)
    if (not isinstance(value, str) or not 0 < len(value) <= 2 * MAX_EDID
            or len(value) % 2 or not re.fullmatch("[0-9a-fA-F]+", value)):
        logger.debug("Invalid EDID hex payload in field %s", field)
        raise ValueError("Expected a valid complete EDID in hexadecimal format.")
    return bytes.fromhex(value)


def flag(data: dict[str, Any], key: str) -> bool:
    value = data.get(key, False)
    if not isinstance(value, bool):
        logger.debug("Non-boolean value supplied for flag %s", key)
        raise ValueError("Expected a boolean (true or false) option.")
    return value


def confirmed(data: dict[str, Any]) -> None:
    if not flag(data, "confirm"):
        raise ValueError("Explicit confirmation is required before continuing.")


def privilege(action: str) -> None:
    """Only a pre-operation refusal can promise the display is untouched."""
    g.privilege_check = True
    system.require_root(action)
    g.privilege_check = False


def use_polkit() -> bool:
    """Return True when running unprivileged with narrow Polkit elevation available."""
    return bool(hasattr(os, "geteuid") and os.geteuid() != 0 and _polkit.is_polkit_available())


def privilege_or_polkit(action: str) -> bool:
    """Verify direct root privileges first, falling back to Polkit elevation if available."""
    try:
        privilege(action)
    except PermissionError:
        if use_polkit():
            g.privilege_check = False
            return True
        raise
    return False


def matches(value: Any, expected: Any) -> bool:
    return bool(isinstance(value, str) and isinstance(expected, str) and expected
                and hmac.compare_digest(value.encode("utf-8", "replace"), expected.encode()))


def owner() -> str:
    return str(session["owner"])


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class Delivery:
    original: bytes
    candidate: bytes
    connector: str | None
    override_sha256: str | None = None
    model_profile: bool = False


class Reviews:
    """Bind reads to their original bytes. Device review tickets are single use."""

    def __init__(self) -> None:
        self._key = secrets.token_bytes(32)
        self._tickets: dict[str, tuple[str, str, str | None]] = {}
        self._deliveries: dict[str, tuple[str, str, str | None, bytes, bytes, str | None, bool]] = {}
        self._group_plans: dict[str, str] = {}
        self._removal_plans: dict[str, str] = {}
        self._recovery_approvals: dict[str, dict[str, Any]] = {}
        self._lock = Lock()

    def origin(
        self, original: bytes, connector: str | None, *, model_profile: bool = False,
    ) -> dict[str, Any]:
        if connector is not None:
            if model_profile:
                conflict("connector_mismatch", "A model profile cannot identify a display connector.")
            validate_connector(connector)
        sha = digest(original)
        message = f"{owner()}/{connector or ''}/{sha}".encode()
        origin: dict[str, Any] = {"connector": connector, "original_sha256": sha}
        if model_profile:
            # A candidate and a separately loaded original can contain identical bytes.
            message = b"profile/" + message
            origin["model_profile"] = True
        origin["token"] = hmac.digest(self._key, message, "sha256").hex()
        return origin

    def verify(self, data: dict[str, Any], original: bytes) -> dict[str, Any]:
        value = fields(data["origin"], ("connector", "original_sha256", "token"), ("model_profile",))
        expected = self.origin(original, value["connector"], model_profile=flag(value, "model_profile"))
        if not matches(value["token"], expected["token"]) or value["original_sha256"] != expected["original_sha256"]:
            conflict("session_or_restart", "The source display or session changed. Read or import it again.")
        return expected

    def issue(
        self,
        origin: dict[str, Any],
        candidate: bytes,
        override_sha256: str | None = None,
        *,
        original: bytes | None = None,
        connector: str | None = None,
        model_profile: bool = False,
    ) -> str:
        """Without a prior digest, a review can never replace an occupied override slot."""
        token = secrets.token_urlsafe(32)
        cand_sha = digest(candidate)
        with self._lock:
            self._remember_locked(token, (origin["token"], cand_sha, override_sha256))
            if original is not None:
                self._remember_mapping(
                    self._deliveries,
                    token,
                    (origin["token"], cand_sha, override_sha256, original, candidate, connector, model_profile),
                )
        return token

    def _remember_locked(self, token: str, binding: tuple[str, str, str | None]) -> str:
        # A single request can contain two hex-encoded 128-byte EDIDs
        # per display. Keep enough tickets for any group fitting the body limit.
        if len(self._tickets) >= MAX_PLAN_BYTES // (4 * 128):
            evicted = next(iter(self._tickets))
            del self._tickets[evicted]
            self._deliveries.pop(evicted, None)
            self._removal_plans.pop(evicted, None)
            self._recovery_approvals.pop(evicted, None)
        self._tickets[token] = binding
        return token

    def _remember(self, token: str, binding: tuple[str, str, str | None]) -> str:
        with self._lock:
            return self._remember_locked(token, binding)

    @staticmethod
    def _remember_mapping(store: dict[str, _T], token: str, value: _T) -> None:
        if len(store) >= MAX_PLAN_BYTES // (4 * 128):
            del store[next(iter(store))]
        store[token] = value

    def removal_review(
        self, installations: list[tuple[str, str]], plan: str, supplied: str | None, *, consume: bool = True,
    ) -> str:
        """Issue or consume a single review without requiring a connected display."""
        targets = [f"{connector}:{identifier}" for connector, identifier in installations]
        message = "\n".join(["unpersist-group", owner(), plan, *targets]).encode("ascii")
        token = self._single_use(
            "unpersist-group", message, supplied,
            "The removal review is stale, different or already used. Check all installations again.",
            consume=consume,
        )
        with self._lock:
            if supplied is None:
                self._remember_mapping(self._removal_plans, token, plan)
            elif consume:
                self._removal_plans.pop(token, None)
        return token

    def lookup_removal_plan(self, supplied: str | None) -> str | None:
        """Return the server-held removal plan digest bound to a preview review token."""
        if not isinstance(supplied, str):
            return None
        with self._lock:
            return self._removal_plans.get(supplied)

    def recovery_review(self, plan: dict[str, Any], supplied: str | None, *, consume: bool = True) -> str:
        """Only the owning session may confirm this exact retained snapshot and live state."""
        message = encode_json(["trial-recovery", owner(), plan])
        token = self._single_use(
            "trial-recovery", message, supplied,
            "The recovery review changed or was already used. Review the display again.",
            consume=consume,
            reason="recovery_stale",
        )
        with self._lock:
            if supplied is None:
                self._remember_mapping(self._recovery_approvals, token, dict(plan))
            elif consume:
                self._recovery_approvals.pop(token, None)
        return token

    def lookup_recovery_approval(self, supplied: str | None) -> dict[str, Any] | None:
        """Return the server-held recovery approval dict bound to a preview review token."""
        if not isinstance(supplied, str):
            return None
        with self._lock:
            stored = self._recovery_approvals.get(supplied)
            return dict(stored) if stored is not None else None

    def _single_use(
        self,
        scope: str,
        message: bytes,
        supplied: str | None,
        stale: str,
        *,
        consume: bool = True,
        reason: str = "ticket_stale_or_used",
    ) -> str:
        binding = (scope, digest(message), None)
        if supplied is None:
            token = hmac.digest(self._key, secrets.token_bytes(32) + message, "sha256").hex()
            return self._remember(token, binding)
        with self._lock:
            if self._tickets.get(supplied) != binding:
                conflict(reason, stale)
            if consume:
                del self._tickets[supplied]
        return supplied

    def resolve_delivery(self, data: dict[str, Any], *, device: bool = False, consume: bool = False) -> Delivery:
        return self.check_many([data], device=device, consume=consume)[0]

    def check(self, data: dict[str, Any], *, device: bool = False, consume: bool = False) -> Delivery:
        return self.check_many([data], device=device, consume=consume)[0]

    def group_review(
        self,
        entries: list[dict[str, Any]],
        plan: str,
        *,
        removals: Sequence[tuple[str, str]] = (),
        record: bool = True,
    ) -> str:
        """Bind the preview to ordered single-use tickets, explicit removals and the backend plan."""
        tokens = [data["review_token"] for data in entries]
        targets = [f"remove:{connector}:{identifier}" for connector, identifier in removals]
        message = "\n".join(["persist-group", plan, *tokens, *targets]).encode("ascii")
        review = hmac.digest(self._key, message, "sha256").hex()
        if record:
            with self._lock:
                self._remember_mapping(self._group_plans, review, plan)
        return review

    def lookup_group_plan(self, supplied: str | None) -> str | None:
        """Return the server-held group plan digest bound to a preview review digest."""
        if not isinstance(supplied, str):
            return None
        with self._lock:
            return self._group_plans.get(supplied)

    def consume_group_plan(self, supplied: str | None) -> None:
        """Drop a cached group plan binding after committing or aborting post-launch."""
        if not isinstance(supplied, str):
            return
        with self._lock:
            self._group_plans.pop(supplied, None)

    def device_edits(
        self, entries: list[dict[str, Any]], *, allow_experimental: bool = False,
    ) -> list[system.DisplayEdit]:
        edits = []
        for delivery in self.check_many(entries):
            if delivery.connector is None:
                raise ValueError("Read the intended display before starting a trial")
            if allow_experimental:
                system.validate_connector_candidate(
                    delivery.connector, delivery.original, delivery.candidate, allow_experimental=True,
                )
            else:
                system.validate_connector_candidate(delivery.connector, delivery.original, delivery.candidate)
            # None means only an empty slot was authorized. An existing
            # override must still match the server-held review digest, then
            # the exact bytes are checked again under the transaction lock.
            expected = b""
            if delivery.override_sha256 is not None:
                current = system.override_status(delivery.connector)
                if (
                    not current.connected or current.original != delivery.original or current.override is None
                    or digest(current.override) != delivery.override_sha256
                ):
                    conflict(
                        "override_changed",
                        f"Display or override changed on {delivery.connector}. Read and review it again.",
                    )
                if current.activation_issue:
                    raise ValueError(f"Cannot safely restore the existing override on {delivery.connector}")
                expected = current.override
            edits.append(system.DisplayEdit(delivery.connector, delivery.original, delivery.candidate, expected))
        return edits

    def check_many(
        self, entries: list[dict[str, Any]], *, device: bool = True, consume: bool = False,
    ) -> list[Delivery]:
        """Check every binding before consuming any ticket, under one lock."""
        deliveries = []
        connectors: set[str] = set()
        tickets: dict[str, tuple[str, str]] = {}
        for data in entries:
            if "review_id" in data and not any(key in data for key in DELIVERY):
                token = data.get("review_id")
                if not isinstance(token, str) or token in tickets:
                    conflict("ticket_stale_or_used", "Each display needs a separate, current review.")
                with self._lock:
                    stored_delivery = self._deliveries.get(token)
                if stored_delivery is None:
                    conflict(
                        "ticket_stale_or_used",
                        "Review the edited copy again. This review is stale, different or already used.",
                    )
                origin_token, cand_sha, _override_sha, original, candidate, connector, model_profile = stored_delivery
                expected_origin = self.origin(original, connector, model_profile=model_profile)
                if not matches(origin_token, expected_origin["token"]):
                    conflict(
                        "session_or_restart",
                        "The source display or session changed. Read or import it again.",
                    )
                if device:
                    conn_arg = data.get("connector")
                    if not isinstance(conn_arg, str):
                        raise ValueError("Expected a valid connector name.")
                    validate_connector(conn_arg)
                    if not connector or connector != conn_arg:
                        conflict("connector_mismatch", "Read this connector before applying its display settings.")
                    if connector in connectors:
                        raise ValueError("A display trial requires distinct connectors")
                    connectors.add(connector)
                tickets[token] = origin_token, cand_sha
                deliveries.append(Delivery(original, candidate, connector, model_profile=model_profile))
                continue
            original, candidate = hex_data(data, "original_hex"), hex_data(data, "edid_hex")
            origin = self.verify(data, original)
            connector = origin["connector"]
            if device:
                validate_connector(data["connector"])
                if not connector or connector != data["connector"]:
                    conflict("connector_mismatch", "Read this connector before applying its display settings.")
                if connector in connectors:
                    raise ValueError("A display trial requires distinct connectors")
                connectors.add(connector)
            token = data["review_token"]
            if not isinstance(token, str) or token in tickets:
                conflict("ticket_stale_or_used", "Each display needs a separate, current review.")
            tickets[token] = origin["token"], digest(candidate)
            deliveries.append(Delivery(
                original, candidate, connector, model_profile=origin.get("model_profile", False),
            ))
        with self._lock:
            for index, (token, expected) in enumerate(tickets.items()):
                stored = self._tickets.get(token)
                if stored is None or stored[:2] != expected:
                    conflict(
                        "ticket_stale_or_used",
                        "Review the edited copy again. This review is stale, different or already used.",
                    )
                if stored[2] is not None:
                    deliveries[index] = replace(deliveries[index], override_sha256=stored[2])
            if consume:
                for token in tickets:
                    del self._tickets[token]
                    self._deliveries.pop(token, None)
        return deliveries


def _local_failure(app: Flask) -> str | None:
    try:
        address = ipaddress.ip_address(request.remote_addr or "")
    except ValueError:
        return "host"
    if not address.is_loopback:
        return "host"
    port = app.config["EDID_WIZARD_PORT"]
    suffix = "" if port == 80 else f":{port}"
    host = request.environ.get("HTTP_HOST", "").lower()
    allowed = {"127.0.0.1", "localhost", "[::1]"}
    if host not in {name + suffix for name in allowed}:
        return "host"
    origin = request.headers.get("Origin")
    if origin is not None and origin.lower() != f"{request.scheme}://{host}":
        return "origin_null" if origin.lower() == "null" else "origin_mismatch"
    return None


def failure(exc: Exception) -> tuple[int, dict[str, Any]]:
    """Keep exception traces and sensitive data out of responses and logs."""
    status, code, message = 500, "internal_error", "The request failed. Check the current display state."
    extra: dict[str, Any] = {}
    if isinstance(exc, HTTPException):
        status, code = exc.code or 500, exc.name.lower().replace(" ", "_")
        raw_desc = (exc.description or exc.name).splitlines()[0].strip()
        message = _REDACT_PATH_RE.sub("<path>", raw_desc) if raw_desc else exc.name
    elif isinstance(exc, system.RecoveryUnverified):
        return 500, exc.details()
    elif isinstance(exc, _polkit.PolkitCancelledError):
        status, code = 403, "polkit_cancelled"
        message = "Authentication was cancelled. No changes were made."
    elif isinstance(exc, _polkit.PolkitHelperError):
        status = exc.status_code if 400 <= exc.status_code <= 599 else 500
        code = exc.code or "polkit_helper_error"
        is_rollback = code == "rollback_failed" or (
            isinstance(exc.payload, dict) and exc.payload.get("rollback_failed") is True
        )
        message = _sanitize_public_text(
            str(exc),
            exc,
            default=(
                "Rollback did not finish cleanly. Check the current display state and backup."
                if is_rollback
                else "The privileged helper reported an error."
            ),
            preserve_recovery_paths=is_rollback,
            max_len=_MAX_ROLLBACK_DIAGNOSTIC_LEN if is_rollback else _MAX_DIAGNOSTIC_LEN,
        )
        if isinstance(exc.payload, dict):
            for key in _SAFE_POLKIT_ERROR_KEYS:
                if key in exc.payload:
                    extra[key] = exc.payload[key]
        if is_unlaunched_polkit_error(exc):
            extra["needs_sudo"] = True
            if "polkit_reason" not in extra:
                reason = _safe_polkit_reason()
                if reason is not None:
                    extra["polkit_reason"] = reason
    elif isinstance(exc, (OverrideRollbackError, PersistenceRollbackError)):
        code = "rollback_failed"
        first_line = str(exc).splitlines()[0].strip() if str(exc) else ""
        if not first_line or _SECRET_TERM_RE.search(first_line):
            message = "Rollback did not finish cleanly. Check the current display state and backup."
        else:
            for attr in ("filename", "filename2"):
                filename = getattr(exc, attr, None)
                if isinstance(filename, (str, bytes)):
                    fn_text = os.fsdecode(filename)
                    if fn_text and not fn_text.startswith(_RECOVERY_PATH_PREFIX):
                        first_line = first_line.replace(fn_text, "<path>")
            if len(first_line) > _MAX_ROLLBACK_DIAGNOSTIC_LEN:
                first_line = first_line[: _MAX_ROLLBACK_DIAGNOSTIC_LEN - 3].rstrip() + "..."
            message = first_line
        extra["rollback_failed"] = True
    elif isinstance(exc, LockdownActiveError):
        status, code, message = 403, "kernel_lockdown", _plain_lockdown_message(exc)
    elif isinstance(exc, PermissionError) and is_lockdown_permission_error(exc, exc.filename):
        status, code = 403, "kernel_lockdown"
        message = (
            "Kernel lockdown blocks direct overrides. "
            "Choose Firmware at boot in Review installation to check support."
        )
    elif isinstance(exc, ConfirmGateError):
        status, code = 409, "confirmation_refused"
        message = _sanitize_public_text(
            str(exc),
            exc,
            default="Confirmation was refused. Refresh status and review again.",
        )
    elif isinstance(exc, (NoSupportedBootloaderError, NoSupportedInitramfsError)):
        status, code = 409, "unsupported_backend"
        stage = "bootloader" if isinstance(exc, NoSupportedBootloaderError) else "initramfs"
        extra["stage"] = stage
        extra["hint"] = (
            f"No supported {stage} tool was detected. "
            f"Check installation status with `sudo {admin_cli()} persist-status`."
        )
        message = _sanitize_public_text(
            str(exc),
            exc,
            default="No supported boot manager or boot image tool was found.",
        )
    elif isinstance(exc, PermissionError):
        status, code = 403, "permission_denied"
        message = _safe_diagnostic_message(
            exc,
            default=(
                f"Access denied. Check permissions or run `sudo {admin_cli()} persist-status` in a terminal "
                "(read-only status checks do not trigger a desktop Polkit prompt)."
            ),
            pattern=_PERMISSION_DIAGNOSTIC_RE,
        )
    elif isinstance(exc, FileNotFoundError):
        status, code, message = 404, "not_found", "The selected display or required system file is unavailable."
    elif isinstance(exc, (BlockingIOError, TimeoutError)):
        status, code, message = 409, "busy", "This operation is busy or timed out. Check its status."
    elif isinstance(exc, (BootloaderInvocationError, InitramfsRegenerateError)):
        is_bootloader = isinstance(exc, BootloaderInvocationError)
        stage = "bootloader" if is_bootloader else "initramfs"
        extra["stage"] = stage
        default_msg = (
            "The bootloader operation failed. Check installation and recovery status."
            if is_bootloader
            else "The boot image operation failed. Check installation and recovery status."
        )
        message = _safe_diagnostic_message(exc, default=default_msg)
        exit_code = _extract_exit_code(exc)
        if exit_code is not None:
            extra["exit_code"] = exit_code
        is_refusal = (
            exit_code is None
            and "timed out" not in message.lower()
            and bool(_REFUSAL_TERM_RE.search(message))
        )
        if is_refusal:
            status, code = 409, "unsupported_backend"
            extra["hint"] = (
                f"This host's {stage} configuration is unsupported for firmware persistence. "
                f"Inspect details with `sudo {admin_cli()} persist-status`."
            )
        else:
            code = "bootloader_error" if is_bootloader else "initramfs_error"
            extra["hint"] = (
                f"The {stage} step failed. Check installation and recovery details with "
                f"`sudo {admin_cli()} persist-status`."
            )
    elif isinstance(exc, subprocess.TimeoutExpired):
        status, code = 504, "backend_timeout"
        message = "A system command timed out. Check the current state before retrying."
    elif isinstance(exc, subprocess.SubprocessError):
        code, message = "backend_failed", "A system command failed. Check installation and recovery status."
        if isinstance(exc, subprocess.CalledProcessError):
            extra["exit_code"] = exc.returncode
    elif isinstance(exc, OSError):
        code = "system_error"
        default_os = "A system operation failed. Check the current display state."
        if exc.errno is not None:
            errno_name = errno.errorcode.get(exc.errno, str(exc.errno))
            extra["errno"] = errno_name
            if exc.errno in (errno.EIO, errno.EINVAL):
                message = _safe_diagnostic_message(
                    exc,
                    default=f"A system I/O operation failed ({errno_name}). Check the current display state.",
                )
            else:
                message = _ERRNO_MESSAGES.get(
                    exc.errno,
                    _safe_diagnostic_message(
                        exc,
                        default=f"A system operation failed ({errno_name}). Check the current display state.",
                    ),
                )
        else:
            message = _safe_diagnostic_message(exc, default=default_os)
    elif isinstance(exc, ValueError):
        status, code = 400, "invalid_request"
        message = _sanitize_public_text(
            str(exc),
            exc,
            default="The request could not be processed. Check your inputs and try again.",
        )
    elif isinstance(exc, PersistError):
        code = "persistence_error"
        message = _sanitize_public_text(
            str(exc),
            exc,
            default="The persistence operation failed. Check installation status before retrying.",
        )
    return status, {"error": message, "code": code, **extra}


def protect(app: Flask) -> None:
    """One application instance, one launch identity. No shared or persisted secrets."""
    app.config.update(
        listener_config(5000),
        SECRET_KEY=secrets.token_bytes(32),
        EDID_WIZARD_AUTH_TOKEN=secrets.token_urlsafe(32),
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_HTTPONLY=True,
        MAX_CONTENT_LENGTH=MAX_INPUT_BYTES + 65536,
        MAX_FORM_MEMORY_SIZE=131072,
        MAX_FORM_PARTS=4,
        SEND_FILE_MAX_AGE_DEFAULT=0,
    )

    @app.before_request
    def guard() -> None:
        g.started_ns = time.monotonic_ns()
        g.request_id = secrets.token_hex(8)
        local_error = _local_failure(app)
        if local_error is not None:
            g.refusal = "host_not_allowed"
            if local_error == "origin_null":
                abort(
                    403,
                    "Your browser sent Origin: null for this request (often caused by strict privacy "
                    "settings or an extension). Open the exact local EDID Wizard URL in a standard tab "
                    "or allow origin headers for localhost; reloading alone will not fix this.",
                )
            if local_error == "origin_mismatch":
                abort(
                    403,
                    "This request came from a different origin than the local EDID Wizard address. "
                    "Open the exact loopback URL printed at launch in a standard tab.",
                )
            abort(
                403,
                "Open the URL from your terminal or open More → Stop server in any existing EDID Wizard tab "
                "before re-launching from your application menu. Only requests to this computer's local "
                "editor address are allowed.",
            )
        if request.args:
            abort(400, "This endpoint does not accept query parameters.")
        if request.content_length and request.content_length > app.config["MAX_CONTENT_LENGTH"]:
            abort(413)
        if request.endpoint in ("static", "favicon"):
            return
        # Even a forwarded cookie must not authenticate a different loopback origin.
        if session and session.get("origin") != request.host_url:
            session.clear()
        if request.endpoint not in ("index", "api_login", "api_csrf_token") and not session.get("owner"):
            abort(
                401,
                "Your local session is not signed in. Open More → Stop server in any existing EDID Wizard tab "
                "before re-launching from your application menu (a new launch starts a fresh session "
                "without earlier drafts or trial history), or open the launch link from your terminal.",
            )
        if "csrf_token" not in session:
            session.update(origin=request.host_url, csrf_token=secrets.token_urlsafe(32))
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            supplied = request.headers.get("X-CSRF-Token")
            if request.endpoint in _MULTIPART_CSRF_ENDPOINTS and request.mimetype == "multipart/form-data":
                tokens = request.form.getlist("csrf_token")
                if tokens:
                    if len(tokens) != 1 or supplied is not None:
                        abort(403, "Supply exactly one CSRF token.")
                    supplied = tokens[0]
            if not matches(supplied, session["csrf_token"]):
                g.refusal = "csrf_token_invalid"
                abort(
                    403,
                    "Security token expired. Reload the page to refresh it "
                    "(note: reloading clears unsaved edits and drafts in this tab).",
                )

    @app.get("/api/csrf-token")
    def api_csrf_token() -> Response:
        return jsonify(csrf_token=session["csrf_token"])

    @app.post("/api/login")
    def api_login() -> Response:
        data = body("token")
        if not matches(data["token"], app.config.get("EDID_WIZARD_AUTH_TOKEN")):
            abort(
                401,
                "Invalid launch token. Open More → Stop server in any existing EDID Wizard tab before "
                "re-launching from your application menu (a new launch starts a fresh session), "
                "or use the current launch link from your terminal.",
            )
        session.clear()
        session.update(origin=request.host_url, owner=secrets.token_hex(24), csrf_token=secrets.token_urlsafe(32))
        return jsonify(success=True, csrf_token=session["csrf_token"])

    @app.errorhandler(Exception)
    def error(exc: Exception) -> tuple[Response, int]:
        # Preserve the cause for diagnostics without recording command arguments or private paths.
        g.error_type = type(exc).__name__
        status, details = failure(exc)
        if status == 404 and not request.path.startswith("/api/"):
            return Response("Page not found", mimetype="text/html"), 404
        if hasattr(g, "refusal"):
            details.update(code=g.refusal, instructions=details["error"])
        if hasattr(g, "applied_before_error"):
            details.update(applied_before_error=g.applied_before_error, committed=False)
            details["error"] = details["error"].rstrip(".") + ". No changes were committed."
        if status == 413:
            details.update(code="payload_too_large", error="Use an EDID file up to 4 MiB or JSON up to 1 MiB.")
        error_extra = getattr(g, "error_extra", None)
        if isinstance(error_extra, dict):
            for key, value in error_extra.items():
                details.setdefault(key, value)
        if (
            isinstance(exc, PermissionError)
            and not isinstance(exc, _polkit.PolkitCancelledError)
            and getattr(g, "privilege_check", False)
        ):
            details["error"] = "This operation requires administrator access. Nothing was applied."
            details.update(sudo_remediation())
        elif status == 403 and getattr(g, "needs_sudo", False) and not isinstance(exc, _polkit.PolkitCancelledError):
            details.update(sudo_remediation())
        elif details.get("needs_sudo") is True and not isinstance(exc, _polkit.PolkitCancelledError):
            for key, value in sudo_remediation().items():
                details.setdefault(key, value)
        return jsonify(**details, status=status, success=False, request_id=getattr(g, "request_id", None)), status

    @app.after_request
    def headers(response: Response) -> Response:
        response.headers.update(_HEADERS)
        response.headers["X-Request-ID"] = g.request_id
        endpoint = request.endpoint or "unmatched"
        duration_ms = (time.monotonic_ns() - g.started_ns) / 1_000_000
        error_type = getattr(g, "error_type", None)
        level = logger.error if response.status_code >= 500 else logger.info
        level(
            "HTTP %s %s (%s, %.3f ms)%s", endpoint, response.status_code, g.request_id, duration_ms,
            f" {error_type}" if error_type else "",
            extra={"request_id": g.request_id, "status": response.status_code, "endpoint": endpoint,
                   "duration_ms": duration_ms, "error_type": error_type},
        )
        return response
