"""A trial boot followed by explicit confirmation or rollback on a later boot."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path

from .._atomic import atomic_write
from .._errors import ConfirmGateError, PersistError
from .._naming import validate_connector
from ._io import RemovalReview, Transaction, command, connector_lock, encode_json, regular_file, service_enabled
from ._paths import (
    GRACE_SCRIPT_DIR,
    GRACE_STATE_DIR,
    REHEARSAL_MARKER_DIR,
    SERVICE_DIR,
    Paths,
    _grace_bootid_path,
)
from ._result import InstallResult
from ._state import Installation, boot_id, boot_python, checked_path, read_installation, reject_conflicts, valid_boot_id


def _current_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""


@contextmanager
def _check_no_other_grace_pending(
    connector: str, *, state_dir: str = GRACE_STATE_DIR,
) -> Iterator[None]:
    roots = Paths(state=state_dir)
    with connector_lock(connector, roots):
        if any(regular_file(p) is not None for p in roots.grace_files(connector)[:3]):
            raise ValueError(f"grace install pending for {connector}")
        if any(regular_file(p) is not None for p in roots.trial_files(connector)):
            raise ValueError(f"udev oneshot install pending for {connector}")
        yield


_GRACE_UNIT_TEMPLATE = """\
[Unit]
Description=EDID Wizard trial recovery for {connector}
After=local-fs.target
Before=multi-user.target graphical.target display-manager.service
RequiresMountsFor={state_dir} {binary}
ConditionPathExists={marker_or_bootid}

[Service]
Type=oneshot
RemainAfterExit=no
StandardOutput=journal
StandardError=journal
TimeoutStartSec={timeout_start}
ExecStart={exec_start}

