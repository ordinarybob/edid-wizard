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
import secrets
import select
import stat
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, TextIO

from . import _live_guard, _quarantine, _relight, _watchdog
from ._atomic import atomic_write
from ._capabilities import cid_manufacturer
from ._errors import ValidationError
from ._invariants import validate_complete_edid
from ._logging import get_logger
from ._naming import extract_card_number, extract_connector_suffix, validate_connector
from ._pnp_id_codec import decode_pnp_id
from .backup import _MAX_EDID, _read_file, create_backup, restore_backup
from .backup import _directory as _backup_directory
from .diagnostics import check_signal_stress_activation
from .parser import parse_edid
from .validation import validate_candidate

__all__ = [
    "BypassResult",
    "BypassReview",
    "ConnectorDriverInfo",
    "DisplayEdit",
    "OverrideRollbackError",
    "OverrideSnapshot",
    "OverrideStatus",
    "RecoveryUnverified",
    "ReprobeReview",
    "apply_emergency_baseline_edid",
    "await_confirmation",
    "bypass_group",
    "bypass_override",
    "check_unsupervised_single_display",
    "connected_drm_connectors",
    "connector_connected",
    "direct_trial",
    "format_baseline_replay_warning",
    "has_independent_control_session",
    "inspect_connector_driver",
    "is_single_active_display",
    "is_ssh_session",
    "list_drm_connectors",
    "load_override_snapshot",
    "override_status",
    "read_all_edids",
    "read_connector_link_status",
    "read_edid_from_drm",
    "record_trial_mode_switch",
    "release_disconnected_override",
    "reprobe_empty",
    "reprobe_group",
    "require_root",
    "reset_override",
    "restore_override",
    "review_bypass",
    "review_disconnected_override",
    "review_group_bypass",
    "review_reprobe",
    "review_restore_override",
    "scan_all_edids",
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
_REPROBE_TIMEOUT = 3.0
_REPROBE_TIMEOUT_ENV = "EDID_WIZARD_REPROBE_TIMEOUT"
_MAX_REPROBE_TIMEOUT = 30.0
_LINK_STATUS_RECHECK_DELAY = 0.25
_DEFAULT_BACKUP_DIR = "/var/lib/edid-wizard/backups"
_NON_DDC_REPROBE_DRIVERS = frozenset({
    "bochs", "bochs-drm", "bochs_drm", "simpledrm", "simple-framebuffer",
    "efidrm", "vesadrm", "offb", "hyperv_drm", "vkms",
})
_SERIAL_TTY_PREFIXES = ("/dev/ttyS", "/dev/ttyAMA", "/dev/ttyUSB", "/dev/hvc", "/dev/ttyACM")
_SSH_ENV_VARS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
_PRIVILEGE_WRAPPER_ENV_VARS = ("SUDO_UID", "SUDO_USER", "PKEXEC_UID")
_SSH_DAEMON_NAMES = frozenset({"sshd", "sshd-session"})
_TRUSTED_SSHD_DIRS = frozenset({
    "/usr/sbin",
    "/sbin",
    "/usr/lib/ssh",
    "/usr/lib/openssh",
    "/usr/libexec/openssh",
})
_MAX_ANCESTOR_DEPTH = 64
logger = get_logger(__name__)


def _reprobe_timeout() -> float:
    raw = os.environ.get(_REPROBE_TIMEOUT_ENV, "").strip()
    if not raw:
        return float(_REPROBE_TIMEOUT)
    try:
        value = float(raw)
    except ValueError:
        return float(_REPROBE_TIMEOUT)
    if not math.isfinite(value) or value < 0.1:
        return float(_REPROBE_TIMEOUT)
    return min(value, _MAX_REPROBE_TIMEOUT)


def format_baseline_replay_warning(connectors: list[str] | tuple[str, ...]) -> str:
    """Return a plain-English warning when emergency baseline replay left the slot occupied."""
    joined = ", ".join(connectors)
    first = connectors[0] if connectors else "<connector>"
    return (
        f"Native EDID did not return after reset on {joined}; the captured baseline EDID remains in the "
        f"override slot to keep the display active. Run `sudo edid-wizard clear-override {first} --dry-run` "
        "after physical DDC recovers and before installing permanently or running `restore-override`."
    )


@dataclass(frozen=True)
class ConnectorDriverInfo:
    """Bound DRM driver limits and DDC reprobe characteristics for one connector."""

    connector: str
    driver: str | None
    max_edid_bytes: int | None
    non_ddc_reprobe: bool
    note: str | None = None


class OverrideRollbackError(OSError):
    """The prior override could not be verified after a failed operation."""

    rollback_failed = True
    snapshots: tuple[OverrideSnapshot, ...] = ()
    restored_connectors: frozenset[str] = frozenset()


@dataclass(frozen=True)
class DisplayEdit:
    """One connector and its reviewed EDIDs. An expected override of b"" pins an empty slot."""

    connector: str
    original: bytes | None
    candidate: bytes
    expected_override: bytes | None = None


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
    emergency_baseline_replayed: bool = field(default=False, compare=False, repr=False)

    @property
    def metadata_sha256(self) -> str:
        """Digest of the exact sidecar bytes required by load_override_snapshot."""
        return hashlib.sha256(_metadata(self)).hexdigest()


@dataclass(frozen=True)
class OverrideStatus:
    connected: bool
    original: bytes
    override: bytes | None
    activation_issue: str | None = None
    connection_unknown: bool = False
    # Bind a subsequent slot clear to the node that supplied these bytes.
    # This is internal review metadata, separate from the displayed state.
    endpoint: tuple[int, int] | None = field(default=None, compare=False, repr=False)

    @property
    def active(self) -> bool:
        """A matching DRM property does not guarantee a visible display mode."""
        return (
            self.connected and self.override is not None and self.original == self.override
            and self.activation_issue is None
        )

    def summary(self, connector: str) -> dict[str, object]:
        """Expose the two independent readbacks without exposing the EDID or guessing connection state."""
        result: dict[str, object] = {
            "connector": connector,
            "connected": None if self.connection_unknown else self.connected,
            "active": None if self.connection_unknown else self.active,
            "edid_sha256": hashlib.sha256(self.original).hexdigest() if self.original else None,
            "override_sha256": hashlib.sha256(self.override).hexdigest() if self.override is not None else None,
        }
        if self.activation_issue:
            result["activation_issue"] = self.activation_issue
        return result


@dataclass(frozen=True)
class ReprobeReview:
    """Both endpoints and readbacks for one reviewed mode scan."""

    connector: str
    endpoint: tuple[int, int]
    status_endpoint: tuple[int, int]
    current: OverrideStatus


@dataclass(frozen=True)
class BypassReview:
    """The exact readbacks to set aside for a single connector recovery."""

    connector: str
    endpoint: tuple[int, int]
    current: OverrideStatus
    snapshot_ready: bool
    display_id: bytes | None
    status_endpoint: tuple[int, int]


@dataclass(frozen=True)
class BypassResult:
    """A verified readback, or the reason a group member could not be verified."""

    connector: str
    backup_path: Path
    status: OverrideStatus | None
    cleared: bool
    issue: str | None = None


class RecoveryUnverified(OSError):
    """A reset was attempted. Its saved override must never be replayed automatically."""

    def __init__(self, backup_path: Path, cleared: bool, problem: str):
        state = "The override was cleared." if cleared else "The override slot could not be verified."
        super().__init__(
            f"Recovery unverified. {state} {problem} Check the display and override-status. Keep {backup_path}."
        )
        self.backup_path = backup_path
        self.cleared = cleared
        self.problem = problem

    def details(self) -> dict[str, object]:
        return {
            "error": str(self), "code": "recovery_unverified", "cleared": self.cleared,
            "recovery_verified": False, "backup_path": str(self.backup_path),
        }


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


def connected_drm_connectors(*, drm_base: str = _DRM) -> list[str]:
    """Return sorted connector names that currently report status == connected."""
    connectors = list_drm_connectors() if drm_base == _DRM else list_drm_connectors(drm_base=drm_base)
    connected: list[str] = []
    for name in connectors:
        try:
            is_conn = connector_connected(name) if drm_base == _DRM else connector_connected(name, drm_base=drm_base)
            if is_conn:
                connected.append(name)
        except (OSError, ValueError):
            continue
    return connected


def is_single_active_display(connector: str, *, drm_base: str = _DRM) -> bool:
    """Return True when connector is the sole connected display in drm_base."""
    validate_connector(connector)
    active = connected_drm_connectors(drm_base=drm_base)
    return active == [connector]


def _is_verified_sshd_process(proc_dir: Path) -> bool:
    """Confirm a candidate sshd ancestor is a root-owned system binary, not a spoofed comm."""
    try:
        if proc_dir.stat().st_uid != 0:
            return False
        exe_target = os.readlink(proc_dir / "exe")
        if exe_target.endswith(" (deleted)"):
            exe_target = exe_target.removesuffix(" (deleted)")
        resolved = Path(os.path.realpath(exe_target))
        if resolved.name not in _SSH_DAEMON_NAMES:
            return False
        parent = str(resolved.parent)
        if parent not in _TRUSTED_SSHD_DIRS:
            return False
        exe_stat = resolved.stat()
        return stat.S_ISREG(exe_stat.st_mode) and exe_stat.st_uid == 0 and (exe_stat.st_mode & 0o022) == 0
    except OSError:
        return False


def _has_ssh_ancestor(*, start_pid: int | None = None, proc_root: str = "/proc") -> bool:
    """Walk Linux process ancestors to detect sshd behind sudo/pkexec env_reset."""
    if os.name != "posix":
        return False
    pid = os.getpid() if start_pid is None else start_pid
    seen: set[int] = set()
    root = Path(proc_root)
    for _ in range(_MAX_ANCESTOR_DEPTH):
        if pid <= 1 or pid in seen:
            return False
        seen.add(pid)
        proc_dir = root / str(pid)
        try:
            comm = (proc_dir / "comm").read_text(encoding="ascii", errors="replace").strip()
        except OSError:
            return False
        if comm in _SSH_DAEMON_NAMES and _is_verified_sshd_process(proc_dir):
            return True
        try:
            stat_text = (proc_dir / "stat").read_text(encoding="ascii", errors="replace")
        except OSError:
            return False
        _, sep, tail = stat_text.rpartition(")")
        if not sep:
            return False
        parts = tail.split()
        if len(parts) < 2 or not parts[1].isdigit():
            return False
        pid = int(parts[1])
    return False


def is_ssh_session(*, environ: Mapping[str, str] | None = None) -> bool:
    """Return True when invoked from an SSH session, including behind sudo/pkexec env stripping."""
    env = os.environ if environ is None else environ
    if any(env.get(name, "").strip() for name in _SSH_ENV_VARS):
        return True
    if environ is None or any(env.get(name, "").strip() for name in _PRIVILEGE_WRAPPER_ENV_VARS):
        return _has_ssh_ancestor()
    return False


def has_independent_control_session(*, environ: Mapping[str, str] | None = None) -> bool:
    """Return True when running from SSH or a serial console independent of local display output."""
    if is_ssh_session(environ=environ):
        return True
    if os.name == "posix":
        for fd in (0, 1):
            try:
                tty = os.ttyname(fd)
            except OSError:
                continue
            if tty.startswith(_SERIAL_TTY_PREFIXES):
                return True
    return False


def check_unsupervised_single_display(
    connector: str,
    *,
    allow_override: bool = False,
    drm_base: str = _DRM,
    environ: Mapping[str, str] | None = None,
    action: str = "unsupervised display override",
) -> None:
    """Refuse unsupervised single-monitor operations unless an independent recovery channel exists."""
    if allow_override:
        return
    if is_single_active_display(connector, drm_base=drm_base) and not has_independent_control_session(environ=environ):
        env = os.environ if environ is None else environ
        sudo_hint = ""
        if (env.get("SUDO_UID", "").strip() or env.get("SUDO_USER", "").strip()) and not any(
            env.get(name, "").strip() for name in _SSH_ENV_VARS
        ):
            sudo_hint = (
                " Note: if you are connected over SSH, sudo may have stripped SSH_* environment variables; "
                "retry with `sudo --preserve-env=SSH_CONNECTION` (or `sudo -E`)."
            )
        raise ValueError(
            f"Refusing {action} on {connector}: it is the only connected active display and no SSH or serial "
            "recovery session was detected. Keep timed trial recovery enabled (default), connect a second display "
            f"or SSH session, or pass --allow-single-display-unsupervised explicitly.{sudo_hint}"
        )


def _connector_driver(connector: str, *, drm_base: str = _DRM) -> str | None:
    card = extract_card_number(connector)
    link = Path(drm_base) / f"card{card}" / "device" / "driver"
    try:
        return link.readlink().name
    except OSError:
        return None


def inspect_connector_driver(connector: str, *, drm_base: str = _DRM) -> ConnectorDriverInfo:
    """Classify the DRM driver's override size cap and physical DDC reset capability."""
    validate_connector(connector)
    driver = _connector_driver(connector, drm_base=drm_base)
    max_bytes = _DRIVER_MAX_EDID if driver in {"nvidia", "nvidia-drm", "nvidia_drm", "amdgpu"} else None
    non_ddc = driver in _NON_DDC_REPROBE_DRIVERS
    note = (
        f"Driver {driver!r} does not re-read physical DDC EDID after a debugfs reset; "
        "live rollback replays the captured baseline EDID automatically if reset leaves an empty EDID."
        if non_ddc
        else None
    )
    return ConnectorDriverInfo(connector, driver, max_bytes, non_ddc, note)


_DRM_IOC_NRBITS = 8
_DRM_IOC_TYPEBITS = 8
_DRM_IOC_SIZEBITS = 14
_DRM_IOC_TYPESHIFT = _DRM_IOC_NRBITS
_DRM_IOC_SIZESHIFT = _DRM_IOC_TYPESHIFT + _DRM_IOC_TYPEBITS
_DRM_IOC_DIRSHIFT = _DRM_IOC_SIZESHIFT + _DRM_IOC_SIZEBITS
_DRM_IOC_READ = 2
_DRM_IOC_WRITE = 1
_DRM_PROP_NAME_LEN = 32
_DRM_MODE_PROP_ENUM = 1 << 3
_DRM_MAX_CONNECTORS = 256
_DRM_MAX_PROPS = 256
_DRM_MAX_ENUM_BLOBS = 64
_DRM_CONNECTOR_TYPE_NAMES: dict[int, str] = {
    0: "Unknown",
    1: "VGA",
    2: "DVI-I",
    3: "DVI-D",
    4: "DVI-A",
    5: "Composite",
    6: "SVIDEO",
    7: "LVDS",
    8: "Component",
    9: "DIN",
    10: "DP",
    11: "HDMI-A",
    12: "HDMI-B",
    13: "TV",
    14: "eDP",
    15: "Virtual",
    16: "DSI",
    17: "DPI",
    18: "Writeback",
    19: "SPI",
    20: "USB",
}


def _drm_iowr(nr: int, size: int) -> int:
    return (
        ((_DRM_IOC_READ | _DRM_IOC_WRITE) << _DRM_IOC_DIRSHIFT)
        | (ord("d") << _DRM_IOC_TYPESHIFT)
        | (size << _DRM_IOC_SIZESHIFT)
        | nr
    )


def _read_sysfs_connector_id(connector: str, drm_base: str) -> int | None:
    try:
        raw = _read_file(Path(drm_base) / connector / "connector_id", 32).decode("ascii", errors="replace").strip()
    except (OSError, ValueError):
        return None
    return int(raw) if raw.isascii() and raw.isdigit() else None


def _query_kms_link_status(connector: str, drm_base: str) -> str | None:
    """Query the KMS 'link-status' enum connector property via Linux DRM ioctls."""
    if os.name != "posix" or not sys.platform.startswith("linux"):
        return None
    import ctypes
    import fcntl

    class _DrmModeCardRes(ctypes.Structure):
        _fields_ = [
            ("fb_id_ptr", ctypes.c_uint64),
            ("crtc_id_ptr", ctypes.c_uint64),
            ("connector_id_ptr", ctypes.c_uint64),
            ("encoder_id_ptr", ctypes.c_uint64),
            ("count_fbs", ctypes.c_uint32),
            ("count_crtcs", ctypes.c_uint32),
            ("count_connectors", ctypes.c_uint32),
            ("count_encoders", ctypes.c_uint32),
            ("min_width", ctypes.c_uint32),
            ("max_width", ctypes.c_uint32),
            ("min_height", ctypes.c_uint32),
            ("max_height", ctypes.c_uint32),
        ]

    class _DrmModeGetConnector(ctypes.Structure):
        _fields_ = [
            ("encoders_ptr", ctypes.c_uint64),
            ("modes_ptr", ctypes.c_uint64),
            ("props_ptr", ctypes.c_uint64),
            ("prop_values_ptr", ctypes.c_uint64),
            ("count_modes", ctypes.c_uint32),
            ("count_props", ctypes.c_uint32),
            ("count_encoders", ctypes.c_uint32),
            ("encoder_id", ctypes.c_uint32),
            ("connector_id", ctypes.c_uint32),
            ("connector_type", ctypes.c_uint32),
            ("connector_type_id", ctypes.c_uint32),
            ("connection", ctypes.c_uint32),
            ("mm_width", ctypes.c_uint32),
            ("mm_height", ctypes.c_uint32),
            ("subpixel", ctypes.c_uint32),
            ("pad", ctypes.c_uint32),
        ]

    class _DrmModeGetProperty(ctypes.Structure):
        _fields_ = [
            ("values_ptr", ctypes.c_uint64),
            ("enum_blob_ptr", ctypes.c_uint64),
            ("prop_id", ctypes.c_uint32),
            ("flags", ctypes.c_uint32),
            ("name", ctypes.c_char * _DRM_PROP_NAME_LEN),
            ("count_values", ctypes.c_uint32),
            ("count_enum_blobs", ctypes.c_uint32),
        ]

    class _DrmModePropertyEnum(ctypes.Structure):
        _fields_ = [
            ("value", ctypes.c_uint64),
            ("name", ctypes.c_char * _DRM_PROP_NAME_LEN),
        ]

    req_get_res = _drm_iowr(0xA0, ctypes.sizeof(_DrmModeCardRes))
    req_get_conn = _drm_iowr(0xA7, ctypes.sizeof(_DrmModeGetConnector))
    req_get_prop = _drm_iowr(0xAA, ctypes.sizeof(_DrmModeGetProperty))

    card_num = extract_card_number(connector)
    target_suffix = extract_connector_suffix(connector)
    target_conn_id = _read_sysfs_connector_id(connector, drm_base)
    dev_path = f"/dev/dri/card{card_num}"
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(dev_path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISCHR(os.fstat(fd).st_mode):
            return None
        res_buf = bytearray(ctypes.sizeof(_DrmModeCardRes))
        res = _DrmModeCardRes.from_buffer(res_buf)
        fcntl.ioctl(fd, req_get_res, res_buf, True)
        conn_count = int(res.count_connectors)
        if not 1 <= conn_count <= _DRM_MAX_CONNECTORS:
            return None
        conn_ids: Any = (ctypes.c_uint32 * conn_count)()
        for _ in range(2):
            res.count_fbs = 0
            res.fb_id_ptr = 0
            res.count_crtcs = 0
            res.crtc_id_ptr = 0
            res.count_encoders = 0
            res.encoder_id_ptr = 0
            res.count_connectors = conn_count
            res.connector_id_ptr = ctypes.addressof(conn_ids)
            fcntl.ioctl(fd, req_get_res, res_buf, True)
            new_count = int(res.count_connectors)
            if new_count <= conn_count:
                conn_count = new_count
                break
            if not 1 <= new_count <= _DRM_MAX_CONNECTORS:
                return None
            conn_count = new_count
            conn_ids = (ctypes.c_uint32 * conn_count)()
        else:
            return None

        candidate_ids = [int(conn_ids[i]) for i in range(conn_count)]
        if target_conn_id is not None:
            if target_conn_id not in candidate_ids:
                return None
            candidate_ids = [target_conn_id]

        for cid in candidate_ids:
            conn_buf = bytearray(ctypes.sizeof(_DrmModeGetConnector))
            conn = _DrmModeGetConnector.from_buffer(conn_buf)
            conn.connector_id = cid
            fcntl.ioctl(fd, req_get_conn, conn_buf, True)
            if target_conn_id is None:
                type_name = _DRM_CONNECTOR_TYPE_NAMES.get(int(conn.connector_type))
                if type_name is None or f"{type_name}-{int(conn.connector_type_id)}" != target_suffix:
                    continue
            prop_count = int(conn.count_props)
            if not 1 <= prop_count <= _DRM_MAX_PROPS:
                return None
            props_arr: Any = (ctypes.c_uint32 * prop_count)()
            vals_arr: Any = (ctypes.c_uint64 * prop_count)()
            for _ in range(2):
                conn.connector_id = cid
                conn.count_modes = 0
                conn.modes_ptr = 0
                conn.count_encoders = 0
                conn.encoders_ptr = 0
                conn.count_props = prop_count
                conn.props_ptr = ctypes.addressof(props_arr)
                conn.prop_values_ptr = ctypes.addressof(vals_arr)
                fcntl.ioctl(fd, req_get_conn, conn_buf, True)
                new_prop_count = int(conn.count_props)
                if new_prop_count <= prop_count:
                    prop_count = new_prop_count
                    break
                if not 1 <= new_prop_count <= _DRM_MAX_PROPS:
                    return None
                prop_count = new_prop_count
                props_arr = (ctypes.c_uint32 * prop_count)()
                vals_arr = (ctypes.c_uint64 * prop_count)()
            else:
                return None

            for idx in range(prop_count):
                prop_id = int(props_arr[idx])
                prop_val = int(vals_arr[idx])
                prop_buf = bytearray(ctypes.sizeof(_DrmModeGetProperty))
                prop = _DrmModeGetProperty.from_buffer(prop_buf)
                prop.prop_id = prop_id
                fcntl.ioctl(fd, req_get_prop, prop_buf, True)
                prop_name = bytes(prop.name).split(b"\x00", 1)[0]
                if prop_name != b"link-status":
                    continue
                if (int(prop.flags) & _DRM_MODE_PROP_ENUM) == 0:
                    return None
                enum_count = int(prop.count_enum_blobs)
                val_count = int(prop.count_values)
                if not 1 <= enum_count <= _DRM_MAX_ENUM_BLOBS or val_count > _DRM_MAX_ENUM_BLOBS:
                    return None
                enums_arr: Any = (_DrmModePropertyEnum * enum_count)()
                pvals_arr: Any = (ctypes.c_uint64 * val_count)() if val_count > 0 else None
                prop.prop_id = prop_id
                prop.count_enum_blobs = enum_count
                prop.enum_blob_ptr = ctypes.addressof(enums_arr)
                prop.count_values = val_count
                prop.values_ptr = ctypes.addressof(pvals_arr) if pvals_arr is not None else 0
                fcntl.ioctl(fd, req_get_prop, prop_buf, True)
                actual_enums = min(int(prop.count_enum_blobs), enum_count)
                for eidx in range(actual_enums):
                    if int(enums_arr[eidx].value) == prop_val:
                        decoded = bytes(enums_arr[eidx].name).split(b"\x00", 1)[0].decode(
                            "ascii", errors="replace",
                        ).strip()
                        return decoded or None
                return None
            return None
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    return None


def read_connector_link_status(connector: str, drm_base: str = _DRM) -> str | None:
    """Read DRM connector link-status from KMS ioctl on host Linux or sysfs test fixtures."""
    validate_connector(connector)
    if os.path.abspath(drm_base) == "/sys/class/drm":
        return _query_kms_link_status(connector, drm_base)
    for name in ("link_status", "link-status"):
        path = Path(drm_base) / connector / name
        try:
            raw = _read_file(path, 64).decode("ascii", errors="replace").strip()
        except (OSError, ValueError):
            continue
        if raw:
            return raw
    return None


def _connector_link_status(connector: str, drm_base: str) -> str | None:
    """Read DRM link_status via the shared KMS/sysfs connector helper."""
    return read_connector_link_status(connector, drm_base)


def _confirm_link_bad(connector: str, drm_base: str) -> bool:
    link = _connector_link_status(connector, drm_base)
    if link is None or link.lower() != "bad":
        return False
    time.sleep(_LINK_STATUS_RECHECK_DELAY)
    recheck = _connector_link_status(connector, drm_base)
    return recheck is not None and recheck.lower() == "bad"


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
    connector: str,
    original: bytes,
    candidate: bytes,
    *,
    drm_base: str = _DRM,
    allow_experimental: bool = False,
) -> None:
    """Check device-specific transport, display capabilities and physical blanking floor before delivery."""
    validate_driver_capacity(connector, candidate, drm_base=drm_base)
    if allow_experimental:
        validate_candidate(original, candidate, allow_experimental=True)
    else:
        validate_candidate(original, candidate)
        check_signal_stress_activation(original, candidate)


def scan_all_edids(
    *,
    drm_base: str = _DRM,
) -> tuple[dict[str, bytes], dict[str, str]]:
    """Scan DRM connectors and separate readable EDIDs from connected-display errors.

    Disconnected connectors, empty EDIDs on disconnected ports, and virtual
    ``Writeback-*`` connectors are logged at DEBUG and omitted from both dicts.
    WARNING is reserved for connected displays whose EDID cannot be read or fails
    validation.
    """
    readable: dict[str, bytes] = {}
    errors: dict[str, str] = {}
    for connector in list_drm_connectors(drm_base=drm_base):
        if extract_connector_suffix(connector).startswith("Writeback-"):
            logger.debug("Skipping virtual connector %s", connector)
            continue
        try:
            connected = connector_connected(connector, drm_base=drm_base)
        except (OSError, ValueError) as exc:
            logger.debug("Skipping connector %s (status unreadable): %s", connector, exc)
            continue
        if not connected:
            logger.debug("Skipping disconnected connector %s", connector)
            continue
        try:
            data = read_edid_from_drm(connector, drm_base=drm_base)
            validate_complete_edid(data)
            readable[connector] = data
        except (OSError, ValueError) as exc:
            reason = " ".join(str(exc).split()) or type(exc).__name__
            logger.warning("Skipping connected connector %s: %s", connector, exc)
            errors[connector] = reason
    return readable, errors


def read_all_edids(
    *,
    drm_base: str = _DRM,
) -> dict[str, bytes]:
    """Read EDIDs from all connected DRM connectors.

    Logs WARNING only for connected displays with unreadable or invalid EDIDs,
    and returns a dict mapping connector name to raw EDID bytes.
    """
    return scan_all_edids(drm_base=drm_base)[0]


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


def _connector_status(connector: str, drm_base: str) -> bytes:
    validate_connector(connector)
    return _read_file(Path(drm_base) / connector / "status", 64).strip()


def connector_connected(connector: str, *, drm_base: str = _DRM) -> bool:
    """Read the current connector status independently of any cached EDID."""
    return _connector_status(connector, drm_base) == b"connected"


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

    def display() -> tuple[bytes, bytes]:
        try:
            status = _connector_status(connector, drm_base)
            if status != b"connected":
                return status, b""
            try:
                return status, read_edid_from_drm(connector, drm_base=drm_base)
            except _EmptyEdid:
                if not allow_empty:
                    raise
                if not connector_connected(connector, drm_base=drm_base):
                    raise ValueError(f"Display connection changed while reading {connector}") from None
                return status, b""
        except (FileNotFoundError, PermissionError) as exc:
            # Firmware can work without debugfs. Losing sysfs is a different failure.
            raise ValueError(f"Display connection changed while reading {connector}") from exc

    path = _override_path(connector, debug_base)
    identity = _node(path)
    status, original = display()
    connected = status == b"connected"
    issue = None
    try:
        override = _read_override(path, identity)
        if allow_empty and connected and not original:
            issue = (
                f"Linux reports an empty EDID on {connector}. "
                "Check the connector and read the display again before making changes."
            )
        elif override is not None:
            try:
                validate_driver_capacity(connector, override, drm_base=drm_base)
                if connected:
                    validate_candidate(original, override)
            except (OSError, ValueError) as exc:
                # Keep both readbacks available when existing state cannot be used.
                issue = str(exc)
        # A hotplug can change the property without a disconnected interval.
        # A staged override can change independently, even while validating.
        if (status, original) != display():
            raise ValueError(f"Display connection changed while reading {connector}")
        if _read_override(path, identity) != override:
            raise ValueError(f"Override changed while reading {connector}")
    except FileNotFoundError as exc:
        raise ValueError(f"The override endpoint changed at {path}") from exc
    return OverrideStatus(
        connected, original, override, issue, connection_unknown=status not in (b"connected", b"disconnected"),
        endpoint=identity,
    )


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


def _validate_connector_recovery(
    connector: str,
    original: bytes,
    candidate: bytes,
    *,
    drm_base: str = _DRM,
) -> None:
    """Validate a saved override for recovery: try strict first, retry experimental only on ValidationError."""
    try:
        validate_connector_candidate(connector, original, candidate, drm_base=drm_base)
    except ValidationError:
        validate_connector_candidate(connector, original, candidate, drm_base=drm_base, allow_experimental=True)


def _validate_recovery(
    original: bytes, previous: bytes | None, applied: bytes, activate: bool, baseline: bytes | None,
    *, for_write: bool, allow_experimental: bool = False,
) -> None:
    if baseline is not None:
        if not activate or not applied or previous != original or applied == original:
            raise ValueError("A baseline reprobe requires a replacement of the active override")
        original = baseline
    validate_complete_edid(original)
    # A current trial requires two safe directions. An older snapshot may
    # still identify bytes that can be cleared but must never be sent again.
    if previous is not None:
        if for_write:
            try:
                validate_candidate(original, previous)
            except ValidationError:
                validate_candidate(original, previous, allow_experimental=True)
        else:
            validate_complete_edid(previous)
    if applied:
        if for_write:
            if allow_experimental:
                validate_candidate(original, applied, allow_experimental=True)
            else:
                validate_candidate(original, applied)
        else:
            validate_complete_edid(applied)


def _validate_snapshot(
    snapshot: OverrideSnapshot, *, for_write: bool = False, allow_experimental: bool = False,
) -> None:
    if allow_experimental:
        _validate_recovery(
            snapshot.original, snapshot.previous, snapshot.applied, snapshot.activate, snapshot.baseline,
            for_write=for_write, allow_experimental=True,
        )
    else:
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


def _check_restore_slot(
    snapshot: OverrideSnapshot, current: bytes | None, *, failed_write: bytes | None = None,
) -> None:
    # A temporary reset can leave an empty slot. Only a payload we actually
    # attempted can account for a short prefix during compensation.
    expected = snapshot.applied if failed_write is None else failed_write
    if current in (snapshot.previous, expected or None):
        return
    if failed_write is not None and (
        (current is not None and failed_write.startswith(current))
        or (current is None and snapshot.baseline is not None)
    ):
        return
    if current is None:
        raise ValueError(
            f"The override slot is empty on {snapshot.connector}. Cannot verify ownership to replay the previous "
            "override. Keep the backup and check the connector."
        )
    if snapshot.previous is None and current == snapshot.original:
        raise ValueError(
            f"Refusing to overwrite a newer override for {snapshot.connector}: the override slot "
            "currently holds the baseline EDID (possibly from emergency baseline replay after reset "
            f"left an empty EDID). Run `sudo edid-wizard clear-override {snapshot.connector} --dry-run` "
            "after physical DDC recovers and before running `persist` or `restore-override`."
        )
    raise ValueError(f"Refusing to overwrite a newer override for {snapshot.connector}")


def _display_identity(raw: bytes) -> bytes:
    """Compare product and serial together with the company behind a delegated PNP ID."""
    validate_complete_edid(raw)
    identity = raw[8:16]
    if decode_pnp_id(identity[:2]) == "CID":
        company = cid_manufacturer(parse_edid(raw))
        return identity + bytes.fromhex(company.replace("-", ""))
    return identity


def _check_restore_display(snapshot: OverrideSnapshot, actual: bytes) -> None:
    if actual in (snapshot.original, snapshot.applied, snapshot.previous, snapshot.baseline):
        return
    # A reset can expose the native EDID. Require the same display before replay.
    if (snapshot.applied or snapshot.previous is None
            or _display_identity(actual) != _display_identity(snapshot.original)):
        raise ValueError(f"The connected display changed for {snapshot.connector}")
    try:
        validate_candidate(actual, snapshot.previous)
    except ValidationError:
        validate_candidate(actual, snapshot.previous, allow_experimental=True)


@dataclass
class _Endpoint:
    connector: str
    drm_base: str
    path: Path
    fd: int
    identity: tuple[int, int]
    reprobe: ReprobeReview | None = None
    scanned_status: tuple[int, int] | None = None
    detect_attempted: bool = False
    link_wedged: bool = False
    emergency_baseline_replayed: bool = False

    def status_identity(self) -> tuple[int, int]:
        identity = _node(Path(self.drm_base) / self.connector / "status", "DRM status")
        expected = self.reprobe.status_endpoint if self.reprobe is not None else self.scanned_status
        if expected is not None and identity != expected:
            raise ValueError(f"The DRM status endpoint changed for {self.connector}")
        return identity

    def read(self) -> bytes | None:
        if self.reprobe is not None or self.scanned_status is not None:
            self.status_identity()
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

    def property_before_write(self, value: bytes) -> bytes:
        # Driver discovery can span a hotplug. Read the property afterwards,
        # then check ownership of the override slot last.
        validate_driver_capacity(self.connector, value, drm_base=self.drm_base)
        return self.current()

    def replay(self, value: bytes, *, expected: bytes | None, active: bytes) -> None:
        if self.property_before_write(value) != active:
            raise ValueError(f"The DRM property changed before replay for {self.connector}")
        self.require_override(expected)
        self.send(value)

    def send(self, value: bytes | None) -> None:
        """Issue a single command after the caller has checked the slot."""
        if _node(self.path) != self.identity:
            raise ValueError(f"Changed override endpoint for {self.connector}")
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
            observed = force.decode("ascii", errors="replace").strip() or "<empty>"
            raise ValueError(
                f"Refusing operation on forced or unknown connector state for {self.connector} "
                f"(observed force={observed!r} at {path}). If this display is forced via a kernel "
                "parameter such as video=HDMI-A-1:e or video=DP-1:D, remove it or test without forcing "
                "because DRM detect clears connector->force."
            )

    def recovery_property(self) -> bytes:
        """Read even an empty or malformed property for comparison on a connected port."""
        if not connector_connected(self.connector, drm_base=self.drm_base):
            raise ValueError(f"Connector {self.connector} is not connected or its status is unknown")
        return _read_file(Path(self.drm_base) / self.connector / "edid", _MAX_EDID)

    def check_scan_target(
        self, expected: bytes | None, expected_current: tuple[bytes, ...], identity: tuple[int, int],
    ) -> None:
        """Check the reviewed display and slot before a reset or mode scan."""
        self.require_override(expected)
        self.check_force()
        # A force or slot lookup can span a hotplug or independent activation.
        if self.recovery_property() not in expected_current:
            raise ValueError(f"The DRM property changed on {self.connector}")
        # Keep the ownership check after the EDID read, then verify the port itself.
        self.require_override(expected)
        if not connector_connected(self.connector, drm_base=self.drm_base):
            raise ValueError(f"Connector {self.connector} is not connected")
        if self.status_identity() != identity:
            raise ValueError(f"The DRM status endpoint changed for {self.connector}")

    def detect(self, expected: bytes | None, *, expected_current: tuple[bytes, ...]) -> None:
        """Request one synchronous DRM mode reprobe while holding the override lock."""
        path = Path(self.drm_base) / self.connector / "status"
        identity = self.status_identity()
        flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
        try:
            if _identity(os.fstat(fd)) != identity or self.status_identity() != identity:
                raise ValueError(f"The DRM status endpoint changed for {self.connector}")
            # A staged reprobe does not write the slot before its scan. The
            # display must still be the one reviewed, even after backup I/O.
            if self.reprobe is not None and expected is not None:
                expected_current = (self.reprobe.current.original,)
            current = self.recovery_property()
            if current not in expected_current:
                raise ValueError(f"The DRM property changed before reprobe for {self.connector}")
            # Once the driver has published a later state, an earlier one cannot authorize detection again.
            remaining = expected_current[expected_current.index(current):]
            self.check_scan_target(expected, remaining, identity)
            # Once the write starts even an interrupted request can have affected peers.
            self.detect_attempted = True
            try:
                written = os.write(fd, b"detect\n")
            except (KeyboardInterrupt, InterruptedError):
                # A signal may arrive after the driver has processed the command.
                self.scanned_status = identity
                raise
            if written != 7:
                raise OSError(errno.EIO, "Short DRM detect write", str(path))
            self.scanned_status = identity
        finally:
            os.close(fd)
        self._trigger_amdgpu_hotplug()

    def _trigger_amdgpu_hotplug(self) -> bool:
        """Ask amdgpu DC to re-read DDC/edid_override via its sibling trigger_hotplug node."""
        trigger_path = self.path.with_name("trigger_hotplug")
        try:
            info = trigger_path.lstat()
        except OSError:
            return False
        if not stat.S_ISREG(info.st_mode):
            return False
        if _connector_driver(self.connector, drm_base=self.drm_base) != "amdgpu":
            return False
        if _node(self.path) != self.identity:
            raise ValueError(f"The override endpoint changed for {self.connector}")
        flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(trigger_path, flags)
        except OSError as exc:
            logger.debug("Cannot open %s for amdgpu hotplug re-detect: %s", trigger_path, exc)
            return False
        try:
            if _identity(os.fstat(fd)) != _identity(info):
                raise ValueError(f"The DRM trigger_hotplug endpoint changed for {self.connector}")
            # amdgpu_dm_debugfs.c:parse_write_buffer_into_params copies 42 bytes from user buf
            # regardless of write(2) count; keep 48 mapped bytes behind the 2-byte view.
            backed = b"1\n" + (b"\x00" * 46)
            try:
                written = os.write(fd, memoryview(backed)[:2])
            except OSError as exc:
                if exc.errno in (errno.EINVAL, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EACCES, errno.EPERM):
                    logger.debug(
                        "Skipping amdgpu trigger_hotplug on %s (%s); relying on status detect",
                        self.connector,
                        exc,
                    )
                    return False
                raise
            if written != 2:
                raise OSError(errno.EIO, "Short DRM trigger_hotplug write", str(trigger_path))
            return True
        finally:
            os.close(fd)

    def _observed(self, *, cleared: bool, allow_empty: bool = False) -> bytes | None:
        """Linux 6.1 can clear the DRM property along with the override."""
        try:
            return self.current()
        except _EmptyEdid:
            if not (cleared or allow_empty) or not connector_connected(self.connector, drm_base=self.drm_base):
                raise
            if cleared and self.read() is not None:
                raise ValueError(f"Override changed during reset for {self.connector}") from None
            return None

    def activate(
        self, desired: bytes, *, prior: bytes, override: bytes | None, detect_if_equal: bool = False,
    ) -> None:
        """Require the exact property after any requested mode scan."""
        allow_empty = override is None or prior == b""
        active = self._observed(cleared=override is None, allow_empty=allow_empty)
        if active is None:
            # Once the driver has cleared the old property, seeing it again is a new change.
            active = self._observed(cleared=override is None, allow_empty=allow_empty)
            if active is not None and active != desired:
                raise ValueError(f"The DRM property changed after clearing {self.connector}")
        # Linux 6.1 can mirror a payload before the driver detects modes.
        # A matching earlier stage or interrupted restore also needs a scan.
        if active == desired and not detect_if_equal:
            return
        if active not in (None, prior, desired) or self.read() != override:
            raise ValueError(f"Display or override changed before reprobe for {self.connector}")
        # A write may still be publishing the requested EDID. A reset can clear
        # the property first. Never let detection mask an unrelated readback.
        expected_current: tuple[bytes, ...]
        if active == desired:
            expected_current = (desired,)
        elif override is None and active is not None:
            expected_current = (active, b"", desired)
        else:
            expected_current = (active or b"", desired)
        self.detect(override, expected_current=expected_current)
        deadline = time.monotonic() + _reprobe_timeout()
        while True:
            active = self._observed(cleared=override is None, allow_empty=allow_empty)
            if active == desired:
                if _confirm_link_bad(self.connector, self.drm_base):
                    self.link_wedged = True
                    if override is not None:
                        _quarantine.record_quarantine(
                            self.connector, desired, reason="DRM link_status=Bad", drm_base=self.drm_base,
                        )
                    raise OSError(
                        f"DRM link training failed on {self.connector} (link_status=Bad). "
                        "Rolling back override immediately."
                    )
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
        *,
        allow_experimental: bool = False,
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
        if allow_experimental:
            _validate_recovery(
                original, previous, data, activate, baseline, for_write=bool(data), allow_experimental=True,
            )
        else:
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

    def check_prepared(self, snapshot: OverrideSnapshot) -> None:
        """Recheck the live target after backup I/O or a peer's mode scan."""
        if self.property_before_write(snapshot.applied) != snapshot.original:
            raise ValueError(f"Display changed during preparation for {self.connector}")
        if snapshot.activate:
            self.check_force()
        if self.read() != snapshot.previous:
            raise ValueError(f"Override changed during preparation for {self.connector}")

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
        if require_active and _confirm_link_bad(self.connector, self.drm_base):
            self.link_wedged = True
            if snapshot.applied:
                _quarantine.record_quarantine(
                    self.connector, snapshot.applied, reason="DRM link_status=Bad", drm_base=self.drm_base,
                )
            raise OSError(
                f"DRM link training failed on {self.connector} (link_status=Bad). Refusing to keep override."
            )
        # Reset may immediately expose the original physical EDID.
        if current not in (snapshot.original, snapshot.applied) and (
            snapshot.applied or _display_identity(current) != _display_identity(snapshot.original)
        ):
            raise ValueError(f"The connected display changed for {self.connector}")

    def verify_restored(self, snapshot: OverrideSnapshot) -> None:
        expected_slot = snapshot.original if self.emergency_baseline_replayed else snapshot.previous
        if self.current() != snapshot.original or self.read() != expected_slot:
            raise OSError(f"Active EDID or override restoration failed for {self.connector}")

    def restore_scan_peer(
        self, snapshot: OverrideSnapshot, status_endpoint: tuple[int, int], restage: list[OverrideSnapshot] | None,
    ) -> None:
        """A shared scan may activate the old staged slot before this peer's requested edit."""
        previous = snapshot.previous
        if previous is None or self.status_identity() != status_endpoint:
            raise ValueError(f"The reviewed status endpoint changed for {self.connector}")
        self.scanned_status = status_endpoint
        self.require_override(previous)
        active = self.current()
        if active == snapshot.original:
            self.require_override(previous)
            return
        if active != previous:
            raise ValueError(f"The connected display changed for {self.connector}")
        self.check_force()
        # Only the saved slot could have been activated. Exclude the unsent candidate
        # from recovery and rescan the native mode even if reset immediately mirrors it.
        self.restore(replace(snapshot, applied=previous), rollback=True, require_active=True, restage=restage)

    def restore(
        self,
        snapshot: OverrideSnapshot,
        *,
        failed_write: bytes | None = None,
        rollback: bool = False,
        require_active: bool = False,
        reviewed: OverrideStatus | None = None,
        restage: list[OverrideSnapshot] | None = None,
        force_detect: bool = False,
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
            current = self._read_interrupted() if failed_write is not None else self.read()
        # Explicit undo needs the same connected port as its preview, even
        # when a staged write has no previous payload to replay. Compensation
        # can still remove our own trial after an unplug.
        if not rollback and not connector_connected(self.connector, drm_base=self.drm_base):
            raise ValueError(f"Connector {self.connector} is not connected")
        if reviewed is not None:
            if verify_property:
                self.check_force()
            if current != reviewed.override or self.current() != reviewed.original:
                raise ValueError(f"The reviewed override or DRM property changed for {self.connector}")
            self.require_override(current)
        restored = current == snapshot.previous
        cleared = current is None
        if restored and not verify_property:
            return
        _check_restore_slot(snapshot, current, failed_write=failed_write)
        # Never put a stored EDID on a replacement display. Removing our own
        # override remains safe even if the connector was unplugged.
        replay_active = False
        # A reset may mirror native bytes before the driver refreshes its
        # modes. Only a changed live payload that reached detect needs this
        # extra scan. In particular, don't retry a denied apply on rollback.
        scanned_change = (
            snapshot.activate and snapshot.original != snapshot.applied
            and (not rollback or self.scanned_status is not None or force_detect)
        )
        if snapshot.previous is not None:
            try:
                base_ref = snapshot.baseline or snapshot.original
                if rollback:
                    from ._capabilities import check_cid_match
                    from .parser import parse_edid
                    from .validation import validate_draft

                    validate_driver_capacity(self.connector, snapshot.previous, drm_base=self.drm_base)
                    validate_complete_edid(base_ref)
                    validate_complete_edid(snapshot.previous)
                    if (
                        base_ref[8:16] != snapshot.previous[8:16]
                        or base_ref[18:20] != snapshot.previous[18:20]
                        or (base_ref[20] ^ snapshot.previous[20]) & 128
                    ):
                        raise ValueError(
                            f"Previous override identity, EDID version or interface differs from {self.connector}"
                        )
                    check_cid_match(parse_edid(base_ref), parse_edid(snapshot.previous))
                    validate_draft(snapshot.previous)
                    try:
                        _validate_connector_recovery(
                            self.connector, base_ref, snapshot.previous, drm_base=self.drm_base,
                        )
                    except ValueError as exc:
                        logger.warning(
                            "Replaying previous working override on %s despite strict policy check failure: %s",
                            self.connector, exc,
                        )
                else:
                    _validate_connector_recovery(
                        self.connector, base_ref, snapshot.previous, drm_base=self.drm_base,
                    )
                actual = self.current()
                if reviewed is not None and actual != reviewed.original:
                    raise ValueError(f"The reviewed DRM property changed for {self.connector}")
                _check_restore_display(snapshot, actual)
                if actual == snapshot.baseline:
                    prior = actual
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
                    actual = snapshot.baseline
                    prior = actual
                    current = None
                except BaseException:
                    # If the reset failed and the original active state persists,
                    # retain the corresponding override so undo remains retryable.
                    if self._observed(cleared=True) == snapshot.applied and self.read() is None:
                        try:
                            validate_candidate(snapshot.baseline, snapshot.applied)
                        except ValidationError:
                            validate_candidate(snapshot.baseline, snapshot.applied, allow_experimental=True)
                        # A delayed reprobe can expose another display during validation.
                        if self._observed(cleared=True) == snapshot.applied:
                            self.replay(snapshot.applied, expected=None, active=snapshot.applied)
                    raise
            if verify_property and snapshot.previous != snapshot.original and actual != snapshot.original:
                # A different override was staged but inactive before the trial.
                # Restore the physical property before staging that override again.
                deferred = False
                try:
                    self.send(None)
                    self.activate(
                        snapshot.original, prior=actual, override=None,
                        detect_if_equal=(scanned_change or force_detect) and actual == snapshot.applied,
                    )
                finally:
                    visible = self._observed(cleared=True)
                    if visible is not None and visible in (actual, snapshot.original) and self.read() is None:
                        if restage is not None and visible == snapshot.original:
                            restage.append(snapshot)
                            deferred = True
                        else:
                            self.replay(snapshot.previous, expected=None, active=visible)
                if deferred:
                    return
                restored = True
            # A retry can find both properties restored even though the
            # earlier scan failed. A manual live undo still requests one.
            # During a failed write the original may never have changed.
            replay_active = snapshot.previous == snapshot.original and (not rollback or actual != snapshot.original)
            if verify_property and replay_active and not restored:
                self.check_force()
        if not restored:
            if snapshot.previous is None:
                if scanned_change:
                    try:
                        before_reset = self.current()
                        if reviewed is not None and before_reset != reviewed.original:
                            raise ValueError(f"The reviewed DRM property changed for {self.connector}")
                        _check_restore_display(snapshot, before_reset)
                    except (OSError, ValueError):
                        # Never leave our trial staged for a replacement screen.
                        # A changed or unreadable display cannot authorize a scan.
                        if rollback:
                            self.require_override(current)
                            self.send(None)
                        raise
                    replay_active = before_reset == snapshot.applied
                    self.require_override(current)
                self.send(None)
            else:
                self.replay(snapshot.previous, expected=current, active=actual)
        if verify_property:
            if snapshot.previous in (None, snapshot.original):
                try:
                    self.activate(
                        snapshot.original,
                        prior=prior,
                        override=snapshot.previous,
                        detect_if_equal=replay_active or (force_detect and snapshot.activate),
                    )
                except OSError:
                    # Part 8: Emergency Baseline Replay when reset leaves 0-byte EDID on a connected port.
                    if (
                        rollback
                        and snapshot.previous is None
                        and connector_connected(self.connector, drm_base=self.drm_base)
                        and self.read() is None
                        and self._observed(cleared=True) is None
                    ):
                        self.send(snapshot.original)
                        self.activate(
                            snapshot.original, prior=b"", override=snapshot.original, detect_if_equal=True,
                        )
                        self.emergency_baseline_replayed = True
                        logger.warning(
                            "Native EDID did not return after reset on %s; replayed captured baseline EDID "
                            "to keep the display active. The baseline EDID remains in the override slot; "
                            "run `sudo edid-wizard clear-override %s --dry-run` after physical DDC recovers "
                            "and before running `persist` or `restore-override`.",
                            self.connector,
                            self.connector,
                        )
                    else:
                        raise
            self.verify_restored(snapshot)


@contextmanager
def _locked(
    connector: str, drm_base: str, debug_base: str, *, read_only: bool = False, reprobe: ReprobeReview | None = None,
    expected_endpoint: tuple[int, int] | None = None,
) -> Iterator[_Endpoint]:
    path = _override_path(connector, debug_base)
    identity = _node(path)
    if (
        reprobe is not None and (reprobe.connector != connector or reprobe.endpoint != identity)
        or expected_endpoint is not None and expected_endpoint != identity
    ):
        raise ValueError(f"The reviewed override endpoint changed for {connector}")
    flags = os.O_RDONLY if read_only else os.O_RDWR
    flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        _lock(fd)
        if identity != _identity(os.fstat(fd)):
            raise ValueError(f"Override endpoint changed for {connector}")
        yield _Endpoint(connector, drm_base, path, fd, identity, reprobe)
    finally:
        os.close(fd)


_RelightEntry = tuple[str, _relight.PreTrialDisplayState | None, str, bool]


def _watchdog_timeout_seconds(trial_timeout: float | None) -> float:
    if trial_timeout is None:
        return 90.0
    return max(float(trial_timeout) + 45.0, 90.0)


def _run_relight_queue(queue: list[_RelightEntry]) -> set[str]:
    reverted_mode_switches: set[str] = set()
    for connector, pre_state, drm_base, wedged in queue:
        try:
            actions = _relight.recover_display_output(
                connector,
                pre_state,
                drm_base=drm_base,
                link_wedged=wedged,
                quiescent_seconds=3.0 if (os.path.abspath(drm_base) == "/sys/class/drm" and wedged) else 0.0,
            )
            if isinstance(actions, list) and any(
                isinstance(act, str) and act.startswith("reverted_mode_switch:") for act in actions
            ):
                reverted_mode_switches.add(connector)
        except BaseException as exc:
            logger.warning("Post-rollback relight failed for %s: %s", connector, exc)
    return reverted_mode_switches


def _warn_guard_unarmed(connector: str) -> None:
    logger.warning(
        "Volatile live-override udev guard was not armed for %s; unplug or monitor swap will not "
        "automatically clear this temporary override.",
        connector,
    )


class _TrialKeep:
    """Callable keep() handle that also records compositor mode switches for rollback/watchdog."""

    def __init__(
        self,
        keep_fn: Callable[[], None],
        record_mode_switch_fn: Callable[[Mapping[str, Any]], bool],
        *,
        clear_mode_switch_fn: Callable[[str], bool] | None = None,
        reverted_mode_switches: set[str] | None = None,
    ) -> None:
        self._keep_fn = keep_fn
        self._record_mode_switch_fn = record_mode_switch_fn
        self._clear_mode_switch_fn = clear_mode_switch_fn
        self.reverted_mode_switches: set[str] = (
            reverted_mode_switches if reverted_mode_switches is not None else set()
        )

    def __call__(self) -> None:
        self._keep_fn()

    def record_mode_switch(self, entry: Mapping[str, Any]) -> bool:
        """Persist validated compositor mode-switch rollback metadata on the active trial and watchdog."""
        return self._record_mode_switch_fn(entry)

    def clear_mode_switch(self, connector: str) -> bool:
        """Clear pre-recorded compositor mode-switch metadata after a definitive non-timeout failure."""
        if self._clear_mode_switch_fn is None:
            return False
        return self._clear_mode_switch_fn(connector)


def record_trial_mode_switch(keep: Callable[[], None], entry: Mapping[str, Any]) -> bool:
    """Record a compositor mode switch on an active trial's keep handle if supported."""
    recorder = getattr(keep, "record_mode_switch", None)
    if callable(recorder):
        return bool(recorder(entry))
    return False


def clear_trial_mode_switch(keep: Callable[[], None], connector: str) -> bool:
    """Clear pre-recorded compositor mode-switch metadata on an active trial's keep handle if supported."""
    cleaner = getattr(keep, "clear_mode_switch", None)
    if callable(cleaner):
        return bool(cleaner(connector))
    return False


@contextmanager
def _protected(
    devices: dict[str, _Endpoint],
    snapshots: list[OverrideSnapshot],
    *,
    trial: bool = False,
    already_written: bool = False,
    scan: Callable[[], None] | None = None,
    check_peers: Callable[[], None] | None = None,
    trial_timeout: float | None = None,
    watchdog_dir: str | None = None,
    session_context: Mapping[str, Any] | None = None,
    clear_quarantine: bool = False,
    relight_queue: list[_RelightEntry] | None = None,
    reverted_mode_switches: set[str] | None = None,
) -> Iterator[Callable[[], None]]:
    """Arm compensation before the first command and retain it through trial I/O."""
    # A prepared snapshot alone never authorizes undo. Track slot commands
    # separately from scans that can activate an already-staged peer.
    changed = {s.connector for s in snapshots} if already_written else set()
    peers = {
        s.connector: devices[s.connector].status_identity()
        for s in snapshots
        if not already_written and s.activate and s.previous is not None and s.previous != s.original
        and (len(snapshots) > 1 or s.previous == s.applied)
    }
    pending: tuple[OverrideSnapshot, bytes] | None = None
    committed = False
    exited = False
    retained = not trial
    pre_trial_lock = threading.Lock()
    pre_trial_state: _relight.PreTrialDisplayState | None = None
    trial_connectors = frozenset(s.connector for s in snapshots)
    watchdog = _watchdog.TrialWatchdogHandle(active=False)
    active_trial = trial and any(s.activate for s in snapshots)
    if active_trial and snapshots:
        first_target = devices[snapshots[0].connector]
        drm_base = getattr(first_target, "drm_base", _DRM)
        debug_base = str(first_target.path.parent.parent.parent) if hasattr(first_target, "path") else _DEBUG
        if isinstance(drm_base, str):
            pre_trial_state = _relight.capture_pre_trial_state(
                [s.connector for s in snapshots],
                drm_base=drm_base,
                session_context=session_context,
            )
            watchdog = _watchdog.arm_trial_watchdog(
                snapshots,
                timeout_seconds=_watchdog_timeout_seconds(trial_timeout),
                drm_base=drm_base,
                debug_base=debug_base,
                watchdog_dir=watchdog_dir,
                pre_trial_state=pre_trial_state,
            )
    if clear_quarantine and not already_written and scan is None:
        for snapshot in snapshots:
            if snapshot.applied:
                target = devices[snapshot.connector]
                target_drm = getattr(target, "drm_base", _DRM)
                if isinstance(target_drm, str):
                    _quarantine.clear_quarantine(snapshot.connector, snapshot.applied, drm_base=target_drm)

    def verify(*, require_active: bool = False) -> None:
        for snapshot in snapshots:
            target = devices[snapshot.connector]
            if snapshot.activate:
                target.check_force()
            target.verify(snapshot, require_active=require_active)
            if already_written and snapshot.activate and not require_active:
                target.scanned_status = target.status_identity()
        if check_peers is not None:
            check_peers()

    def keep() -> None:
        nonlocal retained
        verify(require_active=True)
        retained = True

    def record_mode_switch(entry: Mapping[str, Any]) -> bool:
        nonlocal pre_trial_state
        if not active_trial:
            return False
        validated = _relight.validate_mode_switch_entry(entry)
        if validated is None or validated["connector"] not in trial_connectors:
            return False
        with pre_trial_lock:
            if committed or exited:
                return False
            updated_pre = False
            if pre_trial_state is not None:
                merged = _relight.merge_mode_switch_entries(pre_trial_state.mode_switches, validated)
                if merged is None:
                    return False
                pre_trial_state = replace(pre_trial_state, mode_switches=merged)
                updated_pre = True
            wd_recorded = _watchdog.record_watchdog_mode_switch(watchdog, validated)
            return wd_recorded or updated_pre

    def clear_mode_switch(connector: str) -> bool:
        nonlocal pre_trial_state
        if not active_trial or connector not in trial_connectors:
            return False
        with pre_trial_lock:
            if committed or exited:
                return False
            cleared_pre = False
            if pre_trial_state is not None and pre_trial_state.mode_switches:
                remaining = tuple(
                    item for item in pre_trial_state.mode_switches if item.get("connector") != connector
                )
                if len(remaining) != len(pre_trial_state.mode_switches):
                    pre_trial_state = replace(pre_trial_state, mode_switches=remaining)
                    cleared_pre = True
            wd_cleared = _watchdog.clear_watchdog_mode_switch(watchdog, connector)
            return wd_cleared or cleared_pre

    reverted_ms_target = reverted_mode_switches if reverted_mode_switches is not None else set()

    try:
        if scan is not None:
            scan()
        elif not already_written:
            for snapshot in snapshots:
                target = devices[snapshot.connector]
                if len(snapshots) > 1:
                    target.check_prepared(snapshot)
                command = snapshot.previous != (snapshot.applied or None)
                if command or (trial and not snapshot.activate and snapshot.original != snapshot.applied):
                    changed.add(snapshot.connector)
                visible = snapshot.original
                if snapshot.baseline is not None:
                    # A current cap can hide both the original capabilities and a
                    # monitor swap. Prove the saved baseline on the live connector
                    # before sending the replacement, under this same lock.
                    pending = snapshot, b""
                    target.send(None)
                    target.activate(snapshot.baseline, prior=visible, override=None)
                    visible = snapshot.baseline
                    current = target.property_before_write(snapshot.applied)
                    target.check_force()
                    if current != visible or target.read() is not None:
                        raise ValueError(f"The original display changed before applying to {target.connector}")
                if command:
                    pending = snapshot, snapshot.applied
                    target.send(snapshot.applied or None)
                    pending = None
                if snapshot.activate:
                    target.activate(
                        snapshot.applied, prior=visible, override=snapshot.applied, detect_if_equal=True,
                    )
        verify()
        yield _TrialKeep(
            keep,
            record_mode_switch,
            clear_mode_switch_fn=clear_mode_switch,
            reverted_mode_switches=reverted_ms_target,
        )
        if trial and retained:
            verify(require_active=True)
        with pre_trial_lock:
            committed = retained
        if committed:
            watchdog.commit()
    finally:
        with pre_trial_lock:
            exited = True
            final_pre_trial_state = pre_trial_state
        # A shared scan can activate a staged peer only on the same DRM card.
        scanned_cards = {extract_card_number(name) for name, target in devices.items() if target.detect_attempted}
        if not committed and (changed or scanned_cards or not any(s.activate for s in snapshots)):
            failures: dict[str, str] = {}
            # A later undo scan can re-activate a peer's staged slot. Finish the
            # native scans under the group locks before putting those slots back.
            restage: list[OverrideSnapshot] | None = [] if len(snapshots) > 1 else None
            for prior in reversed(snapshots):
                try:
                    target = devices[prior.connector]
                    if prior.connector in changed:
                        target.restore(
                            prior,
                            failed_write=pending[1] if pending is not None and prior is pending[0] else None,
                            rollback=True,
                            require_active=trial and bool(prior.applied),
                            restage=restage,
                        )
                        if target.emergency_baseline_replayed:
                            object.__setattr__(prior, "emergency_baseline_replayed", True)
                    elif prior.connector in peers and extract_card_number(prior.connector) in scanned_cards:
                        target.restore_scan_peer(prior, peers[prior.connector], restage)
                except BaseException as exc:
                    # Part 5: If force-state blocked detect during rollback, ensure our slot is cleared.
                    try:
                        target = devices[prior.connector]
                        if (
                            prior.connector in changed
                            and prior.previous is None
                            and prior.applied
                            and target.read() == prior.applied
                        ):
                            target.send(None)
                    except BaseException:
                        pass
                    failures[prior.connector] = f"{prior.connector} ({exc}), backup {prior.backup_path}"
            for prior in restage or ():
                try:
                    target = devices[prior.connector]
                    assert prior.previous is not None
                    target.check_force()
                    target.replay(prior.previous, expected=None, active=prior.original)
                    target.verify_restored(prior)
                except BaseException as exc:
                    failures[prior.connector] = f"{prior.connector} ({exc}), backup {prior.backup_path}"
            # Part 4 & 10: Schedule escalating compositor/DPMS/VT relight ladder after rollback.
            # When relight_queue is supplied, the caller runs it after releasing debugfs locks.
            if active_trial:
                pending_relight: list[_RelightEntry] = []
                for prior in reversed(snapshots):
                    target = devices[prior.connector]
                    drm_base = getattr(target, "drm_base", None)
                    if isinstance(drm_base, str):
                        wedged = getattr(target, "link_wedged", False) is True
                        pending_relight.append((prior.connector, final_pre_trial_state, drm_base, wedged))
                if relight_queue is not None:
                    relight_queue.extend(pending_relight)
                else:
                    reverted_ms_target.update(_run_relight_queue(pending_relight))
            # A single compensated target was verified by restore(). A scan can
            # affect other connectors, even when every override already matched.
            restored: set[str] = set()
            if trial and (not changed or len(snapshots) > 1):
                for prior in snapshots:
                    if prior.connector not in failures:
                        try:
                            devices[prior.connector].verify_restored(prior)
                            restored.add(prior.connector)
                        except BaseException as exc:
                            failures[prior.connector] = f"{prior.connector} ({exc}), backup {prior.backup_path}"
            if failures:
                watchdog.disarm_reverted()
                error = OverrideRollbackError("Rollback incomplete. " + " | ".join(failures.values()))
                error.snapshots = tuple(snapshots)
                error.restored_connectors = frozenset(restored)
                raise error
            watchdog.disarm_reverted()
            if check_peers is not None:
                check_peers()
        elif not committed:
            watchdog.disarm_reverted()


def _verify_snapshot_set(snapshots: list[OverrideSnapshot]) -> None:
    """A later backup must not invalidate an earlier member before the first command."""
    for snapshot in snapshots:
        if load_override_snapshot(snapshot.backup_path) != snapshot:
            raise OSError(f"Override snapshot failed verification at {snapshot.backup_path}")


@contextmanager
def _operation(
    edits: list[DisplayEdit],
    *,
    backup_dir: str | None,
    drm_base: str,
    debug_base: str,
    expected_baseline: bytes | None = None,
    expected_endpoint: tuple[int, int] | None = None,
    reprobe: ReprobeReview | None = None,
    trial: bool = False,
    activate: bool = False,
    trial_timeout: float | None = None,
    watchdog_dir: str | None = None,
    session_context: Mapping[str, Any] | None = None,
    clear_quarantine: bool = False,
    allow_experimental: bool = False,
) -> Iterator[tuple[list[OverrideSnapshot], Callable[[], None]]]:
    """Lock in stable order. Complete every snapshot before writing any display."""
    if type(activate) is not bool:
        raise ValueError("activate must be a boolean")
    connectors = [edit.connector for edit in edits]
    if len(set(connectors)) != len(connectors):
        raise ValueError("A batch cannot contain duplicate connectors")
    for edit in edits:
        validate_driver_capacity(edit.connector, edit.candidate, drm_base=drm_base)
    relight_queue: list[_RelightEntry] = []
    reverted_mode_switches: set[str] = set()
    try:
        with ExitStack() as locks:
            devices = {
                name: locks.enter_context(
                    _locked(name, drm_base, debug_base, reprobe=reprobe, expected_endpoint=expected_endpoint)
                )
                for name in sorted(connectors)
            }
            if len(edits) > 1:
                # Reject stale group reviews before creating even the first backup.
                for edit in edits:
                    if edit.expected_override is not None:
                        devices[edit.connector].require_override(edit.expected_override or None)
            prep_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
            snapshots = [
                devices[edit.connector].prepare(
                    edit.candidate, edit.original, backup_dir, activate, edit.expected_override, expected_baseline,
                    **prep_kw,
                )
                for edit in edits
            ]
            if len(snapshots) > 1:
                _verify_snapshot_set(snapshots)
            # Verify every member before the first command. Groups repeat this at
            # each target because a peer's scan can change its state.
            for snapshot in snapshots:
                devices[snapshot.connector].check_prepared(snapshot)
            with _protected(
                devices,
                snapshots,
                trial=trial,
                trial_timeout=trial_timeout,
                watchdog_dir=watchdog_dir,
                session_context=session_context,
                clear_quarantine=clear_quarantine,
                relight_queue=relight_queue,
                reverted_mode_switches=reverted_mode_switches,
            ) as keep:
                yield snapshots, keep
    finally:
        reverted_mode_switches.update(_run_relight_queue(relight_queue))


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
    clear_quarantine: bool = False,
    allow_experimental: bool = False,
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
    if not clear_quarantine:
        _quarantine.check_not_quarantined(connector, data, clear=False, drm_base=drm_base)
    op_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
    with _operation(
        [DisplayEdit(connector, expected_original, data, expected_override)],
        backup_dir=backup_dir,
        drm_base=drm_base,
        debug_base=debug_base,
        expected_baseline=expected_baseline,
        activate=activate,
        clear_quarantine=clear_quarantine,
        **op_kw,
    ) as (snapshots, _):
        snapshot = snapshots[0]
    if not _live_guard.arm_live_override_guard(
        connector, snapshot.original, data, drm_base=drm_base, debug_base=debug_base,
    ):
        _warn_guard_unarmed(connector)
    return snapshot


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
    expected_override: bytes | None = None,
    reprobe: ReprobeReview | None = None,
    trial_timeout: float | None = None,
    watchdog_dir: str | None = None,
    clear_quarantine: bool = False,
    session_context: Mapping[str, Any] | None = None,
    allow_experimental: bool = False,
) -> Iterator[tuple[OverrideSnapshot, Callable[[], None]]]:
    """Keep one lock from preflight through the final readback or verified undo.

    Use expected_override=b"" to require an empty slot. None omits that assertion.
    Each live write requests a guarded mode scan. Even staging-only trials
    can be kept only when the DRM property matches at confirmation and exit.
    Prompt output, input and all messages that may fail belong inside the context.
    """
    _require_confirm(confirm)
    validate_connector(connector)
    _validate_input(data)
    require_root("write_trial")
    if not clear_quarantine:
        _quarantine.check_not_quarantined(connector, data, clear=False, drm_base=drm_base)
    if reprobe is not None and (
        not activate or expected_original != reprobe.current.original
        or data != reprobe.current.override or expected_override != data
    ):
        raise ValueError("A staged mode scan requires the exact reviewed EDID and override")
    kept = False
    op_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
    with _operation(
        [DisplayEdit(connector, expected_original, data, expected_override)],
        reprobe=reprobe,
        backup_dir=backup_dir,
        drm_base=drm_base,
        debug_base=debug_base,
        activate=activate,
        trial=True,
        trial_timeout=trial_timeout,
        watchdog_dir=watchdog_dir,
        session_context=session_context,
        clear_quarantine=clear_quarantine,
        **op_kw,
    ) as (snapshots, keep):
        snapshot = snapshots[0]

        def keep_and_record() -> None:
            nonlocal kept
            keep()
            kept = True

        yield snapshot, _TrialKeep(
            keep_and_record,
            lambda entry: record_trial_mode_switch(keep, entry),
            clear_mode_switch_fn=lambda conn: clear_trial_mode_switch(keep, conn),
            reverted_mode_switches=getattr(keep, "reverted_mode_switches", None),
        )
    if kept and not _live_guard.arm_live_override_guard(
        connector, snapshot.original, data, drm_base=drm_base, debug_base=debug_base,
    ):
        _warn_guard_unarmed(connector)


def _disconnected_slot(target: _Endpoint, status_endpoint: tuple[int, int], expected: bytes | None) -> bool:
    """Require the reviewed slot and disconnected port to agree across both reads."""
    status = Path(target.drm_base) / target.connector / "status"

    def still_disconnected() -> bool:
        return _read_file(status, 64) == b"disconnected\n" and target.status_identity() == status_endpoint

    target.require_override(expected)
    if not still_disconnected():
        return False
    # Recheck ownership after reading status. A hotplug or a
    # replacement status node can also occur while reopening the slot.
    target.require_override(expected)
    return still_disconnected()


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
        if not _disconnected_slot(endpoint, identity, installed):
            return False
        endpoint.send(None)
        return True


def review_reprobe(
    connector: str, *, drm_base: str = _DRM, debug_base: str = _DEBUG,
) -> ReprobeReview:
    """Read the target and reject scans that could silently clear a forced connector."""
    with _locked(connector, drm_base, debug_base, read_only=True) as target:
        return _reprobe_review(target, debug_base)


def _reprobe_review(target: _Endpoint, debug_base: str) -> ReprobeReview:
    connector, drm_base = target.connector, target.drm_base
    status_endpoint = target.status_identity()
    current = override_status(connector, drm_base=drm_base, debug_base=debug_base, allow_empty=True)
    if not current.connected:
        raise ValueError(f"Cannot verify a connected display on {connector}")
    # A reset can leave no reported EDID until the next scan. Only an
    # empty slot can be scanned without an original for supervised undo.
    if current.override is not None and current.activation_issue:
        raise ValueError(f"Cannot safely test the staged override on {connector}. {current.activation_issue}")
    target.check_force()
    if (target._observed(cleared=current.override is None) or b"") != current.original:
        raise ValueError(f"The DRM property changed while reviewing {connector}")
    target.require_override(current.override)
    if target.status_identity() != status_endpoint:
        raise ValueError(f"The DRM status endpoint changed while reviewing {connector}")
    return ReprobeReview(connector, target.identity, status_endpoint, current)


def reprobe_empty(
    connector: str,
    *,
    reviewed: ReprobeReview,
    confirm: bool = False,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
) -> OverrideStatus:
    """Request a single detect with no staged bytes. Nonempty slots require write_trial."""
    _require_confirm(confirm)
    validate_connector(connector)
    current = reviewed.current
    if not current.connected or current.connection_unknown or current.override is not None:
        raise ValueError("A standalone scan requires a connected display and a reviewed empty override")
    require_root("reprobe")
    with _locked(connector, drm_base, debug_base, read_only=True, reprobe=reviewed) as target:
        return _reprobe_empty(target, debug_base, current.original)


def _reprobe_empty(target: _Endpoint, debug_base: str, original: bytes) -> OverrideStatus:
    result = _scan_empty(target, debug_base, original)
    # A reset may have left no trustworthy identity until this scan.
    try:
        prior = _display_identity(original)
    except ValueError:
        return result
    if prior != _display_identity(result.original):
        raise ValueError(f"The connected display changed during the mode scan on {target.connector}")
    return result


def _scan_empty(target: _Endpoint, debug_base: str, expected: bytes) -> OverrideStatus:
    """Detect once while holding the override lock, then require stable independent readbacks."""
    connector = target.connector
    target.detect(None, expected_current=(expected,))
    deadline = time.monotonic() + _reprobe_timeout()
    while target._observed(cleared=True) is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise OSError(f"No EDID returned after the mode scan on {connector}. Check the connector.")
        time.sleep(min(0.05, remaining))
    result = override_status(connector, drm_base=target.drm_base, debug_base=debug_base)
    if not result.connected or result.override is not None:
        raise ValueError(f"Display connection or override changed during the mode scan on {connector}")
    validate_complete_edid(result.original)
    target.require_override(None)
    return result


def _check_empty_peer(target: _Endpoint, expected: OverrideStatus) -> None:
    """Keep a scan-only peer pinned without ever programming its override slot."""
    target.check_force()
    if target.recovery_property() != expected.original:
        raise ValueError(f"The DRM property changed during the group scan on {target.connector}")
    target.require_override(None)


@contextmanager
def reprobe_group(
    reviewed: tuple[ReprobeReview, ...],
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    trial_timeout: float | None = None,
    watchdog_dir: str | None = None,
    session_context: Mapping[str, Any] | None = None,
) -> Iterator[tuple[tuple[OverrideStatus, ...], list[OverrideSnapshot], Callable[[], None]]]:
    """Scan in review order. Only staged overrides participate in supervised undo."""
    _require_confirm(confirm)
    require_root("reprobe_group")
    if not isinstance(reviewed, tuple) or not all(
        isinstance(item, ReprobeReview) and isinstance(item.connector, str) and isinstance(item.current, OverrideStatus)
        and isinstance(item.current.original, bytes)
        and (item.current.override is None or isinstance(item.current.override, bytes))
        for item in reviewed
    ):
        raise ValueError("A group scan needs an ordered review for each connector")
    names = tuple(item.connector for item in reviewed)
    by_name = {item.connector: item for item in reviewed}
    relight_queue: list[_RelightEntry] = []
    try:
        with _group_targets(names, drm_base, debug_base, read_only=False, reprobes=by_name) as devices:
            # Check every review under the group locks before creating even the first backup.
            for item in reviewed:
                if _reprobe_review(devices[item.connector], debug_base) != item:
                    raise ValueError(f"Reviewed display or override changed on {item.connector}. Repeat the dry run.")
            staged = {}
            for item in reviewed:
                override = item.current.override
                if override is not None:
                    staged[item.connector] = devices[item.connector].prepare(
                        override, item.current.original, backup_dir, True, expected_override=override,
                    )
            snapshots = list(staged.values())
            _verify_snapshot_set(snapshots)
            # A later backup can disturb an earlier peer, including a connector with no EDID yet.
            for item in reviewed:
                target = devices[item.connector]
                if item.connector in staged:
                    target.check_prepared(staged[item.connector])
                else:
                    _check_empty_peer(target, item.current)

            after: dict[str, OverrideStatus] = {}

            def scan() -> None:
                for item in reviewed:
                    name = item.connector
                    target = devices[name]
                    current = item.current
                    if current.override is None:
                        after[name] = _reprobe_empty(target, debug_base, current.original)
                    else:
                        target.check_prepared(staged[name])
                        target.activate(
                            current.override, prior=current.original, override=current.override, detect_if_equal=True,
                        )
                        after[name] = _reprobe_review(target, debug_base).current
                        if not after[name].active or after[name].override != current.override:
                            raise ValueError(f"The staged override did not become active on {name}")

            def check_peers() -> None:
                for name, status in after.items():
                    if name not in staged:
                        _check_empty_peer(devices[name], status)

            with _protected(
                devices,
                snapshots,
                trial=True,
                scan=scan,
                check_peers=check_peers,
                trial_timeout=trial_timeout,
                watchdog_dir=watchdog_dir,
                session_context=session_context,
                relight_queue=relight_queue,
            ) as keep:
                yield tuple(after[name] for name in names), snapshots.copy(), keep
    finally:
        _run_relight_queue(relight_queue)


def _bypass_review(target: _Endpoint) -> BypassReview:
    # Bind the status node before clearing the slot. The subsequent detect
    # must use the same endpoint, even if its replacement reports identical bytes.
    status_endpoint = target.status_identity()
    target.scanned_status = status_endpoint
    original = target.recovery_property()
    previous = target.read()
    if previous is None:
        raise ValueError(f"No override to bypass on {target.connector}")
    display_id = None
    issue = None
    try:
        display_id = _display_identity(original)
        previous_id = _display_identity(previous)
    except ValueError:
        ready = False
        issue = "Incomplete or invalid EDID. Save both readbacks offline only."
    else:
        if previous_id != display_id:
            raise ValueError(f"The staged override and reported display identities differ on {target.connector}")
        ready = True
        try:
            _validate_connector_recovery(target.connector, original, previous, drm_base=target.drm_base)
        except (OSError, ValueError):
            issue = "The current driver or display cannot safely replay this override."
    if target.recovery_property() != original:
        raise ValueError(f"The display changed while reviewing {target.connector}")
    target.check_force()
    target.require_override(previous)
    current = OverrideStatus(True, original, previous, issue)
    return BypassReview(target.connector, target.identity, current, ready, display_id, status_endpoint)


def review_bypass(
    connector: str, *, drm_base: str = _DRM, debug_base: str = _DEBUG,
) -> BypassReview:
    """Inspect the exact override and display without changing the slot or starting a scan."""
    with _locked(connector, drm_base, debug_base, read_only=True) as target:
        return _bypass_review(target)


def _offline_capture(review: BypassReview) -> bytes:
    """Preserve damaged input separately from restorable EDID backups."""
    assert review.current.override is not None
    return json.dumps({
        "connector": review.connector, "edid_hex": review.current.original.hex(),
        "override_hex": review.current.override.hex(), "offline_only": True,
    }, sort_keys=True).encode() + b"\n"


def _prepare_bypass(target: _Endpoint, review: BypassReview, backup_dir: str | None) -> Path:
    if review.snapshot_ready:
        current = review.current
        return target.prepare(b"", current.original, backup_dir, False, current.override).backup_path
    directory = _backup_directory(_DEFAULT_BACKUP_DIR if backup_dir is None else backup_dir, create=True)
    path = directory / f"{review.connector}_{secrets.token_hex(12)}.recovery.json"
    atomic_write(path, _offline_capture(review), exclusive=True)
    return path


def _check_bypass_capture(review: BypassReview, path: Path) -> None:
    if review.snapshot_ready:
        snapshot = OverrideSnapshot(
            review.connector, review.current.original, review.current.override, path, b"", review.endpoint,
        )
        if load_override_snapshot(path) != snapshot:
            raise OSError(f"Override snapshot failed verification at {path}")
    else:
        payload = _offline_capture(review)
        if _read_file(path, len(payload)) != payload:
            raise OSError(f"Recovery capture failed verification at {path}")


def _disconnected_review(target: _Endpoint) -> BypassReview:
    # A cached EDID cannot identify an unplugged panel. Preserve only the
    # actual slot, even if malformed, without authorizing a later replay.
    status_endpoint = target.status_identity()
    status = Path(target.drm_base) / target.connector / "status"
    if _read_file(status, 64) != b"disconnected\n":
        raise ValueError(f"Connector {target.connector} must be disconnected")
    previous = target.read()
    if previous is None:
        raise ValueError(f"No override to clear on {target.connector}")
    if not _disconnected_slot(target, status_endpoint, previous):
        raise ValueError(f"Disconnected status changed while reviewing {target.connector}")
    current = OverrideStatus(False, b"", previous, endpoint=target.identity)
    return BypassReview(target.connector, target.identity, current, False, None, status_endpoint)


def review_disconnected_override(
    connector: str, *, drm_base: str = _DRM, debug_base: str = _DEBUG,
) -> BypassReview:
    """Review a disconnected port's override without reading a cached EDID or requesting a scan."""
    with _locked(connector, drm_base, debug_base, read_only=True) as target:
        return _disconnected_review(target)


def release_disconnected_override(
    review: BypassReview,
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
) -> Path:
    """Save an offline capture and clear only the reviewed disconnected slot. Never scan or replay."""
    _require_confirm(confirm)
    if not isinstance(review, BypassReview):
        raise ValueError("A disconnected override review is required")
    connector = review.connector
    validate_connector(connector)
    require_root("release_disconnected_override")
    with _locked(connector, drm_base, debug_base, expected_endpoint=review.endpoint) as target:
        fresh = _disconnected_review(target)
        if fresh != review:
            raise ValueError(f"Reviewed disconnected port or override changed on {connector}. Repeat the dry run.")
        path = _prepare_bypass(target, fresh, backup_dir)
        _check_bypass_capture(fresh, path)
        if not _disconnected_slot(target, fresh.status_endpoint, fresh.current.override):
            raise ValueError(f"Disconnected status changed on {connector}. Repeat the dry run.")
        cleared = False
        try:
            target.send(None)
            cleared = True
            _check_bypass_capture(fresh, path)
            if not _disconnected_slot(target, fresh.status_endpoint, None):
                raise ValueError(f"Disconnected status changed after clearing {connector}.")
        except (ValueError, OSError, KeyboardInterrupt) as error:
            problem = str(error) if isinstance(error, ValueError) else "Slot or offline backup could not be verified."
            raise RecoveryUnverified(path, cleared, problem) from error
        _live_guard.disarm_live_override_guard(connector, drm_base=drm_base)
        return path


def _check_bypass(target: _Endpoint, review: BypassReview, path: Path, expected: OverrideStatus) -> None:
    """Verify the backup and target around each reset and after any later peer scans."""
    _check_bypass_capture(review, path)
    target.check_scan_target(expected.override, (expected.original,), review.status_endpoint)


def _apply_bypass(
    target: _Endpoint, review: BypassReview, path: Path, debug_base: str, retained: OverrideSnapshot | None = None,
) -> OverrideStatus:
    """Reset and scan exactly once. Never replay a suspected bad override."""
    _check_bypass(target, review, path, review.current)
    cleared = False
    try:
        target.send(None)
        cleared = True
        visible = target.recovery_property()
        if visible and review.display_id is not None and _display_identity(visible) != review.display_id:
            raise ValueError("The connected display changed after reset.")
        result = _scan_empty(target, debug_base, visible)
        if review.display_id is None:
            raise ValueError("The original EDID was unreadable. The display identity cannot be confirmed.")
        if _display_identity(result.original) != review.display_id:
            raise ValueError("The connected display changed after the mode scan.")
        if result.original == review.current.override:
            raise ValueError("Linux still reports the bypassed override. Its EDID may be cached.")
        if retained and retained.previous != retained.original and result.original != retained.original:
            raise ValueError("The EDID differs from the display recorded before the trial.")
        _check_bypass(target, review, path, result)
        return result
    except (ValueError, OSError, KeyboardInterrupt) as error:
        problem = str(error) if isinstance(error, ValueError) else "Could not verify the display or recovery backup."
        raise RecoveryUnverified(path, cleared, problem) from error


def bypass_override(
    review: BypassReview,
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    retained: OverrideSnapshot | None = None,
) -> tuple[OverrideStatus, Path]:
    """Set the slot aside and rescan. A failed recovery must not reinstate a suspected bad override."""
    _require_confirm(confirm)
    connector = review.connector
    validate_connector(connector)
    require_root("bypass_override")
    with _locked(connector, drm_base, debug_base) as target:
        if _bypass_review(target) != review:
            raise ValueError(f"Reviewed display or override changed on {connector}. Repeat the dry run.")
        if retained is not None and (
            retained.connector != connector or retained.endpoint != review.endpoint
            or retained.applied != review.current.override or load_override_snapshot(retained.backup_path) != retained
        ):
            raise ValueError("The retained trial no longer matches this override or its backup")
        path = _prepare_bypass(target, review, backup_dir)
        observed = _apply_bypass(target, review, path, debug_base, retained)
    _live_guard.disarm_live_override_guard(connector, drm_base=drm_base)
    return observed, path


@contextmanager
def _group_targets(
    names: tuple[str, ...], drm_base: str, debug_base: str, *, read_only: bool,
    reprobes: dict[str, ReprobeReview] | None = None,
) -> Iterator[dict[str, _Endpoint]]:
    operation = "Group recovery" if reprobes is None else "Group scan"
    if not 2 <= len(names) <= 16:
        raise ValueError(f"{operation} needs 2 to 16 connectors")
    for name in names:
        validate_connector(name)
    if len(set(names)) != len(names):
        raise ValueError(f"{operation} needs distinct connectors")
    with ExitStack() as locks:
        devices = {}
        for name in sorted(names):
            review = reprobes[name] if reprobes is not None else None
            inspect = read_only or (review is not None and review.current.override is None)
            devices[name] = locks.enter_context(
                _locked(name, drm_base, debug_base, read_only=inspect, reprobe=review)
            )
        yield devices


def review_group_bypass(
    connectors: list[str] | tuple[str, ...], *, drm_base: str = _DRM, debug_base: str = _DEBUG,
) -> tuple[BypassReview, ...]:
    """Review only the selected live slots. Keep the requested order for recovery."""
    if not isinstance(connectors, (list, tuple)):
        raise ValueError("Specify the connectors to recover in order")
    names = tuple(connectors)
    with _group_targets(names, drm_base, debug_base, read_only=True) as devices:
        reviews = tuple(_bypass_review(devices[name]) for name in names)
        for review in reviews[:-1]:
            if _bypass_review(devices[review.connector]) != review:
                raise ValueError(f"The display or override changed while reviewing {review.connector}")
        return reviews


def bypass_group(
    reviews: tuple[BypassReview, ...] | list[BypassReview],
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
) -> tuple[BypassResult, ...]:
    """Back up every selected slot before the first reset. Verify each recovery independently."""
    _require_confirm(confirm)
    require_root("bypass_group")
    if not isinstance(reviews, (list, tuple)) or not all(isinstance(item, BypassReview) for item in reviews):
        raise ValueError("Group recovery needs a review for every connector")
    requested = tuple(reviews)
    names = tuple(item.connector for item in requested)
    with _group_targets(names, drm_base, debug_base, read_only=False) as devices:
        for item in requested:
            if _bypass_review(devices[item.connector]) != item:
                raise ValueError(f"Reviewed display or override changed on {item.connector}. Repeat the dry run.")
        paths = {
            item.connector: _prepare_bypass(devices[item.connector], item, backup_dir) for item in requested
        }
        for item in requested:
            _check_bypass(devices[item.connector], item, paths[item.connector], item.current)

        results = []
        interrupted = False
        for item in requested:
            name = item.connector
            path = paths[name]
            if interrupted:
                results.append(BypassResult(name, path, None, False, "Not attempted after interruption."))
                continue
            try:
                observed = _apply_bypass(devices[name], item, path, debug_base)
            except (ValueError, OSError, KeyboardInterrupt) as exc:
                if not results and not isinstance(exc, RecoveryUnverified):
                    raise  # No reset was attempted.
                cleared = isinstance(exc, RecoveryUnverified) and exc.cleared
                interrupted = isinstance(exc, (KeyboardInterrupt, InterruptedError)) or isinstance(
                    exc.__cause__, (KeyboardInterrupt, InterruptedError),
                )
                issue = exc.problem if isinstance(exc, RecoveryUnverified) else str(exc) or "Recovery interrupted."
                results.append(BypassResult(name, path, None, cleared, issue))
            else:
                results.append(BypassResult(name, path, observed, True))

        # A later scan can disturb a peer even if each individual scan succeeded.
        for index, result in enumerate(results):
            if result.cleared:
                _live_guard.disarm_live_override_guard(result.connector, drm_base=drm_base)
            if result.status is None:
                continue
            name = result.connector
            try:
                _check_bypass(devices[name], requested[index], result.backup_path, result.status)
            except (ValueError, OSError, KeyboardInterrupt) as exc:
                results[index] = BypassResult(name, result.backup_path, None, True, str(exc) or "Recovery interrupted.")
        return tuple(results)


def apply_emergency_baseline_edid(
    connector: str,
    baseline_edid: bytes,
    *,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
) -> bool:
    """Push a verified safe baseline EDID live into debugfs during Boot-2 firmware recovery."""
    validate_connector(connector)
    _validate_input(baseline_edid)
    try:
        connected = (
            connector_connected(connector)
            if drm_base == _DRM
            else connector_connected(connector, drm_base=drm_base)
        )
        if not connected:
            logger.warning("Emergency baseline recovery skipped on %s: connector is not connected.", connector)
            return False
        with _locked(connector, drm_base, debug_base) as target:
            target.send(baseline_edid)
            try:
                target.check_force()
            except (OSError, ValueError) as exc:
                logger.warning(
                    "Skipping DRM detect during emergency baseline recovery on %s because connector force state "
                    "is not unspecified (%s); baseline EDID was written to the override slot.",
                    connector,
                    exc,
                )
                return True
            try:
                target.activate(
                    baseline_edid, prior=target.recovery_property(), override=baseline_edid, detect_if_equal=True,
                )
            except (OSError, ValueError) as exc:
                logger.warning(
                    "Emergency baseline EDID was written to %s override slot, but live activation failed (%s); "
                    "fallback reboot may be required to clear the running firmware EDID.",
                    connector,
                    exc,
                )
                return False
        return True
    except (OSError, ValueError) as exc:
        logger.warning("Emergency baseline recovery failed on %s: %s", connector, exc)
        return False


def reset_override(
    connector: str,
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    expected_original: bytes | None = None,
    expected_override: bytes | None = None,
    expected_endpoint: tuple[int, int] | None = None,
) -> OverrideSnapshot:
    """Save and clear a debugfs override. Replaying the saved bytes requires current validation."""
    _require_confirm(confirm)
    validate_connector(connector)
    require_root("reset_override")
    with _operation(
        [DisplayEdit(connector, expected_original, b"", expected_override)],
        expected_endpoint=expected_endpoint,
        backup_dir=backup_dir,
        drm_base=drm_base,
        debug_base=debug_base,
    ) as (snapshots, _):
        snapshot = snapshots[0]
    _live_guard.disarm_live_override_guard(connector, drm_base=drm_base)
    return snapshot


@contextmanager
def write_group_trial(
    edits: list[DisplayEdit],
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    trial_timeout: float | None = None,
    watchdog_dir: str | None = None,
    clear_quarantine: bool = False,
    session_context: Mapping[str, Any] | None = None,
    allow_experimental: bool = False,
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
        if allow_experimental:
            validate_candidate(edit.original, edit.candidate, allow_experimental=True)
        else:
            validate_candidate(edit.original, edit.candidate)
            check_signal_stress_activation(edit.original, edit.candidate)
        if not clear_quarantine:
            _quarantine.check_not_quarantined(edit.connector, edit.candidate, clear=False, drm_base=drm_base)
    kept = False
    op_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
    with _operation(
        requested,
        backup_dir=backup_dir,
        drm_base=drm_base,
        debug_base=debug_base,
        trial=True,
        activate=True,
        trial_timeout=trial_timeout,
        watchdog_dir=watchdog_dir,
        session_context=session_context,
        clear_quarantine=clear_quarantine,
        **op_kw,
    ) as (snapshots, keep):
        saved = snapshots.copy()

        def keep_and_record() -> None:
            nonlocal kept
            keep()
            kept = True

        yield saved, _TrialKeep(
            keep_and_record,
            lambda entry: record_trial_mode_switch(keep, entry),
            clear_mode_switch_fn=lambda conn: clear_trial_mode_switch(keep, conn),
            reverted_mode_switches=getattr(keep, "reverted_mode_switches", None),
        )
    if kept:
        armed_any = False
        for snapshot in saved:
            if _live_guard.arm_live_override_guard(
                snapshot.connector,
                snapshot.original,
                snapshot.applied,
                drm_base=drm_base,
                debug_base=debug_base,
                reload_rules=False,
            ):
                armed_any = True
            else:
                _warn_guard_unarmed(snapshot.connector)
        if armed_any and os.path.abspath(drm_base) == "/sys/class/drm":
            _live_guard._reload_udev_rules()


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


def _check_restore_options(snapshot: OverrideSnapshot, activate: bool) -> None:
    if type(activate) is not bool or (activate and not snapshot.applied):
        raise ValueError("activate must be boolean and applies only to a saved override write")
    _validate_snapshot(snapshot)


def review_restore_override(
    snapshot: OverrideSnapshot,
    *,
    activate: bool = False,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
) -> OverrideStatus:
    """Check a saved undo against the live connector without opening any file for writing."""
    _check_restore_options(snapshot, activate)
    connector = snapshot.connector
    with _locked(connector, drm_base, debug_base, read_only=True) as target:
        if snapshot.endpoint != target.identity:
            raise ValueError(f"The original endpoint changed for {connector}")
        current = override_status(connector, drm_base=drm_base, debug_base=debug_base)
        if not current.connected:
            raise ValueError(f"Connector {connector} is not connected")
        _check_restore_slot(snapshot, current.override)
        _check_restore_display(snapshot, current.original)
        verify = activate or snapshot.activate
        if verify:
            target.check_force()
        if snapshot.previous is not None and (verify or current.override != snapshot.previous):
            _validate_connector_recovery(
                connector, snapshot.baseline or snapshot.original, snapshot.previous, drm_base=drm_base,
            )
        if target.current() != current.original:
            raise ValueError(f"The DRM property changed while reviewing {connector}")
        target.require_override(current.override)
        return current


def restore_override(
    snapshot: OverrideSnapshot,
    *,
    confirm: bool = False,
    activate: bool = False,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    reviewed: OverrideStatus | None = None,
    verify_returned: bool = False,
) -> None:
    """Restore the saved slot or verify a previously unconfirmed undo without writing the slot."""
    _require_confirm(confirm)
    validate_connector(snapshot.connector)
    require_root("restore_override")
    _check_restore_options(snapshot, activate)
    if type(verify_returned) is not bool:
        raise ValueError("verify_returned must be boolean")
    with _locked(snapshot.connector, drm_base, debug_base) as target:
        if reviewed is not None and load_override_snapshot(snapshot.backup_path) != snapshot:
            raise ValueError("The reviewed override backup changed. Repeat the dry run.")
        if verify_returned:
            if (
                not snapshot.activate or snapshot.endpoint != target.identity
                or reviewed != OverrideStatus(True, snapshot.original, snapshot.previous)
            ):
                raise ValueError("Rechecking an undo requires a review of both saved readbacks")
            # The EDID may mirror a write before a failed mode scan. Repeat the
            # scan only for an empty or active slot, never for a staged override.
            target.check_force()
            target.verify_restored(snapshot)
            if snapshot.previous in (None, snapshot.original):
                target.detect(snapshot.previous, expected_current=(snapshot.original,))
            if override_status(snapshot.connector, drm_base=drm_base, debug_base=debug_base) != reviewed:
                raise ValueError(f"Display state changed while verifying recovery on {snapshot.connector}")
            target.check_force()
            target.verify_restored(snapshot)
            return
        target.restore(snapshot, require_active=activate, reviewed=reviewed)
    if snapshot.previous is None:
        _live_guard.disarm_live_override_guard(snapshot.connector, drm_base=drm_base)
    else:
        removed = _live_guard.disarm_live_override_guard(
            snapshot.connector, drm_base=drm_base, reload_rules=False,
        )
        rearmed = _live_guard.arm_live_override_guard(
            snapshot.connector, snapshot.original, snapshot.previous, drm_base=drm_base, debug_base=debug_base,
        )
        if not rearmed:
            if removed and os.path.abspath(drm_base) == "/sys/class/drm":
                _live_guard._reload_udev_rules()
            logger.warning(
                "Disarmed stale live-override udev guard for %s after restoring previous override, "
                "but could not re-arm it for the restored payload.",
                snapshot.connector,
            )


@contextmanager
def direct_trial(
    snapshot: OverrideSnapshot,
    *,
    drm_base: str = _DRM,
    debug_base: str = _DEBUG,
    trial_timeout: float | None = None,
    watchdog_dir: str | None = None,
    session_context: Mapping[str, Any] | None = None,
) -> Iterator[Callable[[], None]]:
    """Retain an override only after keep() and a clean, verified exit."""
    require_root("direct_trial")
    _validate_snapshot(snapshot, for_write=True)
    relight_queue: list[_RelightEntry] = []
    try:
        with ExitStack() as locks:
            try:
                target = locks.enter_context(_locked(snapshot.connector, drm_base, debug_base))
            except BaseException as error:
                raise OverrideRollbackError(
                    f"Cannot start the display trial ({error}). Recovery backup {snapshot.backup_path}"
                ) from error
            with _protected(
                {snapshot.connector: target},
                [snapshot],
                trial=True,
                already_written=True,
                trial_timeout=trial_timeout,
                watchdog_dir=watchdog_dir,
                session_context=session_context,
                relight_queue=relight_queue,
            ) as keep:
                yield keep
    finally:
        _run_relight_queue(relight_queue)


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
