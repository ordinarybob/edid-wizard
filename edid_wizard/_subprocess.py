"""Canonical subprocess + safe-write primitives shared across persist/backend modules."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

__all__ = ["run", "check_call", "safe_write_text"]

# Default ceiling for short-running control-plane calls (systemctl,
# udevadm, bootctl, grubby). Initramfs regenerators override with a
# longer timeout via the `timeout` kwarg — dracut/mkinitcpio/booster
# routinely exceed 2 minutes on slow disks.
_DEFAULT_TIMEOUT: float = 30.0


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
    """Write `text` to `target` refusing to follow a final-component symlink.

    Uses O_NOFOLLOW so a pre-existing symlink at the drop-in location
    fails with ELOOP rather than writing through to an attacker-chosen
    target. `mode` is baked into the open() creation, eliminating the
    chmod-after-write race window.
    """
    fd = os.open(
        str(target),
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
        mode,
    )
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
