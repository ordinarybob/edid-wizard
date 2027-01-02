"""Out-of-process dead-man trial watchdog that survives parent SIGKILL, OOM or session crash."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._atomic import atomic_write
from ._logging import get_logger
from ._quarantine import record_quarantine
from ._relight import (
    PreTrialDisplayState,
    deserialize_pre_trial_state,
    merge_mode_switch_entries,
    recover_display_output,
    serialize_pre_trial_state,
    validate_mode_switch_entry,
)

if TYPE_CHECKING:
    from .system import OverrideSnapshot

logger = get_logger(__name__)

DEFAULT_WATCHDOG_DIR = "/run/edid-wizard/watchdogs"
_ARM_TIMEOUT = 20.0
_SYSTEMD_READY_WAIT = 2.0
_LOCK_RETRY_ATTEMPTS = 10
_LOCK_RETRY_BASE_SLEEP = 0.05


def _process_start_ticks(pid: int) -> str | None:
    """Read /proc/<pid>/stat field 22 (starttime) to guard against PID reuse."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    end = raw.rfind(")")
    if end == -1:
        return None
    fields = raw[end + 2 :].split()
    return fields[19] if len(fields) > 19 else None


def _owner_alive(pid: int, start_ticks: str | None) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    if start_ticks is not None:
        current = _process_start_ticks(pid)
        if current is None or current != start_ticks:
            return False
    return True


def _write_state(path: Path, payload: dict[str, Any]) -> None:
    data = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
    atomic_write(path, data, mode=0o600)


@dataclass
class TrialWatchdogHandle:
    active: bool
    state_path: Path | None = None
    ready_path: Path | None = None
    payload: dict[str, Any] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def _finish(self, final_state: str) -> None:
        with self._lock:
            if not self.active or self.state_path is None or self.payload is None:
                return
            updated = {**self.payload, "state": final_state}
            with suppress(OSError):
                _write_state(self.state_path, updated)
            if self.ready_path is not None:
                with suppress(OSError):
                    self.ready_path.unlink(missing_ok=True)
            self.payload = updated
            self.active = False

    def commit(self) -> None:
        """Mark the trial kept so the watchdog exits without rolling back."""
        self._finish("committed")

    def disarm_reverted(self) -> None:
        """Mark the trial cleanly rolled back in-process so the watchdog exits."""
        self._finish("reverted")


def record_watchdog_mode_switch(
    handle: TrialWatchdogHandle | None,
    entry: Mapping[str, Any],
) -> bool:
    """Atomically persist a validated compositor mode switch into the active watchdog state file."""
    if handle is None:
        return False
    validated = validate_mode_switch_entry(entry)
    if validated is None:
        return False
    with handle._lock:
        if not handle.active or handle.state_path is None or handle.payload is None:
            return False
        raw_pre = handle.payload.get("pre_trial_state")
        if isinstance(raw_pre, Mapping):
            pre_dict: dict[str, Any] = dict(raw_pre)
        else:
            pre_dict = {
                "kms": {},
                "layout_files": {},
                "layout_meta": {},
                "layout_dirs": [],
                "captured_at": time.time(),
                "session_context": None,
                "mode_switches": [],
            }
        raw_existing = pre_dict.get("mode_switches")
        existing: list[Mapping[str, Any]] = (
            [item for item in raw_existing if isinstance(item, Mapping)]
            if isinstance(raw_existing, list)
            else []
        )
        merged = merge_mode_switch_entries(existing, validated)
        if merged is None:
            return False
        pre_dict["mode_switches"] = list(merged)
        updated_payload = {**handle.payload, "pre_trial_state": pre_dict}
        try:
            _write_state(handle.state_path, updated_payload)
        except OSError as exc:
            logger.warning("Failed to persist watchdog mode-switch state: %s", exc)
            return False
        handle.payload = updated_payload
        return True


