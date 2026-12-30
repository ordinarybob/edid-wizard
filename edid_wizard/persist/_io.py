"""Persistence locks, file snapshots and service compensation."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .._atomic import atomic_write, sync_directory
from .._errors import ConfirmGateError, PersistenceRollbackError, PersistError
from .._naming import validate_connector
from ..backup import _read_file
from ._paths import Paths, _install_lock_path

_SUBPROCESS_TIMEOUT = 30.0

# Competing writers use the configured search directories, including methods
# whose directories are unused by the owner stored on disk.
RemovalReview = tuple[Paths, dict[str, object]]


def _atomic_write_bytes(
    path: str | os.PathLike[str], data: bytes, *, mode: int = 0o644, exclusive: bool = False,
    published: Callable[[os.stat_result], None] | None = None,
) -> None:
    atomic_write(Path(path), data, mode=mode, exclusive=exclusive, published=published)


def _atomic_write_text(
    path: str | os.PathLike[str], text: str, *, mode: int = 0o644, encoding: str = "utf-8",
) -> None:
    _atomic_write_bytes(path, text.encode(encoding), mode=mode)


def encode_json(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def remove_file(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return
    sync_directory(path.parent)


def regular_file(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise OSError(errno.ELOOP, "Expected a regular file, refusing link or device", str(path))
    return info


def check_removal_directory(path: Path) -> None:
    """Do not follow a substituted state, service, helper or payload directory."""
    try:
        actual = path.resolve()
    except RuntimeError as exc:
        raise PersistError(f"Cannot resolve installation directory {path}") from exc
    # On merged-usr systems /lib is a distribution link to /usr/lib.
    # On OSTree/rpm-ostree systems /usr/local is a distribution link to /var/usrlocal.
    allowed_link = (
        path == Path("/lib/firmware/edid")
        and actual == Path("/usr/lib/firmware/edid")
        and Path("/lib").resolve() == Path("/usr/lib")
    ) or (
        path == Path("/usr/local/sbin")
        and actual == Path("/var/usrlocal/sbin")
        and Path("/usr/local").resolve() == Path("/var/usrlocal")
    )
    if actual != path and not allowed_link:
        raise PersistError(f"Refusing a linked installation directory: {path}")
    try:
        info = path.stat()
    except FileNotFoundError:
        return
    if os.name == "posix" and (info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022):
        raise PersistError(f"Untrusted installation directory: {path}")


@contextmanager
def advisory_lock(path: Path, *, wait: bool = False) -> Iterator[None]:
    """Keep the lock name stable across failed acquisition, release and subsequent writers."""
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(f"concurrent install in progress ({path})") from exc
        yield
    finally:
        os.close(fd)


def pending_group(roots: Paths) -> tuple[str, ...]:
    """An interrupted group must block all its writers, including boot helpers."""
    journal = roots.journal("group")
    try:
        entry = json.loads(_read_file(journal, 8 * 1024 * 1024))
        names, files = entry["members"], entry["files"]
        if (entry["connector"] != "group" or entry["method"] != "systemd-group"
                or not isinstance(files, dict) or not isinstance(names, list) or len(names) < 2
                or any(not isinstance(n, str) for n in names) or names != sorted(set(names))):
            raise ValueError("Invalid group")
        for name in names:
            validate_connector(name)
        records = {p for p in files if Path(p).match("installation-*.json")}
        if records != {str(roots.record(name)) for name in names}:
            raise ValueError("Inconsistent group ownership")
        return tuple(names)
    except FileNotFoundError:
        # Another group completed between inspection and open.
        return ()
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise PersistError(f"Unreadable group recovery record: {journal}") from exc


def check_pending(connector: str, roots: Paths, *, allow_pending: bool = False) -> None:
    if connector in pending_group(roots):
        raise PersistError(f"Incomplete group operation for {connector}. Recovery record: {roots.journal('group')}")
    journal = roots.journal(connector)
    if not allow_pending and regular_file(journal) is not None:
        raise PersistError(f"Incomplete persistence transaction for {connector}. Recovery record: {journal}")


@contextmanager
def connector_lock(connector: str, roots: Paths, *, allow_pending: bool = False) -> Iterator[None]:
    validate_connector(connector)
    with advisory_lock(_install_lock_path(connector, state_dir=roots.state)):
        check_pending(connector, roots, allow_pending=allow_pending)
        yield


def command(*args: str) -> None:
    """All service commands use the facade's runner and require a successful exit."""
    from . import _run

    result = _run(list(args), timeout=_SUBPROCESS_TIMEOUT)
    if result.returncode:
        detail = result.stderr or ""
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        raise PersistError(f"{' '.join(args)} failed (exit {result.returncode}) {detail.strip()}")


