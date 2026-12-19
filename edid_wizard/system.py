"""Linux DRM reads and recoverable, verified debugfs overrides.

The DRM property and the debugfs override are independent. Kernel behavior:
https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_debugfs.c.html#548
https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#2240
https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_sysfs.c.html#188
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import select
import stat
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from ._atomic import atomic_write
from ._invariants import validate_complete_edid
from ._logging import get_logger
from ._naming import extract_card_number, extract_connector_suffix, validate_connector
from .backup import _MAX_EDID, _read_file, create_backup, restore_backup
from .validation import validate_candidate

__all__ = [
    "DisplayEdit",
    "OverrideRollbackError",
    "OverrideSnapshot",
    "OverrideStatus",
    "await_confirmation",
    "connector_connected",
    "direct_trial",
    "list_drm_connectors",
    "load_override_snapshot",
    "override_status",
    "read_all_edids",
    "read_edid_from_drm",
    "require_root",
    "reset_override",
    "restore_override",
    "validate_confirmation",
    "validate_connector_candidate",
    "validate_driver_capacity",
    "write_edid_to_connectors",
    "write_edid_to_drm",
    "write_group_trial",
    "write_trial",
]

_DRM = "/sys/class/drm/"
_DEBUG = "/sys/kernel/debug/dri/"
# NVKMS_KAPI_EDID_BUFFER_SIZE and DC_MAX_EDID_BUFFER_SIZE both limit
# the modeset copy. DRM can expose the property before either driver
# checks its buffer. See standards/linux for the driver sources.
_DRIVER_MAX_EDID = 2048
_REPROBE_TIMEOUT = 1.0
_DEFAULT_BACKUP_DIR = "/var/lib/edid-wizard/backups"
logger = get_logger(__name__)


class OverrideRollbackError(OSError):
    """The prior override could not be verified after a failed operation."""

    rollback_failed = True
    snapshots: tuple[OverrideSnapshot, ...] = ()


@dataclass(frozen=True)
class DisplayEdit:
    """One connector, the bytes reviewed for it and its requested replacement."""

    connector: str
    original: bytes | None
    candidate: bytes


@dataclass(frozen=True)
class OverrideSnapshot:
    connector: str
    original: bytes
    previous: bytes | None
    backup_path: Path
    applied: bytes
    endpoint: tuple[int, int] = (0, 0)
    activate: bool = False
    baseline: bytes | None = None


@dataclass(frozen=True)
class OverrideStatus:
    connected: bool
    original: bytes
    override: bytes | None
    activation_issue: str | None = None

    @property
    def active(self) -> bool:
        """A matching DRM property does not guarantee a visible display mode."""
        return (
            self.connected and self.override is not None and self.original == self.override
            and self.activation_issue is None
        )


def require_root(operation: str) -> None:
    """Fail before writing any files or devices when effective UID is not zero."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise PermissionError(f"{operation} requires root privileges. Re-run with sudo.")


def _require_confirm(confirm: bool) -> None:
    if confirm is not True:
        raise ValueError("Write Safety: confirm=True is required to write to hardware.")


def _is_valid_connector(name: str) -> bool:
    """Return True if name is a valid DRM connector name (non-raising)."""
    try:
        validate_connector(name)
    except ValueError:
        return False
    return True


def list_drm_connectors(*, drm_base: str = _DRM) -> list[str]:
    """
    Scan drm_base for connector directories and return a sorted list of names.

    Returns [] if the directory doesn't exist or is empty.
    """
    base = Path(drm_base)
    if not base.is_dir():
        return []
    entries = sorted(entry.name for entry in base.iterdir() if entry.is_dir() and _is_valid_connector(entry.name))
    return entries


class _EmptyEdid(ValueError):
    """The DRM EDID property exists but currently has no blob."""


def read_edid_from_drm(
    connector: str,
    *,
    drm_base: str = _DRM,
    raw: bool = False,
) -> bytes:
    """
    Read EDID from /sys/class/drm/{connector}/edid.

    DRM may keep the last EDID after unplugging. Only a diagnostic raw
    capture may return bytes without a confirmed connection.

    Raises:
        ValueError: For an invalid connector, a disconnected display, or an
                    empty or misaligned EDID.
        FileNotFoundError: If a required connector file doesn't exist.
    """
    validate_connector(connector)
    # Sysfs connector directories are links to /sys/devices/.
    edid_path = Path(drm_base) / connector / "edid"
    try:
        data = _read_file(edid_path, _MAX_EDID)
    except FileNotFoundError:
        if not edid_path.parent.is_dir():
            raise FileNotFoundError(f"Connector directory not found: {connector}") from None
        raise FileNotFoundError(f"EDID file not found for connector: {connector}") from None

    if len(data) == 0:
        raise _EmptyEdid(f"EDID file is empty for connector: {connector}")

    if len(data) % 128 != 0:
        raise ValueError(f"EDID data for {connector} is {len(data)} bytes, not a multiple of 128 bytes.")

    if not raw and not connector_connected(connector, drm_base=drm_base):
        raise ValueError(f"Connector {connector} is not connected. Read the display again.")
    return data


