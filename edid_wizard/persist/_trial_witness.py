"""Current-boot live-trial proof witnesses for safe-by-default persistence."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .. import system
from .._atomic import atomic_write
from .._logging import get_logger
from .._naming import validate_connector
from ._io import encode_json, regular_file
from ._paths import GRACE_STATE_DIR
from ._state import digest, valid_boot_id

logger = get_logger(__name__)


def witness_path(connector: str, *, state_dir: str = GRACE_STATE_DIR) -> Path:
    """Return the per-connector live-trial witness path outside installation records."""
    validate_connector(connector)
    return Path(os.path.abspath(state_dir)) / f"verified-live-{connector}.witness"


def _boot_token(current_boot: str | None) -> str:
    if current_boot is not None:
        return current_boot
    from . import _current_boot_id

    return _current_boot_id()


def record_live_trial_witness(
    connector: str,
    original: bytes,
    candidate: bytes,
    *,
    state_dir: str = GRACE_STATE_DIR,
    current_boot: str | None = None,
) -> bool:
    """Record proof that a candidate EDID passed an explicit live confirmation on this boot."""
    validate_connector(connector)
    boot = _boot_token(current_boot)
    if not valid_boot_id(boot):
        logger.warning(
            "Could not record live-trial proof for %s: invalid or unreadable boot ID.",
            connector,
        )
        return False
    root = Path(os.path.abspath(state_dir))
    if root.is_symlink():
        logger.warning(
            "Could not record live-trial proof for %s: state directory %s is a symlink.",
            connector,
            root,
        )
        return False
    try:
        root.mkdir(parents=True, exist_ok=True)
        payload = encode_json({
            "connector": connector,
            "original_sha256": digest(original),
            "candidate_sha256": digest(candidate),
            "boot_id": boot,
        })
        atomic_write(witness_path(connector, state_dir=str(root)), payload, mode=0o600)
    except OSError as exc:
        logger.warning(
            "Could not record live-trial proof for %s under %s: %s",
            connector,
            root,
            exc,
        )
        return False
    return True


def has_live_trial_witness(
    connector: str,
    original: bytes,
    candidate: bytes,
    *,
    state_dir: str = GRACE_STATE_DIR,
    current_boot: str | None = None,
) -> bool:
    """Return True only when this exact EDID transition was confirmed live on the current boot."""
    validate_connector(connector)
    boot = _boot_token(current_boot)
    if not valid_boot_id(boot):
        return False
    path = witness_path(connector, state_dir=state_dir)
    if regular_file(path) is None:
        return False
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except PermissionError:
        raise
    except (OSError, UnicodeDecodeError, ValueError):
        return False
    return (
        isinstance(data, dict)
        and data.get("connector") == connector
        and data.get("original_sha256") == digest(original)
        and data.get("candidate_sha256") == digest(candidate)
        and data.get("boot_id") == boot
    )


def require_permanent_persist_safety(
    connector: str,
    original: bytes,
    candidate: bytes,
    *,
    allow_untested: bool = False,
    allow_single_display_unsupervised: bool = False,
    state_dir: str = GRACE_STATE_DIR,
    drm_base: str = system._DRM,
) -> None:
    """Refuse permanent persistence unless live-verified on this boot or explicitly authorized."""
    if has_live_trial_witness(connector, original, candidate, state_dir=state_dir):
        return
    if not allow_untested:
        raise ValueError(
            f"Refusing permanent persistence on {connector} without a confirmed live display trial on this boot. "
            "Use default next-boot trial recovery (--grace or --oneshot), preview and confirm this candidate live "
            f"first with sudo edid-wizard write {connector} your-edid.bin --dry-run (then --confirm), "
            "or pass --no-grace --allow-untested explicitly."
        )
    system.check_unsupervised_single_display(
        connector,
        allow_override=allow_single_display_unsupervised,
        drm_base=drm_base,
        action="untested permanent boot persistence",
    )
