"""Out-of-process dead-man trial watchdog that survives parent SIGKILL, OOM or session crash."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._atomic import atomic_write
from ._logging import get_logger
from ._quarantine import record_quarantine
from ._relight import (
    PreTrialDisplayState,
    deserialize_pre_trial_state,
    recover_display_output,
    serialize_pre_trial_state,
)

if TYPE_CHECKING:
    from .system import OverrideSnapshot

logger = get_logger(__name__)

DEFAULT_WATCHDOG_DIR = "/run/edid-wizard/watchdogs"
_ARM_TIMEOUT = 20.0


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

    def _finish(self, final_state: str) -> None:
        if not self.active or self.state_path is None or self.payload is None:
            return
        updated = {**self.payload, "state": final_state}
        with suppress(OSError):
            _write_state(self.state_path, updated)
        if self.ready_path is not None:
            with suppress(OSError):
                self.ready_path.unlink(missing_ok=True)
        self.active = False

    def commit(self) -> None:
        """Mark the trial kept so the watchdog exits without rolling back."""
        self._finish("committed")

    def disarm_reverted(self) -> None:
        """Mark the trial cleanly rolled back in-process so the watchdog exits."""
        self._finish("reverted")


Launcher = Callable[[Path, str, bool], None]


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
        systemd_run = shutil.which("systemd-run")
        if systemd_run is not None:
            with suppress(OSError, subprocess.SubprocessError):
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
                    stderr=subprocess.DEVNULL,
                    env=env,
                    timeout=10.0,
                    check=False,
                )
                if res.returncode == 0:
                    return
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


def _execute_watchdog_rollback(payload: dict[str, Any]) -> None:
    from . import system

    drm_base = str(payload["drm_base"])
    debug_base = str(payload["debug_base"])
    pre_state = deserialize_pre_trial_state(payload.get("pre_trial_state"))
    snapshots = [system.load_override_snapshot(path) for path in payload.get("snapshots", [])]
    for snapshot in reversed(snapshots):
        try:
            with system._locked(snapshot.connector, drm_base, debug_base) as endpoint:
                endpoint.restore(snapshot, rollback=True, require_active=bool(snapshot.applied))
            if snapshot.applied:
                record_quarantine(
                    snapshot.connector,
                    snapshot.applied,
                    reason="dead-man watchdog crash recovery",
                    drm_base=drm_base,
                )
        except BaseException as exc:
            logger.error("Watchdog rollback error on %s: %s", snapshot.connector, exc)
        try:
            recover_display_output(
                snapshot.connector,
                pre_state,
                drm_base=drm_base,
                link_wedged=True,
                quiescent_seconds=0.0 if os.path.abspath(drm_base) != "/sys/class/drm" else 3.0,
            )
        except BaseException as exc:
            logger.error("Watchdog relight error on %s: %s", snapshot.connector, exc)


def run_watchdog_daemon(state_path: str, *, poll_interval: float = 0.05) -> int:
    """Monitor an active live trial and restore snapshots if the parent dies or hangs."""
    _protect_watchdog_process()
    path = Path(os.path.abspath(state_path))
    if path.is_symlink() or not path.is_file():
        return 1
    ready_path = path.with_suffix(".ready")
    try:
        initial = json.loads(path.read_bytes().decode("utf-8"))
        owner_pid = int(initial["owner_pid"])
        owner_ticks = initial.get("owner_start_ticks")
        deadline = float(initial["deadline_monotonic"])
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
        return 1

    atomic_write(ready_path, f"{os.getpid()}\n".encode("ascii"), mode=0o600)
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
                return 0
            dead = not _owner_alive(owner_pid, owner_ticks)
            expired = time.monotonic() >= deadline
            if dead or expired:
                if expired and not dead:
                    _terminate_hung_owner(owner_pid, owner_ticks)
                _execute_watchdog_rollback(current)
                with suppress(OSError):
                    _write_state(path, {**current, "state": "watchdog_recovered"})
                return 0
            time.sleep(poll_interval)
    finally:
        ready_path.unlink(missing_ok=True)
        path.unlink(missing_ok=True)
