"""Canonical subprocess + safe-write primitives shared across persist/backend modules."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ._atomic import atomic_write

__all__ = ["run", "check_call", "safe_write_text", "find_executable"]

# Default ceiling for short-running control-plane calls (systemctl,
# udevadm, bootctl, grubby). Initramfs regenerators override with a
# longer timeout via the `timeout` kwarg — dracut/mkinitcpio/booster
# routinely exceed 2 minutes on slow disks.
_DEFAULT_TIMEOUT: float = 30.0
_EXTRA_BIN_DIRS: tuple[str, ...] = ("/usr/sbin", "/sbin", "/usr/bin", "/bin")


def find_executable(
    name: str,
    *,
    extra_paths: Sequence[str] = _EXTRA_BIN_DIRS,
) -> str | None:
    """Locate `name` on PATH, falling back to standard sbin/bin locations."""
    found = shutil.which(name)
    if found:
        return found
    if os.path.sep in name or (os.path.altsep and os.path.altsep in name):
        return None
    for directory in extra_paths:
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def run(
    cmd: list[str],
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Run `cmd` with a timeout, capturing output, never raising on non-zero."""
    kwargs.setdefault("timeout", timeout)
    kwargs.setdefault("capture_output", True)
    kwargs.setdefault("check", False)
    return subprocess.run(cmd, **kwargs)


def check_call(
    cmd: list[str],
    context: str,
    *,
    error_cls: type[Exception] = RuntimeError,
    timeout: float = _DEFAULT_TIMEOUT,
) -> None:
    """Run `cmd`; raise `error_cls` on non-zero exit, timeout, or missing executable."""
    try:
        result = run(cmd, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise error_cls(
            f"{context}: timed out after {timeout}s: {' '.join(cmd)}"
        ) from exc
    except FileNotFoundError as exc:
        raise error_cls(
            f"{context}: executable not found: {cmd[0]}"
        ) from exc
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise error_cls(
            f"{context}: exit {result.returncode}: {' '.join(cmd)}\n{stderr}"
        )


def safe_write_text(target: Path, text: str, *, mode: int = 0o644) -> None:
    """Atomically write `text` to `target`, refusing final-component symlinks."""
    atomic_write(Path(target), text.encode("utf-8"), mode=mode)
