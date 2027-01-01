"""Track active browser tabs and stop the loopback GUI server after the last tab closes."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from typing import Any

CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
MAX_TRACKED_CLIENTS = 64


def validate_client_id(value: Any) -> str:
    """Validate a per-tab browser client identifier."""
    if not isinstance(value, str) or not CLIENT_ID_RE.fullmatch(value):
        raise ValueError("Invalid browser tab client identifier.")
    return value


class ClientLifecycle:
    """Monitor authenticated tab presence and trigger safe shutdown when all tabs close."""

    def __init__(
        self,
        *,
        grace_seconds: float = 5.0,
        heartbeat_timeout: float = 150.0,
        startup_timeout: float = 120.0,
        heartbeat_interval_ms: int = 15_000,
        busy_retry_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.grace_seconds = float(grace_seconds)
        self.heartbeat_timeout = float(heartbeat_timeout)
        self.startup_timeout = float(startup_timeout)
        self.heartbeat_interval_ms = int(heartbeat_interval_ms)
        self.busy_retry_seconds = float(busy_retry_seconds)
        self._clock = clock
        self._cond = threading.Condition()
        self._clients: dict[str, float] = {}
        self._ever_connected = False
        self._empty_since: float | None = None
        self._started_at = clock()
        self._stopped = False
        self._thread: threading.Thread | None = None

    def _prune_locked(self, now: float) -> None:
        expired = [cid for cid, ts in self._clients.items() if now - ts >= self.heartbeat_timeout]
        for cid in expired:
            del self._clients[cid]
        if self._ever_connected and not self._clients and self._empty_since is None:
            self._empty_since = now

    def heartbeat(self, client_id: str) -> None:
        """Record a live tab heartbeat and cancel any pending empty-tab shutdown timer."""
        cid = validate_client_id(client_id)
        with self._cond:
            if self._stopped:
                return
            now = self._clock()
            self._prune_locked(now)
            if cid not in self._clients and len(self._clients) >= MAX_TRACKED_CLIENTS:
                oldest = min(self._clients, key=lambda key: self._clients[key])
                del self._clients[oldest]
            self._clients[cid] = now
            self._ever_connected = True
            self._empty_since = None
            self._cond.notify_all()

    def leave(self, client_id: str) -> None:
        """Record a tab unloading and start the grace countdown if no other tabs remain."""
        cid = validate_client_id(client_id)
        with self._cond:
            if self._stopped:
                return
            now = self._clock()
            self._clients.pop(cid, None)
            self._prune_locked(now)
            if self._ever_connected and not self._clients and self._empty_since is None:
                self._empty_since = now
            self._cond.notify_all()

    def touch_activity(self) -> None:
        """Extend the grace or startup window during an authenticated page load or reload."""
        with self._cond:
            if self._stopped:
                return
            now = self._clock()
            if self._empty_since is not None:
                self._empty_since = now
            elif not self._ever_connected:
                self._started_at = now
            self._cond.notify_all()

    def active_count(self) -> int:
        """Return the number of non-expired browser tabs currently tracked."""
        with self._cond:
            self._prune_locked(self._clock())
            return len(self._clients)

    def should_shutdown_at(self, now: float | None = None) -> tuple[bool, float]:
        """Return (due, seconds_until_next_check) for the given monotonic timestamp."""
        with self._cond:
            t = self._clock() if now is None else now
            self._prune_locked(t)
            if self._clients:
                next_expiry = min(ts + self.heartbeat_timeout for ts in self._clients.values())
                return False, max(0.05, next_expiry - t)
            if self._ever_connected:
                since = t if self._empty_since is None else self._empty_since
                rem = (since + self.grace_seconds) - t
                return rem <= 0.0, max(0.0, rem)
            rem = (self._started_at + self.startup_timeout) - t
            return rem <= 0.0, max(0.0, rem)

    def start(self, trials: Any, shutdown_fn: Callable[[], None]) -> None:
        """Start the background daemon thread monitoring tab presence."""
        with self._cond:
            if self._stopped or self._thread is not None:
                return

            def _run() -> None:
                while True:
                    with self._cond:
                        if self._stopped:
                            return
                    due, wait_s = self.should_shutdown_at()
                    if not due:
                        with self._cond:
                            if self._stopped:
                                return
                            self._cond.wait(timeout=min(wait_s, 1.0))
                        continue
                    if not trials.try_begin_shutdown():
                        with self._cond:
                            if self._stopped:
                                return
                            self._cond.wait(timeout=self.busy_retry_seconds)
                        continue
                    with self._cond:
                        if self._stopped:
                            trials.abort_shutdown()
                            return
                        self._stopped = True
                        self._cond.notify_all()
                    try:
                        shutdown_fn()
                    except BaseException:
                        trials.abort_shutdown()
                        raise
                    return

            thread = threading.Thread(target=_run, name="EDID Wizard lifecycle", daemon=True)
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        """Stop monitoring without self-joining if called from the monitor thread."""
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=1.0)