def validate_driver_capacity(connector: str, data: bytes, *, drm_base: str = _DRM) -> None:
    """Check an override against the bound driver, independently of its EDID format."""
    card = extract_card_number(connector)
    if len(data) <= _DRIVER_MAX_EDID:
        return
    # Check this card's bound driver. For example, nouveau also serves NVIDIA devices.
    link = Path(drm_base) / f"card{card}" / "device" / "driver"
    try:
        driver = link.readlink().name
    except FileNotFoundError as exc:
        raise ValueError(f"Cannot identify the driver for {connector} to check a {len(data)}-byte override") from exc
    if driver in {"nvidia", "nvidia-drm", "nvidia_drm", "amdgpu"}:
        interface = "AMD Display Core" if driver == "amdgpu" else "NVIDIA NVKMS"
        raise ValueError(
            f"EDID Wizard limits {interface} overrides on {connector} to {_DRIVER_MAX_EDID} bytes "
            f"(16 EDID blocks). This override has {len(data)} bytes. Keep it as an offline file."
        )


def validate_connector_candidate(
    connector: str, original: bytes, candidate: bytes, *, drm_base: str = _DRM,
) -> None:
    """Check device-specific transport and display capabilities before delivery."""
    validate_driver_capacity(connector, candidate, drm_base=drm_base)
    validate_candidate(original, candidate)


def read_all_edids(
    *,
    drm_base: str = _DRM,
) -> dict[str, bytes]:
    """
    Read EDIDs from all connected DRM connectors.

    Skips connectors that have no EDID file or invalid EDID data
    (logs a warning for each). Returns a dict mapping connector name
    to raw EDID bytes.
    """
    connectors = list_drm_connectors(drm_base=drm_base)
    result: dict[str, bytes] = {}
    for connector in connectors:
        try:
            data = read_edid_from_drm(connector, drm_base=drm_base)
            validate_complete_edid(data)
            result[connector] = data
        except (OSError, ValueError) as e:
            logger.warning("Skipping connector %s: %s", connector, e)
    return result


def _override_path(connector: str, debug_base: str) -> Path:
    validate_connector(connector)
    root = Path(debug_base).resolve(strict=True)
    # Numeric DRM minors can be symlinks to a device within the same DRI tree.
    card = (root / extract_card_number(connector)).resolve(strict=True)
    directory = card / extract_connector_suffix(connector)
    if not card.is_relative_to(root) or directory.is_symlink():
        raise ValueError(f"Unexpected debugfs path for {connector}")
    return directory / "edid_override"


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _node(path: Path, kind: str = "debugfs override") -> tuple[int, int]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Expected an existing {kind} file at {path}")
    return _identity(info)


def _read_override(path: Path, identity: tuple[int, int]) -> bytes | None:
    # Reopen to read a fresh seq_file. An empty result means no override.
    if _node(path) != identity:
        raise ValueError(f"The override endpoint changed at {path}")
    data = _read_file(path, _MAX_EDID)
    if _node(path) != identity:
        raise ValueError(f"The override endpoint changed at {path}")
    return data or None


def connector_connected(connector: str, *, drm_base: str = _DRM) -> bool:
    """Read the current connector status independently of any cached EDID."""
    validate_connector(connector)
    return _read_file(Path(drm_base) / connector / "status", 64).strip() == b"connected"


def _property(connector: str, drm_base: str) -> bytes:
    if not connector_connected(connector, drm_base=drm_base):
        raise ValueError(f"Connector {connector} is not connected")
    return read_edid_from_drm(connector, drm_base=drm_base)


