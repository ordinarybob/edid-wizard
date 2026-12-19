"""Desktop-environment detection used by the status reporter."""

from __future__ import annotations

import os
import subprocess


def detect_desktop_environment() -> str | None:
    """Detect the running desktop environment.

    Returns one of ``"KDE"``, ``"GNOME"``, ``"sway"``, ``"hyprland"``,
    or ``None`` if detection fails.

    Checks ``XDG_CURRENT_DESKTOP``, ``DESKTOP_SESSION``, and running
    processes.
    """
    from . import _run

    # Check XDG_CURRENT_DESKTOP first (most reliable)
    xdg = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if "kde" in xdg:
        return "KDE"
    if "gnome" in xdg:
        return "GNOME"
    if "sway" in xdg:
        return "sway"
    if "hyprland" in xdg:
        return "hyprland"

    # Fall back to DESKTOP_SESSION
    session = os.environ.get("DESKTOP_SESSION", "").lower()
    if "kde" in session or "plasma" in session:
        return "KDE"
    if "gnome" in session:
        return "GNOME"
    if "sway" in session:
        return "sway"
    if "hyprland" in session:
        return "hyprland"

    # Last resort: check running processes
    try:
        result = _run(
            ["ps", "-eo", "comm", "--no-headers"],
            text=True,
        )
        if result.returncode == 0:
            procs = set(result.stdout.lower().split())
            if "plasmashell" in procs:
                return "KDE"
            if "gnome-shell" in procs:
                return "GNOME"
            if "sway" in procs:
                return "sway"
            if "hyprland" in procs:
                return "hyprland"
    except (OSError, subprocess.TimeoutExpired):
        pass

    return None
