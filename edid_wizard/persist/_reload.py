"""Complete an interrupted service reload only after all original files verify."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .._errors import ConfirmGateError, PersistError
from .._naming import validate_connector
from ..backup import _read_file
from ._io import Snapshot, command, connector_lock, encode_json, regular_file, remove_file, service_enabled
from ._paths import GRACE_STATE_DIR, Paths


def _backups_match(connector: str, roots: Paths, journal: dict[str, Any]) -> bool:
    """Check only archives derived from the restored owner and its validated predecessor."""
    from ._state import _decode_installation

    path = roots.record(connector)
    saved = journal["files"][str(path)]
    if saved is None:
        return "reload_backups" not in journal
    owner = _decode_installation(connector, path, bytes.fromhex(saved["data"]))
    if owner.method != journal["method"] or owner.roots != roots:
        return False
    if owner.rehearsal:
        return "reload_backups" not in journal

    _, previous = owner.recovery_generation()
    generations = (owner, previous) if previous else (owner,)
    if "reload_backups" not in journal:
        # Older journals only have the archive digests checked by recovery_generation().
        # An owner pinning just the original EDID cannot authenticate the saved files.
        return all(isinstance(item.artifacts.get(str(item.backup)), str) for item in generations)

    current = {}
    for item in generations:
        snapshot = Snapshot.capture(item.backup)
        if snapshot is None:
            return False
        current[str(item.backup)] = snapshot.fingerprint()
    return encode_json(current) == encode_json(journal["reload_backups"])


def _pending(connector: str, state_dir: str) -> tuple[str, dict[str, bool], frozenset[str]] | None:
    validate_connector(connector)
    state = Paths(state=state_dir)
    try:
        raw = _read_file(state.journal(connector), 2 * 1024 * 1024)
        journal = json.loads(raw)
        if not isinstance(journal, dict) or "reload_roots" not in journal or raw != encode_json(journal):
            return None
        identifier = journal.pop("reload_id")
        if not isinstance(identifier, str) or identifier != hashlib.sha256(encode_json(journal)).hexdigest():
            return None
        roots = Paths(**journal["reload_roots"])
        method, files, services = journal["method"], journal["files"], journal["services"]
        if (
            roots.state != state.state or journal["connector"] != connector or method not in ("systemd", "udev")
            or not isinstance(files, dict) or not isinstance(services, dict) or not journal["failure"]
        ):
            return None
        # The only accepted paths are the connector's own files. The journal
        # never supplies a command, executable, service to start or file to restore.
        primary = roots.primary(connector, method)
        grace = roots.grace_files(connector)
        units = {grace[-1], primary[-1]}
        owned = {*primary, *grace, roots.record(connector)}
        if method == "udev":
            owned.update(roots.primary(connector, method, oneshot=True))
            owned.update(roots.trial_files(connector))
        if str(roots.record(connector)) not in files or not any(str(unit) in files for unit in units):
            return None
        for name, enabled in services.items():
            if type(enabled) is not bool or not any(unit.name == name and str(unit) in files for unit in units):
                return None
        for filename, before in files.items():
            path = Path(filename)
            if path not in owned:
                match = re.fullmatch(re.escape(connector) + r"-([0-9a-f]{32})\.json", path.name)
                if before is not None or not match or path != roots.backup(connector, match[1]):
                    return None
            if before is None:
                if regular_file(path) is not None:
                    return None
                continue
            # Older journals can prove absence, but bytes and mode alone cannot
            # establish who controls a restored unit, helper or owner record.
            if not isinstance(before, dict) or not isinstance(before["data"], str) or "fingerprint" not in before:
                return None
            restored = Snapshot.capture(path, limit=len(before["data"]) // 2)
            if (
                restored is None or restored.mode != before["mode"] or restored.data.hex() != before["data"]
                or encode_json(restored.fingerprint()) != encode_json(before["fingerprint"])
            ):
                return None
        if not _backups_match(connector, roots, journal):
            return None
        absent = frozenset(unit.name for unit in units if str(unit) in files and files[str(unit)] is None)
        return identifier, services, absent
    except (OSError, KeyError, ValueError, TypeError, RecursionError, PersistError):
        return None


def service_reload_id(connector: str, *, state_dir: str = GRACE_STATE_DIR) -> str | None:
    """Offer a retry only for the exact rollback journal and unchanged original files."""
    pending = _pending(connector, state_dir)
    return pending[0] if pending else None


def retry_service_reload(
    connector: str, *, expected_recovery_id: str, confirm: bool = False, state_dir: str = GRACE_STATE_DIR,
) -> bool:
    """Retry a failed daemon reload. Leave the journal in place on every failed check."""
    from . import require_root

    validate_connector(connector)
    if confirm is not True:
        raise ValueError("Write Safety: confirm=True is required to retry the service reload.")
    if not isinstance(expected_recovery_id, str) or not re.fullmatch("[0-9a-f]{64}", expected_recovery_id):
        raise ValueError("Use the service reload ID from persist-status")
    require_root("retry_service_reload")
    roots = Paths(state=state_dir)
    with connector_lock(connector, roots, allow_pending=True):
        pending = _pending(connector, state_dir)
        if not pending or pending[0] != expected_recovery_id:
            raise ConfirmGateError(
                "No matching service reload is pending. Refresh persist-status. If the journal remains without "
                "a reload ID, preserve it and verify file ownership and service state before manual recovery."
            )
        command("systemctl", "daemon-reload")
        for name, enabled in pending[1].items():
            retired = not enabled and name in pending[2]
            if service_enabled(name, strict=True, retired=retired) != enabled:
                raise PersistError(f"Service activation changed for {name}. Recovery record retained.")
        if _pending(connector, state_dir) != pending:
            raise ConfirmGateError("Files changed during the service reload. Recovery record retained.")
        remove_file(roots.journal(connector))
        return True
