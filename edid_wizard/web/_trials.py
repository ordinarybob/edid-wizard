"""Direct-display trials whose lifetime does not depend on a browser connection."""

from __future__ import annotations

import inspect
import math
import os
import secrets
import shlex
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import replace
from typing import Any, Literal, TypedDict

from flask import abort, g
from werkzeug.exceptions import HTTPException

from .. import _modeset, _polkit, _signal, persist, system
from .._logging import get_logger
from .._relight import (
    SESSION_ENV_ALLOWLIST,
    SessionContext,
    capture_session_context,
    valid_session_env_value,
)
from ..persist._state import admin_cli
from ._http import (
    Reviews,
    conflict,
    digest,
    failure,
    is_pre_write_polkit_error,
    privilege_or_polkit,
    use_polkit,
)

logger = get_logger(__name__)

_FINAL = ("kept", "reverted", "failed", "rollback_failed")
_HOST_DRM_BASE = "/sys/class/drm"
_SIGNAL_SETTLE_MAX_SECONDS = 0.8
_SIGNAL_SETTLE_POLL_INTERVAL = 0.2
_SIGNAL_MODE_REFRESH_TOLERANCE_HZ = 0.15
_MODE_SWITCH_MIN_REMAINING_SECONDS = 2.0
_MODE_REVERT_MAX_ATTEMPTS = 3
_MODE_REVERT_RETRY_SLEEP_SECONDS = 0.3
_MODE_REVERT_BUDGET_SECONDS = 1.2
_SIGNAL_SETTLE_FIELDS: tuple[str, ...] = (
    "width",
    "height",
    "refresh_hz",
    "bpc",
    "pixel_format",
    "hdr_active",
    "vrr_active",
    "dpms",
    "link_status",
    "link_rate",
    "dsc_active",
)
_MERGE_SIGNAL_FIELDS: tuple[str, ...] = (
    "connected",
    "enabled",
    "dpms",
    "driver",
    "width",
    "height",
    "refresh_hz",
    "bpc",
    "max_bpc",
    "pixel_format",
    "colorspace",
    "framebuffer_format",
    "hdr_active",
    "hdr_format",
    "vrr_capable",
    "vrr_active",
    "vrr_mode",
    "link_status",
    "link_rate",
    "dsc_active",
    "scale",
    "preferred_mode",
    "compositor",
    "dp_lanes",
    "dp_rate",
    "dp_fec_capable",
    "dp_dsc_capable",
    "dp_mst",
)
_SESSION_ENV_ALLOWLIST: tuple[str, ...] = SESSION_ENV_ALLOWLIST


def _capture_session_metadata() -> dict[str, Any]:
    """Capture invoking desktop UID and allowlisted display env vars for Polkit relight."""
    meta: dict[str, Any] = {}
    if hasattr(os, "getuid"):
        uid = int(os.getuid())
        if uid > 0:
            meta["session_uid"] = uid
    env: dict[str, str] = {}
    for key in _SESSION_ENV_ALLOWLIST:
        value = os.environ.get(key)
        if isinstance(value, str) and valid_session_env_value(key, value):
            env[key] = value
    if env:
        meta["session_env"] = env
    return meta


def _start_polkit_session(
    session: _polkit.PolkitLiveTrialSession,
    edit_dicts: list[dict[str, Any]],
    timeout_seconds: int,
    *,
    allow_experimental: bool = False,
) -> dict[str, Any]:
    params = inspect.signature(session.start).parameters
    accepts_var_kw = any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values())
    kwargs: dict[str, Any] = {}
    meta = _capture_session_metadata()
    if "session_uid" in meta and ("session_uid" in params or accepts_var_kw):
        kwargs["session_uid"] = meta["session_uid"]
    if "session_env" in meta and ("session_env" in params or accepts_var_kw):
        kwargs["session_env"] = meta["session_env"]
    if allow_experimental and ("allow_experimental" in params or accepts_var_kw):
        kwargs["allow_experimental"] = True
    return session.start(edit_dicts, timeout_seconds, **kwargs)


def _preempt_polkit_session(session: _polkit.PolkitLiveTrialSession | None) -> None:
    if session is None:
        return
    begin = getattr(session, "begin_decide", None)
    if callable(begin):
        with suppress(Exception):
            begin()


def _wire_exit_callback(
    session: _polkit.PolkitLiveTrialSession | None,
    callback: Callable[[], None] | None,
) -> None:
    if session is None:
        return
    setter = getattr(session, "set_exit_callback", None)
    if callable(setter):
        with suppress(Exception):
            setter(callback)


def _is_polkit_refresh_disabled(session: _polkit.PolkitLiveTrialSession | None) -> bool:
    if session is None:
        return True
    if getattr(session, "_refresh_disabled", False):
        return True
    supported = getattr(session, "refresh_supported", None)
    if isinstance(supported, bool):
        return not supported
    return False


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        num = float(value)
    except OverflowError:
        return None
    return num if math.isfinite(num) else None


def _resolve_polkit_deadline(
    pending_data: Mapping[str, Any],
    timeout: int,
    started_monotonic: float | None,
) -> float:
    now = time.monotonic()
    upper = now + float(timeout)
    raw_deadline = _finite_number(pending_data.get("deadline_monotonic"))
    if raw_deadline is not None:
        return min(raw_deadline, upper)
    raw_emitted = _finite_number(pending_data.get("emitted_monotonic"))
    if raw_emitted is not None:
        return min(raw_emitted + float(timeout), upper)
    base = float(started_monotonic) if started_monotonic is not None else now
    return min(base + float(timeout), upper)


class _Outcome(TypedDict, total=False):
    recovery: dict[str, str]
    restored_edid_sha256: str
    emergency_baseline_replayed: bool
    mode_switch: dict[str, Any] | None


class _Target(_Outcome):
    connector: str
    sha256: str
    backup_path: str | None
    recovery_command: str | None
    recovery_preview_command: str | None
    signal_before: dict[str, Any] | None
    signal_after: dict[str, Any] | None
    signal_diff: dict[str, Any] | None


def _safe_read_signal(connector: str) -> _signal.SignalReading | None:
    try:
        return _signal.read_live_signal(connector)
    except Exception:
        return None


def _safe_read_signal_no_compositor(connector: str) -> _signal.SignalReading | None:
    try:
        return _signal.read_live_signal(connector, allow_compositor=False)
    except Exception:
        return None


_DEFAULT_READ_LIVE_SIGNAL = _signal.read_live_signal
_DEFAULT_READ_LOCAL_SIGNALS = _signal.read_local_compositor_signals
_DEFAULT_SAFE_READ_SIGNAL = _safe_read_signal


def read_local_compositor_signal(connector: str) -> _signal.SignalReading | None:
    """Read unprivileged compositor signal telemetry with debugfs explicitly disabled."""
    if _signal.read_live_signal is _DEFAULT_READ_LIVE_SIGNAL:
        try:
            batch = _signal.read_local_compositor_signals((connector,))
            return batch.get(connector)
        except Exception:
            return None
    try:
        params = inspect.signature(_signal.read_live_signal).parameters
        accepts_var_kw = any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values())
        kwargs: dict[str, Any] = {}
        if "allow_debugfs" in params:
            kwargs["allow_debugfs"] = False
        elif "include_debugfs" in params:
            kwargs["include_debugfs"] = False
        elif accepts_var_kw:
            kwargs["allow_debugfs"] = False
        if "allow_compositor" in params or accepts_var_kw:
            kwargs["allow_compositor"] = True
        return _signal.read_live_signal(connector, **kwargs)
    except Exception:
        return None


_DEFAULT_READ_LOCAL_SIGNAL = read_local_compositor_signal


def _should_capture_local_polkit_signal(connector: str) -> bool:
    if (
        _signal.read_live_signal is not _DEFAULT_READ_LIVE_SIGNAL
        or _signal.read_local_compositor_signals is not _DEFAULT_READ_LOCAL_SIGNALS
        or read_local_compositor_signal is not _DEFAULT_READ_LOCAL_SIGNAL
    ):
        return True
    return os.path.isdir(os.path.join(_HOST_DRM_BASE, connector))


def _capture_local_signals(connectors: Sequence[str]) -> dict[str, _signal.SignalReading | None]:
    """Read unprivileged compositor telemetry for a batch of connectors in one compositor probe."""
    eligible: list[str] = []
    seen: set[str] = set()
    for conn in connectors:
        if conn not in seen and _should_capture_local_polkit_signal(conn):
            seen.add(conn)
            eligible.append(conn)
    if not eligible:
        return {}
    if read_local_compositor_signal is not _DEFAULT_READ_LOCAL_SIGNAL or (
        _signal.read_live_signal is not _DEFAULT_READ_LIVE_SIGNAL
        and _signal.read_local_compositor_signals is _DEFAULT_READ_LOCAL_SIGNALS
    ):
        return {conn: read_local_compositor_signal(conn) for conn in eligible}
    try:
        readings = _signal.read_local_compositor_signals(eligible)
    except Exception:
        return {}
    return {conn: readings.get(conn) for conn in eligible}


def _safe_read_signals_batch(connectors: Sequence[str]) -> dict[str, _signal.SignalReading | None]:
    """Read live signals for connectors, batching compositor probing to once per multi-display tick."""
    ordered: list[str] = []
    seen: set[str] = set()
    for conn in connectors:
        if conn not in seen:
            seen.add(conn)
            ordered.append(conn)
    if not ordered:
        return {}
    if (
        len(ordered) <= 1
        or _safe_read_signal is not _DEFAULT_SAFE_READ_SIGNAL
        or _signal.read_live_signal is not _DEFAULT_READ_LIVE_SIGNAL
    ):
        return {conn: _safe_read_signal(conn) for conn in ordered}
    local_map: dict[str, _signal.SignalReading] = {}
    with suppress(Exception):
        local_map = _signal.read_local_compositor_signals(ordered)
    results: dict[str, _signal.SignalReading | None] = {}
    for conn in ordered:
        root_reading = _safe_read_signal_no_compositor(conn)
        local_reading = local_map.get(conn)
        if root_reading is not None:
            results[conn] = merge_signal_readings_safe(root_reading, local_reading)
        else:
            results[conn] = local_reading
    return results


