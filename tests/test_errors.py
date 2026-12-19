"""Tests for the persistence error hierarchy (W9a)."""

from __future__ import annotations

import pytest

from edid_wizard._errors import (
    BootloaderInvocationError,
    ConfirmGateError,
    InitramfsRegenerateError,
    LockdownActiveError,
    NoSupportedBootloaderError,
    NoSupportedInitramfsError,
    PersistError,
)


class TestHierarchy:
    def test_all_persist_errors_inherit_from_persisterror(self) -> None:
        for cls in (
            BootloaderInvocationError,
            NoSupportedBootloaderError,
            InitramfsRegenerateError,
            NoSupportedInitramfsError,
            LockdownActiveError,
            ConfirmGateError,
        ):
            assert issubclass(cls, PersistError), cls.__name__

    def test_persisterror_is_exception(self) -> None:
        assert issubclass(PersistError, Exception)

    def test_lockdown_active_error_subclasses_valueerror(self) -> None:
        # Backward-compat with today's install_*_override callers that
        # catch ValueError on lockdown.
        assert issubclass(LockdownActiveError, ValueError)

    def test_lockdown_active_error_caught_as_valueerror(self) -> None:
        with pytest.raises(ValueError):
            raise LockdownActiveError("lockdown blocks debugfs")

    def test_lockdown_active_error_caught_as_persisterror(self) -> None:
        with pytest.raises(PersistError):
            raise LockdownActiveError("lockdown blocks debugfs")

    def test_confirm_gate_error_subclasses_valueerror(self) -> None:
        # R-S22 B3-M1: diamond inheritance matches LockdownActiveError
        # so confirm_oneshot's existing ValueError-catching callers
        # keep working.
        assert issubclass(ConfirmGateError, ValueError)

    def test_confirm_gate_error_caught_as_valueerror(self) -> None:
        with pytest.raises(ValueError):
            raise ConfirmGateError("confirm refused")

    def test_confirm_gate_error_caught_as_persisterror(self) -> None:
        with pytest.raises(PersistError):
            raise ConfirmGateError("confirm refused")


class TestInstantiation:
    @pytest.mark.parametrize(
        "cls",
        [
            BootloaderInvocationError,
            NoSupportedBootloaderError,
            InitramfsRegenerateError,
            NoSupportedInitramfsError,
            LockdownActiveError,
            ConfirmGateError,
        ],
    )
    def test_each_error_carries_message(self, cls: type[Exception]) -> None:
        err = cls("boom")
        assert "boom" in str(err)