def override_status(
    connector: str,
    *,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    allow_empty: bool = False,
) -> OverrideStatus:
    """Only read-only diagnostics may report an empty EDID on a connected port."""
    if type(allow_empty) is not bool:
        raise ValueError("allow_empty must be boolean")

    def display() -> tuple[bool, bytes]:
        try:
            if not connector_connected(connector, drm_base=drm_base):
                return False, b""
            try:
                return True, read_edid_from_drm(connector, drm_base=drm_base)
            except _EmptyEdid:
                if not allow_empty:
                    raise
                if not connector_connected(connector, drm_base=drm_base):
                    raise ValueError(f"Display connection changed while reading {connector}") from None
                return True, b""
        except (FileNotFoundError, PermissionError) as exc:
            # Firmware can work without debugfs. Losing sysfs is a different failure.
            raise ValueError(f"Display connection changed while reading {connector}") from exc

    path = _override_path(connector, debug_base)
    identity = _node(path)
    connected, original = display()
    try:
        override = _read_override(path, identity)
        # Hotplug can replace the EDID without a visible disconnected interval.
        if (connected, original) != display():
            raise ValueError(f"Display connection changed while reading {connector}")
        if allow_empty and connected and not original:
            if _read_override(path, identity) != override:
                raise ValueError(f"Override changed while reading {connector}")
            return OverrideStatus(
                True, b"", override,
                f"Linux reports an empty EDID on {connector}. "
                "Check the connector and read the display again before making changes.",
            )
    except FileNotFoundError as exc:
        raise ValueError(f"The override endpoint changed at {path}") from exc
    if override is not None:
        try:
            validate_driver_capacity(connector, override, drm_base=drm_base)
            if connected:
                validate_candidate(original, override)
        except (OSError, ValueError) as exc:
            # Keep both readbacks available when existing state cannot be used.
            return OverrideStatus(connected, original, override, str(exc))
    return OverrideStatus(connected, original, override)


def _metadata(snapshot: OverrideSnapshot) -> bytes:
    record = {
        "version": 1,
        "file": snapshot.backup_path.name,
        "connector": snapshot.connector,
        "original_sha256": hashlib.sha256(snapshot.original).hexdigest(),
        "previous": snapshot.previous.hex() if snapshot.previous is not None else None,
        "applied": snapshot.applied.hex(),
        "endpoint": snapshot.endpoint,
    }
    # Existing staging-only snapshots are byte-compatible with version one.
    if snapshot.activate:
        record["activate"] = True
    if snapshot.baseline is not None:
        record["baseline"] = snapshot.baseline.hex()
    body = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
    record["sha256"] = hashlib.sha256(body).hexdigest()
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def _validate_recovery(
    original: bytes, previous: bytes | None, applied: bytes, activate: bool, baseline: bytes | None,
    *, for_write: bool,
) -> None:
    if baseline is not None:
        if not activate or not applied or previous != original or applied == original:
            raise ValueError("A baseline reprobe requires a replacement of the active override")
        original = baseline
    validate_complete_edid(original)
    # A current trial requires two safe directions. An older snapshot may
    # still identify bytes that can be cleared but must never be sent again.
    for payload in (previous, applied or None):
        if payload is not None:
            if for_write:
                validate_candidate(original, payload)
            else:
                validate_complete_edid(payload)


def _validate_snapshot(snapshot: OverrideSnapshot, *, for_write: bool = False) -> None:
    _validate_recovery(
        snapshot.original, snapshot.previous, snapshot.applied, snapshot.activate, snapshot.baseline,
        for_write=for_write,
    )


def load_override_snapshot(backup_path: str | Path) -> OverrideSnapshot:
    """Verify both snapshot files and EDID framing. Replay is checked against current rules at restore time."""
    path = Path(backup_path).expanduser()
    original = restore_backup(path)
    raw = _read_file(path.with_suffix(".override.json"), 6 * _MAX_EDID + 4096)
    try:
        record = json.loads(raw)
        connector = record["connector"]
        validate_connector(connector)
        previous = None if record["previous"] is None else bytes.fromhex(record["previous"])
        device, inode = record["endpoint"]
        if type(device) is not int or type(inode) is not int:
            raise ValueError("Invalid endpoint")
        snapshot = OverrideSnapshot(
            connector,
            original,
            previous,
            path,
            bytes.fromhex(record["applied"]),
            (device, inode),
            record.get("activate", False),
            bytes.fromhex(record["baseline"]) if "baseline" in record else None,
        )
        if (
            type(snapshot.activate) is not bool
            or (snapshot.activate and not snapshot.applied)
            or raw != _metadata(snapshot)
        ):
            raise ValueError("Backup contents or metadata changed")
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid override snapshot for {path}: {exc}") from exc
    _validate_snapshot(snapshot)
    return snapshot


def _lock(fd: int) -> None:
    """Serialize all cooperating writers on the endpoint itself, independent of backup location."""
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise ValueError("Another operation is using this override") from exc


def _write_once(fd: int, data: bytes) -> None:
    # Each write is a complete command. Retrying a tail would install different bytes.
    count = os.write(fd, data)
    if count != len(data):
        raise OSError(errno.EIO, f"Short override write ({count} of {len(data)} bytes)")