def clear_watchdog_mode_switch(
    handle: TrialWatchdogHandle | None,
    connector: str,
) -> bool:
    """Atomically remove any recorded mode-switch rollback entry for connector from watchdog state."""
    if handle is None or not isinstance(connector, str) or not connector:
        return False
    with handle._lock:
        if not handle.active or handle.state_path is None or handle.payload is None:
            return False
        raw_pre = handle.payload.get("pre_trial_state")
        if not isinstance(raw_pre, Mapping):
            return False
        raw_existing = raw_pre.get("mode_switches")
        if not isinstance(raw_existing, list) or not raw_existing:
            return False
        remaining = [
            item for item in raw_existing
            if isinstance(item, Mapping) and item.get("connector") != connector
        ]
        if len(remaining) == len(raw_existing):
            return False
        pre_dict: dict[str, Any] = dict(raw_pre)
        pre_dict["mode_switches"] = remaining
        updated_payload = {**handle.payload, "pre_trial_state": pre_dict}
        try:
            _write_state(handle.state_path, updated_payload)
        except OSError as exc:
            logger.warning("Failed to clear watchdog mode-switch state: %s", exc)
            return False
        handle.payload = updated_payload
        return True


Launcher = Callable[[Path, str, bool], None]


def _which_trusted(name: str, trusted_path: str) -> str | None:
    try:
        return shutil.which(name, path=trusted_path)
    except TypeError:
        return shutil.which(name)


