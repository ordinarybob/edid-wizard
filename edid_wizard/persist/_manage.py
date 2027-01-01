"""The common install/remove state machine for all three Linux persistence methods."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from .. import system
from .._bootloader_backends import BootloaderBackend
from .._errors import ConfirmGateError, LockdownActiveError, PersistError
from .._initramfs_backends import InitramfsBackend
from .._lockdown import require_debugfs_unlocked
from .._naming import validate_connector
from . import _paths
from . import grace as grace_driver
from ._io import (
    RemovalReview,
    Snapshot,
    Transaction,
    advisory_lock,
    check_pending,
    connector_lock,
    encode_json,
    pending_group,
    regular_file,
    remove_file,
    service_enabled,
)
from ._paths import Paths, _debugfs_path_for_connector
from ._result import InstallResult
from ._safety import _validate_edid_data
from ._state import (
    DisplayBaseline,
    Installation,
    _check_running_mapping,
    boot_id,
    boot_python,
    digest,
    read_installation,
    reject_conflicts,
    validate_baseline,
)
from ._trial_witness import witness_path
from .firmware import FirmwareTarget, check_firmware_selector
from .oneshot import witness
from .systemd import render_service
from .udev import render_rule, render_udev_apply_script, render_udev_apply_service_unit


def _action(method: str) -> str:
    return "install_firmware_edid" if method == "firmware" else f"install_{method}_override"


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _safe_display_name(data: bytes) -> str:
    try:
        from ..parser import parse_edid

        name = parse_edid(data).display_name
        return name.strip() if isinstance(name, str) else ""
    except (ValueError, KeyError, IndexError, TypeError):
        return ""


def _install_summary(method: str, *, grace: bool, oneshot: bool) -> str:
    if oneshot:
        return f"{method} one-shot trial"
    if grace:
        return f"{method} next-boot trial"
    return f"{method} permanent install"


def _units(record: Installation) -> list[Path]:
    units = []
    if record.method == "systemd" and not record.rehearsal:
        units.append(record.primary[1])
    if record.grace:
        units.append(record.roots.grace_files(record.connector)[-1])
    return units


def _firmware_lock(roots: Paths, *, wait: bool = False) -> AbstractContextManager[None]:
    """Always acquire the shared image lock after the connector lock."""
    return advisory_lock(Path(roots.state) / ".firmware-lock", wait=wait)


@contextmanager
def _target(
    record: Installation, bootloader: BootloaderBackend | None, initramfs: InitramfsBackend | None,
    *, recovery_boot: str | None = None,
) -> Iterator[FirmwareTarget | None]:
    if record.method == "firmware" and not record.rehearsal:
        # Independent grace services can start together. Queue only their
        # rollbacks on the shared image lock, under the service start timeout.
        with _firmware_lock(record.roots, wait=recovery_boot is not None):
            yield FirmwareTarget.resolve(record, bootloader, initramfs)
    else:
        yield None


def _publish_local(record: Installation, tx: Transaction, python: str) -> None:
    connector, roots = record.connector, record.roots
    if record.method == "systemd":
        service = record.primary[1]
        tx.publish(service, render_service(record, python).encode())
        tx.enable(service)
        record.activation = "enabled"
        return
    _, rule, script, *units = record.primary
    tx.publish(script, render_udev_apply_script(
        connector, state_dir=roots.state, edid_dir=roots.overrides,
        python=python, installation_id=record.installation_id,
    ).encode(), mode=0o755)
    if units:
        tx.publish(units[0], render_udev_apply_service_unit(
            state_dir=roots.state, edid_dir=roots.overrides, apply_script_dir=roots.scripts, connector=connector,
        ).encode())
        tx.reload_units()
    if record.oneshot:
        pending, installed, *_ = roots.trial_files(connector)
        for marker in (pending, installed):
            tx.publish(marker, witness(record, record.boot))
    tx.publish(rule, render_rule(
        connector, oneshot=record.oneshot, systemd=record.systemd_udev, apply_script_dir=roots.scripts,
    ).encode())
    tx.reload_rules()
    record.activation = "rules_loaded"


def prepare_record(
    connector: str, data: bytes, method: str, roots: Paths, *, grace: bool, oneshot: bool,
    expected_original: bytes | None, expected_previous_installation_id: str | None = None,
    allow_experimental: bool = False,
) -> tuple[Installation, Installation | None, DisplayBaseline, str]:
    """Read and validate ownership, original EDID and boot prerequisites without writing anything.

    Installation calls this again under the connector lock. An empty expected ID
    pins a preview of an unoccupied connector, while None omits that assertion.
    """
    previous = read_installation(connector, roots.state)
    actual_id = previous.installation_id if previous else ""
    if expected_previous_installation_id is not None and actual_id != expected_previous_installation_id:
        raise ConfirmGateError("The prior installation changed. Review the current installation again.")
    reject_conflicts(connector, roots, previous)
    if previous:
        same_dirs = (
            replace(previous, roots=roots).files == previous.files
            and (not previous.rehearsal or previous.roots.rehearsal == roots.rehearsal)
        )
        if previous.method != method or not same_dirs or oneshot:
            raise ValueError(
                f"Remove the prior installation on {connector} with "
                f"sudo edid-wizard unpersist {connector} --confirm before changing methods, "
                "directories or trial mode"
            )
    if allow_experimental:
        baseline = validate_baseline(
            connector, data, expected_original, previous, method=method, grace=grace, allow_experimental=True,
        )
    else:
        baseline = validate_baseline(connector, data, expected_original, previous, method=method, grace=grace)
    record = Installation(
        connector, method, roots, digest(data), digest(baseline.original), grace=grace, oneshot=oneshot,
        systemd_udev=method == "udev" and _paths.uses_systemd_udev(),
        boot=boot_id() if grace or oneshot else "",
        bootloader=previous.bootloader if previous else "",
        initramfs=previous.initramfs if previous else "",
        installed_at=_utc_timestamp(),
        display_name=_safe_display_name(data),
        summary=_install_summary(method, grace=grace, oneshot=oneshot),
        experimental=allow_experimental,
    )
    # A confirmed one-shot uses the 91 rule. Its ordinary successor uses 90.
    # The shared helper and dispatcher must still have exactly the same paths.
    if previous and method == "udev" and previous.systemd_udev != record.systemd_udev:
        raise ValueError(
            f"Service management changed on {connector}. Remove the prior installation with "
            f"sudo edid-wizard unpersist {connector} --confirm before replacing it."
        )
    if method == "firmware":
        check_firmware_selector(connector)
    python = boot_python() if method != "firmware" or grace else ""
    return record, previous, baseline, python


def _check_previous(prior: Installation, baseline: DisplayBaseline) -> None:
    if read_installation(prior.connector, prior.roots.state) != prior or prior.baseline() != baseline.original:
        raise ConfirmGateError(f"The prior installation changed for {prior.connector}")
    prior.check_writer()


def _check_display(
    record: Installation, previous: Installation | None, candidate: bytes, baseline: DisplayBaseline,
) -> None:
    # The prior payload path may already contain the new EDID. Compare the
    # live state with the actual slot, never the saved fallback for recovery.
    if record.method == "firmware":
        check_firmware_selector(record.connector)
    if record.experimental:
        current = validate_baseline(
            record.connector, candidate, baseline.active, previous, method=record.method, grace=False,
            allow_experimental=True,
        )
    else:
        current = validate_baseline(
            record.connector, candidate, baseline.active, previous, method=record.method, grace=False,
        )
    if current != baseline:
        raise ConfirmGateError(f"The active override changed for {record.connector}")


def _check_published_display(
    record: Installation, previous: Installation | None, candidate: bytes, baseline: DisplayBaseline,
) -> None:
    if read_installation(record.connector, record.roots.state) != record or record.baseline() != baseline.original:
        raise ConfirmGateError(f"Installation changed for {record.connector}")
    _check_display(record, previous, candidate, baseline)


def install(
    connector: str, data: bytes, method: str, roots: Paths, *, confirm: bool, grace: bool,
    expected_original: bytes | None, oneshot: bool = False, bootloader: BootloaderBackend | None = None,
    initramfs: InitramfsBackend | None = None, expected_previous_installation_id: str | None = None,
    reviewed_firmware: str | None = None, require_firmware_mapping: bool = False,
    allow_experimental: bool = False,
) -> InstallResult:
    from . import detect_lockdown_mode, probe_debugfs_writable, require_root

    if confirm is not True:
        raise ValueError(f"Write Safety: confirm=True is required to {_action(method)}.")
    validate_connector(connector)
    _validate_edid_data(data)
    if oneshot and (grace or method != "udev"):
        raise ValueError("oneshot=True and install_grace=True are mutually exclusive")
    require_root(_action(method))
    if method != "firmware":
        require_debugfs_unlocked(detect_lockdown_mode(), method)
        if not probe_debugfs_writable(_debugfs_path_for_connector(connector)):
            raise ValueError(
                f"No writable debugfs override endpoint is available for {connector}. "
                f"Check driver support with sudo edid-wizard persist-status {connector}."
            )

    with connector_lock(connector, roots):
        record, previous, baseline, python = (
            prepare_record(
                connector, data, method, roots, grace=grace, oneshot=oneshot, expected_original=expected_original,
                expected_previous_installation_id=expected_previous_installation_id, allow_experimental=True,
            )
            if allow_experimental
            else prepare_record(
                connector, data, method, roots, grace=grace, oneshot=oneshot, expected_original=expected_original,
                expected_previous_installation_id=expected_previous_installation_id,
            )
        )
        with _target(record, bootloader, initramfs) as target:
            if target:
                target.preflight(replacing=previous is not None)
            files = [*record.files, record.backup]
            if previous and previous.oneshot:
                if expected_previous_installation_id is None:
                    raise ConfirmGateError(
                        f"Replacing a confirmed one-shot on {connector} requires its previous installation ID. "
                        f"Run sudo edid-wizard persist-status {connector} to check it."
                    )
                # Compensation unwinds in reverse, removing 90 before reinstating 91.
                files = [*previous.files, *files]
            tx = Transaction(roots, connector, files, method)
            if previous is None:
                tx.require_unused()
            else:
                # A failed replacement restores the previous owner even without a trial.
                tx.retain_backup(connector, previous.installation_id)
                occupied = {path for path, before in tx.previous.items() if before}
                if occupied != {*previous.settled_files, previous.backup}:
                    raise ConfirmGateError(f"The prior installation files changed for {connector}")
                _check_previous(previous, baseline)

            def verify_display() -> None:
                _check_published_display(record, previous, data, baseline)
                # A service can be disabled during a display read without changing its unit file.
                tx.check_activation()
                record.check_live_writer()
                if require_firmware_mapping:
                    _check_running_mapping(connector, required=True)

            # A one-shot changes the live EDID and verifies its new state in _publish_install.
            with tx.protect(
                _units(record), boot=target.transaction() if target else None,
                verify_display=None if oneshot else verify_display,
            ):
                if target and reviewed_firmware is not None:
                    # The loader or image selection can change while we wait for either transaction.
                    prior_id = previous.installation_id if previous else None
                    current = target.review(record, baseline.active, data, prior_id)
                    if current.sha256 != reviewed_firmware:
                        raise ConfirmGateError(f"The reviewed firmware boot targets changed for {connector}")
                # Model replacement relies on a live mapping. Cached EDID bytes can outlast it.
                if require_firmware_mapping:
                    _check_running_mapping(connector, required=True)
                if previous and previous.oneshot:
                    tx.check_owner()
                return _publish_install(record, tx, data, baseline.original, python, target, previous=previous)


def _publish_install(
    record: Installation, tx: Transaction, data: bytes, original: bytes, python: str, target: FirmwareTarget | None,
    *, previous: Installation | None = None,
) -> InstallResult:
    from .apply import apply_locked

    connector, method, roots = record.connector, record.method, record.roots
    grace, oneshot = record.grace, record.oneshot
    paths = record.primary
    verified = False
    tx.save(record.backup, original=original)
    backup_digest = digest(record.backup.read_bytes())
    if grace:
        record.recovery_data()
    if previous and previous.oneshot:
        # Save the full predecessor before retiring its rule and witnesses.
        tx.consume(previous.primary[1])
        for marker in roots.trial_files(connector):
            tx.consume(marker)
    tx.publish(paths[0], data)
    if target:
        target.install()
        record.activation = "image_verified"
    else:
        _publish_local(record, tx, python)
    if grace:
        paths.append(grace_driver.arm(record, tx, python))
    record.publish(tx, backup_digest=backup_digest)
    if oneshot:
        verified = apply_locked(record, tx)
        if not verified:
            raise PersistError("One-shot installation has no verified activation")
        record.activation = "applied"
        record.publish(tx)
        paths.extend(roots.trial_files(connector)[1:3])
        record.verify_active()
    else:
        record.check_writer()
    return InstallResult(
        success=True, path=paths[0], paths=paths, action=f"{_action(method)}:{connector}",
        method=method, installation_id=record.installation_id, activation=record.activation,
        backup_path=record.backup, apply_verified=verified,
    )


def _group_request(
    edits: Sequence[system.DisplayEdit], previous_ids: Mapping[str, str] | None,
    removals: Sequence[tuple[str, str]],
) -> tuple[list[str], dict[str, str], tuple[tuple[str, str], ...]]:
    names = []
    for edit in edits:
        if (not isinstance(edit, system.DisplayEdit) or not isinstance(edit.original, bytes)
                or not isinstance(edit.candidate, bytes)):
            raise ValueError("Each display needs a connector and the reviewed original EDID")
        validate_connector(edit.connector)
        _validate_edid_data(edit.original)
        _validate_edid_data(edit.candidate)
        if edit.candidate == edit.original:
            raise ValueError(f"No change for {edit.connector}. Omit that display from the group.")
        names.append(edit.connector)
    removed = _removal_request(removals, mixed=True)
    ids = _group_ids(names, previous_ids)
    if removed and (not names or len(names) + len(removed) > 16):
        raise ValueError("A mixed group needs at least one edit and one removal across 2 to 16 connectors")
    if set(ids.values()).intersection(identifier for _, identifier in removed):
        raise ValueError("Replacements and removals require distinct installation IDs")
    names.extend(name for name, _ in removed)
    if len(names) < 2 or len(set(names)) != len(names):
        raise ValueError("A group installation needs at least two distinct connectors")
    return names, ids, removed


def _check_group_journal(roots: Paths) -> None:
    if pending_group(roots):
        raise PersistError(f"Another group operation needs attention. Recovery record: {roots.journal('group')}")


@contextmanager
def _group_locks(names: Sequence[str], roots: Paths) -> Iterator[None]:
    with ExitStack() as locks:
        for connector in sorted(names):
            locks.enter_context(connector_lock(connector, roots))
        # A disjoint group must not acquire the journal between unlink and
        # directory sync, including rollback after an interrupted sync.
        locks.enter_context(advisory_lock(Path(roots.state) / ".install-group-lock"))
        yield


def _group_ids(names: Sequence[str], previous_ids: Mapping[str, str] | None) -> dict[str, str]:
    if previous_ids is None:
        return {}
    if not isinstance(previous_ids, Mapping):
        raise ValueError("Previous installation IDs must be keyed by connector")
    ids = dict(previous_ids)
    for connector, identifier in ids.items():
        if connector not in names or not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{32}", identifier):
            raise ValueError("Each replacement needs a selected connector and a valid previous installation ID")
    if len(set(ids.values())) != len(ids):
        raise ValueError("Replacements require distinct previous installation IDs")
    return ids


@dataclass(frozen=True)
class _GroupTarget:
    edit: system.DisplayEdit
    record: Installation
    previous: Installation | None
    baseline: DisplayBaseline
    python: str


def _prepare_group(
    edits: Sequence[system.DisplayEdit], roots: Paths, previous_ids: dict[str, str],
    removals: tuple[tuple[str, str], ...],
    *,
    allow_experimental: bool = False,
) -> tuple[Transaction, list[_GroupTarget], list[Installation], str]:
    from . import preflight_install

    _check_group_journal(roots)
    prepared = []
    members = {}
    occupied: set[Path] = set()
    retained = []
    plan = []
    for edit in edits:
        assert edit.original is not None  # Checked for every edit by _group_request.
        name = edit.connector
        check_pending(name, roots)
        try:
            preflight_install(name, "systemd")
        except LockdownActiveError as exc:
            raise LockdownActiveError(
                f"Group persistence on {name} requires systemd debugfs writes, which are blocked while "
                "kernel lockdown is active or cannot be verified. Install connectors individually if "
                "firmware persistence is supported, or disable Secure Boot/lockdown."
            ) from exc
        identifier = previous_ids.get(name, "")
        record, previous, baseline, python = (
            prepare_record(
                name, edit.candidate, "systemd", roots, grace=True, oneshot=False,
                expected_original=edit.original, expected_previous_installation_id=identifier,
                allow_experimental=True,
            )
            if allow_experimental
            else prepare_record(
                name, edit.candidate, "systemd", roots, grace=True, oneshot=False,
                expected_original=edit.original, expected_previous_installation_id=identifier,
            )
        )
        files = [*record.files, record.backup]
        if previous:
            if previous.activation not in ("enabled", "confirmed") or previous.rehearsal:
                raise ConfirmGateError(
                    "Only an active or confirmed systemd installation (not a pending trial or rehearsal) "
                    f"can be replaced on {name}. Confirm or remove the pending trial first."
                )
            if previous.artifacts.get(str(previous.backup)) is None:
                raise ConfirmGateError(f"The prior installation has no verified backup for {name}")
            files.append(previous.backup)
            retained.append(previous.backup)
            occupied.update([*previous.files, previous.backup])
        members[name] = files
        if previous and baseline.override is None:
            raise PermissionError(f"Cannot review the prior override on {name}. Check as administrator.")
        override = digest(baseline.override) if baseline.override else None
        prepared.append(_GroupTarget(edit, record, previous, baseline, python))
        plan.append((name, identifier, digest(edit.original), record.original_sha256, record.sha256,
                     override, record.boot, python))

    # A removal can be disconnected. Inspect its saved owner only and keep its backups.
    retiring = [_removal_owner(name, identifier, roots) for name, identifier in removals]
    members.update({record.connector: record.files for record in retiring})
    tx = Transaction.systemd_group(
        roots, members, removing=[record.connector for record in retiring], retained=retained,
    )
    if {p for p, snapshot in tx.previous.items() if snapshot}.difference(tx.removal_paths) != occupied:
        raise ConfirmGateError("Group installation paths changed or are already in use")
    units = [unit for item in prepared for unit in _units(item.record)]
    retiring_units = [unit for record in retiring for unit in _units(record)]
    tx.capture_services([*units, *retiring_units])
    for unit in units:
        if unit in occupied and not tx.services[unit.name]:
            raise ConfirmGateError(f"The prior systemd writer is no longer enabled: {unit.name}")
    for item in prepared:
        prior = item.previous
        if prior:
            _check_previous(prior, item.baseline)
        if previous_ids or removals:
            _check_display(item.record, prior, item.edit.candidate, item.baseline)
    for record in retiring:
        if _removal_owner(record.connector, record.installation_id, roots) != record:
            raise ConfirmGateError(f"The removal owner changed for {record.connector}")
    tx.check_owner()
    tx.check_group_removals()
    state = tx.review_state(new_backups=[item.record.backup for item in prepared])
    review: list[object] = ["persist-group", "systemd", "grace", plan, state]
    if removals:
        review.append(["remove", removals])
    return tx, prepared, retiring, digest(encode_json(review))


def preflight_group(
    edits: Sequence[system.DisplayEdit], *, previous_ids: Mapping[str, str] | None = None,
    removals: Sequence[tuple[str, str]] = (), roots: Paths | None = None,
    allow_experimental: bool = False,
) -> str:
    """Review ordered installs, replacements and optional systemd removals together."""
    requested = tuple(edits)
    _, ids, removed = _group_request(requested, previous_ids, removals)
    if allow_experimental:
        return _prepare_group(requested, roots or Paths(), ids, removed, allow_experimental=True)[3]
    return _prepare_group(requested, roots or Paths(), ids, removed)[3]


def install_group(
    edits: Sequence[system.DisplayEdit], *, confirm: bool = False, previous_ids: Mapping[str, str] | None = None,
    removals: Sequence[tuple[str, str]] = (), review_sha256: str | None = None, roots: Paths | None = None,
    allow_experimental: bool = False,
) -> list[InstallResult]:
    """Commit systemd trials and removals together. Return only the independently recoverable trials."""
    from . import require_root

    if confirm is not True:
        raise ValueError("Write Safety: confirm=True is required to install a group.")
    require_root("install_group")
    requested = tuple(edits)
    names, ids, removed = _group_request(requested, previous_ids, removals)
    if (ids or removed or review_sha256 is not None) and (
        not isinstance(review_sha256, str) or not re.fullmatch("[0-9a-f]{64}", review_sha256)
    ):
        raise ConfirmGateError("A valid group review SHA-256 is required for replacement or removal")
    roots = roots or Paths()
    with _group_locks(names, roots):
        tx, prepared, retiring, current = (
            _prepare_group(requested, roots, ids, removed, allow_experimental=True)
            if allow_experimental
            else _prepare_group(requested, roots, ids, removed)
        )
        if review_sha256 is not None and review_sha256 != current:
            raise ConfirmGateError("The reviewed group changed. Review the installations again.")
        for record in retiring:
            _retain_removal(tx, record)

        def verify_displays() -> None:
            for item in prepared:
                _check_published_display(item.record, item.previous, item.edit.candidate, item.baseline)
            # A service can be disabled while we read another connector.
            # Recheck activation before looking for competing writers one last time.
            tx.check_activation()
            for item in prepared:
                item.record.check_live_writer()

        with tx.protect(verify_display=verify_displays):
            results = []
            for item in prepared:
                if item.previous:
                    unit = item.previous.primary[1]
                    if not service_enabled(unit.name, strict=True):
                        raise ConfirmGateError(f"The prior systemd writer is no longer enabled: {unit.name}")
                    tx.check_owner(unit.name)
                results.append(_publish_install(
                    item.record, tx, item.edit.candidate, item.baseline.original, item.python, None,
                ))
            if retiring:
                _retire_group(tx, retiring)
            # A later service operation or hotplug can invalidate an earlier member.
            # Keep the group journal and all locks until every member still verifies.
            for item in prepared:
                record, edit = item.record, item.edit
                record.check_writer()
                if grace_driver._verify_marker(record) is not None:
                    raise ConfirmGateError(f"Unexpected trial boot during installation for {edit.connector}")
                for unit in _units(record):
                    if not service_enabled(unit.name, strict=True):
                        raise ConfirmGateError(f"Trial service {unit.name} is no longer enabled")
        return results


def _removal_request(
    installations: Sequence[tuple[str, str]], *, mixed: bool = False,
) -> tuple[tuple[str, str], ...]:
    if not isinstance(installations, Sequence) or isinstance(installations, (str, bytes)):
        raise ValueError("Removals must be a sequence of connector and installation ID pairs")
    if len(installations) > 16 or (not mixed and len(installations) < 2):
        raise ValueError("Group removal requires 2 to 16 distinct connectors")
    requested = tuple(installations)
    for item in requested:
        if not isinstance(item, tuple) or len(item) != 2:
            raise ValueError("Each removal needs a connector and installation ID")
        connector, identifier = item
        validate_connector(connector)
        if not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{32}", identifier):
            raise ValueError("Each removal needs a valid installation ID")
    if len({name for name, _ in requested}) != len(requested):
        raise ValueError("Group removal requires 2 to 16 distinct connectors")
    if len({identifier for _, identifier in requested}) != len(requested):
        raise ValueError("Group removal requires distinct installation IDs")
    return requested


def _removal_owner(connector: str, identifier: str, roots: Paths) -> Installation:
    """Inspect only the saved configuration. The display can be unplugged."""
    check_pending(connector, roots)
    record = read_installation(connector, roots.state)
    if record is None:
        raise ConfirmGateError(f"The expected installation is no longer present for {connector}")
    record.check_id(identifier)
    if record.method != "systemd" or record.rehearsal or record.oneshot:
        raise ConfirmGateError(f"Group removal requires a managed systemd installation for {connector}")
    if record.primary != roots.primary(connector, "systemd"):
        raise ConfirmGateError(f"Removal directories differ from the installation for {connector}")
    record.check_writer()
    grace = roots.grace_files(connector)
    if record.grace:
        grace_driver._verify_marker(record)
    elif any(regular_file(path) for path in grace):
        raise ConfirmGateError(f"Unexpected grace files for {connector}. Recovery state retained.")
    return record


def _prepare_removal(
    requested: Sequence[tuple[str, str]], roots: Paths,
) -> tuple[Transaction, list[Installation], str]:
    _check_group_journal(roots)
    records = [_removal_owner(name, identifier, roots) for name, identifier in requested]
    # Backups remain available after removal, just as for a single connector.
    members = {record.connector: record.files for record in records}
    tx = Transaction.systemd_group(roots, members, removing=list(members))
    units = [unit for record in records for unit in _units(record)]
    tx.capture_services(units)
    if any(Snapshot.capture(path) != prior for path, prior in tx.previous.items()):
        raise ConfirmGateError("Installation files changed during the service checks")
    # Match the exact reviewed files, even after a byte-identical replacement.
    tx.check_group_removals()
    review = digest(encode_json(["remove-group", requested, tx.review_state()]))
    return tx, records, review


def preflight_removal(installations: Sequence[tuple[str, str]], *, roots: Paths | None = None) -> str:
    """Review the ordered owners, contents, service states and pending boot trials."""
    return _prepare_removal(_removal_request(installations), roots or Paths())[2]


def remove_group(
    installations: Sequence[tuple[str, str]], *, confirm: bool = False, review_sha256: str,
    roots: Paths | None = None, reviewed_owners: Mapping[str, dict[str, object]] | None = None,
) -> None:
    """Remove reviewed systemd configurations together. Leave active displays and backups alone."""
    from . import require_root

    if confirm is not True:
        raise ValueError("Write Safety: confirm=True is required to remove a group.")
    if not isinstance(review_sha256, str) or not re.fullmatch("[0-9a-f]{64}", review_sha256):
        raise ConfirmGateError("A valid removal review SHA-256 is required")
    requested = _removal_request(installations)
    require_root("remove_group")
    roots = roots or Paths()
    with _group_locks([name for name, _ in requested], roots):
        tx, records, current = _prepare_removal(requested, roots)
        if review_sha256 != current:
            raise ConfirmGateError("The reviewed removal changed. Review the installations again.")
        for record in records:
            _retain_removal(tx, record, recovery=reviewed_owners is not None)
        if reviewed_owners is not None:
            # Model selection depends on each private archive. Match the exact
            # snapshots retained by this transaction, including trial predecessors.
            state = tx.review_state()
            captured = {
                record.connector: {
                    "files": {str(path): state["files"][str(path)] for path in tx.members[record.connector]},
                    "services": {unit.name: state["services"][unit.name] for unit in _units(record)},
                }
                for record in records
            }
            if captured != reviewed_owners:
                raise ConfirmGateError("The reviewed installations or backups changed. Repeat the dry run.")
            tx.check_owner()
        with tx.protect():
            _retire_group(tx, records)


def _retain_removal(tx: Transaction, record: Installation, *, recovery: bool = False) -> None:
    # Privileged execution alone reads private backups. An explicit cleanup may
    # remove a damaged installation, but automatic recovery needs verified data.
    tx.retain_backup(record.connector, record.installation_id, optional=not recovery)
    if not record.grace:
        return
    try:
        _, previous = record.recovery_generation()
    except PersistError:
        if recovery:
            raise
        return
    if previous:
        tx.retain_backup(record.connector, previous.installation_id)


def _retire_group(tx: Transaction, records: Sequence[Installation]) -> None:
    units = [unit for record in records for unit in _units(record)]
    for unit in units:
        if tx.services[unit.name]:
            tx.check_owner(unit.name)
            tx.disable(unit)
    # Check all registrations while systemd can still see the unit files.
    if any(service_enabled(unit.name, strict=True) for unit in units):
        raise PersistError("A group service remains enabled. Restoring the installations.")
    tx.retire_group()
    tx.reload_units()
    if any(regular_file(path) for path in tx.removal_paths):
        raise PersistError("Removal left owned files. Restoring the installations.")


def _restore_previous(
    record: Installation, tx: Transaction, target: FirmwareTarget | None,
) -> Installation | None:
    """A grace replacement must put the previous working generation back, including its writer."""
    try:
        backup, prior = record.recovery_generation()
        previous = backup["files"]
        if prior is None:
            tx.check_owner()  # First-install recovery still depends on the files read with the archive.
            return None
        if prior.oneshot and any(tx.previous[path] is not None for path in prior.files if path not in record.files):
            raise ValueError("The prior one-shot rule or trial paths are already occupied")
        # Atomic replacement preserves the destination mode. Do not silently
        # inherit a permission change or override it during unattended recovery.
        if os.name == "posix":
            for path in prior.settled_files:
                current = tx.previous[path]
                if current is not None and current.mode != previous[str(path)]["mode"]:
                    raise PersistError(f"Installation permissions changed before recovery: {path}")
        # Replaying firmware writes the boot mapping again. Its selector and
        # registration must still belong to the trial on this recovery boot.
        if target:
            check_firmware_selector(record.connector)
            target.preflight(replacing=True)
        # Driver or validation rules may have changed since the trial was armed.
        payload = bytes.fromhex(previous[str(record.primary[0])]["data"])
        if prior.experimental:
            system.validate_connector_candidate(
                record.connector, bytes.fromhex(backup["original"]), payload, allow_experimental=True,
            )
        else:
            system.validate_connector_candidate(record.connector, bytes.fromhex(backup["original"]), payload)
        tx.check_owner()
        if prior.oneshot:
            tx.consume(record.primary[1])
        for path in prior.settled_files:
            entry = previous[str(path)]
            tx.publish(path, bytes.fromhex(entry["data"]), mode=entry["mode"])
        restored = read_installation(record.connector, record.roots.state)
        if restored is None or restored != prior:
            raise ValueError("Invalid prior generation")
        restored.baseline()
        restored.check_live_writer()
        if restored.method == "systemd":
            unit = restored.primary[1]
            if backup["services"][unit.name]:
                tx.enable(unit)
            else:
                tx.disable(unit)
        return restored
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise PersistError(f"Cannot restore prior installation from {record.backup}: {exc}") from exc


def remove_record(
    record: Installation, *, recovery_boot: str | None = None, bootloader: BootloaderBackend | None = None,
    initramfs: InitramfsBackend | None = None, reviewed: RemovalReview | None = None,
    reviewed_firmware: str | None = None,
) -> None:
    """Caller holds the connector lock. Successful removal includes every owned recovery artifact."""
    roots, connector = record.roots, record.connector
    if record.rehearsal:
        grace_driver._finish_rehearsal(record, keep=False, reviewed=reviewed)
        return
    with _target(record, bootloader, initramfs, recovery_boot=recovery_boot) as target:
        # Discovery can block. Validate the captured generation after it returns,
        # then check the same files again before the first change.
        files = record.files
        if recovery_boot is not None and record.method == "udev":
            # Guard all possible predecessor destinations, including absent claims.
            files.extend([roots.primary(connector, "udev", oneshot=True)[1], *roots.trial_files(connector)])
        tx = Transaction(roots, connector, files, record.method)
        if read_installation(connector, roots.state) != record:
            raise ConfirmGateError(f"The installation changed before removal for {connector}")
        if recovery_boot is not None and grace_driver._verify_marker(record) != recovery_boot:
            raise ConfirmGateError(f"The trial boot changed before recovery for {connector}")
        record.check_files(missing_ok=True)
        _retain_removal(tx, record, recovery=recovery_boot is not None)
        previous: Installation | None = None

        def verify_restored_writer() -> None:
            # A competing rule can appear while retiring grace or checking services.
            if previous is not None:
                previous.check_live_writer()

        with tx.protect(
            _units(record), boot=target.transaction() if target else None,
            verify_display=verify_restored_writer if recovery_boot is not None else None, reviewed=reviewed,
        ):
            # Check the actual builder and ordered boot outputs after entering
            # the shared lock and both adapter transactions, before any removal.
            if target and reviewed is not None and target.removal_review(record).sha256 != reviewed_firmware:
                raise ConfirmGateError(f"The reviewed firmware boot targets changed for {connector}")
            # Service queries can outlive a trial witness. Never disable the
            # writer or retire recovery on the strength of a stale snapshot.
            tx.check_owner()
            previous = _restore_previous(record, tx, target) if recovery_boot is not None else None
            if target:
                if previous:
                    target.install()
                else:
                    target.remove(transaction=tx)
            elif previous:
                if record.method == "udev":
                    if record.systemd_udev:
                        tx.reload_units()
                    tx.reload_rules()
            else:
                if record.method == "systemd":
                    tx.disable(record.primary[1])
                for path in reversed(record.primary):
                    tx.consume(path)
                if record.method == "systemd" or record.systemd_udev:
                    tx.reload_units()
                if record.method == "udev":
                    tx.reload_rules()
            if record.grace:
                grace_driver.retire(record, tx)
            if record.oneshot:
                for path in roots.trial_files(connector):
                    tx.consume(path)
            if not previous:
                tx.consume(record.record)
                if any(regular_file(path) for path in record.files):
                    raise PersistError("Removal left owned files. Restoring the prior installation.")
        if record.grace or (record.oneshot and record.activation != "confirmed"):
            remove_file(witness_path(connector, state_dir=roots.state))
        if record.grace:
            grace_driver._cancel_grace_deadline_timer(connector, state_dir=roots.state)


def remove(
    connector: str, method: str, roots: Paths, *, confirm: bool, expected_installation_id: str | None,
    bootloader: BootloaderBackend | None = None, initramfs: InitramfsBackend | None = None,
) -> bool:
    from . import require_root

    if confirm is not True:
        raise ValueError("Write Safety: confirm=True is required to remove an EDID override.")
    validate_connector(connector)
    require_root(_action(method).replace("install_", "remove_"))
    with connector_lock(connector, roots):
        record = read_installation(connector, roots.state)
        if not record:
            if expected_installation_id:
                raise ConfirmGateError("The expected installation is no longer present")
            return False
        record.check_id(expected_installation_id)
        if record.method != method:
            return False
        if roots.primary(connector, method)[0] != record.primary[0]:
            raise ConfirmGateError("Removal directory differs from the installed payload location")
        remove_record(record, bootloader=bootloader, initramfs=initramfs)
        return True
