"""One ownership record per DRM connector. Only installed content can be kept or retired."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from .. import system
from .._errors import ConfirmGateError, PersistError
from .._naming import validate_connector
from ._io import Transaction, encode_json, pending_group, regular_file
from ._kernel import running_firmware_mapping, running_firmware_override
from ._paths import GRACE_STATE_DIR, Paths
from ._safety import _validate_edid_data

_MAX_RECORD_BYTES = 128 * 1024
_MAX_STATE_ENTRIES = 4096


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_firmware_display(connector: str, reported: bytes, *, preview: bool = False) -> bytes | None:
    """Return b"" for an observed empty slot, or None when debugfs is unavailable."""
    from . import detect_lockdown_mode, read_edid_from_drm

    try:
        observed = system.override_status(connector)
    except (FileNotFoundError, PermissionError) as exc:
        # Firmware also works without debugfs, including under kernel lockdown.
        # Never mistake an unexplained denial or a lost connector for that case.
        if isinstance(exc, PermissionError):
            if hasattr(os, "geteuid") and os.geteuid() != 0:
                if not preview:
                    raise
            elif detect_lockdown_mode() not in {"integrity", "confidentiality"}:
                raise
        slot = None
        unchanged = system.connector_connected(connector) and read_edid_from_drm(connector) == reported
    else:
        # A debugfs override takes precedence over firmware, even with identical bytes.
        if observed.override is not None:
            raise ConfirmGateError(
                f"A separate debugfs override takes precedence over firmware on {connector}. "
                "Undo the temporary override first, then read the display again."
            )
        slot = b""
        unchanged = observed.connected and observed.original == reported
    if not unchanged:
        raise ConfirmGateError(f"The connected display changed during the firmware check for {connector}")
    return slot


def _check_running_mapping(connector: str, *, required: bool = False) -> None:
    from .firmware import get_firmware_kernel_param

    selected = running_firmware_mapping(get_firmware_kernel_param(connector))
    if selected is None and required:
        raise ConfirmGateError(f"The running DRM firmware parameter disappeared during confirmation on {connector}")
    if selected is False:
        raise ConfirmGateError(f"The running DRM firmware parameter no longer selects the installation on {connector}")


def valid_boot_id(value: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value,
    ))


def boot_id() -> str:
    from . import _current_boot_id

    value = _current_boot_id()
    if not valid_boot_id(value):
        raise ConfirmGateError("Could not read current boot_id. Recovery state has been retained.")
    return value


def checked_path(value: str) -> str:
    """Accept only unambiguous systemd, udev and shell path tokens."""
    if not os.path.isabs(value) or not re.fullmatch(r"[A-Za-z0-9/+_.:@-]+", value):
        raise ValueError(f"Unsupported path characters in service command: {value}")
    return value


def _trusted_paths(*locations: Path) -> None:
    for location in locations:
        if str(location).startswith(("/home/", "/root/", "/run/", "/tmp/", "/var/tmp/", "/media/")):
            raise PersistError("Install EDID Wizard into a root-owned, boot-available environment first")
        for component in (location, *location.parents):
            info = component.stat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                raise PersistError(f"Boot command depends on a writable or non-root path: {component}")


_DEFAULT_CLI = "/opt/edid-wizard/bin/edid-wizard"


def _absolute_cli_path() -> str:
    """Resolve the console script to the exact path to show, independent of sudo's PATH."""
    return os.path.realpath(shutil.which("edid-wizard") or Path(sys.executable).with_name("edid-wizard"))


def admin_cli() -> str:
    """Show a trusted launcher or the administrator installation example, never a personal PATH entry."""
    try:
        invoked = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
        path = invoked.resolve() if invoked and invoked.name == "edid-wizard" else Path(_absolute_cli_path())
        if path.name == "edid-wizard" and path.is_file() and os.access(path, os.X_OK):
            _trusted_paths(path)
            return checked_path(str(path))
    except (OSError, PersistError, RuntimeError, ValueError):
        pass
    from .._immutable import detect_host_environment
    from .._platform_contract import STEAMOS_INSTALL_PREFIX

    try:
        kind = detect_host_environment().kind
    except (OSError, ValueError):
        return _DEFAULT_CLI
    if kind == "steamos":
        return f"{STEAMOS_INSTALL_PREFIX}/bin/edid-wizard"
    return _DEFAULT_CLI