def _default_launcher(state_path: Path, trial_id: str, use_systemd: bool) -> None:
    pkg_root = str(Path(__file__).resolve().parents[1])
    entry = (
        "import sys; "
        "from edid_wizard._watchdog import run_watchdog_daemon; "
        "raise SystemExit(run_watchdog_daemon(sys.argv[1]))"
    )
    cmd = [sys.executable, "-s", "-B", "-c", entry, str(state_path)]
    env = {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "PYTHONPATH": pkg_root,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if use_systemd:
        systemd_run = _which_trusted("systemd-run", env["PATH"])
        if systemd_run is not None:
            try:
                res = subprocess.run(
                    [
                        systemd_run,
                        "--quiet",
                        "--no-block",
                        "--collect",
                        "-p",
                        "DefaultDependencies=no",
                        f"--setenv=PYTHONPATH={pkg_root}",
                        f"--unit=edid-wizard-watchdog-{trial_id}",
                        *cmd,
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    timeout=10.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                logger.warning("systemd-run watchdog launch failed (%s); falling back to detached process", exc)
            else:
                if res.returncode == 0:
                    ready_path = state_path.with_suffix(".ready")
                    wait_deadline = time.monotonic() + _SYSTEMD_READY_WAIT
                    while time.monotonic() < wait_deadline:
                        if ready_path.is_file() and not ready_path.is_symlink():
                            return
                        time.sleep(0.02)
                    logger.warning(
                        "systemd-run queued watchdog %s but it did not become ready within %.1fs; "
                        "stopping unit and falling back to detached process",
                        trial_id,
                        _SYSTEMD_READY_WAIT,
                    )
                    systemctl = _which_trusted("systemctl", env["PATH"])
                    if systemctl is not None:
                        with suppress(OSError, subprocess.SubprocessError):
                            subprocess.run(
                                [systemctl, "stop", f"edid-wizard-watchdog-{trial_id}"],
                                capture_output=True,
                                env=env,
                                timeout=5.0,
                                check=False,
                            )
                else:
                    stderr_raw: Any = res.stderr
                    if isinstance(stderr_raw, bytes):
                        stderr_text = stderr_raw.decode("utf-8", errors="replace").strip()
                    else:
                        stderr_text = str(stderr_raw or "").strip()
                    logger.warning(
                        "systemd-run exited %d launching watchdog %s%s; falling back to detached process",
                        res.returncode,
                        trial_id,
                        f": {stderr_text}" if stderr_text else "",
                    )
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
        close_fds=True,
    )


def arm_trial_watchdog(
    snapshots: Sequence[OverrideSnapshot],
    *,
    timeout_seconds: float = 90.0,
    drm_base: str = "/sys/class/drm",
    debug_base: str = "/sys/kernel/debug/dri",
    watchdog_dir: str | None = None,
    pre_trial_state: PreTrialDisplayState | None = None,
    launcher: Launcher | None = None,
) -> TrialWatchdogHandle:
    """Spawn an independent dead-man recovery watchdog before writing edid_override."""
    host_drm = os.path.abspath(drm_base) == "/sys/class/drm"
    if not host_drm and watchdog_dir is None:
        return TrialWatchdogHandle(active=False)
    if os.name != "posix":
        return TrialWatchdogHandle(active=False)

    root = Path(os.path.abspath(watchdog_dir or DEFAULT_WATCHDOG_DIR))
    if root.is_symlink():
        raise OSError(f"Refusing symlinked watchdog directory: {root}")
    root.mkdir(parents=True, exist_ok=True)
    trial_id = secrets.token_hex(16)
    auth_token = secrets.token_hex(16)
    state_path = root / f"trial-{trial_id}.state"
    ready_path = root / f"trial-{trial_id}.ready"
    owner_pid = os.getpid()
    payload: dict[str, Any] = {
        "trial_id": trial_id,
        "auth_token": auth_token,
        "owner_pid": owner_pid,
        "owner_start_ticks": _process_start_ticks(owner_pid),
        "deadline_monotonic": time.monotonic() + float(timeout_seconds),
        "drm_base": drm_base,
        "debug_base": debug_base,
        "snapshots": [str(item.backup_path) for item in snapshots],
        "pre_trial_state": serialize_pre_trial_state(pre_trial_state) if pre_trial_state is not None else None,
        "state": "armed",
    }
    _write_state(state_path, payload)
    use_systemd = (
        host_drm
        and hasattr(os, "geteuid")
        and os.geteuid() == 0
        and Path("/run/systemd/system").is_dir()
        and Path("/run/systemd/private").exists()
    )
    spawn = _default_launcher if launcher is None else launcher
    try:
        spawn(state_path, trial_id, use_systemd)
    except Exception as exc:
        state_path.unlink(missing_ok=True)
        raise OSError(
            f"Refusing live display trial because the out-of-process recovery watchdog could not start: {exc}"
        ) from exc

    deadline = time.monotonic() + _ARM_TIMEOUT
    while time.monotonic() < deadline:
        if ready_path.is_file() and not ready_path.is_symlink():
            return TrialWatchdogHandle(active=True, state_path=state_path, ready_path=ready_path, payload=payload)
        time.sleep(0.02)

    state_path.unlink(missing_ok=True)
    ready_path.unlink(missing_ok=True)
    raise OSError("Refusing live display trial because the out-of-process recovery watchdog did not become ready")


def _protect_watchdog_process() -> None:
    if os.name != "posix":
        return
    for sig in (signal.SIGHUP, signal.SIGINT):
        with suppress(OSError, ValueError):
            signal.signal(sig, signal.SIG_IGN)
    with suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("-900\n", encoding="ascii")


def _terminate_hung_owner(pid: int, start_ticks: str | None) -> None:
    if not _owner_alive(pid, start_ticks):
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not _owner_alive(pid, start_ticks):
            return
        try:
            os.kill(pid, sig)
        except OSError:
            return
        time.sleep(0.2)


def _acquire_and_restore(
    system_mod: Any,
    snapshot: OverrideSnapshot,
    drm_base: str,
    debug_base: str,
) -> tuple[bool, bool]:
    """Retry flock acquisition with bounded backoff; return (slot_held_applied, link_was_bad)."""
    for attempt in range(_LOCK_RETRY_ATTEMPTS):
        try:
            with system_mod._locked(snapshot.connector, drm_base, debug_base) as endpoint:
                current_slot = endpoint.read()
                slot_held_applied = bool(snapshot.applied) and current_slot == snapshot.applied
                link_before = system_mod.read_connector_link_status(snapshot.connector, drm_base=drm_base)
                link_was_bad = link_before is not None and link_before.lower() == "bad"
                force_detect = (
                    slot_held_applied
                    and snapshot.activate
                    and bool(snapshot.applied)
                    and snapshot.applied != snapshot.original
                )
                endpoint.restore(
                    snapshot,
                    rollback=True,
                    require_active=bool(snapshot.applied),
                    force_detect=force_detect,
                )
                return slot_held_applied, link_was_bad or bool(getattr(endpoint, "link_wedged", False))
        except ValueError as exc:
            if isinstance(exc.__cause__, BlockingIOError) and attempt + 1 < _LOCK_RETRY_ATTEMPTS:
                delay = min(_LOCK_RETRY_BASE_SLEEP * (attempt + 1), 0.5)
                logger.debug(
                    "Watchdog lock contention on %s (attempt %d/%d); retrying in %.2fs",
                    snapshot.connector,
                    attempt + 1,
                    _LOCK_RETRY_ATTEMPTS,
                    delay,
                )
                time.sleep(delay)
                continue
            raise
    raise ValueError(f"Timed out waiting for override lock on {snapshot.connector}")


def _execute_watchdog_rollback(payload: dict[str, Any]) -> bool:
    from . import system

    drm_base = str(payload["drm_base"])
    debug_base = str(payload["debug_base"])
    host_drm = os.path.abspath(drm_base) == "/sys/class/drm"
    pre_state = deserialize_pre_trial_state(payload.get("pre_trial_state"))
    snapshots: list[OverrideSnapshot] = []
    all_ok = True
    for raw_path in payload.get("snapshots", []):
        try:
            snapshots.append(system.load_override_snapshot(raw_path))
        except BaseException as exc:
            logger.error("Watchdog snapshot load error for %s: %s", raw_path, exc)
            all_ok = False
    for snapshot in reversed(snapshots):
        rolled_back = False
        link_was_bad = False
        try:
            slot_held_applied, link_was_bad = _acquire_and_restore(system, snapshot, drm_base, debug_base)
            rolled_back = True
            if slot_held_applied and snapshot.applied:
                record_quarantine(
                    snapshot.connector,
                    snapshot.applied,
                    reason="dead-man watchdog crash recovery",
                    drm_base=drm_base,
                )
        except BaseException as exc:
            logger.error("Watchdog rollback error on %s: %s", snapshot.connector, exc)
            all_ok = False
        if rolled_back:
            try:
                recover_display_output(
                    snapshot.connector,
                    pre_state,
                    drm_base=drm_base,
                    link_wedged=link_was_bad,
                    quiescent_seconds=3.0 if (host_drm and link_was_bad) else 0.0,
                )
            except BaseException as exc:
                logger.error("Watchdog relight error on %s: %s", snapshot.connector, exc)
    return all_ok


def run_watchdog_daemon(state_path: str, *, poll_interval: float = 0.05) -> int:
    """Monitor an active live trial and restore snapshots if the parent dies or hangs."""
    _protect_watchdog_process()
    path = Path(os.path.abspath(state_path))
    if path.is_symlink() or not path.is_file():
        return 1
    ready_path = path.with_suffix(".ready")
    lock_fd: int | None = None
    if os.name == "posix":
        import fcntl

        lock_path = path.with_suffix(".lock")
        try:
            lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if lock_fd is not None:
                os.close(lock_fd)
            return 0
        except OSError:
            if lock_fd is not None:
                os.close(lock_fd)
                lock_fd = None
    try:
        try:
            initial = json.loads(path.read_bytes().decode("utf-8"))
            owner_pid = int(initial["owner_pid"])
            owner_ticks = initial.get("owner_start_ticks")
            deadline = float(initial["deadline_monotonic"])
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
            return 1

        atomic_write(ready_path, f"{os.getpid()}\n".encode("ascii"), mode=0o600)
        cleanup_state = False
        try:
            while True:
                if not path.is_file() or path.is_symlink():
                    return 0
                try:
                    current = json.loads(path.read_bytes().decode("utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    return 0
                state = current.get("state")
                if state in ("committed", "reverted"):
                    cleanup_state = True
                    return 0
                dead = not _owner_alive(owner_pid, owner_ticks)
                expired = time.monotonic() >= deadline
                if dead or expired:
                    if expired and not dead:
                        _terminate_hung_owner(owner_pid, owner_ticks)
                    ok = _execute_watchdog_rollback(current)
                    if ok:
                        with suppress(OSError):
                            _write_state(path, {**current, "state": "watchdog_recovered"})
                        cleanup_state = True
                        return 0
                    failed_path = path.with_suffix(".failed")
                    failure_payload = {**current, "state": "watchdog_rollback_failed", "failed_at": time.time()}
                    with suppress(OSError):
                        _write_state(failed_path, failure_payload)
                    with suppress(OSError):
                        _write_state(path, failure_payload)
                    return 1
                time.sleep(poll_interval)
        finally:
            ready_path.unlink(missing_ok=True)
            if cleanup_state:
                path.unlink(missing_ok=True)
                path.with_suffix(".lock").unlink(missing_ok=True)
    finally:
        if lock_fd is not None:
            with suppress(OSError):
                os.close(lock_fd)
