"""Durable, non-overwriting EDID backups for files and live overrides."""

from __future__ import annotations

import os
import re
import stat
from datetime import datetime
from pathlib import Path

from ._atomic import atomic_write, sync_directory
from ._invariants import validate_complete_edid

__all__ = ["create_backup", "list_backups", "restore_backup"]

_STAMP = re.compile(r"_\d{8}_\d{6}(?:_\d{6}(?:_\d+)?)?\Z")
_MAX_EDID = 256 * 128
FILE_BACKUP_DIR = "~/.edid-wizard/backups/"


def _directory(name: str, *, create: bool) -> Path:
    if not name:
        raise ValueError("A backup directory is required")
    directory = Path(name).expanduser().absolute()
    if ".." in directory.parts:
        raise ValueError("Backup directory contains a parent traversal")
    # Inspect every existing component without following links. Only the
    # actual backup may create missing parents and sync their entries.
    for part in (*reversed(directory.parents), directory):
        try:
            mode = part.lstat().st_mode
        except FileNotFoundError:
            if not create:
                break
            part.mkdir(mode=0o700, exist_ok=True)
            sync_directory(part.parent)
            mode = part.lstat().st_mode
        except PermissionError:
            # An unprivileged preview cannot inspect a private backup tree.
            # The writer repeats every check with its own credentials.
            if create:
                raise
            break
        if stat.S_ISLNK(mode):
            raise ValueError(f"Refusing symbolic link in backup directory {part}")
        if not stat.S_ISDIR(mode):
            raise NotADirectoryError(f"Backup path component is not a directory: {part}")
    return directory.resolve(strict=True) if create else directory


def _read_file(path: Path, limit: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"Expected a regular file at {path}")
    with open(path, "rb", opener=lambda filename, options: os.open(filename, flags | options)) as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise ValueError(f"File changed while opening {path}")
        data = stream.read(limit + 1)
        if not os.path.samestat(opened, path.lstat()):
            raise ValueError(f"File changed while reading {path}")
    if len(data) > limit:
        raise ValueError(f"File exceeds {limit} bytes at {path}")
    return data


def create_backup(
    edid_data: bytes,
    connector_name: str,
    backup_dir: str = FILE_BACKUP_DIR,
) -> Path:
    """Save one validated EDID. A label may also be the stem of an offline input file."""
    validate_complete_edid(edid_data)
    if (
        not isinstance(connector_name, str)
        or not connector_name.strip()
        or connector_name in {".", ".."}
        or re.search(r"[/\\:\x00-\x1f\x7f]", connector_name)
    ):
        raise ValueError("Invalid backup name. Use a filename stem without path components.")
    directory = _directory(backup_dir, create=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    prefix = f"{connector_name}_{stamp}"
    index = 0
    while True:
        name = f"{prefix}_{index}" if index else prefix
        path = directory / f"{name}.bin"
        try:
            atomic_write(path, edid_data, exclusive=True)
        except FileExistsError:
            index += 1
            continue
        return path


def list_backups(
    backup_dir: str = FILE_BACKUP_DIR,
) -> list[tuple[str, Path]]:
    """List regular EDID files, including both second and microsecond timestamps."""
    directory = Path(backup_dir).expanduser()
    return [
        (_STAMP.sub("", path.stem), path)
        for path in sorted(directory.glob("*.bin"), key=lambda p: p.name)
        if not path.is_symlink() and path.is_file()
    ]


def restore_backup(backup_path: str | Path) -> bytes:
    """Load a validated EDID file without changing any device."""
    data = _read_file(Path(backup_path).expanduser(), _MAX_EDID)
    if not data or len(data) % 128:
        raise ValueError(f"Invalid EDID backup: size {len(data)} is not a multiple of 128 bytes")
    validate_complete_edid(data)
    return data
