"""Rollback scope shared by the boot entry and initramfs adapters.

The caller serializes configuration changes. Save only the files actually
touched, including a builder's outputs, before publishing any change to them.
Keep copies on the same volume so even a full volume permits a rename back.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from ._atomic import _identity, atomic_write, sync_directory
from ._errors import PersistError
from ._logging import get_logger

logger = get_logger(__name__)
_CHUNK = 1024 * 1024


def _same_bytes(left: IO[bytes], right: IO[bytes]) -> bool:
    """Read both files again even when a builder preserved size and timestamps."""
    left.seek(0)
    right.seek(0)
    while True:
        chunk = left.read(_CHUNK)
        if chunk != right.read(_CHUNK):
            return False
        if not chunk:
            return True


def _preserved(info: os.stat_result) -> tuple[int, ...]:
    return info.st_mode, info.st_uid, info.st_gid, info.st_size, info.st_mtime_ns


def _unchanged(path: Path, copy: Path) -> bool:
    saved = copy.lstat()
    if not stat.S_ISREG(saved.st_mode):
        raise OSError(f"Invalid rollback copy of {path}")
    try:
        current = path.lstat()
    except FileNotFoundError:
        return False
    if _preserved(current) != _preserved(saved):
        return False
    with path.open("rb") as src, copy.open("rb") as backup:
        return _same_bytes(src, backup)


class BootRollbackError(PersistError):
    """A compensation failed. Retain the installation record for recovery."""

    rollback_failed = True


class BootFiles:
    def __init__(self) -> None:
        self.saved: dict[Path, Path | None] = {}

    def remember(self, path: Path) -> None:
        if path in self.saved:
            return
        try:
            info = path.lstat()
        except FileNotFoundError:
            self.saved[path] = None
            return
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"Refusing to replace non-regular boot file {path}")
        fd, name = tempfile.mkstemp(prefix=".edid-rollback-", dir=path.parent)
        copy = Path(name)
        try:
            try:
                with os.fdopen(fd, "r+b", closefd=False) as out, path.open("rb") as src:
                    if not os.path.samestat(info, os.fstat(src.fileno())):
                        raise OSError(f"Boot file changed before backup of {path}")
                    shutil.copyfileobj(src, out, length=_CHUNK)
                    out.flush()
                    if hasattr(os, "fchown"):
                        saved = os.fstat(fd)
                        if (saved.st_uid, saved.st_gid) != (info.st_uid, info.st_gid):
                            os.fchown(fd, info.st_uid, info.st_gid)
                    shutil.copystat(path, copy)
                    os.fsync(fd)
                    saved = os.fstat(fd)
                    if saved.st_size != info.st_size or not _same_bytes(src, out):
                        raise OSError(f"Incomplete rollback copy of {path}")
            finally:
                os.close(fd)
            if _identity(path.lstat()) != _identity(info):
                raise OSError(f"Boot file changed during backup of {path}")
            staged = copy.lstat()
            if not os.path.samestat(saved, staged) or _preserved(staged) != _preserved(info):
                raise OSError(f"Incomplete rollback copy of {path}")
        except BaseException:
            copy.unlink(missing_ok=True)
            raise
        self.saved[path] = copy

    def write(self, path: Path, text: str, *, executable: bool = False) -> None:
        data = text.encode("utf-8")
        if path.is_symlink():
            raise OSError(f"Refusing to replace symlink {path}")
        try:
            same = path.read_bytes() == data
        except FileNotFoundError:
            same = False
        if same and (not executable or path.stat().st_mode & stat.S_IXUSR):
            return
        self.remember(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, data, mode=0o755 if executable else 0o644)
        if executable and not path.stat().st_mode & stat.S_IXUSR:
            # atomic_write preserves an existing mode, including a disabled hook.
            path.chmod(0o755)

    def remove(self, path: Path) -> None:
        self.remember(path)
        try:
            path.unlink()
        except FileNotFoundError:
            return
        sync_directory(path.parent)

    def finish(self, *, restore: bool) -> list[str]:
        errors: list[str] = []
        for path, copy in reversed(self.saved.items()):
            try:
                if restore:
                    if copy is None:
                        if path.is_symlink() or path.exists():
                            path.unlink()
                            sync_directory(path.parent)
                    elif not _unchanged(path, copy):
                        os.replace(copy, path)
                        sync_directory(path.parent)
                        continue
                if copy is not None:
                    copy.unlink(missing_ok=True)
            except OSError as exc:
                if restore:
                    errors.append(f"{path} (saved copy {copy}): {exc}")
                else:
                    logger.warning("Failed to remove rollback copy %s: %s", copy, exc)
        return errors


class Reversible:
    """An adapter's local changes join any enclosing firmware transaction."""

    _files: BootFiles | None = None

    @contextmanager
    def _changes(self) -> Iterator[BootFiles]:
        if self._files is not None:
            yield self._files
            return
        files = self._files = BootFiles()
        try:
            yield files
        except BaseException as exc:
            errors = files.finish(restore=True)
            if errors:
                raise BootRollbackError(f"{exc}. Could not restore boot state: " + ", ".join(errors)) from exc
            raise
        else:
            files.finish(restore=False)
        finally:
            self._files = None
