"""Review and retire EDID Wizard's saved installations without probing active displays."""

from __future__ import annotations

import os
import re
import subprocess
from contextlib import nullcontext, suppress
from dataclasses import dataclass, replace
from pathlib import Path

from .._errors import ConfirmGateError, PersistError
from .._naming import validate_connector
from . import _manage, grace
from ._io import (
    Transaction,
    check_pending,
    check_removal_directory,
    encode_json,
    pending_group,
    regular_file,
    service_enabled,
)
from ._paths import FIRMWARE_DIR, Paths, effective_firmware_dir
from ._state import _MAX_STATE_ENTRIES, Installation, _state_entries, digest, read_installation
from .firmware import FirmwareTarget
from .oneshot import confirmed_oneshot, witnessed

_FAILURES = (OSError, ValueError, PersistError, subprocess.SubprocessError)


@dataclass(frozen=True)
class ResetEntry:
    connector: str
    outcome: str
    method: str = ""
    installation_id: str = ""
    mode: str = ""
    backups: tuple[str, ...] = ()
    issue: str = ""
    recovery_record: str = ""
    kernel_parameter: str | None = None
    boot_targets: tuple[str, ...] = ()
    plan_sha256: str | None = None


@dataclass(frozen=True)
class ResetReport:
    installations: tuple[ResetEntry, ...]
    review_sha256: str | None
    issue: str = ""

    @property
    def ok(self) -> bool:
        return not self.issue and all(not item.issue for item in self.installations)


def _writer_paths(roots: Paths, connector: str) -> tuple[Path, ...]:
    udev = roots.primary(connector, "udev")
    return (
        roots.primary(connector, "systemd")[1], roots.grace_files(connector)[-1], udev[-1],
        udev[1], roots.primary(connector, "udev", oneshot=True)[1],
    )


def _inventory(roots: Paths) -> list[str]:
    check_removal_directory(Path(roots.state))
    # Include interrupted operations without assuming that every record can be decoded.
    names = {connector for _, connector, _ in _state_entries(roots.state)}
    names.update(pending_group(roots))
    # A unit or event rule can survive loss of the state directory. Only
    # exact application names warrant a warning. A .bin alone proves no ownership.
    for directory in dict.fromkeys((Path(roots.services), Path(roots.rules))):
        check_removal_directory(directory)
        try:
            entries = os.scandir(directory)
        except FileNotFoundError:
            continue
        with entries:
            for entry in entries:
                if "edid-wizard-" not in entry.name:
                    continue
                match = re.search(r"(card[^.]+)\.(?:service|rules)\Z", entry.name)
                if not match:
                    continue
                connector = match[1]
                try:
                    validate_connector(connector)
                except ValueError:
                    continue
                if Path(entry.path) in _writer_paths(roots, connector):
                    names.add(connector)
                    if len(names) > _MAX_STATE_ENTRIES:
                        raise PersistError("Too many saved display installations to review")
    return sorted(names)


def _capture_owner(connector: str, roots: Paths) -> tuple[Installation, Transaction]:
    """Check one exact removal using only saved evidence and service registration."""
    validate_connector(connector)
    check_removal_directory(Path(roots.state))
    check_pending(connector, roots)
    record = read_installation(connector, roots.state)
    if record is None:
        writer = next((p for p in _writer_paths(roots, connector) if regular_file(p) is not None), None)
        detail = f". Preserving {writer}" if writer else ""
        raise ConfirmGateError(
            f"No installation owner is available for {connector}{detail}. "
            f"Run sudo edid-wizard persist-status {connector} as administrator before manual cleanup."
        )
    # The record cannot choose the directories operated on by a bulk removal.
    # Ignore unused method defaults, which may differ for a custom installation.
    expected = replace(record, roots=roots)
    if expected.files != record.files or (record.rehearsal and record.roots.rehearsal != roots.rehearsal):
        raise ConfirmGateError(f"Installation directories do not match the configured locations for {connector}")
    directories = {p.parent for p in record.files}
    directories.add(Path(roots.rehearsal) if record.rehearsal else record.backup.parent)
    for directory in sorted(directories):
        check_removal_directory(directory)

    tx = Transaction(roots, connector, record.files, record.method)
    if read_installation(connector, roots.state) != record:
        raise ConfirmGateError(f"The installation changed during review for {connector}")
    if record.rehearsal:
        record.check_files()
    else:
        expected.check_writer()
        if record.artifacts.get(str(record.backup)) is None:
            raise ConfirmGateError(f"No verified backup for {connector}. Review this installation individually.")
        _manage._retain_removal(tx, record, recovery=True)
        if not record.grace:
            record.baseline()  # Grace retention already verified both archives.
    if record.grace:
        grace._verify_marker(record)
    if record.oneshot and not confirmed_oneshot(record) and (
        record.activation != "applied" or not witnessed(record, record.boot)
    ):
        raise ConfirmGateError(
            f"Cannot identify the one-shot evidence for {connector}. "
            f"Remove it with sudo edid-wizard unpersist {connector} --confirm."
        )
    if os.name == "posix":
        for path, before in tx.previous.items():
            if before and (before.owner[0] not in (0, os.getuid()) or before.mode & 0o022):
                raise PersistError(f"Untrusted installation file: {path}")
    tx.capture_services(_manage._units(record))
    tx.check_removal(roots)
    tx.check_owner()
    return record, tx


