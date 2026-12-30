"""Candidate quarantine for EDIDs that caused link training failure or crash recovery."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from ._atomic import atomic_write
from ._naming import validate_connector

DEFAULT_QUARANTINE_DIR = "/run/edid-wizard/quarantine"


def _resolve_dir(drm_base: str, quarantine_dir: str | None) -> Path | None:
    if quarantine_dir is not None:
        return Path(os.path.abspath(quarantine_dir))
    if os.path.abspath(drm_base) != "/sys/class/drm":
        return None
    return Path(DEFAULT_QUARANTINE_DIR)


def quarantine_path(
    connector: str,
    candidate: bytes,
    *,
    quarantine_dir: str = DEFAULT_QUARANTINE_DIR,
) -> Path:
    validate_connector(connector)
    digest = hashlib.sha256(candidate).hexdigest()
    return Path(os.path.abspath(quarantine_dir)) / f"{connector}-{digest[:16]}.quarantine"


def record_quarantine(
    connector: str,
    candidate: bytes,
    *,
    reason: str,
    drm_base: str = "/sys/class/drm",
    quarantine_dir: str | None = None,
) -> Path | None:
    """Record a candidate digest that failed link training or triggered crash recovery."""
    validate_connector(connector)
    root = _resolve_dir(drm_base, quarantine_dir)
    if root is None or root.is_symlink():
        return None
    path = quarantine_path(connector, candidate, quarantine_dir=str(root))
    payload = (
        json.dumps(
            {
                "connector": connector,
                "candidate_sha256": hashlib.sha256(candidate).hexdigest(),
                "reason": reason,
            },
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")
    try:
        root.mkdir(parents=True, exist_ok=True)
        atomic_write(path, payload, mode=0o600)
    except OSError:
        return None
    return path


def clear_quarantine(
    connector: str,
    candidate: bytes,
    *,
    drm_base: str = "/sys/class/drm",
    quarantine_dir: str | None = None,
) -> bool:
    """Remove a matching quarantine marker for this connector and candidate."""
    validate_connector(connector)
    root = _resolve_dir(drm_base, quarantine_dir)
    if root is None:
        return False
    path = quarantine_path(connector, candidate, quarantine_dir=str(root))
    if path.is_symlink() or not path.is_file():
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


def check_not_quarantined(
    connector: str,
    candidate: bytes,
    *,
    clear: bool = False,
    drm_base: str = "/sys/class/drm",
    quarantine_dir: str | None = None,
) -> None:
    """Block re-application of a quarantined candidate unless explicitly cleared."""
    validate_connector(connector)
    root = _resolve_dir(drm_base, quarantine_dir)
    if root is None:
        return
    path = quarantine_path(connector, candidate, quarantine_dir=str(root))
    if path.is_symlink() or not path.is_file():
        return
    if clear:
        clear_quarantine(connector, candidate, drm_base=drm_base, quarantine_dir=str(root))
        return
    digest = hashlib.sha256(candidate).hexdigest()
    reason = "previous activation failure"
    permission_denied = False
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
        if isinstance(data, dict) and data.get("candidate_sha256") == digest:
            raw_reason = data.get("reason")
            if isinstance(raw_reason, str):
                reason = raw_reason
    except PermissionError:
        permission_denied = True
    except (OSError, UnicodeDecodeError, ValueError):
        pass
    if permission_denied:
        raise ValueError(
            f"Candidate EDID {digest[:16]} is quarantined on {connector}, and the quarantine marker at {path} "
            "requires administrator privileges (sudo) to inspect its failure reason. "
            "Re-run with sudo to inspect it, or pass --clear-quarantine to test again."
        )
    raise ValueError(
        f"Candidate EDID {digest[:16]} is quarantined on {connector} after {reason}. "
        "Review timings and link limits before retrying, or pass --clear-quarantine to test again."
    )