def _fallback_overlay_readings(
    base: _signal.SignalReading,
    overlay: _signal.SignalReading,
) -> _signal.SignalReading:
    updates: dict[str, Any] = {}
    for field_name in _MERGE_SIGNAL_FIELDS:
        overlay_val = getattr(overlay, field_name, None)
        if overlay_val is not None:
            updates[field_name] = overlay_val
    if overlay.hdr_active is False and overlay.hdr_format is None:
        updates["hdr_format"] = None
    merged_vrr_active = updates.get("vrr_active", base.vrr_active)
    merged_vrr_capable = updates.get("vrr_capable", base.vrr_capable)
    if merged_vrr_active is True and merged_vrr_capable is None:
        updates["vrr_capable"] = True
    kernel_modes_present = bool(base.kernel_modes_present or overlay.kernel_modes_present)
    kernel_modes = (
        overlay.kernel_modes if (overlay.kernel_modes_present or overlay.kernel_modes) else base.kernel_modes
    )
    if kernel_modes_present != base.kernel_modes_present:
        updates["kernel_modes_present"] = kernel_modes_present
    if kernel_modes != base.kernel_modes:
        updates["kernel_modes"] = kernel_modes
    merged_sources = tuple(dict.fromkeys((*base.sources, *overlay.sources)))
    if merged_sources != base.sources:
        updates["sources"] = merged_sources
    debugfs_enriched = bool(base.debugfs_enriched or overlay.debugfs_enriched)
    debugfs_access_limited = (
        False if debugfs_enriched else bool(base.debugfs_access_limited or overlay.debugfs_access_limited)
    )
    if debugfs_enriched != base.debugfs_enriched:
        updates["debugfs_enriched"] = debugfs_enriched
    if debugfs_access_limited != base.debugfs_access_limited:
        updates["debugfs_access_limited"] = debugfs_access_limited
    if not base.connector and overlay.connector:
        updates["connector"] = overlay.connector
    merged = replace(base, **updates) if updates else base
    try:
        return replace(merged, summary=_signal.format_signal_summary(merged))
    except Exception:
        return merged


def merge_signal_readings_safe(
    root_reading: _signal.SignalReading,
    local_reading: _signal.SignalReading | None,
) -> _signal.SignalReading:
    """Merge local compositor fields into an authoritative root/debugfs signal reading."""
    if local_reading is None:
        return root_reading
    merger = getattr(_signal, "merge_signal_readings", None)
    if callable(merger):
        with suppress(Exception):
            merged_result = merger(local_reading, root_reading)
            if isinstance(merged_result, _signal.SignalReading):
                return merged_result
    return _fallback_overlay_readings(local_reading, root_reading)


_ROOT_AUTHORITATIVE_SIGNAL_FIELDS: tuple[str, ...] = (
    "bpc",
    "max_bpc",
    "pixel_format",
    "colorspace",
    "link_rate",
    "link_status",
    "dsc_active",
    "dp_lanes",
    "dp_rate",
    "dp_fec_capable",
    "dp_dsc_capable",
    "dp_mst",
    "hdr_format",
)


def _overlay_fresh_local_reading(
    prev_after: _signal.SignalReading,
    local_after: _signal.SignalReading,
) -> _signal.SignalReading:
    filtered_local = local_after
    if prev_after.debugfs_enriched or "debugfs" in prev_after.sources:
        keep_prev: dict[str, Any] = {
            field_name: None
            for field_name in _ROOT_AUTHORITATIVE_SIGNAL_FIELDS
            if getattr(prev_after, field_name, None) is not None
            and getattr(local_after, field_name, None) is not None
        }
        if keep_prev:
            filtered_local = replace(local_after, **keep_prev)
    merger = getattr(_signal, "merge_signal_readings", None)
    if callable(merger):
        with suppress(Exception):
            merged_result = merger(prev_after, filtered_local)
            if isinstance(merged_result, _signal.SignalReading):
                return merged_result
    return _fallback_overlay_readings(prev_after, filtered_local)


def _negotiated_mode_unchanged(
    prev_after: _signal.SignalReading,
    local_after: _signal.SignalReading,
) -> bool:
    if local_after.width is not None and prev_after.width is not None and local_after.width != prev_after.width:
        return False
    if local_after.height is not None and prev_after.height is not None and local_after.height != prev_after.height:
        return False
    if (
        local_after.refresh_hz is not None
        and prev_after.refresh_hz is not None
        and abs(local_after.refresh_hz - prev_after.refresh_hz) > _SIGNAL_MODE_REFRESH_TOLERANCE_HZ
    ):
        return False
    for field_name in ("hdr_active", "vrr_active", "connected", "enabled"):
        prev_val = getattr(prev_after, field_name)
        local_val = getattr(local_after, field_name)
        if prev_val is not None and local_val is not None and prev_val != local_val:
            return False
    return True


def _as_local_only_reading(
    local_reading: _signal.SignalReading,
    *,
    mark_access_limited: bool,
) -> _signal.SignalReading:
    access_limited = mark_access_limited or local_reading.debugfs_access_limited
    if not local_reading.debugfs_enriched and local_reading.debugfs_access_limited == access_limited:
        return local_reading
    updated = replace(
        local_reading,
        debugfs_enriched=False,
        debugfs_access_limited=access_limited,
    )
    try:
        return replace(updated, summary=_signal.format_signal_summary(updated))
    except Exception:
        return updated


def _serialize_trial_signal(reading: _signal.SignalReading | None) -> dict[str, Any] | None:
    if reading is None:
        return None
    try:
        return reading.to_dict(include_kernel_modes=False)
    except TypeError:
        payload = reading.to_dict()
        payload.pop("kernel_modes", None)
        return payload