[Install]
WantedBy=multi-user.target
"""


def render_grace_unit(
    connector: str, *, rehearse: bool = False, state_dir: str = GRACE_STATE_DIR,
    service_dir: str = SERVICE_DIR, rehearsal_marker_dir: str = REHEARSAL_MARKER_DIR,
    binary: str | None = None, timeout_start: int = 1200, script_dir: str = GRACE_SCRIPT_DIR,
    installation_id: str = "", firmware_dir: str | None = None, edid_dir: str | None = None,
    rules_dir: str | None = None, python: str | None = None,
) -> str:
    """Render the actual isolated interpreter invocation. Unbound previews cannot drive a real trial."""
    validate_connector(connector)
    if timeout_start <= 0:
        raise ValueError("grace unit timeout must be positive")
    if installation_id and (len(installation_id) != 32 or any(c not in "0123456789abcdef" for c in installation_id)):
        raise ValueError("Invalid installation ID")
    program = checked_path(binary or python or sys.executable)
    parts = [program] if binary else [program, "-I", "-m", "edid_wizard"]
    parts.extend(["grace-revert", connector, f"--installation-id={installation_id or 'preview'}"])
    for name, value in (
        ("state-dir", state_dir), ("service-dir", service_dir), ("firmware-dir", firmware_dir),
        ("edid-dir", edid_dir), ("rules-dir", rules_dir),
    ):
        if value is not None:
            parts.append(f"--{name}={checked_path(os.path.abspath(value))}")
    if rehearse:
        parts.extend(["--rehearse", f"--rehearsal-marker-dir={checked_path(os.path.abspath(rehearsal_marker_dir))}"])
    return _GRACE_UNIT_TEMPLATE.format(
        connector=connector, binary=program, state_dir=os.path.abspath(state_dir),
        marker_or_bootid=_grace_bootid_path(connector, state_dir=state_dir),
        timeout_start=timeout_start, exec_start=" ".join(parts),
    )


def _marker(record: Installation) -> bytes:
    return encode_json({
        "connector": record.connector, "method": record.method, "installation_id": record.installation_id,
        "sha256": record.sha256, "rehearsal": record.rehearsal, "installed_boot": record.boot,
    })


def _parse_grace_marker_method(marker_path: Path) -> str | None:
    try:
        value = json.loads(marker_path.read_bytes())["method"]
    except (OSError, TypeError, ValueError, KeyError):
        return None
    return str(value) if value in ("firmware", "udev", "systemd") else None


def arm(record: Installation, tx: Transaction, python: str) -> Path:
    roots = record.roots
    marker, installed, _, unit = roots.grace_files(record.connector)
    body = render_grace_unit(
        record.connector, state_dir=roots.state, service_dir=roots.services, python=python,
        rehearse=record.rehearsal, rehearsal_marker_dir=roots.rehearsal, installation_id=record.installation_id,
        firmware_dir=roots.firmware, edid_dir=roots.overrides, rules_dir=roots.rules,
    )
    tx.publish(marker, _marker(record))
    tx.publish(installed, (record.boot + "\n").encode())
    tx.publish(unit, body.encode())
    tx.enable(unit)
    return unit


def install_grace_rehearsal_unit(
    connector: str, *, confirm: bool = False, method: str = "systemd", service_dir: str = SERVICE_DIR,
    script_dir: str = GRACE_SCRIPT_DIR, state_dir: str = GRACE_STATE_DIR,
    rehearsal_marker_dir: str = REHEARSAL_MARKER_DIR,
) -> InstallResult:
    from . import require_root

    if confirm is not True:
        raise ValueError("Write Safety: confirm=True is required to install rehearsal unit.")
    validate_connector(connector)
    if method not in ("firmware", "systemd", "udev"):
        raise ValueError(f"unknown persist method: {method}")
    require_root("install_grace_rehearsal_unit")
    roots = Paths(state=state_dir, services=service_dir, scripts=script_dir, rehearsal=rehearsal_marker_dir)
    with connector_lock(connector, roots):
        previous = read_installation(connector, state_dir)
        if previous:
            raise ValueError("Remove the existing installation before a rehearsal")
        reject_conflicts(connector, roots, None)
        python = boot_python()
        record = Installation(
            connector, method, roots, "", "", grace=True, rehearsal=True, boot=boot_id(), activation="rehearsal",
        )
        unit = roots.grace_files(connector)[-1]
        tx = Transaction(roots, connector, record.files, method)
        tx.require_unused()
        with tx.protect([unit]):
            arm(record, tx, python)
            record.publish(tx)
    return InstallResult(
        success=True, path=unit, action=f"install_grace_rehearsal_unit:{connector}",
        installation_id=record.installation_id, method=method, activation="rehearsal",
    )


def _verify_marker(record: Installation) -> str | None:
    """Check the installation and return its trial boot, absent until the first reboot."""
    marker, installed, trial, _ = record.roots.grace_files(record.connector)
    try:
        valid = (
            record.grace and regular_file(marker) is not None and regular_file(installed) is not None
            and marker.read_bytes() == _marker(record) and installed.read_text(encoding="ascii").strip() == record.boot
        )
        if not valid:
            raise ConfirmGateError("Grace metadata is inconsistent. Refusing to infer a recovery target.")
        if regular_file(trial) is None:
            return None
        trial_boot = trial.read_text(encoding="ascii", errors="replace").strip()
    except (OSError, UnicodeError) as exc:
        raise ConfirmGateError("Grace metadata is missing or unreadable. Recovery state retained.") from exc
    if not valid_boot_id(trial_boot) or trial_boot == record.boot:
        raise ConfirmGateError(f"Invalid trial boot evidence for {record.connector}. Recovery state retained.")
    return trial_boot


def require_trial(record: Installation) -> None:
    trial_boot = _verify_marker(record)
    recovery = record.roots.grace_files(record.connector)[-1]
    if trial_boot != boot_id():
        raise ConfirmGateError("Confirmation requires the recorded trial boot, after the installation boot")
    if not service_enabled(recovery.name, strict=True):
        raise ConfirmGateError("Trial recovery is not enabled")
    _require_writer_enabled(record)
    # The manager queries can block while trial evidence or ownership changes.
    if _verify_marker(record) != trial_boot or read_installation(record.connector, record.roots.state) != record:
        raise ConfirmGateError("The trial boot or installation changed during the service checks")


def _require_writer_enabled(record: Installation) -> None:
    if not record.rehearsal and record.method == "systemd" and not service_enabled(record.primary[1].name, strict=True):
        raise ConfirmGateError("The installed systemd override is no longer enabled")


def retire(record: Installation, tx: Transaction) -> None:
    files = record.roots.grace_files(record.connector)
    unit = files[-1]
    tx.disable(unit)
    for path in files:
        tx.consume(path)
    command("systemctl", "daemon-reload")


def _write_rehearsal_log(rehearsal_marker_dir: str, connector: str, method: str, outcome: str) -> None:
    directory = Path(rehearsal_marker_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
    body = f"connector={connector} method={method} outcome=would-{outcome} ts={stamp}\n"
    atomic_write(directory / f"rehearsal-{outcome}-{connector}-{stamp}.log", body.encode(), exclusive=True)


def _finish_rehearsal(record: Installation, *, keep: bool, reviewed: RemovalReview | None = None) -> None:
    roots = record.roots
    unit = roots.grace_files(record.connector)[-1]
    tx = Transaction(roots, record.connector, record.files, record.method)
    record.check_files(missing_ok=True)
    if keep:
        require_trial(record)
    with tx.protect([unit], reviewed=reviewed):
        tx.check_owner()
        retire(record, tx)
        tx.consume(record.record)
        _write_rehearsal_log(roots.rehearsal, record.connector, record.method, "committed" if keep else "reverted")


def _verify_firmware_confirmation(record: Installation, *, require_mapping: bool) -> None:
    from . import firmware_kernel_support
    from ._kernel import running_kernel_support
    from .firmware import FirmwareTarget, check_firmware_selector

    # The original adapters must still own the selected boot entries and images.
    # Confirmation holds the image lock and has already opened its own journal.
    try:
        target = FirmwareTarget._select(record, None, None)
        target.verify(present=True)
        selected = firmware_kernel_support(target.image)
        running = running_kernel_support()
        # Discovery and image inspection can block. Recheck the display last.
        check_firmware_selector(record.connector)
        record.verify_active(require_firmware_mapping=require_mapping)
        for support in (selected, running):
            if support.supported is not True:
                raise ConfirmGateError(support.issue)
    except ConfirmGateError:
        raise
    except (OSError, ValueError, PersistError) as exc:
        raise ConfirmGateError(f"Cannot confirm firmware selection on {record.connector}: {exc}") from exc


def confirm_grace(
    connector: str, *, confirm: bool = False, state_dir: str = GRACE_STATE_DIR,
    expected_installation_id: str | None = None,
) -> bool:
    from . import require_root
    from ._manage import _firmware_lock, _retain_removal
    from ._state import _check_running_mapping
    from .firmware import _check_firmware_journals

    if confirm is not True:
        raise ValueError("Write Safety: confirm=True is required to confirm grace.")
    validate_connector(connector)
    require_root("confirm_grace")
    with connector_lock(connector, Paths(state=state_dir)), ExitStack() as locks:
        record = read_installation(connector, state_dir)
        if not record:
            if expected_installation_id is not None:
                raise ConfirmGateError("The expected installation is no longer present")
            return False
        record.check_id(expected_installation_id)
        if not record.grace:
            return False
        if record.rehearsal:
            _finish_rehearsal(record, keep=True)
            return True
        if record.method == "firmware":
            locks.enter_context(_firmware_lock(record.roots))
            _check_firmware_journals(record.roots.state)
        # Capture the trial before the first manager query. Keep both generations
        # available until the final writer and display checks have passed.
        tx = Transaction(record.roots, connector, record.files, record.method)
        require_trial(record)
        _retain_removal(tx, record, recovery=True)
        record.verify_active()
        require_mapping = False
        if record.method == "firmware":
            from .status import get_persistence_status

            status = get_persistence_status(connector, state_dir=record.roots.state)
            if not status["apply_verified"] or not status["firmware_install_effective"]:
                raise ConfirmGateError("The running kernel and next boot must both verify this firmware override")
            require_mapping = status["firmware_runtime_mapping"] is True

        def verify_confirmation() -> None:
            # Service queries and display reads can both block while the trial is being confirmed.
            if record.method == "firmware":
                _verify_firmware_confirmation(record, require_mapping=require_mapping)
            else:
                _require_writer_enabled(record)
                record.verify_active()
            # Either service can change during the display read without changing its unit file.
            tx.check_activation()
            _require_writer_enabled(record)
            record.check_live_writer()
            if record.method == "firmware":
                _check_running_mapping(connector, required=require_mapping)

        unit = record.roots.grace_files(connector)[-1]
        with tx.protect([unit], verify_display=verify_confirmation):
            tx.check_owner()
            retire(record, tx)
            record.grace = False
            record.activation = "confirmed"
            record.publish(tx)
        return True


def run_grace_revert(
    connector: str, *, rehearse: bool = False, state_dir: str = GRACE_STATE_DIR,
    service_dir: str | None = None, rehearsal_marker_dir: str | None = None,
    firmware_dir: str | None = None, edid_dir: str | None = None, rules_dir: str | None = None,
    installation_id: str | None = None,
) -> str:
    """Bind the action to its generation. A failed action keeps all retry evidence."""
    from . import require_root
    from ._manage import remove_record

    validate_connector(connector)
    require_root("run_grace_revert")
    roots = Paths(state=state_dir)
    if regular_file(roots.record(connector)) is None:
        if any(regular_file(p) is not None for p in roots.grace_files(connector)[:3]):
            raise PersistError("Grace installation metadata is missing. No action was taken.")
        return "not-installed"
    with connector_lock(connector, roots):
        record = read_installation(connector, state_dir)
        if not record or not record.grace:
            return "not-installed"
        if not installation_id:
            raise ConfirmGateError("Grace recovery requires the bound installation ID")
        record.check_id(installation_id)
        if rehearse != record.rehearsal:
            raise ConfirmGateError("Rehearsal mode does not match the installation")
        for supplied, stored in (
            (service_dir, record.roots.services), (rehearsal_marker_dir, record.roots.rehearsal),
            (firmware_dir, record.roots.firmware), (edid_dir, record.roots.overrides),
            (rules_dir, record.roots.rules),
        ):
            if supplied is not None and os.path.abspath(supplied) != stored:
                raise ConfirmGateError("Recovery directory differs from the installation")
        test_boot = _verify_marker(record)
        current = boot_id()
        if current == record.boot:
            return "skip-install-boot"
        if test_boot is None:
            trial = roots.grace_files(connector)[2]
            atomic_write(trial, (current + "\n").encode(), mode=0o644, exclusive=True)
            return "record-test-boot"
        if current == test_boot:
            return "skip-test-boot"
        if rehearse:
            _finish_rehearsal(record, keep=False)
            return "reverted-rehearse"
        remove_record(record, recovery_boot=test_boot)
        return "reverted"


def remove_grace_unit(
    connector: str, *, service_dir: str = SERVICE_DIR, script_dir: str = GRACE_SCRIPT_DIR,
    state_dir: str = GRACE_STATE_DIR,
) -> bool:
    """Only standalone rehearsals may be disarmed independently from their owner."""
    from . import require_root

    validate_connector(connector)
    require_root("remove_grace_unit")
    roots = Paths(state=state_dir, services=service_dir, scripts=script_dir)
    with connector_lock(connector, roots):
        record = read_installation(connector, state_dir)
        if not record or not record.grace:
            return False
        if not record.rehearsal:
            raise ConfirmGateError("Confirm the trial or remove the owned override instead of disarming recovery")
        _finish_rehearsal(record, keep=False)
        return True