def boot_python() -> str:
    """Select the interpreter that actually imports this installation in isolated mode."""
    from . import _run

    python = checked_path(os.path.abspath(sys.executable))
    source = Path(__file__).resolve()
    _trusted_paths(Path(python), Path(python).resolve(), source)
    probe = _run(
        [python, "-I", "-B", "-c",
         "from edid_wizard.persist import _state, apply; from edid_wizard.cli import build_parser; "
         "build_parser().parse_args(['grace-revert','card0-DP-1','--installation-id','0'*32]); "
         "print(_state.__file__)"],
        text=True, timeout=30,
    )
    if probe.returncode != 0 or Path(probe.stdout.strip()).resolve() != source:
        raise PersistError("The isolated boot interpreter cannot load this installation and recovery command")
    return python


@dataclass
class Installation:
    connector: str
    method: str
    roots: Paths
    sha256: str
    original_sha256: str
    installation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    grace: bool = False
    oneshot: bool = False
    systemd_udev: bool = True
    rehearsal: bool = False
    bootloader: str = ""
    initramfs: str = ""
    boot: str = ""
    activation: str = "configured"
    artifacts: dict[str, str] = field(default_factory=dict)
    installed_at: str = ""
    display_name: str = ""
    summary: str = ""
    experimental: bool = False

    def human_label(self) -> str:
        """Return a readable summary label for this installation."""
        target = self.display_name or self.connector
        when = self.installed_at or "date unknown"
        base = f"{target} ({self.method}, {when})"
        return f"{base} — {self.summary}" if self.summary else base

    @property
    def record(self) -> Path:
        return self.roots.record(self.connector)

    @property
    def backup(self) -> Path:
        return self.roots.backup(self.connector, self.installation_id)

    @property
    def primary(self) -> list[Path]:
        paths = self.roots.primary(self.connector, self.method, oneshot=self.oneshot)
        if self.method == "udev" and not self.systemd_udev:
            paths.pop()
        return paths

    @property
    def files(self) -> list[Path]:
        paths = [] if self.rehearsal else self.primary
        if self.grace:
            paths.extend(self.roots.grace_files(self.connector))
        if self.oneshot:
            paths.extend(self.roots.trial_files(self.connector))
        return [*paths, self.record]

    @property
    def settled_files(self) -> list[Path]:
        """Existing paths to archive or replay for a verified, settled predecessor."""
        paths = self.primary
        if self.oneshot:
            # Both pending and consuming claims must be absent after confirmation.
            paths.extend(self.roots.trial_files(self.connector)[1:4])
        return [*paths, self.record]

    @property
    def tracked(self) -> list[Path]:
        paths = [] if self.rehearsal else self.primary
        if self.grace:
            paths.append(self.roots.grace_files(self.connector)[-1])
        return paths

    def publish(self, tx: Transaction, *, backup_digest: str | None = None) -> None:
        artifacts = {str(p): digest(p.read_bytes()) for p in self.tracked}
        if not self.rehearsal and artifacts.get(str(self.primary[0])) != self.sha256:
            raise ConfirmGateError("The installed EDID changed before publication")
        if self.artifacts and any(self.artifacts.get(path) != sha for path, sha in artifacts.items()):
            raise ConfirmGateError("Installed file changed during confirmation")
        # Bind the entire saved generation, including its prior owner and
        # services. Status can still inspect public files without reading it.
        saved = self.artifacts.get(str(self.backup), backup_digest)
        if saved is not None:
            artifacts[str(self.backup)] = saved
        self.artifacts = artifacts
        tx.publish(self.record, encode_json(asdict(self)))

    def check_id(self, expected: str | None) -> None:
        if expected is not None and self.installation_id != expected:
            raise ConfirmGateError("The installation changed. Refresh status before continuing.")

    def check_files(self, *, missing_ok: bool = False) -> None:
        # Require an executable, non-writable-by-others helper before trusting
        # a writer. Removal still accepts an owned helper that no longer runs.
        helper = self.primary[2] if self.method == "udev" and os.name == "posix" and not missing_ok else None
        for path in self.tracked:
            info = regular_file(path)
            if info is None:
                if missing_ok:
                    continue
                raise ConfirmGateError(f"Installation is missing {path}")
            if path == helper and (info.st_mode & 0o022 or info.st_mode & 0o500 != 0o500):
                raise ConfirmGateError(f"Invalid udev helper permissions: {path}")
            if digest(path.read_bytes()) != self.artifacts.get(str(path)):
                raise ConfirmGateError(f"Installed file changed since this operation: {path}")

    def _read_backup(self) -> dict[str, Any]:
        """Check one archive against its owner without following older generations."""
        try:
            if regular_file(self.backup) is None:
                raise ValueError("Missing backup")
            raw = self.backup.read_bytes()
            expected = self.artifacts.get(str(self.backup))
            if expected is not None and digest(raw) != expected:
                raise PersistError(
                    f"Original EDID backup changed at {self.backup}. "
                    f"Preserve this backup and run sudo edid-wizard persist-status {self.connector} as administrator."
                )
            backup = json.loads(raw)
            if not isinstance(backup, dict):
                raise ValueError("Invalid backup")
            data = bytes.fromhex(backup["original"])
        except (ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
            raise PersistError(
                f"Original EDID backup unavailable at {self.backup}. "
                f"Run sudo edid-wizard persist-status {self.connector} as administrator before removing or retrying."
            ) from exc
        if digest(data) != self.original_sha256:
            raise PersistError(
                f"Original EDID backup changed at {self.backup}. "
                f"Preserve this backup and run sudo edid-wizard persist-status {self.connector} as administrator."
            )
        # Older records only pin the original EDID. Their transaction archives
        # also name the generation-specific backup as absent before installation.
        # A baseline-only copy cannot supply any prior files for replay.
        if "files" in backup and (
            backup.get("connector") != self.connector or backup.get("method") != self.method
            or not isinstance(backup["files"], dict)
            or str(self.backup) not in backup["files"] or backup["files"][str(self.backup)] is not None
        ):
            raise PersistError(f"Installation backup changed at {self.backup}")
        return backup

    def recovery_data(self) -> dict[str, Any]:
        return self.recovery_generation()[0]

    def recovery_generation(self) -> tuple[dict[str, Any], Installation | None]:
        """Validate the archive and return the exact predecessor a trial would restore."""
        backup = self._read_backup()
        if not self.grace or self.rehearsal:
            return backup, None
        try:
            files = backup["files"]
            primary = self.primary
            if files[str(self.record)] is None:
                if any(files[str(path)] is not None for path in primary):
                    raise ValueError("Saved installation files have no prior owner")
                return backup, None  # No predecessor on a first installation.

            # Older archives pin only the original EDID. Check the actual files
            # that recovery would publish before allowing the trial to run.
            def saved(path: Path) -> bytes:
                entry = files[str(path)]
                mode = entry["mode"]
                required = 0o500 if self.method == "udev" and path == primary[2] else 0o400
                if type(mode) is not int or not 0 <= mode <= 0o777 or (
                    os.name == "posix" and (mode & 0o022 or mode & required != required)
                ):
                    raise ValueError(f"Invalid saved permissions for {path}")
                return bytes.fromhex(entry["data"])

            prior = _decode_installation(self.connector, self.record, saved(self.record))
            if (prior.grace or prior.installation_id == self.installation_id
                    or prior.method != self.method or prior.roots != self.roots
                    or (self.method == "udev" and prior.systemd_udev != self.systemd_udev)
                    or prior.original_sha256 != self.original_sha256):
                raise ValueError("The saved owner is not a matching prior installation")
            if prior.oneshot:
                from .oneshot import witness

                # This transition always archives the complete confirmed set.
                # A new trial has no published artifacts yet. A stored one must
                # pin this archive before it can reinstate a permanent writer.
                pending, installed, applied, permanent, claim = self.roots.trial_files(self.connector)
                expected = witness(prior, prior.boot)
                if (
                    prior.activation != "confirmed" or prior.artifacts.get(str(prior.backup)) is None
                    or (self.artifacts and self.artifacts.get(str(self.backup)) is None)
                    or any(files[str(p)] is not None for p in (primary[1], pending, claim))
                    or any(saved(p) != expected for p in (installed, applied, permanent))
                ):
                    raise ValueError("Invalid saved one-shot confirmation evidence")
            if self.method == "firmware" and (prior.bootloader, prior.initramfs) != (self.bootloader, self.initramfs):
                raise ValueError("The saved firmware adapters differ from the trial")
            for path in prior.primary:
                if digest(saved(path)) != prior.artifacts.get(str(path)):
                    raise ValueError(f"The saved file differs from the prior installation: {path}")
            if self.method == "systemd" and type(backup["services"][primary[1].name]) is not bool:
                raise ValueError("Invalid prior service activation")
            prior._read_backup()
        except (KeyError, TypeError, ValueError, PersistError) as exc:
            if isinstance(exc.__cause__, PermissionError):
                raise  # Status distinguishes insufficient access from a damaged backup.
            raise PersistError(f"Cannot verify prior installation backup for {self.connector}: {exc}") from exc
        return backup, prior

    def baseline(self) -> bytes:
        return bytes.fromhex(self.recovery_data()["original"])

    def matches_active(self, reported: bytes, *, baseline: bytes) -> bool:
        """An EDID can remain cached after a disconnect, reset or different staged override."""
        if digest(reported) != self.sha256:
            return False
        # A matching installation can predate the current display and driver checks.
        if self.experimental:
            system.validate_connector_candidate(self.connector, baseline, reported, allow_experimental=True)
        else:
            system.validate_connector_candidate(self.connector, baseline, reported)
        if self.method == "firmware":
            _check_firmware_display(self.connector, reported)
            return True
        observed = system.override_status(self.connector)
        return observed.active and observed.original == reported

    def check_writer(self) -> None:
        """Check ownership and competing files before writing or retiring recovery."""
        self.check_files()
        if self.oneshot and self.activation == "confirmed":
            from .oneshot import confirmed_oneshot

            confirmed_oneshot(self)
        if conflict := writer_conflict(self.connector, self.roots, self):
            raise ConfirmGateError(conflict)

    def check_live_writer(self) -> None:
        """A local writer cannot claim a firmware selection. File-only removal remains available."""
        self.check_writer()
        if self.method != "firmware":
            check_unmanaged_firmware(self.connector)

    def verify_active(self, *, require_firmware_mapping: bool = False) -> None:
        from . import read_edid_from_drm

        self.check_writer()
        original = self.baseline()
        if not system.connector_connected(self.connector) or not self.matches_active(
            read_edid_from_drm(self.connector), baseline=original,
        ):
            raise ConfirmGateError("The display does not report the exact installed EDID. Refusing confirmation.")
        if self.method == "firmware":
            _check_running_mapping(self.connector, required=require_firmware_mapping)
        # A competing writer or firmware mapping can appear during DRM reads.
        self.check_live_writer()


def read_installation(connector: str, state_dir: str = GRACE_STATE_DIR) -> Installation | None:
    validate_connector(connector)
    path = Paths(state=state_dir).record(connector)
    if regular_file(path) is None:
        return None
    with path.open("rb") as stream:
        data = stream.read(_MAX_RECORD_BYTES + 1)
    return _decode_installation(connector, path, data)


_OPTIONAL_INSTALL_FIELDS = frozenset({"installed_at", "display_name", "summary", "experimental"})


def _decode_installation(connector: str, path: Path, data: bytes) -> Installation:
    try:
        if len(data) > _MAX_RECORD_BYTES:
            raise ValueError("Installation record exceeds the size limit")
        raw = json.loads(data)
        # Constructor defaults describe a new install. A damaged record must
        # never silently lose its trial or fall back to different directories.
        all_fields = {item.name for item in fields(Installation)}
        required_fields = all_fields - _OPTIONAL_INSTALL_FIELDS
        if not isinstance(raw, dict) or not required_fields <= raw.keys() <= all_fields:
            raise ValueError("Incomplete installation record")
        if not isinstance(raw["roots"], dict) or raw["roots"].keys() != {item.name for item in fields(Paths)}:
            raise ValueError("Incomplete installation directories")
        raw["roots"] = Paths(**raw["roots"])
        record = Installation(**raw)
        if (
            record.connector != connector
            or record.method not in {"systemd", "udev", "firmware"}
            or record.record != path
            or not re.fullmatch("[0-9a-f]{32}", record.installation_id)
            or not all(type(v) is bool for v in (
                record.grace, record.oneshot, record.rehearsal, record.systemd_udev, record.experimental,
            ))
            or not all(type(v) is str for v in (record.installed_at, record.display_name, record.summary))
            or (record.oneshot and (record.grace or record.method != "udev"))
            or (record.rehearsal and not record.grace)
            or (record.method == "firmware" and not record.rehearsal and not all(
                isinstance(name, str) and name for name in (record.bootloader, record.initramfs)
            ))
            or ((record.grace or record.oneshot) and not valid_boot_id(record.boot))
            or not isinstance(record.artifacts, dict)
            or (not record.rehearsal and (
                record.artifacts.get(str(record.primary[0])) != record.sha256
                or not re.fullmatch("[0-9a-f]{64}", record.sha256)
                or not re.fullmatch("[0-9a-f]{64}", record.original_sha256)
            ))
        ):
            raise ValueError("Invalid installation fields")
        return record
    except (TypeError, KeyError, ValueError, AttributeError, RecursionError) as exc:
        raise PersistError(
            f"Invalid installation record {path}. No method was inferred. "
            f"Preserve this file and run sudo edid-wizard persist-status {connector} as administrator."
        ) from exc


def _state_entries(state_dir: str) -> Iterator[tuple[str, str, Path]]:
    """Scan bounded, connector-specific names. Group membership comes from its own journal."""
    root = Path(state_dir)
    if root.is_symlink():
        raise PersistError("The installation state directory must not be a link")
    try:
        entries = os.scandir(root)
    except FileNotFoundError:
        return
    with entries:
        for index, entry in enumerate(entries):
            if index >= _MAX_STATE_ENTRIES:
                raise PersistError("Too many entries in the installation state directory")
            prefix, _, tail = entry.name.partition("-")
            if prefix in {"installation", "transaction"} and tail.endswith(".json"):
                connector = tail[:-len(".json")]
            elif prefix in {"pending", "install", "test", "udev"} and "-card" in entry.name:
                # A marker can outlive its owner. Match only the exact paths
                # generated for this connector, never a similarly named backup.
                prefix = "recovery"
                connector = entry.name[entry.name.index("-card") + 1:].removesuffix(".consuming")
            else:
                continue
            if not connector.isascii():
                continue
            try:
                validate_connector(connector)
            except ValueError:
                continue
            path = root / entry.name
            if prefix == "recovery":
                roots = Paths(state=state_dir)
                if path.absolute() not in (*roots.grace_files(connector)[:3], *roots.trial_files(connector)):
                    continue
            if prefix == "transaction" and regular_file(path) is None:
                continue
            yield prefix, connector, path


def iter_journals(state_dir: str) -> Iterator[tuple[str, Path]]:
    """Yield connector journals even when their contents are incomplete or unreadable."""
    for kind, connector, path in _state_entries(state_dir):
        if kind == "transaction":
            yield connector, path


def list_installations(*, state_dir: str = GRACE_STATE_DIR) -> list[str]:
    """Include interrupted operations even before an owner exists or after the GPU is detached."""
    names = set()
    for kind, connector, _ in _state_entries(state_dir):
        # The filename identifies a blocked port. Only status can offer a verified reload.
        if kind != "installation" or read_installation(connector, state_dir) is not None:
            names.add(connector)
    names.update(pending_group(Paths(state=state_dir)))
    return sorted(names)


def installed_method(connector: str, *, state_dir: str = GRACE_STATE_DIR) -> str | None:
    """Resolve the owner, independently of today's available tools or preference."""
    record = (
        read_installation(connector)
        if state_dir == GRACE_STATE_DIR
        else read_installation(connector, state_dir=state_dir)
    )
    if record:
        return record.method
    return None


def validate_delivery(
    connector: str, active: bytes, candidate: bytes, *, allow_experimental: bool = False,
) -> str | None:
    """Check a persistence request and pin the owner when its override hides real limits.

    Ordinary edits are validated against the user's read. A local override can
    deliberately reduce those limits. Only its exact, active installation can
    use the saved original during review. Live replacement must still expose
    the same original on the connector before writing.
    """
    from ..validation import validate_candidate

    # A saved baseline can explain a difference in display features. It
    # cannot change the maximum size the current driver's transport accepts.
    system.validate_driver_capacity(connector, candidate)
    try:
        if allow_experimental:
            validate_candidate(active, candidate, allow_experimental=True)
        else:
            validate_candidate(active, candidate)
    except ValueError as validation_error:
        owner = read_installation(connector)
        if (
            not owner or owner.method not in {"systemd", "udev"} or owner.grace
            or (owner.oneshot and (owner.activation != "confirmed" or owner.artifacts.get(str(owner.backup)) is None))
            or owner.original_sha256 == owner.sha256 or digest(active) != owner.sha256
            or regular_file(owner.roots.journal(connector)) is not None or connector in pending_group(owner.roots)
        ):
            raise
        try:
            owner.check_live_writer()
            original = owner.baseline()
            matches = owner.matches_active(active, baseline=original)
        except PermissionError:
            raise
        except PersistError as exc:
            if isinstance(exc.__cause__, PermissionError):
                raise PermissionError(str(exc.__cause__) or str(exc)) from exc
            raise
        if not matches:
            raise validation_error
        if allow_experimental:
            validate_candidate(original, candidate, allow_experimental=True)
        else:
            validate_candidate(original, candidate)
        return owner.installation_id
    return None


@dataclass(frozen=True)
class DisplayBaseline:
    """Keep the original capabilities, visible EDID and observed slot distinct."""

    original: bytes
    active: bytes
    # b"" means verified empty. None means no debugfs observation was required or permitted.
    override: bytes | None


def validate_baseline(
    connector: str, candidate: bytes, expected: bytes | None, previous: Installation | None,
    *, method: str, grace: bool, allow_experimental: bool = False,
) -> DisplayBaseline:
    from . import read_edid_from_drm

    if not system.connector_connected(connector):
        raise ConfirmGateError(f"Connector {connector} is not connected. Read the display again.")
    actual = read_edid_from_drm(connector)
    _validate_edid_data(actual)
    if expected is not None and expected != actual:
        raise ValueError("Connector EDID changed since preview. Read the selected display again.")
    if previous is None or method != "firmware":
        check_unmanaged_firmware(connector)
    original = previous.baseline() if previous else actual
    if previous and digest(actual) not in (previous.original_sha256, previous.sha256):
        raise ValueError("This connector no longer reports the original or installed display EDID")
    prior = slot = None
    if method == "firmware":
        # Only an unprivileged preview may defer a restricted observation.
        # The installer requires root and repeats this check under its lock.
        slot = _check_firmware_display(connector, actual, preview=hasattr(os, "geteuid") and os.geteuid() != 0)
        if previous and actual != original:
            _check_running_mapping(connector)
    else:
        # Installation always runs as root and repeats this observation. A
        # non-root preview can still review the candidate against visible DRM
        # bytes if only the debugfs read is restricted.
        try:
            observed = system.override_status(connector)
        except PermissionError:
            if not hasattr(os, "geteuid") or os.geteuid() == 0:
                raise
        else:
            if not observed.connected or observed.original != actual:
                raise ConfirmGateError("The connected display changed during the installation check")
            if observed.override is not None and (
                previous is None or digest(observed.override) != previous.sha256
            ):
                raise ConfirmGateError(
                    f"A separate override is present on {connector}. Save your candidate. For a temporary test, "
                    "use Undo now or run sudo edid-wizard restore-override with that test's backup file and "
                    "--confirm (or preview clearing it with sudo edid-wizard clear-override "
                    f"{connector} --rescan --dry-run). Read the original display again before installing."
                )
            # Even a staged override must be replayable if the live replacement fails.
            if observed.activation_issue:
                raise ConfirmGateError(
                    f"{observed.activation_issue} Cannot guarantee rollback of the existing override. "
                    f"Run sudo edid-wizard clear-override {connector} --rescan --dry-run to preview clearing it, "
                    "then re-run with --confirm, reconnect, and read the display again."
                )
            if actual != original and not observed.active:
                raise ConfirmGateError(
                    "The installed override is no longer active. Reconnect and read the display again."
                )
            prior = observed.override
            slot = prior or b""
    # A live replacement may need immediate undo. Grace can also restore a
    # disk-only generation on a later boot, including a firmware image.
    if previous and grace and prior is None:
        prior = previous.primary[0].read_bytes()
    if prior is not None:
        if previous and previous.experimental:
            system.validate_connector_candidate(connector, original, prior, allow_experimental=True)
        else:
            system.validate_connector_candidate(connector, original, prior)
    if allow_experimental:
        system.validate_connector_candidate(connector, original, candidate, allow_experimental=True)
    else:
        system.validate_connector_candidate(connector, original, candidate)
    return DisplayBaseline(original, actual, slot)


def check_unmanaged_firmware(connector: str) -> None:
    """Only a managed firmware installation may rely on a boot or live firmware mapping."""
    try:
        selected = running_firmware_override(connector)
    except (OSError, ValueError, PersistError) as exc:
        raise ConfirmGateError(
            f"Cannot check the DRM firmware settings for {connector}. "
            "Check /sys/module/drm/parameters/edid_firmware and /proc/cmdline before installing."
        ) from exc
    if selected:
        raise ConfirmGateError(
            f"A boot or running setting selects an unmanaged EDID firmware file for {connector}. "
            "Reboot without this mapping and read the display again before installing or applying an override."
        )


def reject_conflicts(connector: str, roots: Paths, previous: Installation | None) -> None:
    """Reject unrelated writers and stale or incomplete recovery state before any publication."""
    grace = roots.grace_files(connector)
    trial = roots.trial_files(connector)
    if any(regular_file(p) is not None for p in grace):
        raise ValueError(
            f"grace install pending for {connector}. Confirm it after rebooting into the trial boot, "
            f"or remove it with sudo edid-wizard unpersist {connector} --confirm."
        )
    if previous and previous.oneshot:
        from .oneshot import confirmed_oneshot, witnessed

        if not confirmed_oneshot(previous):
            # Only an application witnessed on this boot can still be confirmed.
            if previous.activation != "applied" or not witnessed(previous, boot_id()):
                raise ValueError(
                    f"Prior recovery state is incomplete for this boot on {connector}. "
                    f"Remove the installation with sudo edid-wizard unpersist {connector} --confirm first."
                )
            raise ValueError(
                f"udev oneshot install pending for {connector}. Confirm it on this boot with "
                f"sudo edid-wizard confirm {connector} --confirm, or remove it with "
                f"sudo edid-wizard unpersist {connector} --confirm."
            )
        if previous.artifacts.get(str(previous.backup)) is None:
            raise ConfirmGateError(
                f"The confirmed one-shot has no verified backup for {connector}. "
                f"Run sudo edid-wizard persist-status {connector} as administrator."
            )
    elif any(regular_file(p) is not None for p in trial):
        raise ValueError(
            f"udev oneshot install pending for {connector}. Confirm or remove it with "
            f"sudo edid-wizard unpersist {connector} --confirm first."
        )
    if previous:
        previous.check_files()
        if previous.grace:
            raise ValueError(
                f"Prior recovery state is incomplete for {connector}. "
                f"Remove the prior installation with sudo edid-wizard unpersist {connector} --confirm first."
            )
    if conflict := writer_conflict(connector, roots, previous):
        raise ValueError(conflict)


def writer_conflict(connector: str, roots: Paths, owner: Installation | None) -> str | None:
    """Check competing methods without rejecting the owner's own trial or one-shot files."""
    owned = set(owner.primary) if owner else set()
    for method in ("firmware", "systemd", "udev"):
        for path in roots.primary(connector, method):
            if path not in owned and regular_file(path) is not None:
                return f"An existing override or unmanaged file must be reconciled first: {path}"
    one_rule = roots.primary(connector, "udev", oneshot=True)[1]
    if one_rule not in owned and regular_file(one_rule) is not None:
        return "A one-shot rule already exists. Remove the prior installation first."
    return None