def service_enabled(name: str, *, strict: bool = False, retired: bool = False) -> bool:
    from . import _run

    result = _run(["systemctl", "is-enabled", name], text=True, timeout=_SUBPROCESS_TIMEOUT)
    output = result.stdout or ""
    if isinstance(output, bytes):
        output = output.decode(errors="replace")
    state = output.strip()
    if result.returncode == 0 and state == "enabled":
        return True
    # systemd 252 reports a missing unit only on stderr. Never infer absence
    # from a failed lookup or translated text. Consult the manager only for
    # a unit whose file this transaction expects to be absent.
    if strict and retired and result.returncode == 1 and not state:
        check = _run(
            ["systemctl", "show", "--property=LoadState", "--value", name],
            text=True, timeout=_SUBPROCESS_TIMEOUT,
        )
        if check.returncode == 0 and (check.stdout or "").strip() in ("not-found", b"not-found"):
            return False
    if strict and (result.returncode == 0 or state not in {"disabled", "not-found"}):
        raise PersistError(f"Could not determine activation of {name} (exit {result.returncode}, {state!r})")
    return False


@dataclass(frozen=True)
class Snapshot:
    mode: int
    data: bytes
    # File identity belongs to this transaction, never to the portable archive.
    device: int
    inode: int
    owner: tuple[int, int]

    @classmethod
    def from_stat(cls, info: os.stat_result, data: bytes) -> Snapshot:
        return cls(stat.S_IMODE(info.st_mode), data, info.st_dev, info.st_ino, (info.st_uid, info.st_gid))

    @classmethod
    def capture(cls, path: Path, *, limit: int | None = None) -> Snapshot | None:
        info = regular_file(path)
        if info is None:
            return None
        if limit is not None and info.st_size > limit:
            raise PersistError(f"File exceeds {limit} bytes at {path}")
        data = _read_file(path, info.st_size)
        snapshot = cls.from_stat(info, data)
        if len(data) != info.st_size or snapshot != cls.from_stat(path.lstat(), data):
            raise PersistError(f"File changed during capture: {path}")
        return snapshot

    @classmethod
    def write(
        cls, path: Path, data: bytes, *, exclusive: bool, mode: int = 0o600, owner: tuple[int, int] | None = None,
    ) -> Snapshot:
        published: list[os.stat_result] = []
        atomic_write(path, data, mode=mode, exclusive=exclusive, owner=owner, published=published.append)
        result = cls.from_stat(published[0], data)
        result.verify(path)
        return result

    def fingerprint(self) -> list[object]:
        """Stable JSON identity for reviews and reload retries without including file contents."""
        return [self.device, self.inode, list(self.owner), self.mode, hashlib.sha256(self.data).hexdigest()]

    def verify(self, path: Path) -> None:
        if self.capture(path) != self:
            raise PersistError(f"Installation file changed during the transaction: {path}")

    def restore(self, path: Path, *, exclusive: bool = False) -> Snapshot:
        if self.capture(path) == self:
            return self
        path.parent.mkdir(parents=True, exist_ok=True)
        restored = self.write(path, self.data, mode=self.mode, exclusive=exclusive, owner=self.owner)
        if restored.mode != self.mode or restored.owner != self.owner:
            raise OSError(f"Restoration did not verify for {path}")
        return restored