def _strip_kernel_modes(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    if "kernel_modes" not in raw:
        return dict(raw)
    cleaned = dict(raw)
    cleaned.pop("kernel_modes", None)
    return cleaned


def _should_settle_signal(connectors: Sequence[str]) -> bool:
    if _safe_read_signal is not _DEFAULT_SAFE_READ_SIGNAL:
        return False
    if _signal.read_live_signal is not _DEFAULT_READ_LIVE_SIGNAL:
        return False
    return any(os.path.isdir(os.path.join(_HOST_DRM_BASE, name)) for name in connectors)


def _signal_fingerprint(reading: _signal.SignalReading | None) -> tuple[Any, ...]:
    if reading is None:
        return ()
    return tuple(getattr(reading, field_name, None) for field_name in _SIGNAL_SETTLE_FIELDS)


def _parse_signal_dict(raw: Any) -> _signal.SignalReading | None:
    if not isinstance(raw, dict):
        return None
    try:
        return _signal.SignalReading.from_dict(raw)
    except (KeyError, TypeError, ValueError):
        return None


def _safe_diff_signals(
    before: _signal.SignalReading | None,
    after: _signal.SignalReading | None,
) -> _signal.SignalDiff | None:
    if before is None or after is None:
        return None
    try:
        return _signal.diff_signals(before, after)
    except Exception:
        return None


def _polkit_edit_dicts(edits: list[system.DisplayEdit]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for edit in edits:
        if edit.original is None:
            raise ValueError(f"Missing original EDID for {edit.connector}")
        entry: dict[str, Any] = {
            "connector": edit.connector,
            "original_hex": edit.original.hex(),
            "candidate_hex": edit.candidate.hex(),
        }
        if edit.expected_override is not None:
            entry["expected_override_hex"] = edit.expected_override.hex()
        rows.append(entry)
    return rows


def _activation_from_status(
    *,
    expected: str,
    connection_unknown: bool,
    connected: bool,
    active: bool,
    reported: str | None,
    staged: str | None,
    activation_issue: str | None,
) -> str:
    if connection_unknown:
        return "connection_unknown"
    if not connected:
        return "disconnected"
    if activation_issue is not None or reported is None:
        return "unavailable"
    if staged == expected:
        return "active" if active else "staged"
    if reported == expected:
        return "conflict"
    return "absent" if staged is None else "different"


def _observe(target: _Target) -> dict[str, Any]:
    """Compare both live readbacks with this trial, without claiming ownership of a matching override."""
    connector, expected = target["connector"], target["sha256"]
    row = {"connector": connector, "sha256": expected}
    try:
        current = system.override_status(connector, allow_empty=True)
    except PermissionError:
        if use_polkit():
            try:
                summary = _polkit.invoke_override_status_helper(connector)
            except _polkit.PolkitCancelledError:
                raise
            except (_polkit.PolkitHelperError, OSError, ValueError):
                return {
                    **row,
                    "activation": "unavailable",
                    "connected": None,
                    "edid_sha256": None,
                    "override_sha256": None,
                    "activation_issue": "permission_denied",
                }
            connection_unknown = bool(summary.get("connection_unknown", False))
            connected = bool(summary.get("connected", False))
            active = bool(summary.get("active", False))
            reported = summary.get("edid_sha256") if isinstance(summary.get("edid_sha256"), str) else None
            staged = summary.get("override_sha256") if isinstance(summary.get("override_sha256"), str) else None
            raw_issue = summary.get("activation_issue")
            issue = raw_issue if isinstance(raw_issue, str) else None
            activation = _activation_from_status(
                expected=expected,
                connection_unknown=connection_unknown,
                connected=connected,
                active=active,
                reported=reported,
                staged=staged,
                activation_issue=issue,
            )
            return {
                **row,
                "activation": activation,
                "connected": None if connection_unknown else connected,
                "edid_sha256": reported,
                "override_sha256": staged,
                "activation_issue": issue,
            }
        return {
            **row,
            "activation": "unavailable",
            "connected": None,
            "edid_sha256": None,
            "override_sha256": None,
            "activation_issue": "permission_denied",
        }
    except (OSError, ValueError):
        return {
            **row, "activation": "unavailable", "connected": None, "edid_sha256": None, "override_sha256": None,
        }
    reported = digest(current.original) if current.connected and current.original else None
    staged = digest(current.override) if current.override is not None else None
    activation = _activation_from_status(
        expected=expected,
        connection_unknown=current.connection_unknown,
        connected=current.connected,
        active=current.active,
        reported=reported,
        staged=staged,
        activation_issue=current.activation_issue,
    )
    return {
        **row, "activation": activation, "connected": None if current.connection_unknown else current.connected,
        "edid_sha256": reported, "override_sha256": staged, "activation_issue": current.activation_issue,
    }


def _invoke_revert_compositor_mode(
    connector: str,
    switch_result: _modeset.ModeSwitchResult,
    *,
    session_context: SessionContext | None,
    timeout: float | None,
) -> bool:
    fn = _modeset.revert_compositor_mode
    params = inspect.signature(fn).parameters
    accepts_var_kw = any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values())
    kwargs: dict[str, Any] = {}
    if "session_context" in params or accepts_var_kw:
        kwargs["session_context"] = session_context
    if timeout is not None and ("timeout" in params or accepts_var_kw):
        kwargs["timeout"] = timeout
    return bool(fn(connector, switch_result, **kwargs))


def _format_revert_success_message(switch_result: _modeset.ModeSwitchResult) -> str:
    prev = switch_result.previous_mode
    if isinstance(prev, dict):
        width = prev.get("width")
        height = prev.get("height")
        hz = _finite_number(prev.get("refresh_hz"))
        if type(width) is int and type(height) is int and hz is not None:
            return f"Restored previous mode ({width}x{height}@{hz:.2f} Hz)."
    return "Restored previous compositor mode."


@contextmanager
def _write(
    edits: list[system.DisplayEdit],
    *,
    timeout: int = 30,
    allow_experimental: bool = False,
) -> Iterator[tuple[list[system.OverrideSnapshot], Callable[[], None]]]:
    watchdog_timeout = float(timeout)
    if len(edits) == 1:
        edit = edits[0]
        extra: dict[str, Any] = {}
        params = inspect.signature(system.write_trial).parameters
        if "trial_timeout" in params:
            extra["trial_timeout"] = watchdog_timeout
        if allow_experimental and "allow_experimental" in params:
            extra["allow_experimental"] = True
        with system.write_trial(
            edit.connector, edit.candidate, confirm=True, activate=True, expected_original=edit.original,
            expected_override=edit.expected_override, **extra,
        ) as (snapshot, keep):
            yield [snapshot], keep
    else:
        extra = {}
        params = inspect.signature(system.write_group_trial).parameters
        if "trial_timeout" in params:
            extra["trial_timeout"] = watchdog_timeout
        if allow_experimental and "allow_experimental" in params:
            extra["allow_experimental"] = True
        with system.write_group_trial(edits, confirm=True, **extra) as result:
            yield result


class Trial:
    def __init__(
        self,
        session_id: str,
        edits: list[system.DisplayEdit],
        timeout: int,
        *,
        via_polkit: bool = False,
        allow_experimental: bool = False,
        target_mode: _modeset.ModeTarget | None = None,
    ) -> None:
        self.session_id = session_id
        self.connectors = frozenset(edit.connector for edit in edits)
        self.trial_id = secrets.token_urlsafe(24)
        self._via_polkit = via_polkit
        self._allow_experimental = allow_experimental
        self._target_mode = target_mode
        self._mode_switches: dict[str, _modeset.ModeSwitchResult] = {}
        self._revert_attempted_connectors: set[str] = set()
        self._mode_switch_pending = False
        self._retain_requested = False
        self._helper_exited_early = False
        self._mode_session_context: SessionContext | None = None
        self._mode_session_resolved = False
        self._polkit_session: _polkit.PolkitLiveTrialSession | None = None
        self._local_before_signals: dict[str, _signal.SignalReading | None] = {}
        self._signals_before: dict[str, _signal.SignalReading | None] = {}
        self._signals_after: dict[str, _signal.SignalReading | None] = {}
        self._signal_read_gen = 0
        self._signals_after_gen: dict[str, int] = dict.fromkeys(self.connectors, 0)
        self._metadata: dict[str, str] = {}
        self._original_sha256: dict[str, str] = {
            edit.connector: digest(edit.original)
            for edit in edits
            if edit.original is not None
        }
        # Trials owns these counters under its registry lock. A later trial
        # invalidates earlier approvals even if undo restores identical bytes.
        self.recovery_versions = dict.fromkeys(self.connectors, 0)
        self._targets: list[_Target] = [
            {
                "connector": edit.connector, "sha256": digest(edit.candidate),
                "backup_path": None, "recovery_command": None, "recovery_preview_command": None,
                "signal_before": None, "signal_after": None, "signal_diff": None,
            }
            for edit in edits
        ]
        self.timeout = timeout
        self._lock = threading.Condition()
        self._state = "starting"
        self._deadline = 0.0
        self._error: dict[str, Any] = {}
        self._status = 200

    def _capture_local_before(self, edits: Sequence[system.DisplayEdit]) -> None:
        captured = _capture_local_signals([edit.connector for edit in edits])
        if captured:
            self._local_before_signals.update(captured)

    def _recovery(
        self, edits: list[system.DisplayEdit], snapshots: Sequence[system.OverrideSnapshot],
        *, restored: frozenset[str] = frozenset(),
    ) -> bool:
        if len(edits) != len(snapshots) or any(
            (edit.connector, edit.original, edit.candidate) != (saved.connector, saved.original, saved.applied)
            for edit, saved in zip(edits, snapshots, strict=True)
        ):
            return False
        for target, snapshot in zip(self._targets, snapshots, strict=True):
            backup = str(snapshot.backup_path)
            target["backup_path"] = backup
            self._metadata[snapshot.connector] = snapshot.metadata_sha256
            command = ["sudo", admin_cli(), "restore-override", backup]
            target["recovery_command"] = shlex.join([*command, "--confirm"])
            target["recovery_preview_command"] = shlex.join([*command, "--dry-run"])
            # Only a final readback after all peer scans proves this target
            # was restored. Unknown outcomes remain available for review.
            if snapshot.connector in restored:
                target["recovery"] = {"action": "rollback", "backup_path": backup}
        return True

    def _recovery_from_polkit(
        self,
        edits: list[system.DisplayEdit],
        snapshots: Sequence[Any],
        *,
        restored: frozenset[str] = frozenset(),
    ) -> bool:
        if len(edits) != len(snapshots):
            return False
        parsed: list[tuple[str, str, str]] = []
        for edit, saved in zip(edits, snapshots, strict=True):
            if not isinstance(saved, dict) or edit.original is None:
                return False
            backup = saved.get("backup_path")
            meta = saved.get("metadata_sha256")
            if (
                saved.get("connector") != edit.connector
                or saved.get("original_sha256") != digest(edit.original)
                or saved.get("applied_sha256") != digest(edit.candidate)
                or not isinstance(backup, str)
                or not backup
                or not isinstance(meta, str)
                or not meta
            ):
                return False
            parsed.append((edit.connector, backup, meta))
        for target, (connector, backup, meta) in zip(self._targets, parsed, strict=True):
            target["backup_path"] = backup
            self._metadata[connector] = meta
            command = ["sudo", admin_cli(), "restore-override", backup]
            target["recovery_command"] = shlex.join([*command, "--confirm"])
            target["recovery_preview_command"] = shlex.join([*command, "--dry-run"])
            if connector in restored:
                target["recovery"] = {"action": "rollback", "backup_path": backup}
        return True

    def _apply_direct_signals(
        self,
        before_map: dict[str, _signal.SignalReading | None],
        after_map: dict[str, _signal.SignalReading | None],
    ) -> None:
        self._signal_read_gen += 1
        gen = self._signal_read_gen
        for target in self._targets:
            connector = target["connector"]
            before = before_map.get(connector)
            after = after_map.get(connector)
            self._signals_before[connector] = before
            self._signals_after[connector] = after
            self._signals_after_gen[connector] = gen
            diff = _safe_diff_signals(before, after)
            target["signal_before"] = _serialize_trial_signal(before)
            target["signal_after"] = _serialize_trial_signal(after)
            target["signal_diff"] = diff.to_dict() if diff is not None else None

    def _update_direct_signals_after_locked(
        self,
        updates: Mapping[str, _signal.SignalReading],
        *,
        read_gen: int,
        only_if_changed: bool = False,
    ) -> None:
        for target in self._targets:
            connector = target["connector"]
            candidate = updates.get(connector)
            if candidate is None:
                continue
            if read_gen < self._signals_after_gen.get(connector, 0):
                continue
            current_after = self._signals_after.get(connector)
            if only_if_changed and _signal_fingerprint(candidate) == _signal_fingerprint(current_after):
                continue
            self._signals_after_gen[connector] = read_gen
            self._signals_after[connector] = candidate
            before = self._signals_before.get(connector)
            if before is None:
                before = _parse_signal_dict(target["signal_before"])
                self._signals_before[connector] = before
            diff = _safe_diff_signals(before, candidate)
            target["signal_after"] = _serialize_trial_signal(candidate)
            target["signal_diff"] = diff.to_dict() if diff is not None else None

    def _apply_polkit_signals(
        self,
        raw_signals: Any,
        local_after_map: dict[str, _signal.SignalReading | None] | None = None,
        *,
        preserve_existing: bool = False,
        session_refresh_disabled: bool = False,
    ) -> None:
        after_locals = local_after_map or {}
        if preserve_existing:
            has_local_after = any(val is not None for val in after_locals.values())
            if not isinstance(raw_signals, dict) and not has_local_after:
                return
        elif not isinstance(raw_signals, dict) and not self._local_before_signals and not after_locals:
            return
        signals_map = raw_signals if isinstance(raw_signals, dict) else {}
        for target in self._targets:
            connector = target["connector"]
            entry = signals_map.get(connector)
            entry_dict = entry if isinstance(entry, dict) else {}
            raw_before = entry_dict.get("before")
            raw_after = entry_dict.get("after")
            raw_diff = entry_dict.get("diff")

            local_before = self._local_before_signals.get(connector)
            local_after = after_locals.get(connector)

            if preserve_existing:
                has_raw_before = isinstance(raw_before, dict) and bool(raw_before)
                has_raw_after = isinstance(raw_after, dict) and bool(raw_after)
                if not has_raw_before and not has_raw_after and local_after is None:
                    continue
                before_reading = _parse_signal_dict(raw_before) if has_raw_before else None
                if before_reading is not None and local_before is not None:
                    before_reading = merge_signal_readings_safe(before_reading, local_before)
                elif before_reading is None:
                    before_reading = (
                        _parse_signal_dict(target["signal_before"])
                        or self._signals_before.get(connector)
                        or local_before
                    )
                after_reading = _parse_signal_dict(raw_after) if has_raw_after else None
                if after_reading is not None and local_after is not None:
                    after_reading = merge_signal_readings_safe(after_reading, local_after)
                elif after_reading is None and local_after is not None:
                    prev_after = _parse_signal_dict(target["signal_after"]) or self._signals_after.get(connector)
                    if (
                        prev_after is not None
                        and not session_refresh_disabled
                        and _negotiated_mode_unchanged(prev_after, local_after)
                    ):
                        after_reading = _overlay_fresh_local_reading(prev_after, local_after)
                    else:
                        after_reading = _as_local_only_reading(
                            local_after,
                            mark_access_limited=(
                                session_refresh_disabled
                                or prev_after is not None
                                or local_after.debugfs_access_limited
                            ),
                        )
                elif after_reading is None:
                    after_reading = _parse_signal_dict(target["signal_after"]) or self._signals_after.get(connector)

                if before_reading is not None and (has_raw_before or target["signal_before"] is None):
                    self._signals_before[connector] = before_reading
                    target["signal_before"] = _serialize_trial_signal(before_reading)
                if after_reading is not None and (has_raw_after or local_after is not None):
                    self._signals_after[connector] = after_reading
                    target["signal_after"] = _serialize_trial_signal(after_reading)
                diff = _safe_diff_signals(before_reading, after_reading)
                if diff is not None:
                    target["signal_diff"] = diff.to_dict()
                elif isinstance(raw_diff, dict) and has_raw_before and has_raw_after:
                    target["signal_diff"] = raw_diff
                continue

            before_reading = _parse_signal_dict(raw_before)
            after_reading = _parse_signal_dict(raw_after)
            if (
                local_before is not None
                or local_after is not None
                or before_reading is not None
                or after_reading is not None
            ):
                if before_reading is not None and local_before is not None:
                    before_reading = merge_signal_readings_safe(before_reading, local_before)
                elif before_reading is None:
                    before_reading = local_before
                if after_reading is not None and local_after is not None:
                    after_reading = merge_signal_readings_safe(after_reading, local_after)
                elif after_reading is None:
                    after_reading = local_after
                self._signals_before[connector] = before_reading
                self._signals_after[connector] = after_reading
                target["signal_before"] = (
                    _serialize_trial_signal(before_reading)
                    if before_reading is not None
                    else _strip_kernel_modes(raw_before)
                )
                target["signal_after"] = (
                    _serialize_trial_signal(after_reading)
                    if after_reading is not None
                    else _strip_kernel_modes(raw_after)
                )
                diff = _safe_diff_signals(before_reading, after_reading)
                if diff is not None:
                    target["signal_diff"] = diff.to_dict()
                elif isinstance(raw_diff, dict):
                    target["signal_diff"] = raw_diff
                else:
                    target["signal_diff"] = None
                continue

            if not isinstance(entry, dict):
                continue
            target["signal_before"] = _strip_kernel_modes(raw_before)
            target["signal_after"] = _strip_kernel_modes(raw_after)
            target["signal_diff"] = raw_diff if isinstance(raw_diff, dict) else None

    def _resolve_mode_session_context(self) -> SessionContext | None:
        if not self._mode_session_resolved:
            try:
                self._mode_session_context = capture_session_context(_capture_session_metadata())
            except Exception:
                self._mode_session_context = None
            self._mode_session_resolved = True
        return self._mode_session_context

    def _clear_polkit_session(self, session: _polkit.PolkitLiveTrialSession) -> None:
        with self._lock:
            if self._polkit_session is session:
                self._polkit_session = None

    def _on_polkit_helper_exit(self, session: _polkit.PolkitLiveTrialSession) -> None:
        with self._lock:
            if self._polkit_session is not session:
                return
            self._helper_exited_early = True
            if self._state == "pending":
                self._state = "reverting"
            self._lock.notify_all()

    def _update_mode_switch_revert_locked(
        self,
        connector: str,
        switch_result: _modeset.ModeSwitchResult,
        *,
        ok: bool,
        message: str,
    ) -> None:
        target = next((row for row in self._targets if row["connector"] == connector), None)
        if target is None:
            return
        existing = target.get("mode_switch")
        updated = dict(existing) if isinstance(existing, dict) else switch_result.to_dict()
        updated["revert_attempted"] = True
        updated["revert_ok"] = ok
        updated["revert_message"] = message
        target["mode_switch"] = updated

    def _revert_single_mode_switch(
        self,
        connector: str,
        switch_result: _modeset.ModeSwitchResult,
        *,
        mark_post_rollback: bool,
    ) -> bool:
        ctx = self._resolve_mode_session_context()
        retry_deadline = time.monotonic() + _MODE_REVERT_BUDGET_SECONDS
        ok = False
        last_exc: Exception | None = None
        for attempt in range(_MODE_REVERT_MAX_ATTEMPTS):
            if attempt > 0:
                remaining = retry_deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(_MODE_REVERT_RETRY_SLEEP_SECONDS, remaining))
            remaining = retry_deadline - time.monotonic()
            if attempt > 0 and remaining <= 0:
                break
            attempt_timeout = max(0.25, remaining)
            try:
                ok = _invoke_revert_compositor_mode(
                    connector,
                    switch_result,
                    session_context=ctx,
                    timeout=attempt_timeout,
                )
            except Exception as exc:
                last_exc = exc
                ok = False
            if ok:
                break

        if ok:
            revert_message = _format_revert_success_message(switch_result)
        elif last_exc is not None:
            detail = str(last_exc).strip() or type(last_exc).__name__
            revert_message = (
                f"Could not restore previous compositor mode ({detail}); "
                "restore your display mode manually in OS Display Settings."
            )
            logger.warning(
                "Failed to revert compositor mode on %s (%s): %s",
                connector,
                switch_result.compositor or "unknown",
                detail,
            )
        else:
            revert_message = (
                "Could not restore previous compositor mode; "
                "restore your display mode manually in OS Display Settings."
            )
            logger.warning(
                "Failed to revert compositor mode on %s (%s) after EDID rollback.",
                connector,
                switch_result.compositor or "unknown",
            )

        with self._lock:
            if mark_post_rollback:
                self._revert_attempted_connectors.add(connector)
            if ok and self._mode_switches.get(connector) is switch_result:
                del self._mode_switches[connector]
            self._update_mode_switch_revert_locked(
                connector,
                switch_result,
                ok=ok,
                message=revert_message,
            )
        return ok

    def _mark_mode_switches_already_reverted(self, connectors: Sequence[str] | set[str]) -> None:
        if not connectors:
            return
        with self._lock:
            for connector in connectors:
                switch_result = self._mode_switches.get(connector)
                if switch_result is None:
                    continue
                self._revert_attempted_connectors.add(connector)
                del self._mode_switches[connector]
                self._update_mode_switch_revert_locked(
                    connector,
                    switch_result,
                    ok=True,
                    message=_format_revert_success_message(switch_result),
                )

    def _revert_mode_switches(self) -> None:
        with self._lock:
            if self._retain_requested or not self._mode_switches:
                return
            pending_reverts = [
                (connector, switch_result)
                for connector, switch_result in self._mode_switches.items()
                if connector not in self._revert_attempted_connectors
            ]
        for connector, switch_result in pending_reverts:
            self._revert_single_mode_switch(connector, switch_result, mark_post_rollback=True)

    def revert_connector_mode_switch(self, connector: str) -> bool:
        """Revert any recorded compositor mode switch for one connector after post-Keep recovery."""
        with self._lock:
            switch_result = self._mode_switches.get(connector)
        if switch_result is None:
            return False
        return self._revert_single_mode_switch(connector, switch_result, mark_post_rollback=False)

    def _run_mode_switch(
        self,
        connector: str,
        before_signal: _signal.SignalReading | None,
        *,
        timeout: float | None = None,
        pre_record_hook: Callable[[dict[str, Any]], None] | None = None,
        post_clear_hook: Callable[[], None] | None = None,
    ) -> _modeset.ModeSwitchResult:
        target_mode = self._target_mode
        assert target_mode is not None
        ctx = self._resolve_mode_session_context()
        fn = _modeset.apply_compositor_mode
        params = inspect.signature(fn).parameters
        accepts_var_kw = any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values())
        kwargs: dict[str, Any] = {}
        if "session_context" in params or accepts_var_kw:
            kwargs["session_context"] = ctx
        if "before_signal" in params or accepts_var_kw:
            kwargs["before_signal"] = before_signal
        if timeout is not None and ("timeout" in params or accepts_var_kw):
            kwargs["timeout"] = timeout
        if pre_record_hook is not None and ("pre_record_hook" in params or accepts_var_kw):
            kwargs["pre_record_hook"] = pre_record_hook
        if post_clear_hook is not None and ("post_clear_hook" in params or accepts_var_kw):
            kwargs["post_clear_hook"] = post_clear_hook
        try:
            return fn(connector, target_mode, **kwargs)
        except Exception as exc:
            return _modeset.ModeSwitchResult(
                applied=False,
                message=str(exc) or type(exc).__name__,
                status="failed",
            )

    def _settle_after_mode_switch(self, connector: str) -> bool:
        if not _should_settle_signal([connector]):
            with self._lock:
                return self._state == "pending"
        with self._lock:
            if self._state != "pending":
                return False
            self._lock.wait(0.25)
            return self._state == "pending"

    def _polkit_refresh_timeout(self, remaining: float) -> float | None:
        reserve = min(2.0, float(self.timeout) * 0.25)
        min_required = reserve + min(0.5, reserve)
        if remaining < min_required:
            return None
        return min(5.0, max(0.5, remaining - reserve))

    def _poll_polkit_signals(
        self,
        session: _polkit.PolkitLiveTrialSession,
    ) -> tuple[dict[str, Any], bool]:
        """Poll root debugfs signals from the active Polkit helper within remaining deadline."""
        with self._lock:
            if self._state != "pending" or self._polkit_session is not session:
                return {}, False
            remaining = self._deadline - time.monotonic()
        if getattr(session, "helper_exited", False):
            self._on_polkit_helper_exit(session)
            return {}, True
        if _is_polkit_refresh_disabled(session):
            return {}, False
        refresh_fn = getattr(session, "refresh_signals", None)
        if not callable(refresh_fn):
            return {}, False
        poll_timeout = self._polkit_refresh_timeout(remaining)
        if poll_timeout is None:
            return {}, False
        raw_signals: dict[str, Any] = {}
        try:
            polled = refresh_fn(timeout=poll_timeout)
            if isinstance(polled, dict):
                raw_signals = polled
        except Exception:
            raw_signals = {}
        if getattr(session, "helper_exited", False):
            self._on_polkit_helper_exit(session)
            return {}, True
        return raw_signals, False

    def _refresh_polkit_signals(
        self,
        session: _polkit.PolkitLiveTrialSession | None,
        connectors: Sequence[str],
    ) -> None:
        if session is None:
            return
        raw_signals, helper_exited = self._poll_polkit_signals(session)
        if helper_exited:
            return
        with self._lock:
            if self._state != "pending" or self._polkit_session is not session:
                return
        local_after_map = _capture_local_signals(connectors)
        refresh_disabled = _is_polkit_refresh_disabled(session)
        with self._lock:
            if self._state == "pending" and self._polkit_session is session:
                self._apply_polkit_signals(
                    raw_signals,
                    local_after_map,
                    preserve_existing=True,
                    session_refresh_disabled=refresh_disabled,
                )

    def _make_pre_record_hook(
        self,
        connector: str,
        *,
        keep: Callable[[], None] | None = None,
        session: _polkit.PolkitLiveTrialSession | None = None,
    ) -> Callable[[dict[str, Any]], None] | None:
        if session is not None:
            recorder = getattr(session, "record_mode_switch", None)
            if not callable(recorder):
                return None

            def _polkit_pre_record(entry: dict[str, Any]) -> None:
                with self._lock:
                    if self._state != "pending" or self._polkit_session is not session:
                        raise RuntimeError("Trial is no longer pending.")
                    remaining = self._deadline - time.monotonic()
                if remaining <= 0.5:
                    raise RuntimeError("Insufficient remaining trial time to record mode switch.")
                params = inspect.signature(recorder).parameters
                accepts_var_kw = any(param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values())
                rec_kwargs: dict[str, Any] = {}
                if "timeout" in params or accepts_var_kw:
                    rec_kwargs["timeout"] = min(1.5, max(0.5, remaining - 0.5))
                ok = bool(recorder(connector, entry, **rec_kwargs))
                if getattr(session, "helper_exited", False):
                    self._on_polkit_helper_exit(session)
                if not ok:
                    raise RuntimeError(f"Polkit helper did not record mode-switch rollback metadata for {connector}.")

            return _polkit_pre_record

        if keep is not None:

            def _direct_pre_record(entry: dict[str, Any]) -> None:
                with self._lock:
                    if self._state != "pending":
                        raise RuntimeError("Trial is no longer pending.")
                supports_record = callable(getattr(keep, "record_mode_switch", None))
                ok = system.record_trial_mode_switch(keep, entry)
                if supports_record and not ok:
                    raise RuntimeError(f"Failed to record mode-switch rollback metadata for {connector}.")

            return _direct_pre_record

        return None

    def _make_post_clear_hook(
        self,
        connector: str,
        *,
        keep: Callable[[], None] | None = None,
        session: _polkit.PolkitLiveTrialSession | None = None,
    ) -> Callable[[], None] | None:
        if session is not None:
            cleaner = getattr(session, "clear_mode_switch", None)
            if not callable(cleaner):
                return None

            def _polkit_post_clear() -> None:
                with self._lock:
                    if self._state != "pending" or self._polkit_session is not session:
                        return
                    remaining = self._deadline - time.monotonic()
                if remaining <= 0.5:
                    return
                with suppress(Exception):
                    cleaner(connector, timeout=min(1.0, max(0.3, remaining - 0.5)))

            return _polkit_post_clear

        if keep is not None:

            def _direct_post_clear() -> None:
                with suppress(Exception):
                    system.clear_trial_mode_switch(keep, connector)

            return _direct_post_clear

        return None

    def _apply_target_mode(
        self,
        edit: system.DisplayEdit,
        *,
        keep: Callable[[], None] | None = None,
        session: _polkit.PolkitLiveTrialSession | None = None,
    ) -> None:
        connector = edit.connector
        with self._lock:
            if self._state != "pending":
                return
            remaining = self._deadline - time.monotonic()
            target = next(row for row in self._targets if row["connector"] == connector)
            if remaining < _MODE_SWITCH_MIN_REMAINING_SECONDS:
                target["mode_switch"] = _modeset.ModeSwitchResult(
                    applied=False,
                    message="Insufficient remaining trial time for compositor mode switch.",
                    status="skipped",
                ).to_dict()
                return
            cmd_timeout = min(5.0, max(1.0, remaining - 1.0))
            before_signal = self._signals_before.get(connector) or _parse_signal_dict(target["signal_before"])

        pre_record_hook = self._make_pre_record_hook(connector, keep=keep, session=session)
        post_clear_hook = self._make_post_clear_hook(connector, keep=keep, session=session)
        result = self._run_mode_switch(
            connector,
            before_signal,
            timeout=cmd_timeout,
            pre_record_hook=pre_record_hook,
            post_clear_hook=post_clear_hook,
        )
        with self._lock:
            target = next(row for row in self._targets if row["connector"] == connector)
            target["mode_switch"] = result.to_dict()
            if result.applied or getattr(result, "uncertain", False):
                self._mode_switches[connector] = result
        if not result.applied or not self._settle_after_mode_switch(connector):
            return

        if self._via_polkit:
            self._refresh_polkit_signals(session, (connector,))
            return

        with self._lock:
            if self._state != "pending":
                return
            self._signal_read_gen += 1
            read_gen = self._signal_read_gen
        refreshed = _safe_read_signal(connector)
        if refreshed is not None:
            with self._lock:
                if self._state == "pending":
                    self._update_direct_signals_after_locked({connector: refreshed}, read_gen=read_gen)

    def _apply_direct_target_mode(
        self,
        edit: system.DisplayEdit,
        before_map: dict[str, _signal.SignalReading | None] | None = None,
        after_map: dict[str, _signal.SignalReading | None] | None = None,
        *,
        keep: Callable[[], None] | None = None,
    ) -> None:
        del after_map
        if before_map is not None:
            with self._lock:
                if edit.connector not in self._signals_before and edit.connector in before_map:
                    self._signals_before[edit.connector] = before_map[edit.connector]
        self._apply_target_mode(edit, keep=keep)

    def _apply_polkit_target_mode(
        self,
        edit: system.DisplayEdit,
        session: _polkit.PolkitLiveTrialSession | None = None,
    ) -> None:
        self._apply_target_mode(edit, session=session)

    def refresh_live_signal(self) -> None:
        """Refresh signal telemetry while pending without altering state or deadline."""
        with self._lock:
            if self._state != "pending":
                return
            via_polkit = self._via_polkit
            session = self._polkit_session
            connectors = [target["connector"] for target in self._targets]
            self._signal_read_gen += 1
            read_gen = self._signal_read_gen
        if via_polkit:
            self._refresh_polkit_signals(session, connectors)
            return

        refreshed_map = _safe_read_signals_batch(connectors)
        valid_updates = {conn: reading for conn, reading in refreshed_map.items() if reading is not None}
        if not valid_updates:
            return
        with self._lock:
            if self._state != "pending":
                return
            self._update_direct_signals_after_locked(valid_updates, read_gen=read_gen)

    def awaits_recovery(self, connector: str) -> bool:
        with self._lock:
            return self._state in ("kept", "rollback_failed") and any(
                row["connector"] == connector and "recovery" not in row for row in self._targets
            )

    def recovery_metadata(self, connector: str) -> tuple[str, str, str]:
        """Return server-owned (backup_path, metadata_sha256, candidate_sha256) for a pending target."""
        with self._lock:
            if connector not in self.connectors:
                abort(404, "No such connector in this trial.")
            target = next(row for row in self._targets if row["connector"] == connector)
            path = target["backup_path"]
            if not path or not self.awaits_recovery(connector):
                conflict("recovery_stale", "No retained trial backup is awaiting recovery for this display.")
            return path, self._metadata[connector], target["sha256"]

    def recovery_snapshot(self, connector: str) -> system.OverrideSnapshot:
        """Use server-owned paths and the exact metadata captured at trial time."""
        path, expected, _ = self.recovery_metadata(connector)
        saved = system.load_override_snapshot(path)
        if saved.connector != connector or not saved.activate or saved.metadata_sha256 != expected:
            conflict("recovery_stale", "The original trial backup changed. Check the recorded backup files.")
        return saved

    def recovered(self, connector: str, action: str, backup: str) -> None:
        with self._lock:
            target = next(row for row in self._targets if row["connector"] == connector)
            target["recovery"] = {"action": action, "backup_path": backup}

    def _settle_direct_signals(self, edits: list[system.DisplayEdit]) -> None:
        """Refresh signal_after briefly on real host DRM while the trial stays pending."""
        connectors = [edit.connector for edit in edits]
        if not _should_settle_signal(connectors):
            return
        host_connectors = [name for name in connectors if os.path.isdir(os.path.join(_HOST_DRM_BASE, name))]
        if not host_connectors:
            return
        settle_deadline = time.monotonic() + min(_SIGNAL_SETTLE_MAX_SECONDS, float(self.timeout))
        while True:
            with self._lock:
                if self._state != "pending":
                    return
                remaining = settle_deadline - time.monotonic()
                if remaining <= 0:
                    return
                self._lock.wait(min(_SIGNAL_SETTLE_POLL_INTERVAL, remaining))
                if self._state != "pending":
                    return
                self._signal_read_gen += 1
                read_gen = self._signal_read_gen
            polled = _safe_read_signals_batch(host_connectors)
            valid_updates = {conn: reading for conn, reading in polled.items() if reading is not None}
            if valid_updates:
                with self._lock:
                    if self._state != "pending":
                        return
                    self._update_direct_signals_after_locked(
                        valid_updates,
                        read_gen=read_gen,
                        only_if_changed=True,
                    )

    def _run_direct(self, edits: list[system.DisplayEdit]) -> None:
        connectors = [edit.connector for edit in edits]
        before_map = _safe_read_signals_batch(connectors)
        retain = False
        snapshots: list[system.OverrideSnapshot] = []
        keep_handle: Callable[[], None] | None = None
        try:
            with _write(edits, timeout=self.timeout, allow_experimental=self._allow_experimental) as (
                snapshots,
                keep,
            ):
                keep_handle = keep
                after_map = _safe_read_signals_batch(connectors)
                with self._lock:
                    if not self._recovery(edits, snapshots):
                        raise ValueError("The verified display does not match the reviewed target")
                    self._apply_direct_signals(before_map, after_map)
                    # A shutdown request may already be restoring this trial.
                    entered_pending = self._state == "starting"
                    if entered_pending:
                        self._deadline = time.monotonic() + self.timeout
                        self._state = "pending"
                        if self._target_mode is not None and len(edits) == 1:
                            self._mode_switch_pending = True
                        self._lock.notify_all()
                if entered_pending:
                    if self._target_mode is not None and len(edits) == 1:
                        try:
                            self._apply_direct_target_mode(edits[0], keep=keep)
                        finally:
                            with self._lock:
                                self._mode_switch_pending = False
                                self._lock.notify_all()
                    self._settle_direct_signals(edits)
                with self._lock:
                    if self._state == "pending":
                        self._lock.wait_for(
                            lambda: self._state != "pending", max(0.0, self._deadline - time.monotonic())
                        )
                        if self._state == "pending":
                            self._state = "reverting"
                    retain = self._state == "keeping"
                if retain:
                    keep()
            if retain:
                with self._lock:
                    self._retain_requested = True
        finally:
            if not self._retain_requested:
                reverted_by_relight = getattr(keep_handle, "reverted_mode_switches", None)
                if isinstance(reverted_by_relight, (set, list, tuple)) and reverted_by_relight:
                    self._mark_mode_switches_already_reverted(
                        [conn for conn in reverted_by_relight if isinstance(conn, str)]
                    )
                self._revert_mode_switches()
        if retain:
            for edit in edits:
                if edit.original is not None:
                    persist.record_live_trial_witness(edit.connector, edit.original, edit.candidate)
        with self._lock:
            if not retain:
                replayed = {
                    snap.connector
                    for snap in snapshots
                    if getattr(snap, "emergency_baseline_replayed", False)
                }
                if replayed:
                    for target in self._targets:
                        if target["connector"] in replayed:
                            target["emergency_baseline_replayed"] = True
            self._state = "kept" if retain else "reverted"
            self._lock.notify_all()

    def _enter_polkit_pending(
        self,
        edits: list[system.DisplayEdit],
        pending_data: dict[str, Any],
        *,
        session: _polkit.PolkitLiveTrialSession | None = None,
        started_monotonic: float | None = None,
    ) -> None:
        raw_snapshots = pending_data.get("snapshots")
        with self._lock:
            if not isinstance(raw_snapshots, list) or not self._recovery_from_polkit(edits, raw_snapshots):
                raise ValueError("The verified display does not match the reviewed target")
        local_after_map = _capture_local_signals([edit.connector for edit in edits])
        with self._lock:
            self._apply_polkit_signals(pending_data.get("signals"), local_after_map)
            # A shutdown request may already be restoring this trial.
            entered_pending = self._state == "starting"
            if entered_pending:
                self._deadline = _resolve_polkit_deadline(pending_data, self.timeout, started_monotonic)
                self._state = "pending"
                if session is not None:
                    self._polkit_session = session
                if self._target_mode is not None and len(edits) == 1:
                    self._mode_switch_pending = True
                self._lock.notify_all()
        if entered_pending and session is not None:
            _wire_exit_callback(session, lambda: self._on_polkit_helper_exit(session))
            if getattr(session, "helper_exited", False):
                self._on_polkit_helper_exit(session)

    def _finish_polkit_session(self, session: _polkit.PolkitLiveTrialSession) -> None:
        kept = False
        outcome: dict[str, Any] = {}
        with self._lock:
            if self._state == "pending" and self._polkit_session is None:
                self._polkit_session = session
        try:
            with self._lock:
                if self._state == "pending" and not self._helper_exited_early:
                    self._lock.wait_for(
                        lambda: self._state != "pending" or self._helper_exited_early,
                        max(0.0, self._deadline - time.monotonic()),
                    )
                if self._state == "pending":
                    self._state = "reverting"
                retain = self._state == "keeping"
                if self._polkit_session is session:
                    self._polkit_session = None
            _preempt_polkit_session(session)
            decision: Literal["keep", "undo"] = "keep" if retain else "undo"
            outcome = session.decide(decision)
            final_state = outcome.get("state")
            if final_state == "kept":
                if not retain:
                    raise _polkit.PolkitHelperError(
                        "Polkit helper kept a trial after undo was requested.",
                        status_code=502,
                        code="polkit_protocol_error",
                    )
                with self._lock:
                    self._retain_requested = True
                kept = True
            elif final_state == "reverted":
                kept = False
            else:
                raise _polkit.PolkitHelperError(
                    "Polkit helper returned an unexpected trial outcome.",
                    status_code=502,
                    code="polkit_protocol_error",
                )
        finally:
            _wire_exit_callback(session, None)
            self._clear_polkit_session(session)
            session.close()
            if not kept:
                raw_reverted_ms = outcome.get("reverted_mode_switches") if isinstance(outcome, dict) else None
                if isinstance(raw_reverted_ms, (list, tuple, set)) and raw_reverted_ms:
                    self._mark_mode_switches_already_reverted(
                        [conn for conn in raw_reverted_ms if isinstance(conn, str)]
                    )
                self._revert_mode_switches()
        with self._lock:
            if not kept:
                raw_replayed = outcome.get("emergency_baseline_replayed")
                replayed: set[str] = set()
                if raw_replayed is True:
                    replayed = {target["connector"] for target in self._targets}
                elif isinstance(raw_replayed, (list, tuple, set)):
                    replayed = {str(name) for name in raw_replayed}
                raw_targets = outcome.get("targets")
                if isinstance(raw_targets, list):
                    for entry in raw_targets:
                        if isinstance(entry, dict) and entry.get("emergency_baseline_replayed") is True:
                            conn = entry.get("connector")
                            if isinstance(conn, str):
                                replayed.add(conn)
                raw_replayed_conns = outcome.get("replayed_connectors")
                if isinstance(raw_replayed_conns, (list, tuple, set)):
                    replayed.update(str(name) for name in raw_replayed_conns)
                if replayed:
                    for target in self._targets:
                        if target["connector"] in replayed:
                            target["emergency_baseline_replayed"] = True
            self._state = "kept" if kept else "reverted"
            self._lock.notify_all()

    def _run_polkit_worker(
        self,
        edits: list[system.DisplayEdit],
        session: _polkit.PolkitLiveTrialSession,
    ) -> None:
        try:
            with self._lock:
                should_modeset = (
                    self._state == "pending"
                    and self._target_mode is not None
                    and len(edits) == 1
                )
            if should_modeset:
                try:
                    self._apply_polkit_target_mode(edits[0], session)
                finally:
                    with self._lock:
                        self._mode_switch_pending = False
                        self._lock.notify_all()
            else:
                with self._lock:
                    if self._mode_switch_pending:
                        self._mode_switch_pending = False
                        self._lock.notify_all()
        except BaseException:
            _wire_exit_callback(session, None)
            self._clear_polkit_session(session)
            _preempt_polkit_session(session)
            try:
                session.close()
            finally:
                self._revert_mode_switches()
            raise
        self._finish_polkit_session(session)

    def _record_failure(self, edits: list[system.DisplayEdit], exc: BaseException) -> None:
        self._revert_mode_switches()
        with self._lock:
            self._mode_switch_pending = False
            self._polkit_session = None
            if isinstance(exc, system.OverrideRollbackError) and exc.snapshots:
                self._recovery(edits, exc.snapshots, restored=exc.restored_connectors)
            elif isinstance(exc, _polkit.PolkitHelperError):
                raw_snaps = exc.payload.get("snapshots")
                raw_restored = exc.payload.get("restored_connectors")
                if isinstance(raw_snaps, list) and raw_snaps:
                    restored: frozenset[str] = (
                        frozenset(str(name) for name in raw_restored)
                        if isinstance(raw_restored, list)
                        else frozenset()
                    )
                    self._recovery_from_polkit(edits, raw_snaps, restored=restored)
            self._status, self._error = failure(exc if isinstance(exc, Exception) else InterruptedError())
            self._state = "rollback_failed" if self._error.get("rollback_failed") else "failed"
            self._lock.notify_all()

    def run_polkit_pending(
        self,
        edits: list[system.DisplayEdit],
        session: _polkit.PolkitLiveTrialSession,
    ) -> None:
        """Run optional async mode switch and finish an already-pending Polkit trial."""
        try:
            self._run_polkit_worker(edits, session)
        except BaseException as exc:
            self._record_failure(edits, exc)

    def run(self, edits: list[system.DisplayEdit]) -> None:
        """Keep the same kernel lock for apply, decision, final readback and rollback."""
        try:
            if self._via_polkit:
                edit_dicts = _polkit_edit_dicts(edits)
                self._capture_local_before(edits)
                session = _polkit.PolkitLiveTrialSession()
                try:
                    pending_data = _start_polkit_session(
                        session,
                        edit_dicts,
                        self.timeout,
                        allow_experimental=self._allow_experimental,
                    )
                    started_monotonic = time.monotonic()
                    self._enter_polkit_pending(
                        edits,
                        pending_data,
                        session=session,
                        started_monotonic=started_monotonic,
                    )
                except BaseException:
                    _wire_exit_callback(session, None)
                    self._clear_polkit_session(session)
                    _preempt_polkit_session(session)
                    session.close()
                    raise
                self._run_polkit_worker(edits, session)
            else:
                self._run_direct(edits)
        except BaseException as exc:
            # An interrupted worker must still release clients waiting for its
            # result after the kernel context finishes compensation.
            self._record_failure(edits, exc)

    def cancel_unconfirmed(self) -> None:
        session_to_preempt: _polkit.PolkitLiveTrialSession | None = None
        with self._lock:
            if self._state in ("starting", "pending"):
                self._state = "reverting"
                session_to_preempt = self._polkit_session
                self._lock.notify_all()
        _preempt_polkit_session(session_to_preempt)

    def wait_finished(self) -> str | None:
        with self._lock:
            self._lock.wait_for(lambda: self._state in _FINAL)
            if self._state == "rollback_failed":
                return str(self._error["error"])
            return None

    @property
    def finished(self) -> bool:
        with self._lock:
            return self._state in _FINAL

    def _claim_decision_locked(self, decision: str) -> _polkit.PolkitLiveTrialSession | None:
        if self._state != "pending" or time.monotonic() >= self._deadline:
            conflict("trial_not_pending", "This trial is no longer pending. Check its current status.")
        if decision == "keep" and self._mode_switch_pending:
            conflict(
                "trial_not_pending",
                "Wait for display mode switching to finish before keeping this trial.",
            )
        self._state = "keeping" if decision == "keep" else "reverting"
        session = self._polkit_session
        self._lock.notify_all()
        return session

    def request_decision(self, decision: str) -> None:
        """Claim a pending trial without waiting for the driver's readback."""
        with self._lock:
            session_to_preempt = self._claim_decision_locked(decision)
        _preempt_polkit_session(session_to_preempt)

    def result(self, decision: str = "status", *, wait_start: bool = False) -> tuple[dict[str, Any], int]:
        if decision == "observe":
            # Final targets cannot change. Read them outside the worker lock and never during history polling.
            if not self.finished:
                conflict("trial_not_pending", "Wait until this trial finishes before checking the display.")
            return {"trial_id": self.trial_id, "observations": [_observe(t) for t in self._targets]}, 200
        if decision == "refresh_signal":
            self.refresh_live_signal()
            decision = "status"
        if decision != "status":
            with self._lock:
                if wait_start:
                    self._lock.wait_for(lambda: self._state != "starting")
                session_to_preempt = self._claim_decision_locked(decision)
            _preempt_polkit_session(session_to_preempt)
        with self._lock:
            if wait_start and decision == "status":
                self._lock.wait_for(lambda: self._state != "starting")
            if decision != "status":
                self._lock.wait_for(lambda: self._state in _FINAL)
            pending = self._state == "pending"
            kept = self._state == "kept"
            mode_switch_pending = bool(self._mode_switch_pending)
            # Only the Keep response has just verified the final readback.
            active = pending or (kept and decision == "keep")
            apply_verified = active and not mode_switch_pending
            activation = "not_checked" if kept else self._state
            if not pending:
                signal_refresh_supported = False
            elif self._via_polkit:
                if self._polkit_session is None:
                    signal_refresh_supported = False
                else:
                    supported = getattr(self._polkit_session, "refresh_supported", None)
                    if isinstance(supported, bool):
                        signal_refresh_supported = supported
                    else:
                        signal_refresh_supported = not getattr(self._polkit_session, "_refresh_disabled", False)
            else:
                signal_refresh_supported = True
            seconds = max(0, math.ceil(self._deadline - time.monotonic())) if pending else 0
            targets = [target.copy() for target in self._targets]
            if self._state == "reverted":
                for row in targets:
                    if row.get("emergency_baseline_replayed"):
                        continue
                    orig_sha = self._original_sha256.get(row["connector"])
                    if orig_sha is not None:
                        row["restored_edid_sha256"] = orig_sha
            return {
                "trial_id": self.trial_id,
                **(targets[0] if len(targets) == 1 else {"targets": targets}),
                "state": self._state, "timeout_seconds": self.timeout, "seconds_remaining": seconds,
                "pending_confirmation": pending,
                "mode_switch_pending": mode_switch_pending,
                "signal_refresh_supported": signal_refresh_supported,
                "verified_at_keep": kept, "apply_verified": apply_verified,
                "activation": "active" if apply_verified else activation,
                **self._error,
            }, self._status