def review_owner(connector: str, roots: Paths) -> tuple[Installation, dict[str, object]]:
    record, tx = _capture_owner(connector, roots)
    return record, tx.review_state()


def _entry(record: Installation, state: dict[str, object]) -> ResetEntry:
    mode = "ordinary"
    if record.rehearsal:
        mode = "rehearsal"
    elif record.grace:
        mode = "boot trial"
    elif record.oneshot:
        mode = "confirmed one-shot" if record.activation == "confirmed" else "one-shot trial"
    files = state["files"]
    assert isinstance(files, dict)
    backups = tuple(sorted(path for path in files if Path(path).parent == record.backup.parent))
    item = ResetEntry(record.connector, "reviewed", record.method, record.installation_id, mode, backups)
    if record.method == "firmware" and not record.rehearsal:
        review = FirmwareTarget.resolve(record, None, None).removal_review(record)
        item = replace(item, kernel_parameter=review.parameter, boot_targets=review.boot_targets,
                       plan_sha256=review.sha256)
    return item


def _problem(item: ResetEntry, roots: Paths, outcome: str, error: BaseException) -> ResetEntry:
    journal = roots.journal(item.connector)
    recovery = ""
    # A missing or unreadable journal must not obscure the original failure.
    with suppress(OSError, PersistError):
        if journal.exists():
            recovery = str(journal)
        elif item.connector in pending_group(roots):
            recovery = str(roots.journal("group"))
    return replace(item, outcome=outcome, issue=str(error) or type(error).__name__, recovery_record=recovery)


def _review(
    roots: Paths, names: list[str],
) -> tuple[ResetReport, list[tuple[Installation, dict[str, object]]]]:
    verified = []
    entries = []
    transactions = []
    for connector in names:
        try:
            record, tx = _capture_owner(connector, roots)
            state = tx.review_state()
            entry = _entry(record, state)
        except _FAILURES as exc:
            entries.append(_problem(ResetEntry(connector, "blocked"), roots, "blocked", exc))
        else:
            transactions.append(tx)
            verified.append((record, state))
            entries.append(entry)
    # A later display's service query can outlive an earlier registration,
    # payload or recovery archive even when the owner JSON is unchanged.
    for tx in transactions[:-1]:
        if any(service_enabled(unit, strict=True) != enabled for unit, enabled in tx.services.items()):
            raise ConfirmGateError(f"Service registration changed for {tx.connector}. Repeat the dry run.")
    if names != _inventory(roots):
        raise ConfirmGateError("The installation list changed during review. Repeat the dry run.")
    for tx in transactions:
        try:
            tx.check_removal(roots)
            tx.check_owner()
        except _FAILURES as exc:
            raise ConfirmGateError(f"Installation changed for {tx.connector}. Repeat the dry run. {exc}") from exc
    key = None
    if len(verified) == len(entries):
        plan = [
            (owner.connector, owner.installation_id, owner.method, state, entry.plan_sha256)
            for entry, (owner, state) in zip(entries, verified, strict=True)
        ]
        key = digest(encode_json(["reset-all-v2", roots.state, plan]))
    return ResetReport(tuple(entries), key), verified


def _default_roots() -> Paths:
    resolved_fw = effective_firmware_dir(FIRMWARE_DIR)
    if resolved_fw != FIRMWARE_DIR:
        return Paths(firmware=resolved_fw)
    return Paths()


def preflight_reset_all(*, roots: Paths | None = None) -> ResetReport:
    """Read-only inventory. An unsafe or interrupted owner prevents approval of the set."""
    roots = roots or _default_roots()
    return _review(roots, _inventory(roots))[0]


def reset_all(*, confirm: bool = False, review_sha256: str, roots: Paths | None = None) -> ResetReport:
    """Remove reviewed owners independently and preserve the outcome of each transaction."""
    from . import require_root

    if confirm is not True or not isinstance(review_sha256, str) or not re.fullmatch("[0-9a-f]{64}", review_sha256):
        raise ConfirmGateError("Reset requires explicit confirmation and the digest from reset-all --dry-run")
    require_root("reset-all")
    roots = roots or _default_roots()
    names = _inventory(roots)
    # Lock existing connectors in group order. A new connector is never authorized
    # by this digest. Avoid creating a directory or lock on an empty machine.
    with _manage._group_locks(names, roots) if names else nullcontext():
        review, verified = _review(roots, names)
        if review.review_sha256 != review_sha256:
            raise ConfirmGateError("The reviewed installations changed. Repeat reset-all --dry-run.")
        results = []
        for item, (record, state) in zip(review.installations, verified, strict=True):
            try:
                _manage.remove_record(record, reviewed=(roots, state), reviewed_firmware=item.plan_sha256)
            except _FAILURES as exc:
                results.append(_problem(item, roots, "failed", exc))
            else:
                results.append(replace(item, outcome="removed"))
        try:
            remaining = _inventory(roots)
        except _FAILURES as exc:
            return ResetReport(tuple(results), review_sha256, f"Cannot verify the final inventory: {exc}")
        failures = {item.connector for item in results if item.outcome == "failed"}
        for connector in remaining:
            if connector not in failures:
                try:
                    current = _entry(*review_owner(connector, roots))
                except _FAILURES as exc:
                    results.append(_problem(ResetEntry(connector, "unreviewed"), roots, "unreviewed", exc))
                else:
                    results.append(replace(current, outcome="unreviewed", issue="Installation appeared during reset."))
        return ResetReport(tuple(results), review_sha256)
