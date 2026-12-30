"""Persistence error hierarchy.

W9a foundation: shared error types for cross-distro bootloader +
initramfs backend operations and the capability cascade in
`auto_select_method`. Defined in their own module so they can be
imported by `_bootloader_backends`, `_initramfs_backends`, and
`persist` without circular imports.

`LockdownActiveError` subclasses `ValueError` to preserve the
existing contract of install paths that today raise `ValueError`
when lockdown blocks debugfs writes — callers that catch
`ValueError` continue to work without modification.
"""

from __future__ import annotations

from ._validation_contract import ValidationIssue, ValidationReport


class ValidationError(ValueError):
    """Structured validation failure that remains backwards-compatible with ValueError callers."""

    def __init__(
        self,
        message: str,
        *,
        report: ValidationReport | None = None,
        issues: tuple[ValidationIssue, ...] = (),
    ) -> None:
        super().__init__(message)
        self.report = report
        self.issues = issues or (report.issues if report is not None else ())


class PersistError(Exception):
    """Base for all persistence-subsystem errors."""


class PersistenceRollbackError(PersistError):
    """A persistence failure left state that could not be fully restored."""

    rollback_failed = True


class BootloaderInvocationError(PersistError):
    """A BootloaderBackend's subprocess invocation failed."""


class NoSupportedBootloaderError(PersistError):
    """auto_select_method found no BootloaderBackend that probes True.

    The error message lists the kernel arg the user must add manually
    and the tool-not-found details from each probe attempt.
    """


class InitramfsRegenerateError(PersistError):
    """An InitramfsBackend's regenerate or register call failed."""


class NoSupportedInitramfsError(PersistError):
    """auto_select_method found no InitramfsBackend that probes True.

    The error message lists the regen + firmware-include commands the
    user must run manually.
    """


class LockdownActiveError(ValueError, PersistError):
    """Lockdown blocks the install path that was selected.

    Subclasses ValueError so callers that catch ValueError (today's
    install_udev_override / install_systemd_override raise ValueError
    on lockdown) keep working without modification.
    """


class ConfirmGateError(ValueError, PersistError):
    """Raised by `confirm_oneshot` on any of its refusal conditions.

    Subclasses ValueError (diamond inheritance matching
    LockdownActiveError) so callers that catch ValueError around
    confirm_oneshot — including all the W9b refusal tests written
    before this class was wired up — keep working without
    modification.

    Surfaces at the six refusal sites in `persist.confirm_oneshot`:
    missing install_bootid marker, missing last_apply_bootid marker,
    FileNotFoundError during last_apply_bootid read (TOCTOU between
    exists() probe and read — typically a concurrent unpersist),
    OSError or UnicodeDecodeError during last_apply_bootid read,
    unreadable current boot_id, and the last_apply != current_bootid
    boot-mismatch gate.
    """


def format_empty_edid_error(
    connector: str,
    *,
    connected: bool | None = None,
    driver: str | None = None,
) -> str:
    """Return a plain-English, actionable message when DRM reports zero EDID bytes."""
    if connected is False:
        return (
            f"No display is currently detected on {connector}, so Linux returned no EDID data. "
            "Check the cable and power on the monitor or TV, then click Identify displays "
            "(or run `edid-wizard read-all` in a terminal). "
            "If you previously saved a backup, open it with Open file."
        )
    driver_note = f" (driver: {driver})" if driver else ""
    if connected is True:
        return (
            f"Linux reports {connector} as connected{driver_note}, but its EDID data is empty. "
            "This usually happens when the display is asleep, an AVR/KVM/dock is not passing EDID, "
            "or a driver failed to probe the screen. Wake the display or replug the cable and try again. "
            "To inspect saved overrides or capture raw bytes, run "
            f"`sudo edid-wizard override-status {connector}` or "
            f"`edid-wizard read {connector} --raw` (or open a backup file with Open file)."
        )
    return (
        f"Linux did not return any EDID data for {connector}{driver_note}. "
        "The port may be disconnected, asleep, or blocked by an adapter/AVR. "
        "Check the cable and power, refresh displays, or run "
        f"`sudo edid-wizard override-status {connector}` / `edid-wizard read {connector} --raw` "
        "to diagnose the port. You can also open a previously saved EDID backup with Open file."
    )
