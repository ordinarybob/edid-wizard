"""Frozen protocol and policy contracts for narrow Polkit (pkexec) privilege elevation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, TypedDict

PolkitScope = Literal["live", "persist"]

ACTION_LIVE = "io.github.ordinarybob.edid-wizard.live"
ACTION_PERSIST = "io.github.ordinarybob.edid-wizard.persist"
POLICY_FILENAME = "io.github.ordinarybob.edid-wizard.policy"
DEFAULT_POLICY_DIR = "/usr/share/polkit-1/actions"
LIVE_HELPER_NAME = "edid-wizard-live-helper"
PERSIST_HELPER_NAME = "edid-wizard-persist-helper"

LIVE_OPERATIONS: frozenset[str] = frozenset({
    "write_trial",
    "write_group_trial",
    "restore_override",
    "bypass_override",
    "review_recovery",
    "preflight_persist",
    "preflight_group",
    "signal_read",
    "persist_status",
    "list_installations",
    "installation_original",
    "override_status",
    "validate_delivery",
    "preflight_removal",
    "preflight_reset_all",
})
PERSIST_OPERATIONS: frozenset[str] = frozenset({
    "persist",
    "persist_group",
    "unpersist",
    "unpersist_group",
    "confirm",
    "retry_service_reload",
    "reset_all",
})

MAX_HELPER_REQUEST_BYTES = 2 * 1024 * 1024
PKEXEC_CANCELLED_EXIT_CODES: frozenset[int] = frozenset({126})


class PolkitRequest(TypedDict, total=False):
    """JSON payload sent over stdin to a scoped root-owned Polkit helper."""

    op: str
    payload: dict[str, Any]


class PolkitResponse(TypedDict, total=False):
    """JSON payload returned over stdout from a scoped root-owned Polkit helper."""

    ok: bool
    event: str
    status_code: int
    code: str
    error: str
    data: dict[str, Any]


@dataclass(frozen=True)
class PolkitStatus:
    """Discovery result for whether Polkit elevation is ready on this host."""

    available: bool
    reason: str
    pkexec_path: str | None = None
    policy_path: str | None = None
    policy_installed: bool = False
    live_helper_path: str | None = None
    persist_helper_path: str | None = None
    helpers_trusted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "reason": self.reason,
            "pkexec_path": self.pkexec_path,
            "policy_path": self.policy_path,
            "policy_installed": self.policy_installed,
            "live_helper_path": self.live_helper_path,
            "persist_helper_path": self.persist_helper_path,
            "helpers_trusted": self.helpers_trusted,
        }


@dataclass(frozen=True)
class PolkitInstallResult:
    """Result of installing or removing Polkit policy and helper wrappers."""

    action: Literal["install", "uninstall"]
    dry_run: bool
    policy_path: str
    live_helper_path: str
    persist_helper_path: str
    python_path: str | None
    changed: bool
    paths: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "dry_run": self.dry_run,
            "policy_path": self.policy_path,
            "live_helper_path": self.live_helper_path,
            "persist_helper_path": self.persist_helper_path,
            "python_path": self.python_path,
            "changed": self.changed,
            "paths": list(self.paths),
        }


class PolkitCancelledError(PermissionError):
    """Raised when the desktop user dismisses or fails the Polkit authentication prompt."""


class PolkitHelperError(RuntimeError):
    """Raised when a scoped Polkit helper reports a structured application or protocol error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 500,
        code: str = "polkit_helper_error",
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.payload = payload or {}
