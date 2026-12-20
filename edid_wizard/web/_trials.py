"""Direct-display trials whose lifetime does not depend on a browser connection."""

from __future__ import annotations

import math
import secrets
import shlex
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any, TypedDict

from flask import abort

from .. import system
from ..persist._state import admin_cli
from ._http import digest, failure

_FINAL = ("kept", "reverted", "failed", "rollback_failed")


class _Target(TypedDict):
    connector: str
    sha256: str
    backup_path: str | None
    recovery_command: str | None
    recovery_preview_command: str | None


def _observe(target: _Target) -> dict[str, Any]:
    """Compare both live readbacks with this trial, without claiming ownership of a matching override."""
    connector, expected = target["connector"], target["sha256"]
    row = {"connector": connector, "sha256": expected}
    try:
        current = system.override_status(connector, allow_empty=True)
    except (OSError, ValueError):
        return {
            **row, "activation": "unavailable", "connected": None, "edid_sha256": None, "override_sha256": None,
        }
    reported = digest(current.original) if current.connected and current.original else None
    staged = digest(current.override) if current.override is not None else None
    if current.connection_unknown:
        activation = "connection_unknown"
    elif not current.connected:
        activation = "disconnected"
    elif current.activation_issue is not None or reported is None:
        activation = "unavailable"
    elif staged == expected:
        activation = "active" if current.active else "staged"
    elif reported == expected:
        activation = "conflict"
    else:
        activation = "absent" if staged is None else "different"
    return {
        **row, "activation": activation, "connected": None if current.connection_unknown else current.connected,
        "edid_sha256": reported, "override_sha256": staged, "activation_issue": current.activation_issue,
    }


@contextmanager
def _write(
    edits: list[system.DisplayEdit],
) -> Iterator[tuple[list[system.OverrideSnapshot], Callable[[], None]]]:
    if len(edits) == 1:
        edit = edits[0]
        with system.write_trial(
            edit.connector, edit.candidate, confirm=True, activate=True, expected_original=edit.original,
        ) as (snapshot, keep):
            yield [snapshot], keep
    else:
        with system.write_group_trial(edits, confirm=True) as result:
            yield result


class Trial:
    def __init__(self, session_id: str, edits: list[system.DisplayEdit], timeout: int) -> None:
        self.session_id = session_id
        self.connectors = frozenset(edit.connector for edit in edits)
        self.trial_id = secrets.token_urlsafe(24)
        self._targets: list[_Target] = [
            {
                "connector": edit.connector, "sha256": digest(edit.candidate),
                "backup_path": None, "recovery_command": None, "recovery_preview_command": None,
            }
            for edit in edits
        ]
        self.timeout = timeout
        self._lock = threading.Condition()
        self._state = "starting"
        self._deadline = 0.0
        self._error: dict[str, Any] = {}
        self._status = 200

    def _recovery(self, edits: list[system.DisplayEdit], snapshots: Sequence[system.OverrideSnapshot]) -> bool:
        if len(edits) != len(snapshots) or any(
            (edit.connector, edit.original, edit.candidate) != (saved.connector, saved.original, saved.applied)
            for edit, saved in zip(edits, snapshots, strict=True)
        ):
            return False
        for target, snapshot in zip(self._targets, snapshots, strict=True):
            backup = str(snapshot.backup_path)
            target["backup_path"] = backup
            command = ["sudo", admin_cli(), "restore-override", backup]
            target["recovery_command"] = shlex.join([*command, "--confirm"])
            target["recovery_preview_command"] = shlex.join([*command, "--dry-run"])
        return True

    def run(self, edits: list[system.DisplayEdit]) -> None:
        """Keep the same kernel lock for apply, decision, final readback and rollback."""
        try:
            with _write(edits) as (snapshots, keep):
                with self._lock:
                    if not self._recovery(edits, snapshots):
                        raise ValueError("The verified display does not match the reviewed target")
                    # A shutdown request may already be restoring this trial.
                    if self._state == "starting":
                        self._deadline = time.monotonic() + self.timeout
                        self._state = "pending"
                        self._lock.notify_all()
                        self._lock.wait_for(
                            lambda: self._state != "pending", max(0.0, self._deadline - time.monotonic())
                        )
                        if self._state == "pending":
                            self._state = "reverting"
                    retain = self._state == "keeping"
                if retain:
                    keep()
            with self._lock:
                self._state = "kept" if retain else "reverted"
                self._lock.notify_all()
        except BaseException as exc:
            # An interrupted worker must still release clients waiting for its
            # result after the kernel context finishes compensation.
            with self._lock:
                if isinstance(exc, system.OverrideRollbackError) and exc.snapshots:
                    self._recovery(edits, exc.snapshots)
                self._status, self._error = failure(exc if isinstance(exc, Exception) else InterruptedError())
                self._state = "rollback_failed" if self._error.get("rollback_failed") else "failed"
                self._lock.notify_all()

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

    def result(self, decision: str = "status", *, wait_start: bool = False) -> tuple[dict[str, Any], int]:
        if decision == "observe":
            # Final targets cannot change. Read them outside the worker lock and never during history polling.
            if not self.finished:
                abort(409, "Wait until this trial finishes before checking the display.")
            return {"trial_id": self.trial_id, "observations": [_observe(t) for t in self._targets]}, 200
        with self._lock:
            if wait_start:
                self._lock.wait_for(lambda: self._state != "starting")
            if decision != "status":
                if self._state != "pending" or time.monotonic() >= self._deadline:
                    abort(409, "This trial is no longer pending. Check its current status.")
                self._state = "keeping" if decision == "keep" else "reverting"
                self._lock.notify_all()
                self._lock.wait_for(lambda: self._state in _FINAL)
            pending = self._state == "pending"
            kept = self._state == "kept"
            # Only the Keep response has just verified the final readback.
            active = pending or (kept and decision == "keep")
            activation = "not_checked" if kept else self._state
            seconds = max(0, math.ceil(self._deadline - time.monotonic())) if pending else 0
            targets = [target.copy() for target in self._targets]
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
            abort(409, "The local editor is shutting down.")
        if connector in self._mutations or any(
            connector in t.connectors and not t.finished for t in self._trials.values()
        ):
            abort(409, "Another operation is in progress on this connector.")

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

    def start(
        self, user: str, edits: list[system.DisplayEdit], timeout: int, *, authorize: Callable[[], object],
    ) -> Trial:
        trial = Trial(user, edits, timeout)
        with self._lock:
            for connector in trial.connectors:
                self._check(connector)
            # Check capacity before consuming a review. Keep the old outcome
            # available for reloads until the replacement worker has started.
            oldest = None
            if len(self._trials) >= 32:
                oldest = next((key for key, item in self._trials.items() if item.finished), None)
                if oldest is None:
                    abort(409, "All display trials are busy.")
            authorize()
            worker = threading.Thread(target=trial.run, args=(edits,), name="EDID confirmation", daemon=False)
            worker.start()
            if oldest is not None:
                del self._trials[oldest]
            self._trials[trial.trial_id] = trial
        return trial

    def lookup(self, user: str, trial_id: str) -> Trial:
        with self._lock:
            trial = self._trials.get(trial_id)
            if trial is None or trial.session_id != user:
                abort(404, "No such trial in this session.")
            return trial

    def recent(self, user: str) -> list[dict[str, Any]]:
        with self._lock:
            return [t.result()[0] for t in reversed(self._trials.values()) if t.session_id == user]
