"""Publish a verified, complete regular file without truncating its predecessor."""

from __future__ import annotations

import errno
import os
import stat
import tempfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path


def sync_directory(directory: Path) -> None:
    """Make a rename durable on Linux. A failed sync must reach the caller."""
    if os.name == "posix":
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _metadata(path: Path) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        raise OSError(errno.ELOOP, "Refusing to replace a symlink", str(path))
    if not stat.S_ISREG(info.st_mode):
        raise OSError(errno.EINVAL, "Expected a regular file", str(path))
    return info


def _identity(info: os.stat_result | None) -> tuple[int, ...] | None:
    if info is None:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def atomic_write(
    path: Path, data: bytes, *, mode: int = 0o600, exclusive: bool = False,
    published: Callable[[os.stat_result], None] | None = None, owner: tuple[int, int] | None = None,
) -> None:
    """Stage beside the destination, sync, verify and publish.

    Preserve owner and permissions on replacement. Never follow a destination
    symlink. Exclusive creation uses a hard link, so it cannot race an earlier
    existence check. Coordinating writers must also hold their operation lock.
    A directory sync error after publication is a durability failure and must
    be handled by the enclosing transaction.
    """
    path = Path(path)
    original = _metadata(path)
    if exclusive and original is not None:
        raise FileExistsError(errno.EEXIST, "File already exists", str(path))
    fd, temporary = tempfile.mkstemp(prefix=".edid-", dir=path.parent)
    tmp = Path(temporary)
    try:
        try:
            with os.fdopen(fd, "w+b", closefd=False) as stream:
                if stream.write(data) != len(data):
                    raise OSError(errno.EIO, "Short write", str(path))
                stream.flush()
                if os.name == "posix":
                    staged = os.fstat(fd)
                    if original is not None:
                        mode = stat.S_IMODE(original.st_mode) & 0o777
                        owner = original.st_uid, original.st_gid
                    if owner is not None and (staged.st_uid, staged.st_gid) != owner:
                        os.fchown(fd, *owner)
                    if stat.S_IMODE(staged.st_mode) != mode:
                        try:
                            os.fchmod(fd, mode)
                        except OSError as exc:
                            # On vfat ESPs mounted with umask=0077 (without quiet), fchmod can
                            # raise EPERM/EOPNOTSUPP even for root and files present mode 0o700
                            # (owner rwx). Tolerate only when creating a new file whose mode adds
                            # at most owner-execute (0o100) and zero group/other/special bits —
                            # never weaken a 0o600 secret.
                            if not (
                                original is None
                                and exc.errno in (errno.EPERM, errno.EOPNOTSUPP)
                                and (stat.S_IMODE(staged.st_mode) & ~(mode | 0o100)) == 0
                            ):
                                raise
                os.fsync(fd)
                stream.seek(0)
                if stream.read(len(data) + 1) != data:
                    raise OSError(errno.EIO, "Staged contents did not verify", str(path))
                staged_stat = os.fstat(fd)
        finally:
            os.close(fd)

        # Windows updates write timestamps on close. Compare the underlying file.
        check = _metadata(tmp)
        if check is None or not os.path.samestat(staged_stat, check) or check.st_size != len(data):
            raise OSError(errno.ESTALE, "Staged file changed", str(path))
        if exclusive:
            os.link(tmp, path)
        else:
            if _identity(_metadata(path)) != _identity(original):
                raise OSError(errno.EBUSY, "Output changed during write", str(path))
            os.replace(tmp, path)
        # Report the exact inode before cleanup or directory sync can fail.
        if published is not None:
            published(staged_stat)
        if exclusive:
            tmp.unlink()
        sync_directory(path.parent)
    finally:
        with suppress(FileNotFoundError):
            tmp.unlink()
