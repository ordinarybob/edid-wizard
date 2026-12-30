"""Bind one-shot application and confirmation to the installed bytes and boot."""

from __future__ import annotations

from .._errors import ConfirmGateError, PersistError
from .._logging import get_logger
from .._naming import validate_connector
from ._io import Transaction, connector_lock, encode_json, regular_file
from ._paths import GRACE_STATE_DIR, Paths
from ._state import Installation, boot_id, read_installation
from ._trial_witness import record_live_trial_witness
from .udev import render_rule

logger = get_logger(__name__)


def witness(record: Installation, current_boot: str) -> bytes:
    return encode_json({
        "connector": record.connector, "installation_id": record.installation_id,
        "sha256": record.sha256, "boot_id": current_boot,
    })


def witnessed(record: Installation, current_boot: str) -> bool:
    pending, installed, applied, _, claim = record.roots.trial_files(record.connector)
    expected = witness(record, current_boot)
    return (
        current_boot == record.boot
        and regular_file(pending) is None and regular_file(claim) is None
        and all(regular_file(p) is not None and p.read_bytes() == expected for p in (installed, applied))
    )


def confirmed_oneshot(record: Installation) -> bool:
    """A kept trial retains the original installation and apply evidence across boots."""
    permanent = record.roots.trial_files(record.connector)[3]
    present = regular_file(permanent) is not None
    if present != (record.activation == "confirmed") or (
        present and (not witnessed(record, record.boot) or permanent.read_bytes() != witness(record, record.boot))
    ):
        raise ConfirmGateError("Permanent one-shot marker does not match the confirmed installation")
    return present


def confirm_oneshot(
    connector: str, *, confirm: bool = False, state_dir: str = GRACE_STATE_DIR,
    expected_installation_id: str | None = None,
) -> bool:
    from . import require_root

    if confirm is not True:
        raise ValueError("Write Safety: confirm=True is required to confirm oneshot.")
    validate_connector(connector)
    require_root("confirm_oneshot")
    with connector_lock(connector, Paths(state=state_dir)):
        record = read_installation(connector, state_dir)
        if not record:
            raise ConfirmGateError(
                f"No one-shot udev trial installation found for {connector}. "
                f"Run sudo edid-wizard persist-status {connector} to inspect saved state."
            )
        if record.method != "udev":
            raise ConfirmGateError(
                f"Cannot confirm {connector} as a one-shot udev trial because its installed method is "
                f"{record.method}. Run sudo edid-wizard persist-status {connector} to inspect saved state."
            )
        record.check_id(expected_installation_id)
        if not record.oneshot:
            if not record.grace and record.activation == "confirmed":
                record.verify_active()
                record.check_writer()
                return True
            raise ConfirmGateError(
                f"No pending one-shot udev trial found for {connector}. "
                f"Run sudo edid-wizard persist-status {connector} to inspect saved state."
            )
        old_rule = record.primary[1]
        new_rule = record.roots.primary(connector, "udev", oneshot=False)[1]
        trial_files = record.roots.trial_files(connector)
        pending, _, _, permanent, claim = trial_files
        tx_files = list(dict.fromkeys([*record.files, new_rule]))
        # Include both absent claims, the legacy 91- rule, the new 90- rule, and
        # the original witnesses in one atomic transaction. Reading DRM may block.
        tx = Transaction(record.roots, connector, tx_files, "udev")
        tx.retain_backup(connector, record.installation_id)
        if read_installation(connector, state_dir) != record:
            raise ConfirmGateError(
                f"The one-shot udev trial changed before confirmation on {connector}. "
                f"Refresh sudo edid-wizard persist-status {connector}."
            )
        if confirmed_oneshot(record):
            record.verify_active()
            tx.check_owner()
            record.check_writer()
            return True
        current = boot_id()
        if current != record.boot:
            raise ConfirmGateError(
                f"Last one-shot apply on {connector} was on a different boot. Refusing confirmation; "
                f"remove it with sudo edid-wizard unpersist {connector} --dry-run and start a new trial."
            )
        if regular_file(claim) is not None:
            raise ConfirmGateError(
                f"An interrupted one-shot udev claim remains on {connector}. Refusing confirmation; "
                f"inspect sudo edid-wizard persist-status {connector} and remove it with "
                f"sudo edid-wizard unpersist {connector} --dry-run."
            )
        if regular_file(pending) is not None:
            raise ConfirmGateError(
                f"One-shot udev trial on {connector} has not finished applying yet (pending marker present). "
                f"Wait or inspect sudo edid-wizard persist-status {connector}, or remove it with "
                f"sudo edid-wizard unpersist {connector} --dry-run."
            )
        try:
            if record.activation != "applied" or not witnessed(record, current):
                raise ConfirmGateError(
                    f"One-shot application evidence on {connector} belongs to different bytes, "
                    "installation, or boot. Remove it with "
                    f"sudo edid-wizard unpersist {connector} --dry-run before retrying."
                )
        except OSError as exc:
            raise ConfirmGateError(
                f"No complete one-shot apply observed for {connector}: {exc}. "
                f"Run sudo edid-wizard unpersist {connector} --dry-run to clean up."
            ) from exc
        record.verify_active()
        tx.check_owner()
        permanent_rule = render_rule(
            connector,
            oneshot=False,
            systemd=record.systemd_udev,
            apply_script_dir=record.roots.scripts,
        ).encode()
        backup_digest = record.artifacts.get(str(record.backup))
        baseline_original = record.baseline()
        record_candidate_bytes = record.primary[0].read_bytes()
        with tx.protect():
            # Atomically promote 91- one-shot trial to a regular 90- permanent udev rule
            # and retire all one-shot trial markers.
            tx.publish(new_rule, permanent_rule)
            tx.consume(old_rule)
            for marker in trial_files:
                tx.consume(marker)
            tx.reload_rules()
            record.oneshot = False
            record.activation = "confirmed"
            record.boot = ""
            record.artifacts = {}
            record.publish(tx, backup_digest=backup_digest)
            if regular_file(old_rule) is not None or any(regular_file(m) is not None for m in trial_files):
                raise PersistError(
                    f"Promotion left a one-shot rule or trial marker behind for {connector}. "
                    "Restoring the prior trial state."
                )
            record.verify_active()
        if not record_live_trial_witness(
            record.connector,
            baseline_original,
            record_candidate_bytes,
            state_dir=record.roots.state,
            current_boot=current,
        ):
            logger.warning(
                "Confirmed udev installation on %s, but live-trial proof could not be recorded.",
                record.connector,
            )
        return True


def is_oneshot_install_pending(connector: str, *, state_dir: str = GRACE_STATE_DIR) -> bool:
    """Also recognize legacy markers so an incomplete one-shot never routes to grace."""
    validate_connector(connector)
    record = read_installation(connector, state_dir)
    if record is not None and record.oneshot and record.activation == "confirmed":
        return False
    paths = Paths(state=state_dir).trial_files(connector)
    return any(regular_file(path) is not None for path in paths)
