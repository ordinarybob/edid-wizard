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
