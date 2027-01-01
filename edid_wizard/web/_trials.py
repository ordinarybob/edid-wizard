"""Direct-display trials whose lifetime does not depend on a browser connection."""

from __future__ import annotations

import inspect
import math
import os
import secrets
import shlex
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from typing import Any, Literal, TypedDict

from flask import abort, g
from werkzeug.exceptions import HTTPException

from .. import _polkit, _signal, persist, system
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

_FINAL = ("kept", "reverted", "failed", "rollback_failed")
_HOST_DRM_BASE = "/sys/class/drm"
_SIGNAL_SETTLE_MAX_SECONDS = 0.8
_SIGNAL_SETTLE_POLL_INTERVAL = 0.2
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
)
_SESSION_ENV_ALLOWLIST: tuple[str, ...] = (
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "SWAYSOCK",
    "HYPRLAND_INSTANCE_SIGNATURE",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CURRENT_DESKTOP",
)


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
        if isinstance(value, str) and value and "\x00" not in value:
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


class _Outcome(TypedDict, total=False):
    recovery: dict[str, str]
    restored_edid_sha256: str
    emergency_baseline_replayed: bool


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


_DEFAULT_READ_LIVE_SIGNAL = _signal.read_live_signal
_DEFAULT_SAFE_READ_SIGNAL = _safe_read_signal


def read_local_compositor_signal(connector: str) -> _signal.SignalReading | None:
    """Read unprivileged compositor signal telemetry with debugfs explicitly disabled."""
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


def merge_signal_readings_safe(
    root_reading: _signal.SignalReading,
    local_reading: _signal.SignalReading | None,
) -> _signal.SignalReading:
    """Merge local compositor fields into a root/debugfs signal reading safely."""
    if local_reading is None:
        return root_reading
    merger = getattr(_signal, "merge_signal_readings", None)
    if callable(merger):
        try:
            merged_result = merger(root_reading, local_reading)
            if isinstance(merged_result, _signal.SignalReading):
                return merged_result
        except Exception:
            pass
    from dataclasses import replace

    updates: dict[str, Any] = {}
    for field_name in _MERGE_SIGNAL_FIELDS:
        root_val = getattr(root_reading, field_name, None)
        local_val = getattr(local_reading, field_name, None)
        if root_val is None and local_val is not None:
            updates[field_name] = local_val
    merged_sources = tuple(dict.fromkeys((*root_reading.sources, *local_reading.sources)))
    if merged_sources != root_reading.sources:
        updates["sources"] = merged_sources
    if not root_reading.debugfs_enriched and local_reading.debugfs_enriched:
        updates["debugfs_enriched"] = True
    if updates:
        merged = replace(root_reading, **updates)
        try:
            return replace(merged, summary=_signal.format_signal_summary(merged))
        except Exception:
            return merged
    return root_reading


def _should_settle_signal(connectors: Sequence[str]) -> bool:
    if _safe_read_signal is not _DEFAULT_SAFE_READ_SIGNAL:
        return False
    if _signal.read_live_signal is not _DEFAULT_READ_LIVE_SIGNAL:
        return False
    return any(os.path.isdir(os.path.join(_HOST_DRM_BASE, name)) for name in connectors)