class Transaction:
    """Register snapshots before publication. Keep evidence if compensation cannot finish."""

    def __init__(self, roots: Paths, connector: str, files: Sequence[Path], method: str) -> None:
        self.roots = roots
        self.connector = connector
        self.method = method
        self.journal = roots.journal(connector)
        self.previous = {p: Snapshot.capture(p) for p in dict.fromkeys(files)}
        self.published: dict[Path, Snapshot] = {}
        self.services: dict[str, bool] = {}
        self.changed_units: dict[str, bool] = {}
        self.reload_systemd = False
        self.reload_udev = False
        self.retry_reload = False
        self.live_snapshot: Any = None
        self.members: dict[str, list[Path]] = {}
        self.retired: set[Path] = set()
        self.retained: set[Path] = set()
        self.removing: tuple[str, ...] = ()
        self.removal_paths: tuple[Path, ...] = ()

    @classmethod
    def systemd_group(
        cls, roots: Paths, members: dict[str, list[Path]], *, removing: Sequence[str] = (),
        retained: Sequence[Path] = (),
    ) -> Transaction:
        """Use one exclusive journal and one commit point for all boot services."""
        paths = [p for files in members.values() for p in files]
        if len(set(paths)) != len(paths):
            raise ValueError("Group operation paths overlap")
        tx = cls(roots, "group", paths, "systemd-group")
        tx.members = members
        tx.removing = tuple(removing)
        tx.removal_paths = tuple(path for name in tx.removing for path in members[name])
        # Prior backups are dependencies, never destinations. Check them
        # through commit and rollback without nesting archives on every edit.
        tx.retained = set(retained)
        return tx

    def retain_backup(self, connector: str, installation_id: str, *, optional: bool = False) -> None:
        """Guard an archive through commit and compensation without copying it into the journal."""
        path = self.roots.backup(connector, installation_id)
        if path in self.previous or connector not in (self.members or {self.connector}):
            raise RuntimeError(f"Invalid retained backup for {connector}")
        try:
            before = Snapshot.capture(path)
        except OSError as exc:
            # Explicit removal can still retire an owner with an unusable archive.
            if optional and (exc.errno == errno.ELOOP or isinstance(exc, PermissionError)):
                return
            raise
        if before is None and not optional:
            raise ConfirmGateError(f"Required installation backup changed. Missing file at {path}")
        self.previous[path] = before
        self.retained.add(path)
        if self.members:
            # Include this dependency in the per-owner checks before re-enabling
            # a service. The list of files to retire was fixed at construction.
            self.members[connector].append(path)

    def require_unused(self) -> None:
        if any(snapshot is not None for snapshot in self.previous.values()):
            raise PersistError("First installation requires unused files and no prior owner")

    def _verify(self, path: Path) -> None:
        """Match a published file by identity, permissions and bytes, or its initial state."""
        expected = self.published.get(path, self.previous[path])
        if expected is not None:
            expected.verify(path)
        elif regular_file(path) is not None:
            raise PersistError(f"Installation file changed during the transaction: {path}")

    def consume(self, path: Path) -> None:
        """Retire only a verified file. Unlink may succeed before a failed directory sync."""
        if path in self.retained:
            raise RuntimeError(f"Cannot retire a retained backup: {path}")
        self._verify(path)
        self.retired.add(path)
        if path not in self.published and self.previous[path] is None:
            return
        remove_file(path)
        self.published.pop(path, None)

    def _undo_file(self, path: Path, prior: Snapshot | None) -> None:
        if path in self.retired:
            if prior is not None:
                self.previous[path] = prior.restore(path, exclusive=True)
            elif regular_file(path) is not None:
                raise PersistError(f"Retired file was replaced: {path}")
            return
        self._verify(path)
        if path in self.published:
            if prior is None:
                remove_file(path)
            else:
                self.previous[path] = prior.restore(path)

    def _check_original(self, paths: Sequence[Path]) -> None:
        for path in paths:
            if Snapshot.capture(path) != self.previous[path]:
                raise PersistError(f"Reviewed installation changed at {path}")

    def check_owner(self, unit: str | None = None) -> None:
        """Recheck the full owner, including absent trial witnesses, before touching a service."""
        for paths in self.members.values() or (list(self.previous),):
            if unit is None or any(path.name == unit for path in paths):
                self._check_original(paths)

    def check_removal(self, roots: Paths, *, started: bool = False) -> None:
        """An independent writer or trial can appear while a service query is pending."""
        name = self.connector
        check_pending(name, roots, allow_pending=started)
        directories = {path.parent for path in self.previous}
        if not self.retained:  # Rehearsals have a log directory instead of an archive.
            directories.add(Path(roots.rehearsal))
        for directory in sorted(directories):
            check_removal_directory(directory)
        self._check_unowned_paths(roots, name)

    def check_group_removals(self) -> None:
        """Check each retiring owner independently of the group's own journal."""
        for name in self.removing:
            if regular_file(self.roots.journal(name)) is not None:
                raise ConfirmGateError(f"Unexpected recovery record for {name}: {self.roots.journal(name)}")
            self._check_unowned_paths(self.roots, name)

    def _check_unowned_paths(self, roots: Paths, name: str) -> None:
        paths = [*roots.grace_files(name), *roots.trial_files(name), roots.primary(name, "udev", oneshot=True)[1]]
        for method in ("firmware", "systemd", "udev"):
            paths.extend(roots.primary(name, method))
        for path in dict.fromkeys(paths):
            if path not in self.previous and regular_file(path) is not None:
                raise ConfirmGateError(f"Unreviewed writer or recovery evidence on {name}: {path}")

    def retire_group(self) -> None:
        if not self.removal_paths:
            raise RuntimeError("Expected a group removal")
        # Other group members may already have published their new trials.
        # Recheck every retiring owner, then each file immediately before unlink.
        self.check_group_removals()
        self._check_original(self.removal_paths)
        for path in reversed(self.removal_paths):
            self.consume(path)
            if path.name in self.services:
                # Even a writer already disabled at review must stay disabled
                # through the reload that follows removal of its unit file.
                self.changed_units[path.name] = False

    def review_state(self, *, new_backups: Sequence[Path] = ()) -> dict[str, Any]:
        """Bind approval to the files inspected on this host, excluding generated destinations."""
        return {
            "services": self.services,
            "files": {
                str(p): before.fingerprint() if before is not None else None
                for p, before in self.previous.items() if p not in new_backups
            },
        }

    def serialize(self) -> dict[str, Any]:
        return {
            "connector": self.connector,
            "method": self.method,
            **({"members": sorted(self.members)} if self.members else {}),
            "services": self.services,
            "files": {
                str(p): {"mode": b.mode, "data": b.data.hex()} if b else None
                for p, b in self.previous.items() if p not in self.retained
            },
        }

    def save(self, path: Path, *, original: bytes) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        archive = self.serialize()
        if self.members:
            # Each owner can recover independently once the common journal is gone.
            owner = next(name for name, paths in self.members.items() if path in paths)
            files = [p for p in self.members[owner] if p not in self.retained]
            archive = {
                "connector": owner, "method": "systemd",
                "services": {p.name: self.services[p.name] for p in files if p.name in self.services},
                "files": {str(p): archive["files"][str(p)] for p in files},
            }
        if self.previous[path] is not None or path in self.published:
            raise FileExistsError(f"Backup already exists: {path}")
        self.publish(path, encode_json({**archive, "original": original.hex()}), mode=0o600)

    def publish(self, path: Path, data: bytes, *, mode: int = 0o644) -> None:
        from . import _atomic_write_bytes

        if path not in self.previous or path in self.retained or path in self.removal_paths:
            raise RuntimeError(f"Unregistered publication path {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        self._verify(path)

        def published(info: os.stat_result) -> None:
            self.published[path] = Snapshot.from_stat(info, data)

        # A first publication cannot replace a file that appeared after review.
        # A one-shot owner can update its own verified record on success.
        exclusive = self.previous[path] is None and path not in self.published
        _atomic_write_bytes(path, data, mode=mode, exclusive=exclusive, published=published)
        self._verify(path)

    def reload_units(self) -> None:
        # A timeout does not establish whether the manager loaded the new unit.
        self.reload_systemd = True
        command("systemctl", "daemon-reload")

    def enable(self, unit: Path) -> None:
        self.reload_units()
        if self.previous.get(unit) is None and service_enabled(unit.name, strict=True):
            raise PersistError(f"An existing registration already enables {unit.name}")
        self._verify(unit)
        self.changed_units[unit.name] = True
        command("systemctl", "enable", unit.name)
        self._verify(unit)
        if not service_enabled(unit.name, strict=True):
            raise PersistError(f"Cannot verify that {unit.name} is enabled")

    def disable(self, unit: Path) -> None:
        self.reload_systemd = True
        self._verify(unit)
        self.changed_units[unit.name] = False
        command("systemctl", "disable", unit.name)
        missing = self.previous[unit] is None and unit not in self.published
        if service_enabled(unit.name, strict=True, retired=missing):
            raise PersistError(f"{unit.name} remains enabled")

    def reload_rules(self) -> None:
        self.reload_udev = True
        command("udevadm", "control", "--reload-rules")

    def compensate(self) -> list[str]:
        failures: list[str] = []

        def attempt(operation: Any, *args: object, **kwargs: object) -> None:
            try:
                operation(*args, **kwargs)
            except Exception as error:
                failures.append(str(error))

        if self.live_snapshot is not None:
            from ..system import restore_override
            attempt(restore_override, self.live_snapshot, confirm=True)
        if self.reload_systemd:
            for name, enabled in self.services.items():
                if not enabled and self.changed_units.get(name):
                    unit = next(p for p in self.previous if p.name == name)
                    try:
                        self._verify(unit)
                    except Exception as error:
                        failures.append(str(error))
                        continue
                    attempt(command, "systemctl", "disable", name)
                    # Check while the new unit still exists. Removing its file can
                    # hide a surviving registration from the service manager.
                    try:
                        if service_enabled(name, strict=True):
                            failures.append(f"{name} remains enabled")
                    except Exception as error:
                        failures.append(str(error))
        for path, previous in reversed(self.previous.items()):
            attempt(self._undo_file, path, previous)
        if self.reload_systemd:
            try:
                command("systemctl", "daemon-reload")
            except Exception as error:
                # An isolated reload failure can be retried without publishing
                # files, toggling services, applying an EDID or rerunning a boot edit.
                self.retry_reload = (
                    self.method in {"systemd", "udev"} and not failures
                    and not self.changed_units and not self.reload_udev and self.live_snapshot is None
                )
                failures.append(str(error))
            for name, enabled in self.services.items():
                if enabled and name in self.changed_units:
                    # Never enable a replaced service or a partially restored owner.
                    try:
                        self.check_owner(name)
                    except Exception as error:
                        failures.append(str(error))
                        continue
                    attempt(command, "systemctl", "enable", name)
            # Reloading or restoring a peer may change an earlier registration.
            # Observe again after every restore, without toggling an unexpected owner.
            for name, enabled in self.services.items():
                if name not in self.changed_units and not (self.removal_paths or self.retained):
                    continue
                present = any(p.name == name and before is not None for p, before in self.previous.items())
                if not present and not self.changed_units.get(name):
                    continue  # No enable attempt on this originally absent unit.
                try:
                    if service_enabled(name, strict=True, retired=not present) != enabled:
                        failures.append(f"Activation mismatch for {name}")
                except Exception as exc:
                    failures.append(str(exc))
        if self.reload_udev:
            attempt(command, "udevadm", "control", "--reload-rules")
        if self.removal_paths or self.retained or self.retry_reload:
            # Recheck restored owners and their backups after the last service
            # operation, even if no file was retired or no unit was enabled.
            attempt(self.check_owner)
        return failures

    def capture_services(self, units: Sequence[Path]) -> None:
        """Include service state in a review before opening the recovery journal."""
        for unit in units:
            self.services[unit.name] = service_enabled(unit.name, strict=True) if self.previous.get(unit) else False

    def check_activation(self) -> None:
        """Verify the expected registration of each changed service, including retired units."""
        for name, expected in self.changed_units.items():
            retired = not expected and any(path.name == name for path in self.retired)
            if service_enabled(name, strict=True, retired=retired) != expected:
                raise PersistError(f"Activation changed before commit for {name}")

    @contextmanager
    def protect(
        self, units: Sequence[Path] = (), *, boot: AbstractContextManager[None] | None = None,
        verify_display: Callable[[], None] | None = None, reviewed: RemovalReview | None = None,
    ) -> Iterator[Transaction]:
        self.capture_services(units)
        if reviewed is not None:
            # Adapter discovery and service queries may outlive a removal review.
            if self.review_state() != reviewed[1]:
                raise ConfirmGateError(f"The reviewed installation changed for {self.connector}")
            self.check_removal(reviewed[0])
            self.check_owner()
        self.check_group_removals()
        journal_bytes = encode_json(self.serialize())
        guard = Snapshot.write(self.journal, journal_bytes, exclusive=True)
        try:
            # Journal removal and its directory sync are part of the commit.
            # Retain the bootloader and image snapshots until both succeed.
            with boot if boot is not None else nullcontext():
                yield self
                self.check_activation()
                # Service queries can wait for the manager. Recheck displays while
                # rollback of the boot image, services and files is still armed.
                if verify_display is not None:
                    verify_display()
                if reviewed is not None:
                    self.check_removal(reviewed[0], started=True)
                self.check_group_removals()
                for path in self.previous:
                    if path in self.retired:
                        if regular_file(path) is not None:
                            raise PersistError(f"Retired file was replaced: {path}")
                    else:
                        self._verify(path)
                guard.verify(self.journal)
                remove_file(self.journal)
        except BaseException as exc:
            # A failed commit sync may follow a successful unlink. Reestablish
            # the guard before compensation, but never replace a different file.
            try:
                if regular_file(self.journal) is None:
                    guard = Snapshot.write(self.journal, journal_bytes, exclusive=True)
                else:
                    guard.verify(self.journal)
            except (OSError, ValueError, PersistError) as guard_error:
                raise PersistenceRollbackError(
                    f"Cannot protect rollback after {exc}. Check installations before restarting. "
                    f"Recovery record: {self.journal} ({guard_error})"
                ) from exc
            failures = self.compensate()
            if not failures and not getattr(exc, "rollback_failed", False):
                try:
                    guard.verify(self.journal)
                    remove_file(self.journal)
                except (OSError, ValueError, PersistError) as cleanup:
                    raise PersistError(
                        f"Changes rolled back, but recovery record cleanup failed at {self.journal}: {cleanup}"
                    ) from exc
                raise
            detail = "; ".join([str(exc), *failures])
            journal = {**self.serialize(), "failure": detail}
            hint = ""
            if self.retry_reload and len(failures) == 1 and not getattr(exc, "rollback_failed", False):
                journal["reload_roots"] = asdict(self.roots)
                # Restoration can replace inodes. Bind only this local retry to the
                # verified post-rollback files, leaving portable archives unchanged.
                for path, restored in self.previous.items():
                    if restored is not None and path not in self.retained:
                        journal["files"][str(path)]["fingerprint"] = restored.fingerprint()
                if self.retained:
                    # A later retry must verify the same private archives as compensation.
                    journal["reload_backups"] = {
                        str(path): before.fingerprint() if before is not None else None
                        for path, before in self.previous.items() if path in self.retained
                    }
                journal["reload_id"] = hashlib.sha256(encode_json(journal)).hexdigest()
            try:
                guard.verify(self.journal)
                atomic_write(self.journal, encode_json(journal))
                if "reload_roots" in journal:
                    hint = f". Check edid-wizard persist-status {self.connector} for the service reload ID."
            except (OSError, ValueError, PersistError) as log_error:
                detail += f". Failed to update recovery log: {log_error}"
            raise PersistenceRollbackError(
                f"Rollback incomplete ({detail}). Recovery record: {self.journal}{hint}"
            ) from exc


@contextmanager
def _install_transaction() -> Iterator[list[Path]]:
    """Compatibility helper for callers creating new paths only. Replacements use Transaction."""
    created: list[Path] = []
    try:
        yield created
    except BaseException:
        for path in reversed(created):
            if path.is_dir():
                path.rmdir()
            else:
                remove_file(path)
        raise