@dataclass(frozen=True)
class _Endpoint:
    connector: str
    drm_base: str
    path: Path
    fd: int
    identity: tuple[int, int]

    def read(self) -> bytes | None:
        return _read_override(self.path, self.identity)

    def require_override(self, expected: bytes | None) -> None:
        if self.read() != expected:
            raise ValueError(f"Refusing to overwrite a newer override for {self.connector}")

    def _read_interrupted(self) -> bytes | None:
        # A failed command can leave a short prefix. Normal reads always open
        # fresh files, so the locked descriptor has never supplied cached data.
        os.lseek(self.fd, 0, os.SEEK_SET)
        data = bytearray()
        while part := os.read(self.fd, _MAX_EDID + 1 - len(data)):
            data.extend(part)
            if len(data) > _MAX_EDID:
                raise ValueError(f"Override exceeds {_MAX_EDID} bytes at {self.path}")
        os.lseek(self.fd, 0, os.SEEK_SET)
        if _node(self.path) != self.identity:
            raise ValueError(f"The override endpoint changed at {self.path}")
        return bytes(data) or None

    def current(self) -> bytes:
        return _property(self.connector, self.drm_base)

    def send(self, value: bytes | None) -> None:
        if _node(self.path) != self.identity:
            raise ValueError(f"Changed override endpoint for {self.connector}")
        if value is not None:
            validate_driver_capacity(self.connector, value, drm_base=self.drm_base)
        try:
            _write_once(self.fd, value if value is not None else b"reset")
        except OSError as error:
            if error.errno is not None and error.filename is None:
                error.filename = str(self.path)
            raise
        if self.read() != value:
            raise OSError(errno.EIO, "Override readback mismatch", str(self.path))

    def check_force(self) -> None:
        # Linux status_store("detect") clears connector->force before probing.
        # Never issue it without a fresh, unambiguous reading of debugfs force.
        path = self.path.with_name("force")
        try:
            force = _read_file(path, 64)
        except (OSError, ValueError) as exc:
            raise OSError(f"Cannot verify unforced state for {self.connector} at {path}: {exc}") from exc
        if force != b"unspecified\n":
            raise ValueError(f"Refusing operation on forced or unknown connector state for {self.connector}")

    def detect(self, expected: bytes | None) -> None:
        """Request one synchronous DRM mode reprobe while holding the override lock."""
        path = Path(self.drm_base) / self.connector / "status"
        identity = _node(path, "DRM status")
        flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
        try:
            if _identity(os.fstat(fd)) != identity or _node(path, "DRM status") != identity:
                raise ValueError(f"The DRM status endpoint changed for {self.connector}")
            self.check_force()
            self.require_override(expected)
            if os.write(fd, b"detect\n") != 7:
                raise OSError(errno.EIO, "Short DRM detect write", str(path))
        finally:
            os.close(fd)

    def _observed(self, *, cleared: bool) -> bytes | None:
        """Linux 6.1 can clear the DRM property along with the override."""
        try:
            return self.current()
        except _EmptyEdid:
            if not cleared or not connector_connected(self.connector, drm_base=self.drm_base):
                raise
            if self.read() is not None:
                raise ValueError(f"Override changed during reset for {self.connector}") from None
            return None

    def activate(
        self, desired: bytes, *, prior: bytes, override: bytes | None, detect_if_equal: bool = False,
    ) -> None:
        """Require the exact property after any requested mode scan."""
        active = self._observed(cleared=override is None)
        if active is None:
            active = self._observed(cleared=True)
        # Linux 6.1 can mirror a payload before the driver detects modes.
        # A matching earlier stage or interrupted restore also needs a scan.
        if active == desired and not detect_if_equal:
            return
        if active not in (None, prior, desired) or self.read() != override:
            raise ValueError(f"Display or override changed before reprobe for {self.connector}")
        self.detect(override)
        deadline = time.monotonic() + _REPROBE_TIMEOUT
        while True:
            active = self._observed(cleared=override is None)
            if active == desired:
                return
            if active not in (None, prior):
                raise ValueError(f"The connected display changed during reprobe for {self.connector}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if active is None:
                    raise OSError(
                        f"Override cleared on {self.connector}. The original EDID did not return after reprobe. "
                        "Keep the backup and check the connector before retrying."
                    )
                raise OSError(f"DRM override inactive on {self.connector}. The property did not change after reprobe")
            time.sleep(min(0.05, remaining))

    def prepare(
        self,
        data: bytes,
        expected: bytes | None,
        backup_dir: str | None,
        activate: bool,
        expected_override: bytes | None = None,
        expected_baseline: bytes | None = None,
    ) -> OverrideSnapshot:
        original = self.current()
        if expected is not None and original != expected:
            raise ValueError(f"Connector EDID changed since preview for {self.connector}")
        previous = self.read()
        if expected_override is not None and expected_override != (previous or b""):
            raise ValueError(f"The override changed since preview for {self.connector}")
        if data and previous is not None:
            # A trial must be able to replay the prior override. Clearing a
            # stale override remains possible even if it is too large to send.
            validate_driver_capacity(self.connector, previous, drm_base=self.drm_base)
        baseline = expected_baseline if expected_baseline != original else None
        if baseline is not None and expected_override != original:
            raise ValueError("The previous active override must match the installation being replaced")
        _validate_recovery(original, previous, data, activate, baseline, for_write=bool(data))
        if activate:
            self.check_force()
        directory = _DEFAULT_BACKUP_DIR if backup_dir is None else backup_dir
        path = create_backup(original, self.connector, directory)
        snapshot = OverrideSnapshot(self.connector, original, previous, path, data, self.identity, activate, baseline)
        atomic_write(path.with_suffix(".override.json"), _metadata(snapshot), exclusive=True)
        if load_override_snapshot(path) != snapshot:
            raise OSError(f"Override snapshot failed verification at {path}")
        return snapshot

    def verify(self, snapshot: OverrideSnapshot, *, require_active: bool = False) -> None:
        if snapshot.endpoint != self.identity or self.read() != (snapshot.applied or None):
            raise ValueError(f"The override changed after writing {self.connector}")
        validate_driver_capacity(self.connector, snapshot.applied, drm_base=self.drm_base)
        # Explicit clear verifies the empty override slot. It does not
        # promise the driver has republished a native EDID. A live undo
        # still requires the exact original in verify_restored().
        cleared = not (snapshot.applied or snapshot.activate or require_active) and snapshot.previous is not None
        current = self._observed(cleared=cleared)
        if current is None:
            current = self._observed(cleared=True)
        self.require_override(snapshot.applied or None)
        if current is None:
            return
        if (snapshot.activate or require_active) and current != snapshot.applied:
            raise OSError(f"DRM override inactive on {self.connector}. The active EDID differs from the trial")
        # Reset may immediately expose the original physical EDID.
        if current not in (snapshot.original, snapshot.applied) and (
            snapshot.applied or current[8:16] != snapshot.original[8:16]
        ):
            raise ValueError(f"The connected display changed for {self.connector}")

    def verify_restored(self, snapshot: OverrideSnapshot) -> None:
        if self.current() != snapshot.original or self.read() != snapshot.previous:
            raise OSError(f"Active EDID or override restoration failed for {self.connector}")

    def restore(
        self,
        snapshot: OverrideSnapshot,
        *,
        failed_write: bool = False,
        rollback: bool = False,
        require_active: bool = False,
    ) -> None:
        verify_property = snapshot.activate or require_active
        if snapshot.endpoint != self.identity:
            raise ValueError(f"The original endpoint changed for {self.connector}")
        prior = snapshot.applied
        try:
            current = self.read()
        except OSError:
            if not rollback:
                raise
            # A completed trial may have lost ownership. An interrupted command
            # can also be inspected through the descriptor that issued it.
            current = self._read_interrupted() if failed_write else self.read()
        restored = current == snapshot.previous
        cleared = current is None
        if restored and not verify_property:
            return
        # Account for an interrupted write or our temporary reset during
        # replacement. A different complete override belongs to another writer.
        interrupted = failed_write and (
            (current is not None and snapshot.applied.startswith(current))
            or (cleared and snapshot.baseline is not None)
        )
        if not restored and not interrupted and current != (snapshot.applied or None):
            if cleared:
                raise ValueError(
                    f"The override slot is empty on {self.connector}. Cannot verify ownership to replay the previous "
                    "override. Keep the backup and check the connector."
                )
            raise ValueError(f"Refusing to overwrite a newer override for {self.connector}")
        # Never put a stored EDID on a replacement display. Removing our own
        # override remains safe even if the connector was unplugged.
        replay_active = False
        if snapshot.previous is not None:
            try:
                validate_connector_candidate(
                    self.connector, snapshot.baseline or snapshot.original, snapshot.previous, drm_base=self.drm_base,
                )
                actual = self.current()
                if actual == snapshot.baseline:
                    prior = actual
                elif actual not in (snapshot.original, snapshot.applied, snapshot.previous):
                    if snapshot.applied or actual[8:16] != snapshot.original[8:16]:
                        raise ValueError(f"The connected display changed for {self.connector}")
                    validate_candidate(actual, snapshot.previous)
            except (OSError, ValueError):
                if rollback and snapshot.applied and not restored and not cleared:
                    self.require_override(current)
                    self.send(None)
                raise
            # A property read can span a reprobe or a write by another tool.
            self.require_override(current)
            if (
                snapshot.baseline is not None and not restored and not cleared
                and (actual == snapshot.applied or not rollback)
            ):
                # The new override can mask a swap since installation. Expose
                # the original again before replaying the older generation.
                self.check_force()
                self.require_override(snapshot.applied)
                try:
                    self.send(None)
                    self.activate(
                        snapshot.baseline, prior=actual, override=None, detect_if_equal=actual == snapshot.baseline,
                    )
                    if self.current() != snapshot.baseline or self.read() is not None:
                        raise ValueError(f"The original display changed during restoration for {self.connector}")
                    prior = snapshot.baseline
                    current = None
                except BaseException:
                    # If the reset failed and the original active state persists,
                    # retain the corresponding override so undo remains retryable.
                    if self._observed(cleared=True) == snapshot.applied and self.read() is None:
                        validate_candidate(snapshot.baseline, snapshot.applied)
                        # A delayed reprobe can expose another display during validation.
                        if self._observed(cleared=True) == snapshot.applied:
                            self.require_override(None)
                            self.send(snapshot.applied)
                    raise
            if verify_property and snapshot.previous != snapshot.original and actual != snapshot.original:
                # A different override was staged but inactive before the trial.
                # Restore the physical property before staging that override again.
                try:
                    self.send(None)
                    self.activate(snapshot.original, prior=actual, override=None)
                finally:
                    if self._observed(cleared=True) in (actual, snapshot.original) and self.read() is None:
                        self.send(snapshot.previous)
                restored = True
            # A retry can find both properties restored even though the
            # earlier scan failed. A manual live undo still requests one.
            # During a failed write the original may never have changed.
            replay_active = snapshot.previous == snapshot.original and (not rollback or actual != snapshot.original)
            if verify_property and replay_active and not restored:
                self.check_force()
                self.require_override(current)
        if not restored:
            self.send(snapshot.previous)
        if verify_property:
            if snapshot.previous in (None, snapshot.original):
                self.activate(
                    snapshot.original, prior=prior, override=snapshot.previous, detect_if_equal=replay_active,
                )
            self.verify_restored(snapshot)


@contextmanager
def _locked(connector: str, drm_base: str, debug_base: str) -> Iterator[_Endpoint]:
    path = _override_path(connector, debug_base)
    identity = _node(path)
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        _lock(fd)
        if identity != _identity(os.fstat(fd)):
            raise ValueError(f"Override endpoint changed for {connector}")
        yield _Endpoint(connector, drm_base, path, fd, identity)
    finally:
        os.close(fd)


@contextmanager
def _protected(
    devices: dict[str, _Endpoint],
    snapshots: list[OverrideSnapshot],
    *,
    trial: bool = False,
    already_written: bool = False,
) -> Iterator[Callable[[], None]]:
    """Arm compensation before the first command and retain it through trial I/O."""
    changed = snapshots.copy() if already_written else []
    pending: OverrideSnapshot | None = None
    committed = False
    retained = not trial

    def keep() -> None:
        nonlocal retained
        for snapshot in snapshots:
            devices[snapshot.connector].verify(snapshot, require_active=True)
        retained = True

    try:
        if not already_written:
            for snapshot in snapshots:
                target = devices[snapshot.connector]
                if target.current() != snapshot.original or target.read() != snapshot.previous:
                    raise ValueError(f"Display or override changed during preparation for {target.connector}")
                command = snapshot.previous != (snapshot.applied or None)
                if command or ((trial or snapshot.activate) and snapshot.original != snapshot.applied):
                    changed.append(snapshot)
                visible = snapshot.original
                if snapshot.baseline is not None:
                    # A current cap can hide both the original capabilities and a
                    # monitor swap. Prove the saved baseline on the live connector
                    # before sending the replacement, under this same lock.
                    pending = snapshot
                    target.send(None)
                    target.activate(snapshot.baseline, prior=visible, override=None)
                    visible = snapshot.baseline
                    if target.current() != visible or target.read() is not None:
                        raise ValueError(f"The original display changed before applying to {target.connector}")
                if command:
                    pending = snapshot
                    target.send(snapshot.applied or None)
                    pending = None
                if snapshot.activate:
                    target.activate(
                        snapshot.applied, prior=visible, override=snapshot.applied, detect_if_equal=True,
                    )
        for snapshot in snapshots:
            devices[snapshot.connector].verify(snapshot)
        yield keep
        if trial and retained:
            for snapshot in snapshots:
                devices[snapshot.connector].verify(snapshot, require_active=True)
        committed = retained
    finally:
        if not committed:
            failures: dict[str, str] = {}
            for prior in reversed(changed):
                try:
                    devices[prior.connector].restore(
                        prior,
                        failed_write=prior is pending,
                        rollback=True,
                        require_active=trial and bool(prior.applied),
                    )
                except BaseException as exc:
                    failures[prior.connector] = f"{prior.connector} ({exc}), backup {prior.backup_path}"
            if trial and changed and len(snapshots) > 1:
                # A GPU reprobe can update other connectors, including unchanged ones.
                for prior in snapshots:
                    if prior.connector not in failures:
                        try:
                            devices[prior.connector].verify_restored(prior)
                        except BaseException as exc:
                            failures[prior.connector] = f"{prior.connector} ({exc}), backup {prior.backup_path}"
            if failures:
                error = OverrideRollbackError("Rollback incomplete. " + " | ".join(failures.values()))
                error.snapshots = tuple(snapshots)
                raise error


@contextmanager
def _operation(
    edits: list[DisplayEdit],
    *,
    backup_dir: str | None,
    drm_base: str,
    debug_base: str,
    expected_override: bytes | None = None,
    expected_baseline: bytes | None = None,
    trial: bool = False,
    activate: bool = False,
) -> Iterator[tuple[list[OverrideSnapshot], Callable[[], None]]]:
    """Lock in stable order. Complete every snapshot before writing any display."""
    if type(activate) is not bool:
        raise ValueError("activate must be a boolean")
    connectors = [edit.connector for edit in edits]
    if len(set(connectors)) != len(connectors):
        raise ValueError("A batch cannot contain duplicate connectors")
    for edit in edits:
        validate_driver_capacity(edit.connector, edit.candidate, drm_base=drm_base)
    with ExitStack() as locks:
        devices = {name: locks.enter_context(_locked(name, drm_base, debug_base)) for name in sorted(connectors)}
        snapshots = [
            devices[edit.connector].prepare(
                edit.candidate, edit.original, backup_dir, activate, expected_override, expected_baseline,
            )
            for edit in edits
        ]
        with _protected(devices, snapshots, trial=trial) as keep:
            yield snapshots, keep


def _validate_input(data: bytes) -> None:
    if not isinstance(data, bytes) or not data:
        raise ValueError("EDID data must be bytes and must not be empty.")
    if len(data) % 128:
        raise ValueError(f"EDID data is {len(data)} bytes, not a multiple of 128 bytes.")
    validate_complete_edid(data)


def write_edid_to_drm(
    connector: str,
    data: bytes,
    *,
    confirm: bool = False,
    activate: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    expected_original: bytes | None = None,
    expected_override: bytes | None = None,
    expected_baseline: bytes | None = None,
) -> OverrideSnapshot:
    """Verify the override and, with activate=True, require exact live DRM adoption.

    Use expected_override=b"" to require an empty slot. None omits that assertion.
    A different expected_baseline requires an active prior override and an exact
    unmasked DRM readback before writing the new override.
    """
    _require_confirm(confirm)
    validate_connector(connector)
    _validate_input(data)
    require_root("write_edid_to_drm")
    with _operation(
        [DisplayEdit(connector, expected_original, data)],
        backup_dir=backup_dir,
        drm_base=drm_base,
        debug_base=debug_base,
        expected_override=expected_override,
        expected_baseline=expected_baseline,
        activate=activate,
    ) as (snapshots, _):
        return snapshots[0]


@contextmanager
def write_trial(
    connector: str,
    data: bytes,
    *,
    confirm: bool = False,
    activate: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    expected_original: bytes | None = None,
) -> Iterator[tuple[OverrideSnapshot, Callable[[], None]]]:
    """Keep one lock from preflight through the final readback or verified undo.

    Each live write requests a guarded mode scan. Even staging-only trials
    can be kept only when the DRM property matches at confirmation and exit.
    Prompt output, input and all messages that may fail belong inside the context.
    """
    _require_confirm(confirm)
    validate_connector(connector)
    _validate_input(data)
    require_root("write_trial")
    with _operation(
        [DisplayEdit(connector, expected_original, data)],
        backup_dir=backup_dir,
        drm_base=drm_base,
        debug_base=debug_base,
        activate=activate,
        trial=True,
    ) as (snapshots, keep):
        yield snapshots[0], keep


def _release_disconnected_override(
    connector: str, installed: bytes, *, confirm: bool = False, drm_base: str = _DRM, debug_base: str = _DEBUG,
) -> bool:
    """Release only an installation's saved payload on a positively disconnected port."""
    _require_confirm(confirm)
    validate_connector(connector)
    _validate_input(installed)
    require_root("release_disconnected_override")
    # The public connected flag is also false for unknown status. A cached
    # EDID can outlive disconnection, so neither is evidence of an empty port.
    status = Path(drm_base) / connector / "status"
    identity = _node(status, "DRM status")
    if _read_file(status, 64) != b"disconnected\n":
        return False
    with _locked(connector, drm_base, debug_base) as endpoint:
        endpoint.require_override(installed)
        endpoint.check_force()
        if _read_file(status, 64) != b"disconnected\n" or _node(status, "DRM status") != identity:
            return False
        # Never request a mode scan here or replay a payload onto a new display.
        endpoint.send(None)
        return True


def reset_override(
    connector: str,
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    expected_original: bytes | None = None,
) -> OverrideSnapshot:
    """Save and clear a debugfs override. Replaying the saved bytes requires current validation."""
    _require_confirm(confirm)
    validate_connector(connector)
    require_root("reset_override")
    with _operation(
        [DisplayEdit(connector, expected_original, b"")],
        backup_dir=backup_dir,
        drm_base=drm_base,
        debug_base=debug_base,
    ) as (snapshots, _):
        return snapshots[0]


@contextmanager
def write_group_trial(
    edits: list[DisplayEdit],
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
) -> Iterator[tuple[list[OverrideSnapshot], Callable[[], None]]]:
    """Apply distinct edits in one trial. Undo all unless every target verifies and the caller keeps."""
    _require_confirm(confirm)
    require_root("write_group_trial")
    if not isinstance(edits, list) or len(edits) < 2:
        raise ValueError("A group trial needs at least two different displays")
    requested = list(edits)
    for edit in requested:
        if not isinstance(edit, DisplayEdit) or not isinstance(edit.original, bytes):
            raise ValueError("A group trial needs each connector's expected original EDID")
        validate_connector(edit.connector)
        _validate_input(edit.original)
        _validate_input(edit.candidate)
        validate_candidate(edit.original, edit.candidate)
    with _operation(
        requested, backup_dir=backup_dir, drm_base=drm_base, debug_base=debug_base, trial=True, activate=True,
    ) as (snapshots, keep):
        yield snapshots.copy(), keep


def write_edid_to_connectors(
    connectors: list[str],
    data: bytes,
    *,
    confirm: bool = False,
    activate: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
) -> dict[str, str | None]:
    """Write a batch or restore all attempted targets. Preserve the caller's result order."""
    _require_confirm(confirm)
    require_root("write_edid_to_connectors")
    names = list(connectors)
    if not names:
        return {}
    try:
        _validate_input(data)
        for name in names:
            validate_connector(name)
        with _operation(
            [DisplayEdit(name, None, data) for name in names],
            backup_dir=backup_dir,
            drm_base=drm_base,
            debug_base=debug_base,
            activate=activate,
        ):
            return dict.fromkeys(names)
    except (ValueError, OSError) as exc:
        return dict.fromkeys(names, f"Aborted: {exc}")


def restore_override(
    snapshot: OverrideSnapshot,
    *,
    confirm: bool = False,
    activate: bool = False,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
) -> None:
    """Restore the exact saved override or issue the kernel reset command for absence."""
    _require_confirm(confirm)
    validate_connector(snapshot.connector)
    require_root("restore_override")
    if type(activate) is not bool or (activate and not snapshot.applied):
        raise ValueError("activate must be boolean and applies only to a saved override write")
    _validate_snapshot(snapshot)
    with _locked(snapshot.connector, drm_base, debug_base) as target:
        target.restore(snapshot, require_active=activate)


@contextmanager
def direct_trial(
    snapshot: OverrideSnapshot,
    *,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
) -> Iterator[Callable[[], None]]:
    """Retain an override only after keep() and a clean, verified exit."""
    require_root("direct_trial")
    _validate_snapshot(snapshot, for_write=True)
    with ExitStack() as locks:
        try:
            target = locks.enter_context(_locked(snapshot.connector, drm_base, debug_base))
        except BaseException as error:
            raise OverrideRollbackError(
                f"Cannot start the display trial ({error}). Recovery backup {snapshot.backup_path}"
            ) from error
        with _protected({snapshot.connector: target}, [snapshot], trial=True, already_written=True) as keep:
            yield keep


def validate_confirmation(seconds: float, word: str) -> None:
    """Validate before applying the trial override."""
    if type(seconds) not in (int, float) or not 0 < seconds < 2**31 or not math.isfinite(seconds):
        raise ValueError("The confirmation timeout must be positive and finite")
    if not isinstance(word, str) or not word.strip() or word.splitlines() != [word] or "\0" in word:
        raise ValueError("The confirmation word must be a nonblank single line")
    word.encode("utf-8")


def await_confirmation(seconds: float, word: str, *, stream: TextIO | None = None) -> bool:
    """Read one line under a deadline. EOF and input errors cancel. Interrupts unwind the trial."""
    validate_confirmation(seconds, word)
    deadline = time.monotonic() + seconds
    expected = word.encode("utf-8")
    line = bytearray()
    try:
        fd = (sys.stdin if stream is None else stream).fileno()
        blocking = os.get_blocking(fd)
        try:
            if blocking:
                os.set_blocking(fd, False)
            while len(line) <= len(expected) + 1:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                    return False
                try:
                    char = os.read(fd, 1)
                except BlockingIOError:
                    continue
                if not char or time.monotonic() >= deadline:
                    return False
                if char == b"\n":
                    return line.removesuffix(b"\r") == expected
                line.extend(char)
        finally:
            if blocking:
                os.set_blocking(fd, True)
    except (AttributeError, OSError, ValueError):
        return False
    return False
