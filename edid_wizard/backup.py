"""
EDID Wizard backup/restore — save and restore EDID binary snapshots.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path


def create_backup(
    edid_data: bytes,
    connector_name: str,
    backup_dir: str = "~/.edid-wizard/backups/",
) -> Path:
    """Save EDID data to a timestamped backup file.

    Creates the backup directory if it does not exist.
    Returns the path to the created backup file.
    """
    dir_path = Path(backup_dir).expanduser()
    dir_path.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{connector_name}_{timestamp}.bin"
    backup_path = dir_path / filename

    backup_path.write_bytes(edid_data)
    return backup_path


def list_backups(
    backup_dir: str = "~/.edid-wizard/backups/",
) -> list[tuple[str, Path]]:
    """Return a sorted list of (connector_name, path) tuples for all backups."""
    dir_path = Path(backup_dir).expanduser()
    if not dir_path.is_dir():
        return []

    results: list[tuple[str, Path]] = []
    for p in sorted(dir_path.glob("*.bin")):
        # Filename format: {connector_name}_{YYYYMMDD_HHMMSS}.bin
        # Split off the last two underscore-separated parts (date, time) to get connector name
        stem = p.stem
        parts = stem.rsplit("_", 2)
        connector_name = parts[0] if len(parts) >= 3 else stem
        results.append((connector_name, p))

    return results


def restore_backup(backup_path: str) -> bytes:
    """Read and return backup file bytes.

    Validates the file size is a multiple of 128 bytes.
    """
    path = Path(backup_path).expanduser()
    data = path.read_bytes()

    if len(data) == 0 or len(data) % 128 != 0:
        raise ValueError(
            f"Invalid EDID backup: size {len(data)} is not a multiple of 128 bytes"
        )

    return data
