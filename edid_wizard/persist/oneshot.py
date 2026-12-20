"""Bind one-shot application and confirmation to the installed bytes and boot."""

from __future__ import annotations

from .._errors import ConfirmGateError
from .._naming import validate_connector
from ._io import Transaction, connector_lock, encode_json, regular_file
from ._paths import GRACE_STATE_DIR, Paths
from ._state import Installation, boot_id, read_installation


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
    """Require both the owner's confirmation and its exact marker before repeated writes."""
    pending, _, _, permanent, claim = record.roots.trial_files(record.connector)
    present = regular_file(permanent) is not None
    if present != (record.activation == "confirmed") or (
        present and (
            regular_file(pending) is not None or regular_file(claim) is not None
            or permanent.read_bytes() != witness(record, record.boot)
        )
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
        if not record or not record.oneshot:
            raise ConfirmGateError(f"no grace install pending for {connector} (missing installation record)")
        record.check_id(expected_installation_id)
        record.check_files()
        pending, installed, applied, permanent, claim = record.roots.trial_files(connector)
        if confirmed_oneshot(record):
            record.verify_active()
            return True
        current = boot_id()
        if current != record.boot:
            raise ConfirmGateError("Last apply was on a different boot. Refusing confirmation.")
        if regular_file(pending) is not None or regular_file(claim) is not None:
            raise ConfirmGateError("No complete apply observed. A one-shot claim is still pending.")
        try:
            if not witnessed(record, current):
                raise ConfirmGateError("Application evidence belongs to different bytes, installation or boot")
        except OSError as exc:
            raise ConfirmGateError(f"No apply observed for {connector}: {exc}") from exc
        record.verify_active()
        with Transaction(record.roots, connector, [permanent, record.record], "udev").protect() as tx:
            tx.publish(permanent, witness(record, current))
            record.activation = "confirmed"
            record.publish(tx)
            record.verify_active()
        return True


def is_oneshot_install_pending(connector: str, *, state_dir: str = GRACE_STATE_DIR) -> bool:
    """Also recognize legacy markers so an incomplete one-shot never routes to grace."""
    validate_connector(connector)
    paths = Paths(state=state_dir).trial_files(connector)
    return any(regular_file(path) is not None for path in paths)