class Trials:
    """Prevent overlapping changes to the same display, including persistent installs."""

    def __init__(self) -> None:
        self._lock = threading.Condition()
        self._closing = False
        self._trials: dict[str, Trial] = {}
        self._mutations: set[str] = set()
        self._closing_rollback_errors: list[str] = []

    def has_active(self) -> bool:
        """Return True if any live trial or persistent mutation is still active."""
        with self._lock:
            return bool(self._mutations) or any(not trial.finished for trial in self._trials.values())

    def try_begin_shutdown(self) -> bool:
        """Atomically block new work and enter shutdown if no trial or mutation is active."""
        with self._lock:
            if self._mutations or any(not trial.finished for trial in self._trials.values()):
                return False
            self._closing = True
            return True

    def abort_shutdown(self) -> None:
        """Clear the closing guard if a shutdown callback fails before stopping."""
        with self._lock:
            self._closing = False
            self._lock.notify_all()

    def shutdown(self) -> None:
        """Stop new changes, undo unconfirmed trials and let active transactions finish."""
        with self._lock:
            self._closing = True
            active = [trial for trial in self._trials.values() if not trial.finished]
            for trial in active:
                trial.cancel_unconfirmed()
            self._lock.wait_for(lambda: not self._mutations)
            for trial in self._trials.values():
                if not trial.finished and trial not in active:
                    trial.cancel_unconfirmed()
                    active.append(trial)
            closing_errors = list(self._closing_rollback_errors)
            self._closing_rollback_errors.clear()
        errors = list(closing_errors)
        errors.extend(error for trial in active if (error := trial.wait_finished()))
        if errors:
            raise system.OverrideRollbackError(" | ".join(errors))

    def _check(self, connector: str) -> None:
        if self._closing:
            conflict("session_or_restart", "The local editor is shutting down.")
        if connector in self._mutations or any(
            connector in t.connectors and not t.finished for t in self._trials.values()
        ):
            conflict("operation_busy", "Another operation is in progress on this connector.")

    @contextmanager
    def reserve(self, connector: str | Sequence[str]) -> Iterator[None]:
        targets = (connector,) if isinstance(connector, str) else tuple(connector)
        with self._lock:
            for target in targets:
                self._check(target)
            self._mutations.update(targets)
        try:
            yield
        finally:
            with self._lock:
                self._mutations.difference_update(targets)
                self._lock.notify_all()

    def _evict_candidate(self, *, excluding: frozenset[str] = frozenset()) -> str | None:
        if len(self._trials) < 32:
            return None
        active_mutations = self._mutations - excluding
        return next(
            (
                key for key, item in self._trials.items()
                if item.finished and item.connectors.isdisjoint(active_mutations)
            ),
            None,
        )

    def _register_failed_polkit_trial(self, trial: Trial, authorize: Callable[[], object]) -> None:
        with self._lock:
            if self._closing and trial._state == "rollback_failed":
                err_msg = str(trial._error.get("error") or "Rollback failed.")
                self._closing_rollback_errors.append(err_msg)
            oldest = self._evict_candidate(excluding=trial.connectors)
            with suppress(Exception):
                authorize()
            if oldest is not None:
                del self._trials[oldest]
            for previous in self._trials.values():
                for name in previous.connectors & trial.connectors:
                    previous.recovery_versions[name] += 1
            self._trials[trial.trial_id] = trial
            self._mutations.difference_update(trial.connectors)
            self._lock.notify_all()

    def _abort_closing_polkit_session(
        self,
        trial: Trial,
        edits: list[system.DisplayEdit],
        session: _polkit.PolkitLiveTrialSession,
    ) -> None:
        _wire_exit_callback(session, None)
        trial._clear_polkit_session(session)
        _preempt_polkit_session(session)
        rollback_err: BaseException | None = None
        try:
            outcome = session.decide("undo")
            if not isinstance(outcome, dict) or outcome.get("state") != "reverted":
                rollback_err = _polkit.PolkitHelperError(
                    "Polkit helper returned an unexpected trial outcome during shutdown.",
                    status_code=502,
                    code="polkit_protocol_error",
                )
        except BaseException as exc:
            rollback_err = exc
        finally:
            session.close()
            trial._revert_mode_switches()
        if rollback_err is not None:
            trial._record_failure(edits, rollback_err)
            err_msg = str(trial._error.get("error") or rollback_err)
            with self._lock:
                self._closing_rollback_errors.append(err_msg)
            raise rollback_err

    def _start_polkit(
        self,
        user: str,
        edits: list[system.DisplayEdit],
        timeout: int,
        *,
        authorize: Callable[[], object],
        allow_experimental: bool = False,
        target_mode: _modeset.ModeTarget | None = None,
    ) -> Trial:
        edit_dicts = _polkit_edit_dicts(edits)
        trial = Trial(
            user,
            edits,
            timeout,
            via_polkit=True,
            allow_experimental=allow_experimental,
            target_mode=target_mode,
        )
        with self._lock:
            for connector in trial.connectors:
                self._check(connector)
            if len(self._trials) >= 32 and self._evict_candidate() is None:
                conflict("operation_busy", "All display trials are busy.")
            self._mutations.update(trial.connectors)

        released = False
        session_closed = False
        trial._capture_local_before(edits)
        session = _polkit.PolkitLiveTrialSession()
        try:
            try:
                pending_data = _start_polkit_session(
                    session,
                    edit_dicts,
                    timeout,
                    allow_experimental=allow_experimental,
                )
                started_monotonic = time.monotonic()
            except BaseException as exc:
                session.close()
                session_closed = True
                if is_pre_write_polkit_error(exc):
                    raise
                trial._record_failure(edits, exc)
                self._register_failed_polkit_trial(trial, authorize)
                released = True
                return trial

            with self._lock:
                closing = self._closing
            if closing:
                session_closed = True
                self._abort_closing_polkit_session(trial, edits, session)
                conflict("session_or_restart", "The local editor is shutting down.")

            try:
                trial._enter_polkit_pending(
                    edits,
                    pending_data,
                    session=session,
                    started_monotonic=started_monotonic,
                )
            except BaseException as exc:
                _wire_exit_callback(session, None)
                trial._clear_polkit_session(session)
                _preempt_polkit_session(session)
                session.close()
                session_closed = True
                trial._record_failure(edits, exc)
                self._register_failed_polkit_trial(trial, authorize)
                released = True
                return trial

            closing = False
            with self._lock:
                if self._closing:
                    closing = True
                else:
                    oldest = self._evict_candidate(excluding=trial.connectors)
                    if len(self._trials) >= 32 and oldest is None:
                        conflict("operation_busy", "All display trials are busy.")
                    authorize()
                    worker = threading.Thread(
                        target=trial.run_polkit_pending,
                        args=(edits, session),
                        name="EDID confirmation",
                        daemon=False,
                    )
                    worker.start()
                    if oldest is not None:
                        del self._trials[oldest]
                    for previous in self._trials.values():
                        for name in previous.connectors & trial.connectors:
                            previous.recovery_versions[name] += 1
                    self._trials[trial.trial_id] = trial
                    self._mutations.difference_update(trial.connectors)
                    self._lock.notify_all()
                    released = True

            if closing:
                session_closed = True
                self._abort_closing_polkit_session(trial, edits, session)
                conflict("session_or_restart", "The local editor is shutting down.")
            return trial
        except BaseException:
            if not released:
                _wire_exit_callback(session, None)
                trial._clear_polkit_session(session)
                _preempt_polkit_session(session)
                try:
                    if not session_closed:
                        session.close()
                finally:
                    trial._revert_mode_switches()
            raise
        finally:
            if not released:
                with self._lock:
                    self._mutations.difference_update(trial.connectors)
                    self._lock.notify_all()

    def start(
        self,
        user: str,
        edits: list[system.DisplayEdit],
        timeout: int,
        *,
        authorize: Callable[[], object],
        via_polkit: bool = False,
        allow_experimental: bool = False,
        target_mode: _modeset.ModeTarget | None = None,
    ) -> Trial:
        if via_polkit:
            return self._start_polkit(
                user,
                edits,
                timeout,
                authorize=authorize,
                allow_experimental=allow_experimental,
                target_mode=target_mode,
            )
        trial = Trial(
            user,
            edits,
            timeout,
            via_polkit=False,
            allow_experimental=allow_experimental,
            target_mode=target_mode,
        )
        with self._lock:
            for connector in trial.connectors:
                self._check(connector)
            # Check capacity before consuming a review. Keep the old outcome
            # available for reloads until the replacement worker has started.
            oldest = None
            if len(self._trials) >= 32:
                oldest = self._evict_candidate()
                if oldest is None:
                    conflict("operation_busy", "All display trials are busy.")
            authorize()
            worker = threading.Thread(target=trial.run, args=(edits,), name="EDID confirmation", daemon=False)
            worker.start()
            if oldest is not None:
                del self._trials[oldest]
            for previous in self._trials.values():
                for name in previous.connectors & trial.connectors:
                    previous.recovery_versions[name] += 1
            self._trials[trial.trial_id] = trial
        return trial

    def _polkit_review_recovery(
        self,
        trial: Trial,
        trial_id: str,
        connector: str,
        action: str,
        version: int | None,
    ) -> tuple[dict[str, Any], dict[str, Any], str, str]:
        path, expected, candidate_sha256 = trial.recovery_metadata(connector)
        review_data = _polkit.invoke_live_recovery_helper(
            "review_recovery",
            {
                "connector": connector,
                "action": action,
                "backup_path": path,
                "metadata_sha256": expected,
                "expected_candidate_sha256": candidate_sha256,
            },
        )
        raw_plan = review_data.get("plan")
        if not isinstance(raw_plan, dict):
            raise _polkit.PolkitHelperError(
                "Polkit helper returned an invalid recovery review.",
                status_code=502,
                code="polkit_protocol_error",
            )
        plan: dict[str, Any] = {**raw_plan, "trial_id": trial_id}
        approval: dict[str, Any] = {**plan, "version": version}
        status_endpoint = review_data.get("status_endpoint")
        if status_endpoint is not None:
            approval["status_endpoint"] = status_endpoint
        return plan, approval, path, expected

    def recover(
        self, user: str, trial_id: str, connector: str, action: str, reviews: Reviews, supplied: str | None,
    ) -> dict[str, Any]:
        """Review or recover one session-owned target. Never accept a browser-supplied file path."""
        trial = self.lookup(user, trial_id)
        with self.reserve(connector):
            with self._lock:
                if trial_id not in self._trials:
                    conflict("recovery_stale", "Trial history changed. Check the retained backups.")
                for newer in reversed(self._trials.values()):
                    if newer is trial:
                        break
                    if connector in newer.connectors and newer.awaits_recovery(connector):
                        conflict(
                            "recovery_stale",
                            "A newer trial used this connector. Check its recovery options first.",
                        )
                version = trial.recovery_versions.get(connector)

            saved: system.OverrideSnapshot | None = None
            bypass: system.BypassReview | None = None
            current: system.OverrideStatus | None = None
            backup_path_str: str
            metadata_sha256: str
            returned: bool

            def _use_stored_recovery(stored: dict[str, Any] | None) -> tuple[
                dict[str, Any], dict[str, Any], str, str, bool,
            ]:
                if stored is None:
                    conflict(
                        "recovery_stale",
                        "The recovery review changed or was already used. Review the display again.",
                    )
                backup_val = stored.get("backup_path")
                meta_val = stored.get("metadata_sha256")
                if (
                    stored.get("trial_id") != trial_id
                    or stored.get("connector") != connector
                    or stored.get("action") != action
                    or stored.get("version") != version
                    or not isinstance(backup_val, str)
                    or not isinstance(meta_val, str)
                ):
                    conflict(
                        "recovery_stale",
                        "The recovery review changed or was already used. Review the display again.",
                    )
                stored_plan = {k: v for k, v in stored.items() if k not in ("version", "status_endpoint")}
                return stored_plan, stored, backup_val, meta_val, bool(stored.get("verify_returned", False))

            if trial._via_polkit and use_polkit():
                if supplied is not None:
                    plan, approval, backup_path_str, metadata_sha256, returned = _use_stored_recovery(
                        reviews.lookup_recovery_approval(supplied),
                    )
                else:
                    plan, approval, backup_path_str, metadata_sha256 = self._polkit_review_recovery(
                        trial, trial_id, connector, action, version,
                    )
                    returned = bool(plan.get("verify_returned", False))
            else:
                try:
                    saved = trial.recovery_snapshot(connector)
                    bypass = system.review_bypass(connector) if action == "bypass" else None
                    current = bypass.current if bypass else system.review_restore_override(saved)
                except PermissionError:
                    if not use_polkit():
                        try:
                            backup_path, _, _ = trial.recovery_metadata(connector)
                            cmd = f"sudo {admin_cli()} restore-override {shlex.quote(backup_path)} --dry-run"
                        except HTTPException:
                            cmd = f"sudo {admin_cli()} restore-override <backup> --dry-run"
                        g.needs_sudo = True
                        g.sudo_command = cmd
                        raise
                    saved = None
                    bypass = None
                    current = None
                    if supplied is not None:
                        plan, approval, backup_path_str, metadata_sha256, returned = _use_stored_recovery(
                            reviews.lookup_recovery_approval(supplied),
                        )
                    else:
                        plan, approval, backup_path_str, metadata_sha256 = self._polkit_review_recovery(
                            trial, trial_id, connector, action, version,
                        )
                        returned = bool(plan.get("verify_returned", False))
                else:
                    if bypass and bypass.endpoint != saved.endpoint:
                        conflict("connector_mismatch", "The trial connector changed. Review the display again.")
                    # A failed undo can restore the slot alone, or both readbacks
                    # before the final scan or read fails. Require a new review either way.
                    prior_slot = not bypass and current.override == saved.previous
                    retry = prior_slot and current.original == saved.applied
                    returned = prior_slot and current.original == saved.original
                    if returned and current.activation_issue:
                        conflict("recovery_stale", "The previous display settings could not be verified.")
                    if (current.override != saved.applied and not retry and not returned) or current.original not in (
                        saved.original, saved.applied, b"",
                    ):
                        conflict("override_changed", "The current display or override no longer matches this trial.")
                    backup_path_str = str(saved.backup_path)
                    metadata_sha256 = saved.metadata_sha256
                    plan = {
                        **current.summary(connector), "trial_id": trial_id, "action": action,
                        "backup_path": backup_path_str, "metadata_sha256": metadata_sha256,
                        "restore_edid_sha256": None if bypass else digest(saved.original),
                        "restore_override_sha256": digest(saved.previous) if not bypass and saved.previous else None,
                        "snapshot_ready": bypass.snapshot_ready if bypass else True, "verify_returned": returned,
                    }
                    approval = {**plan, "version": version}
                    if bypass:
                        approval["status_endpoint"] = bypass.status_endpoint

            if supplied is None:
                return {**plan, "dry_run": True, "review_sha256": reviews.recovery_review(approval, None)}

            is_bypass = action == "bypass"
            try:
                backup_for_cmd, _, _ = trial.recovery_metadata(connector)
                g.sudo_command = f"sudo {admin_cli()} restore-override {shlex.quote(backup_for_cmd)} --dry-run"
            except HTTPException:
                g.sudo_command = f"sudo {admin_cli()} restore-override <backup> --dry-run"
            via_polkit = privilege_or_polkit("bypass_override" if is_bypass else "restore_override")
            if via_polkit or saved is None:
                reviews.recovery_review(approval, supplied, consume=False)
                helper_op = "bypass_override" if is_bypass else "restore_override"
                helper_payload: dict[str, Any] = {
                    "connector": connector,
                    "backup_path": backup_path_str,
                    "metadata_sha256": metadata_sha256,
                }
                if not is_bypass:
                    helper_payload["verify_returned"] = returned
                try:
                    helper_result = _polkit.invoke_live_recovery_helper(helper_op, helper_payload)
                except BaseException as exc:
                    if not is_pre_write_polkit_error(exc):
                        with suppress(HTTPException):
                            reviews.recovery_review(approval, supplied, consume=True)
                    raise
                with suppress(HTTPException):
                    reviews.recovery_review(approval, supplied, consume=True)
                backup_str = str(helper_result.get("backup_path") or backup_path_str)
                raw_edid_sha = helper_result.get("edid_sha256")
                if isinstance(raw_edid_sha, str):
                    reported: str | None = raw_edid_sha
                elif saved is not None:
                    reported = digest(saved.original)
                else:
                    fallback_sha = plan.get("restore_edid_sha256")
                    reported = fallback_sha if isinstance(fallback_sha, str) else None
                override_sha = helper_result.get("override_sha256", plan.get("restore_override_sha256"))
                trial.recovered(connector, action, backup_str)
                trial.revert_connector_mode_switch(connector)
                return {
                    "trial_id": trial_id, "connector": connector, "action": action, "dry_run": False,
                    "recovery_verified": True, "backup_path": backup_str, "edid_sha256": reported,
                    "override_sha256": override_sha,
                }

            reviews.recovery_review(approval, supplied)
            if bypass:
                observed, backup = system.bypass_override(bypass, confirm=True, retained=saved)
                direct_reported = digest(observed.original)
            else:
                assert current is not None
                try:
                    system.restore_override(saved, confirm=True, reviewed=current, verify_returned=returned)
                except (ValueError, OSError) as exc:
                    raise system.RecoveryUnverified(
                        saved.backup_path, False, "The prior trial settings could not be verified.",
                    ) from exc
                backup = saved.backup_path
                direct_reported = digest(saved.original)
            trial.recovered(connector, action, str(backup))
            trial.revert_connector_mode_switch(connector)
            return {
                "trial_id": trial_id, "connector": connector, "action": action, "dry_run": False,
                "recovery_verified": True, "backup_path": str(backup), "edid_sha256": direct_reported,
                "override_sha256": plan["restore_override_sha256"],
            }

    def lookup(self, user: str, trial_id: str) -> Trial:
        with self._lock:
            trial = self._trials.get(trial_id)
            if trial is None or trial.session_id != user:
                abort(404, "No such trial in this session.")
            return trial

    def undo_shortcut(self, user: str, trial_id: str) -> Trial:
        # Another tab may have started a second trial since the last poll.
        # Exclude new starts until this decision is claimed, then release the
        # registry while the worker restores its displays.
        with self._lock:
            trial = self.lookup(user, trial_id)
            if any(t is not trial and t.session_id == user and not t.finished for t in self._trials.values()):
                conflict("operation_busy", "More than one trial is running. Choose Undo for the intended trial.")
            trial.request_decision("undo")
        trial.wait_finished()
        return trial

    def recent(self, user: str) -> list[dict[str, Any]]:
        with self._lock:
            return [t.result()[0] for t in reversed(self._trials.values()) if t.session_id == user]
