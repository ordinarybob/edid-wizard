"""
EDID Wizard system module — Linux DRM/debugfs interactions.

Safety: All hardware write operations are gated behind explicit confirmation.
The confirm parameter must be True for any write to proceed (Write Safety invariant).
Backup support is provided for the Recovery invariant.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

# Connector name pattern: e.g. card0-HDMI-A-1, card1-DP-2, card0-VGA-1,
# card0-DVI-D-1, card0-eDP-1.  Type may contain multiple hyphen-separated
# letter segments (HDMI-A, DVI-D, DVI-I).
_CONNECTOR_RE = re.compile(r"^card\d+(?:-[A-Za-z]+)+-\d+$")


def list_drm_connectors(*, drm_base: str = "/sys/class/drm/") -> list[str]:
    """
    Scan drm_base for connector directories and return a sorted list of names.

    Returns [] if the directory doesn't exist or is empty.
    """
    base = Path(drm_base)
    if not base.is_dir():
        return []
    entries = sorted(
        entry.name
        for entry in base.iterdir()
        if entry.is_dir() and _CONNECTOR_RE.match(entry.name)
    )
    return entries


def read_edid_from_drm(
    connector: str,
    *,
    drm_base: str = "/sys/class/drm/",
) -> bytes:
    """
    Read EDID from /sys/class/drm/{connector}/edid.

    Raises:
        ValueError: If connector name fails path validation, or EDID is empty
                    or not a multiple of 128 bytes.
        FileNotFoundError: If the connector directory or edid file doesn't exist.
    """
    # Path traversal protection
    if not _CONNECTOR_RE.match(connector):
        raise ValueError(
            f"Invalid connector name: {connector!r}. "
            "Must match pattern card<N>-<Type>-<N> (e.g. card0-HDMI-A-1)."
        )

    # Build path using validated connector name (regex guarantees no path
    # separators or traversal characters).  We do NOT resolve symlinks
    # because sysfs entries under /sys/class/drm/ are symlinks to
    # /sys/devices/..., so resolved paths won't share a common prefix.
    edid_path = Path(drm_base) / connector / "edid"

    if not edid_path.parent.exists():
        raise FileNotFoundError(f"Connector directory not found: {connector}")

    if not edid_path.exists():
        raise FileNotFoundError(f"EDID file not found for connector: {connector}")

    data = edid_path.read_bytes()

    if len(data) == 0:
        raise ValueError(f"EDID file is empty for connector: {connector}")

    if len(data) % 128 != 0:
        raise ValueError(
            f"EDID data for {connector} is {len(data)} bytes, "
            "not a multiple of 128 bytes."
        )

    return data


def write_edid_to_drm(
    connector: str,
    data: bytes,
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = "/sys/class/drm/",
    debug_base: str = "/sys/kernel/debug/dri/",
) -> None:
    """
    Write EDID to a DRM connector via debugfs edid_override.

    Safety (Write Safety invariant): confirm must be True to proceed.
    Recovery invariant: if backup_dir is provided, the current EDID is saved
    to {backup_dir}/{connector}_{timestamp}.bin before writing.

    Raises:
        ValueError: If confirm is False, data is invalid, or connector name
                    fails path validation.
        FileNotFoundError: If the debugfs override path doesn't exist.
        OSError: If backup fails.
    """
    if not confirm:
        raise ValueError(
            "Write Safety: confirm=True is required to write to hardware."
        )

    # Path traversal / connector name validation
    if not _CONNECTOR_RE.match(connector):
        raise ValueError(
            f"Invalid connector name: {connector!r}. "
            "Must match pattern card<N>-<Type>-<N> (e.g. card0-HDMI-A-1)."
        )

    # Validate data
    if not data:
        raise ValueError("EDID data must not be empty.")

    if len(data) % 128 != 0:
        raise ValueError(
            f"EDID data is {len(data)} bytes, not a multiple of 128 bytes."
        )

    # Extract card number from connector name (e.g. "card0-HDMI-A-1" -> "0")
    card_match = re.match(r"card(\d+)", connector)
    if not card_match:
        raise ValueError(f"Cannot extract card number from connector: {connector!r}")
    card_num = card_match.group(1)

    # Backup current EDID if requested (Recovery invariant)
    if backup_dir is not None:
        backup_path = Path(backup_dir)
        backup_path.mkdir(parents=True, exist_ok=True)
        current_edid = read_edid_from_drm(connector, drm_base=drm_base)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_file = backup_path / f"{connector}_{timestamp}.bin"
        backup_file.write_bytes(current_edid)

    # Determine the connector suffix (everything after "cardN-")
    connector_suffix = connector[len(f"card{card_num}-"):]

    # Write via debugfs: /sys/kernel/debug/dri/{card}/{connector}/edid_override
    override_path = Path(debug_base) / card_num / f"{connector_suffix}/edid_override"

    override_path.parent.mkdir(parents=True, exist_ok=True)
    override_path.write_bytes(data)


def read_all_edids(
    *,
    drm_base: str = "/sys/class/drm/",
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
            result[connector] = data
        except (FileNotFoundError, ValueError) as e:
            logger.warning("Skipping connector %s: %s", connector, e)
    return result


def write_edid_to_connectors(
    connectors: list[str],
    data: bytes,
    *,
    confirm: bool = False,
    backup_dir: str | None = None,
    drm_base: str = "/sys/class/drm/",
    debug_base: str = "/sys/kernel/debug/dri/",
) -> dict[str, str | None]:
    """
    Write the same EDID data to multiple connectors.

    Safety (Write Safety invariant): confirm must be True to proceed.
    Recovery invariant: if backup_dir is provided, backups are created for
    each connector before writing. Stops on first backup failure.

    Returns a dict mapping connector name to None (success) or an error
    message string (failure). Continues writing to remaining connectors
    if one write fails.

    Raises:
        ValueError: If confirm is False.
    """
    if not confirm:
        raise ValueError(
            "Write Safety: confirm=True is required to write to hardware."
        )

    results: dict[str, str | None] = {}

    # Phase 1: Create all backups first (stop on first failure)
    if backup_dir is not None:
        for connector in connectors:
            try:
                backup_path = Path(backup_dir)
                backup_path.mkdir(parents=True, exist_ok=True)
                current_edid = read_edid_from_drm(connector, drm_base=drm_base)
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                backup_file = backup_path / f"{connector}_{timestamp}.bin"
                backup_file.write_bytes(current_edid)
            except (FileNotFoundError, ValueError, OSError) as e:
                # Stop on first backup failure (Recovery invariant)
                for c in connectors:
                    results[c] = f"Aborted: backup failed for {connector}: {e}"
                return results

    # Phase 2: Write to each connector, continuing on failure
    for connector in connectors:
        try:
            write_edid_to_drm(
                connector,
                data,
                confirm=True,
                backup_dir=None,  # backups already handled above
                drm_base=drm_base,
                debug_base=debug_base,
            )
            results[connector] = None
        except (ValueError, FileNotFoundError, OSError) as e:
            results[connector] = str(e)

    return results