def _should_capture_local_polkit_signal(connector: str) -> bool:
    if _signal.read_live_signal is not _DEFAULT_READ_LIVE_SIGNAL:
        return True
    return os.path.isdir(os.path.join(_HOST_DRM_BASE, connector))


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
    ) -> None:
        self.session_id = session_id
        self.connectors = frozenset(edit.connector for edit in edits)
        self.trial_id = secrets.token_urlsafe(24)
        self._via_polkit = via_polkit
        self._allow_experimental = allow_experimental
        self._local_before_signals: dict[str, _signal.SignalReading | None] = {}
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
        for target in self._targets:
            connector = target["connector"]
            before = before_map.get(connector)
            after = after_map.get(connector)
            diff = _safe_diff_signals(before, after)
            target["signal_before"] = before.to_dict() if before is not None else None
            target["signal_after"] = after.to_dict() if after is not None else None
            target["signal_diff"] = diff.to_dict() if diff is not None else None

    def _apply_polkit_signals(
        self,
        raw_signals: Any,
        local_after_map: dict[str, _signal.SignalReading | None] | None = None,
    ) -> None:
        after_locals = local_after_map or {}
        if not isinstance(raw_signals, dict) and not self._local_before_signals and not after_locals:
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

            if local_before is not None or local_after is not None:
                before_reading = _parse_signal_dict(raw_before)
                after_reading = _parse_signal_dict(raw_after)
                if before_reading is not None and local_before is not None:
                    before_reading = merge_signal_readings_safe(before_reading, local_before)
                elif before_reading is None:
                    before_reading = local_before
                if after_reading is not None and local_after is not None:
                    after_reading = merge_signal_readings_safe(after_reading, local_after)
                elif after_reading is None:
                    after_reading = local_after
                target["signal_before"] = before_reading.to_dict() if before_reading is not None else None
                target["signal_after"] = after_reading.to_dict() if after_reading is not None else None
                diff = _safe_diff_signals(before_reading, after_reading)
                target["signal_diff"] = diff.to_dict() if diff is not None else None
                continue

            if not isinstance(entry, dict):
                continue
            target["signal_before"] = raw_before if isinstance(raw_before, dict) else None
            target["signal_after"] = raw_after if isinstance(raw_after, dict) else None
            target["signal_diff"] = raw_diff if isinstance(raw_diff, dict) else None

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

    def _settle_direct_signals(
        self,
        edits: list[system.DisplayEdit],
        before_map: dict[str, _signal.SignalReading | None],
        after_map: dict[str, _signal.SignalReading | None],
    ) -> None:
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
            updated: dict[str, _signal.SignalReading | None] = {}
            for name in host_connectors:
                candidate = _safe_read_signal(name)
                if candidate is not None and _signal_fingerprint(candidate) != _signal_fingerprint(after_map.get(name)):
                    updated[name] = candidate
            if updated:
                after_map.update(updated)
                with self._lock:
                    if self._state != "pending":
                        return
                    self._apply_direct_signals(before_map, after_map)

    def _run_direct(self, edits: list[system.DisplayEdit]) -> None:
        before_map = {edit.connector: _safe_read_signal(edit.connector) for edit in edits}
        with (
            _write(edits, timeout=self.timeout, allow_experimental=True)
            if self._allow_experimental
            else _write(edits, timeout=self.timeout)
        ) as (snapshots, keep):
            after_map = {edit.connector: _safe_read_signal(edit.connector) for edit in edits}
            with self._lock:
                if not self._recovery(edits, snapshots):
                    raise ValueError("The verified display does not match the reviewed target")
                self._apply_direct_signals(before_map, after_map)
                # A shutdown request may already be restoring this trial.
                entered_pending = self._state == "starting"
                if entered_pending:
                    self._deadline = time.monotonic() + self.timeout
                    self._state = "pending"
                    self._lock.notify_all()
            if entered_pending:
                self._settle_direct_signals(edits, before_map, after_map)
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

    def _enter_polkit_pending(self, edits: list[system.DisplayEdit], pending_data: dict[str, Any]) -> None:
        local_after_map: dict[str, _signal.SignalReading | None] = {}
        for edit in edits:
            if _should_capture_local_polkit_signal(edit.connector):
                local_after_map[edit.connector] = read_local_compositor_signal(edit.connector)
        with self._lock:
            raw_snapshots = pending_data.get("snapshots")
            if not isinstance(raw_snapshots, list) or not self._recovery_from_polkit(edits, raw_snapshots):
                raise ValueError("The verified display does not match the reviewed target")
            self._apply_polkit_signals(pending_data.get("signals"), local_after_map)
            # A shutdown request may already be restoring this trial.
            if self._state == "starting":
                self._deadline = time.monotonic() + self.timeout
                self._state = "pending"
                self._lock.notify_all()

    def _finish_polkit_session(self, session: _polkit.PolkitLiveTrialSession) -> None:
        try:
            with self._lock:
                if self._state == "pending":
                    self._lock.wait_for(
                        lambda: self._state != "pending", max(0.0, self._deadline - time.monotonic())
                    )
                    if self._state == "pending":
                        self._state = "reverting"
                retain = self._state == "keeping"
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
            session.close()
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

    def _record_failure(self, edits: list[system.DisplayEdit], exc: BaseException) -> None:
        with self._lock:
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

    def _run_polkit(self, edits: list[system.DisplayEdit]) -> None:
        edit_dicts = _polkit_edit_dicts(edits)
        for edit in edits:
            if _should_capture_local_polkit_signal(edit.connector):
                self._local_before_signals[edit.connector] = read_local_compositor_signal(edit.connector)
        session = _polkit.PolkitLiveTrialSession()
        try:
            pending_data = (
                _start_polkit_session(session, edit_dicts, self.timeout, allow_experimental=True)
                if self._allow_experimental
                else _start_polkit_session(session, edit_dicts, self.timeout)
            )
            self._enter_polkit_pending(edits, pending_data)
        except BaseException:
            session.close()
            raise
        self._finish_polkit_session(session)

    def run_polkit_pending(
        self,
        edits: list[system.DisplayEdit],
        session: _polkit.PolkitLiveTrialSession,
    ) -> None:
        """Finish an already-pending Polkit trial after decision, timeout, or shutdown."""
        try:
            self._finish_polkit_session(session)
        except BaseException as exc:
            self._record_failure(edits, exc)

    def run(self, edits: list[system.DisplayEdit]) -> None:
        """Keep the same kernel lock for apply, decision, final readback and rollback."""
        try:
            if self._via_polkit:
                self._run_polkit(edits)
            else:
                self._run_direct(edits)
        except BaseException as exc:
            # An interrupted worker must still release clients waiting for its
            # result after the kernel context finishes compensation.
            self._record_failure(edits, exc)

    def cancel_unconfirmed(self) -> None:
        with self._lock:
            if self._state in ("starting", "pending"):
                self._state = "reverting"
                self._lock.notify_all()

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

    def request_decision(self, decision: str) -> None:
        """Claim a pending trial without waiting for the driver's readback."""
        with self._lock:
            if self._state != "pending" or time.monotonic() >= self._deadline:
                conflict("trial_not_pending", "This trial is no longer pending. Check its current status.")
            self._state = "keeping" if decision == "keep" else "reverting"
            self._lock.notify_all()

    def result(self, decision: str = "status", *, wait_start: bool = False) -> tuple[dict[str, Any], int]:
        if decision == "observe":
            # Final targets cannot change. Read them outside the worker lock and never during history polling.
            if not self.finished:
                conflict("trial_not_pending", "Wait until this trial finishes before checking the display.")
            return {"trial_id": self.trial_id, "observations": [_observe(t) for t in self._targets]}, 200
        with self._lock:
            if wait_start:
                self._lock.wait_for(lambda: self._state != "starting")
            if decision != "status":
                self.request_decision(decision)
                self._lock.wait_for(lambda: self._state in _FINAL)
            pending = self._state == "pending"
            kept = self._state == "kept"
            # Only the Keep response has just verified the final readback.
            active = pending or (kept and decision == "keep")
            activation = "not_checked" if kept else self._state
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
                "verified_at_keep": kept, "apply_verified": active, "activation": "active" if active else activation,
                **self._error,
            }, self._status


