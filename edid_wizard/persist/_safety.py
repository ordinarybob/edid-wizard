"""Persistence path containment and EDID validation."""

from __future__ import annotations

import os
from pathlib import Path

from .._invariants import validate_complete_edid


def _guarded_join(base_dir: str | os.PathLike[str], *parts: str) -> Path:
    """Join *parts* under *base_dir* and verify the result stays inside.

    Defense-in-depth against path traversal — even if a caller bypasses
    :func:`validate_connector`, this re-checks that the resolved absolute
    path is contained within *base_dir*.

    Raises:
        ValueError: If the resolved path escapes *base_dir*.
    """
    base = Path(os.path.abspath(os.fspath(base_dir)))
    joined = Path(os.path.abspath(os.path.join(str(base), *parts)))
    # Require strict containment (or equality to the base itself).
    try:
        joined.relative_to(base)
    except ValueError as exc:
        raise ValueError(
            f"Path traversal detected: {joined!r} escapes base {base!r}"
        ) from exc
    return joined


def _validate_edid_data(data: bytes) -> None:
    """Validate raw EDID data for persistence write paths.

    Thin wrapper around :func:`validate_complete_edid` (_invariants.py) —
    the canonical Defense-in-Depth check enforcing header magic, per-block
    checksum, and extension count. Persistence write paths use this so an
    invalid EDID is rejected before it ever reaches disk/sysfs/systemd/udev.

    Raises:
        ValueError: If data is empty, has wrong length, bad header, bad
            checksum, or mismatched extension count.
    """
    validate_complete_edid(data)
