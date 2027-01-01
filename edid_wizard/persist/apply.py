"""Boot and hotplug entry point. Never infer an apply target from the current desktop."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .._errors import ConfirmGateError, PersistError
from .._lockdown import require_debugfs_unlocked
from .._naming import validate_connector
from ._io import Transaction, connector_lock, regular_file
from ._paths import GRACE_STATE_DIR, Paths
from ._state import Installation, boot_id, check_unmanaged_firmware, digest, read_installation
from .oneshot import confirmed_oneshot, witness, witnessed


def _replaced_override(record: Installation, applied: bytes) -> bool:
    """Recognize only the payload and owner saved together during this replacement."""
    try:
        files = record.recovery_data()["files"]
        saved = files[str(record.record)]
        if saved is None:
            return False
        owner = json.loads(bytes.fromhex(saved["data"]))
        payload_path = str(record.primary[0])
        return (
            owner["connector"] == record.connector and owner["method"] == record.method
            and owner["roots"] == asdict(record.roots)
            and owner["installation_id"] != record.installation_id
            and owner["original_sha256"] == record.original_sha256
            and owner["sha256"] == owner["artifacts"][payload_path] == digest(applied)
            and bytes.fromhex(files[payload_path]["data"]) == applied
        )
    except (KeyError, TypeError, ValueError, OSError, RecursionError) as exc:
        raise ConfirmGateError(f"Cannot verify the replaced installation in {record.backup}") from exc


def apply_locked(record: Installation, tx: Transaction) -> bool:
    """Run with the connector lock held. Acknowledged output and DRM activation are distinct."""
    from ..system import (
        _release_disconnected_override,
        connector_connected,
        override_status,
        validate_connector_candidate,
        write_edid_to_drm,
    )
    from . import detect_lockdown_mode, read_edid_from_drm

    if record.method not in {"systemd", "udev"} or record.rehearsal:
        raise ValueError("This installation has no live writer")
    require_debugfs_unlocked(detect_lockdown_mode(), record.method)
    record.check_writer()
    connector = record.connector
    current = boot_id()
    candidate = record.primary[0].read_bytes()
    if digest(candidate) != record.sha256:
        raise ConfirmGateError("The installed payload changed before activation")
    pending, installed, applied, _, claim = record.roots.trial_files(connector)
    trial = record.oneshot and not confirmed_oneshot(record)
    if trial and regular_file(claim) is not None:
        raise ConfirmGateError("An interrupted one-shot claim needs reconciliation")
    consumed = trial and regular_file(pending) is None
    if consumed and (
        record.activation != "applied" or current != record.boot or not witnessed(record, current)
        or connector_connected(connector)
    ):
        return False  # Only a witnessed trial can release its slot on this boot. Never apply it twice.
    if trial and not consumed:
        if record.activation != "rules_loaded" or regular_file(applied) is not None:
            raise ConfirmGateError("A consumed one-shot cannot be reactivated by a pending marker")
        expected = witness(record, current)
        if (
            current != record.boot or regular_file(installed) is None
            or installed.read_bytes() != expected or pending.read_bytes() != expected
        ):
            raise ConfirmGateError("Pending one-shot does not match the installation and boot")

    baseline = record.baseline()
    if record.experimental:
        validate_connector_candidate(connector, baseline, candidate, allow_experimental=True)
    else:
        validate_connector_candidate(connector, baseline, candidate)
    observed = override_status(connector)
    actual, prior = observed.original, observed.override
    if not observed.connected:
        # An override can survive unplug and mask the next panel's EDID.
        # A replacement may still have its predecessor's live payload until
        # the next event. Trust it only in the current owner's pinned archive.
        if record.method == "udev" and prior is not None and (not trial or consumed):
            owned = prior == candidate or (
                not record.oneshot and not record.grace
                and record.artifacts.get(str(record.backup)) is not None and _replaced_override(record, prior)
            )
            if owned and _release_disconnected_override(connector, prior, confirm=True):
                return False
        if consumed:
            return False
        raise ConfirmGateError(f"Connector {connector} is not connected")
    if consumed:
        return False  # Reconnected during the disconnect check.
    # A disconnected slot can still be released. Never accept or write a connected
    # override over a firmware mapping, even when the reported bytes still match.
    check_unmanaged_firmware(connector)
    if trial and prior is not None:
        raise ConfirmGateError("A separate override appeared before the one-shot trial")
    if prior is not None and prior != candidate and not _replaced_override(record, prior):
        raise ConfirmGateError("Refusing to replace an unrelated live override on the connected display")
    if not trial and observed.active and actual == candidate:
        return True
    if actual != baseline and (not observed.active or trial):
        raise ConfirmGateError("The connected display differs from the installation baseline")
    if trial:
        # An interrupted claim blocks a second attempt, even if pending
        # still exists. Publish it exclusively before consuming pending.
        tx.publish(claim, expected)
        tx.consume(pending)
    tx.live_snapshot = write_edid_to_drm(
        connector, candidate, confirm=True, activate=True, expected_original=actual, expected_override=prior or b"",
        expected_baseline=baseline, backup_dir=str(Path(record.roots.state) / "backups"),
    )
    if tx.live_snapshot.applied != candidate:
        raise PersistError("Live override readback did not match the candidate")
    if not tx.live_snapshot.activate or not record.matches_active(read_edid_from_drm(connector), baseline=baseline):
        raise PersistError("DRM activation did not verify the exact installed EDID")
    record.check_live_writer()
    if trial:
        tx.publish(applied, witness(record, current))
        tx.consume(claim)
        record.verify_active()
    return True


def apply_installed(connector: str, installation_id: str, *, state_dir: str = GRACE_STATE_DIR) -> bool:
    from . import require_root

    validate_connector(connector)
    require_root("apply_installed")
    roots = Paths(state=state_dir)
    with connector_lock(connector, roots):
        record = read_installation(connector, state_dir)
        if not record or not installation_id:
            raise ConfirmGateError("Application requires a current installation ID")
        record.check_id(installation_id)
        if record.grace:
            from .grace import require_trial
            require_trial(record)
        files = roots.trial_files(connector) if record.oneshot else []
        with Transaction(roots, connector, files, record.method).protect() as tx:
            return apply_locked(record, tx)


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply an owned EDID override")
    parser.add_argument("connector")
    parser.add_argument("--state-dir", default=GRACE_STATE_DIR)
    parser.add_argument("--installation-id", required=True)
    args = parser.parse_args()
    try:
        apply_installed(args.connector, args.installation_id, state_dir=args.state_dir)
    except (OSError, ValueError, PersistError) as exc:
        print(f"EDID apply failed: {exc}", file=sys.stderr)
        return 75
    return 0


if __name__ == "__main__":
    sys.exit(main())