class Trials:
    """Prevent overlapping changes to the same display, including persistent installs."""

    def __init__(self) -> None:
        self._lock = threading.Condition()
        self._closing = False
        self._trials: dict[str, Trial] = {}
        self._mutations: set[str] = set()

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
        errors = [error for trial in active if (error := trial.wait_finished())]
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

    def _start_polkit(
        self,
        user: str,
        edits: list[system.DisplayEdit],
        timeout: int,
        *,
        authorize: Callable[[], object],
        allow_experimental: bool = False,
    ) -> Trial:
        edit_dicts = _polkit_edit_dicts(edits)
        trial = (
            Trial(user, edits, timeout, via_polkit=True, allow_experimental=True)
            if allow_experimental
            else Trial(user, edits, timeout, via_polkit=True)
        )
        with self._lock:
            for connector in trial.connectors:
                self._check(connector)
            if len(self._trials) >= 32 and self._evict_candidate() is None:
                conflict("operation_busy", "All display trials are busy.")
            self._mutations.update(trial.connectors)

        released = False
        for edit in edits:
            if _should_capture_local_polkit_signal(edit.connector):
                trial._local_before_signals[edit.connector] = read_local_compositor_signal(edit.connector)
        session = _polkit.PolkitLiveTrialSession()
        try:
            try:
                pending_data = (
                    _start_polkit_session(session, edit_dicts, timeout, allow_experimental=True)
                    if allow_experimental
                    else _start_polkit_session(session, edit_dicts, timeout)
                )
            except BaseException as exc:
                session.close()
                if is_pre_write_polkit_error(exc):
                    raise
                trial._record_failure(edits, exc)
                with self._lock:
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
                    released = True
                return trial

            try:
                trial._enter_polkit_pending(edits, pending_data)
            except BaseException as exc:
                session.close()
                trial._record_failure(edits, exc)
                with self._lock:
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
                try:
                    session.decide("undo")
                finally:
                    session.close()
                conflict("session_or_restart", "The local editor is shutting down.")
            return trial
        except BaseException:
            if not released:
                session.close()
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
    ) -> Trial:
        if via_polkit:
            return (
                self._start_polkit(user, edits, timeout, authorize=authorize, allow_experimental=True)
                if allow_experimental
                else self._start_polkit(user, edits, timeout, authorize=authorize)
            )
        trial = (
            Trial(user, edits, timeout, via_polkit=False, allow_experimental=True)
            if allow_experimental
            else Trial(user, edits, timeout, via_polkit=False)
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
