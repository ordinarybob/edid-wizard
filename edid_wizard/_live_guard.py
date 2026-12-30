"""Volatile /run/udev/rules.d disconnect and monitor-swap guard for temporary live overrides."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from contextlib import suppress
from pathlib import Path

from ._atomic import atomic_write
from ._logging import get_logger
from ._naming import extract_card_number, extract_connector_suffix, validate_connector
from .backup import _read_file

logger = get_logger(__name__)

DEFAULT_RUNTIME_DIR = "/run/edid-wizard"
DEFAULT_VOLATILE_RULES_DIR = "/run/udev/rules.d"
_DISCONNECT_DEBOUNCE_SECONDS = 0.25


def _validate_udev_token(label: str, value: str) -> str:
    if not value or any(ch.isspace() or ch in {'"', "'", "\\", "\0"} for ch in value):
        raise ValueError(f"Unsafe {label} for udev rule (contains whitespace or metacharacters): {value!r}")
    return value


def _resolve_dirs(
    drm_base: str,
    runtime_dir: str | None,
    volatile_rules_dir: str | None,
) -> tuple[Path, Path] | None:
    if runtime_dir is not None or volatile_rules_dir is not None:
        return (
            Path(os.path.abspath(runtime_dir or DEFAULT_RUNTIME_DIR)),
            Path(os.path.abspath(volatile_rules_dir or DEFAULT_VOLATILE_RULES_DIR)),
        )
    if os.path.abspath(drm_base) != "/sys/class/drm":
        return None
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    return Path(DEFAULT_RUNTIME_DIR), Path(DEFAULT_VOLATILE_RULES_DIR)


def _state_file(connector: str, runtime_dir: Path) -> Path:
    return runtime_dir / "live" / f"{connector}.state"


def _rule_file(connector: str, volatile_rules_dir: Path) -> Path:
    return volatile_rules_dir / f"92-edid-wizard-live-{connector}.rules"


def _reload_udev_rules() -> None:
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["udevadm", "control", "--reload-rules"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
        )


def render_live_guard_rule(
    connector: str,
    python_path: str,
    *,
    runtime_dir: str = DEFAULT_RUNTIME_DIR,
    volatile_rules_dir: str = DEFAULT_VOLATILE_RULES_DIR,
) -> str:
    validate_connector(connector)
    card = extract_card_number(connector)
    suffix = extract_connector_suffix(connector)
    pkg_root = _validate_udev_token("pkg_root", str(Path(__file__).resolve().parents[1]))
    safe_python = _validate_udev_token("python_path", python_path)
    safe_runtime_dir = _validate_udev_token("runtime_dir", os.path.abspath(runtime_dir))
    safe_rules_dir = _validate_udev_token("volatile_rules_dir", os.path.abspath(volatile_rules_dir))
    cmd = (
        f"/usr/bin/env PYTHONPATH={pkg_root} {safe_python} -s -B -m edid_wizard _live-udev-guard {connector} "
        f"--runtime-dir={safe_runtime_dir} "
        f"--volatile-rules-dir={safe_rules_dir}"
    )
    return (
        "# Volatile EDID Wizard live override disconnect/swap guard (auto-cleared on reboot)\n"
        f'SUBSYSTEM=="drm", ACTION=="add|change", KERNEL=="{connector}", RUN+="{cmd}"\n'
        f'SUBSYSTEM=="drm", ACTION=="change", KERNEL=="card{card}", ENV{{HOTPLUG}}=="1", '
        f'ENV{{PROPERTY}}=="", ENV{{CONNECTOR}}=="", RUN+="{cmd}"\n'
        f'SUBSYSTEM=="drm", ACTION=="change", KERNEL=="card{card}", ENV{{HOTPLUG}}=="1", '
        'ENV{PROPERTY}=="", ENV{CONNECTOR}=="[1-9]*", ENV{CONNECTOR}!="*[!0-9]*", '
        f'TEST=="/sys/class/drm/{connector}/connector_id", '
        f'PROGRAM=="/usr/bin/test $env{{CONNECTOR}} = $attr{{{connector}/connector_id}}", '
        f'RUN+="{cmd}"\n'
        f'SUBSYSTEM=="drm", ACTION=="change", KERNEL=="card{card}", ENV{{HOTPLUG}}=="1", '
        'ENV{PROPERTY}=="", ENV{CONNECTOR}=="[1-9]*", ENV{CONNECTOR}!="*[!0-9]*", '
        f'TEST!="/sys/class/drm/{connector}/connector_id", '
        f'PROGRAM=="/bin/grep -Fxq \'connector[$env{{CONNECTOR}}]: {suffix}\' '
        f'/sys/kernel/debug/dri/{card}/state", '
        f'RUN+="{cmd}"\n'
    )


def arm_live_override_guard(
    connector: str,
    original: bytes,
    applied: bytes,
    *,
    drm_base: str = "/sys/class/drm",
    debug_base: str = "/sys/kernel/debug/dri",
    runtime_dir: str | None = None,
    volatile_rules_dir: str | None = None,
    python_path: str | None = None,
    reload_rules: bool = True,
) -> bool:
    """Install a volatile /run udev rule that clears a temporary live override on unplug or swap."""
    from . import system

    validate_connector(connector)
    dirs = _resolve_dirs(drm_base, runtime_dir, volatile_rules_dir)
    if dirs is None:
        return False
    if runtime_dir is None and volatile_rules_dir is None:
        try:
            from . import persist

            if persist.installed_method(connector) is not None:
                return False
        except Exception:
            pass
    run_root, rules_root = dirs
    if run_root.is_symlink() or rules_root.is_symlink():
        return False

    interpreter = python_path
    if interpreter is None:
        try:
            from .persist._state import boot_python

            interpreter = boot_python()
        except Exception as exc:
            logger.warning(
                "Skipping volatile live-override udev guard for %s because the interpreter or package path "
                "is not trusted for root hotplug execution: %s",
                connector,
                exc,
            )
            return False

    identity_hex = system._display_identity(original).hex()
    applied_identity_hex = system._display_identity(applied).hex()
    payload = (
        json.dumps(
            {
                "connector": connector,
                "applied_sha256": hashlib.sha256(applied).hexdigest(),
                "baseline_identity_hex": identity_hex,
                "applied_identity_hex": applied_identity_hex,
                "drm_base": drm_base,
                "debug_base": debug_base,
            },
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")
    try:
        rule_body = render_live_guard_rule(
            connector,
            interpreter,
            runtime_dir=str(run_root),
            volatile_rules_dir=str(rules_root),
        ).encode("utf-8")
    except ValueError as exc:
        logger.warning("Skipping volatile live-override udev guard for %s: %s", connector, exc)
        return False
    try:
        (run_root / "live").mkdir(parents=True, exist_ok=True)
        rules_root.mkdir(parents=True, exist_ok=True)
        atomic_write(_state_file(connector, run_root), payload, mode=0o600)
        atomic_write(_rule_file(connector, rules_root), rule_body, mode=0o644)
    except OSError:
        return False
    if reload_rules and runtime_dir is None and volatile_rules_dir is None:
        _reload_udev_rules()
    return True


def disarm_live_override_guard(
    connector: str,
    *,
    drm_base: str = "/sys/class/drm",
    runtime_dir: str | None = None,
    volatile_rules_dir: str | None = None,
    reload_rules: bool = True,
) -> bool:
    """Remove the volatile /run live-override guard rule and state file."""
    validate_connector(connector)
    dirs = _resolve_dirs(drm_base, runtime_dir, volatile_rules_dir)
    if dirs is None:
        return False
    run_root, rules_root = dirs
    removed = False
    for target in (_rule_file(connector, rules_root), _state_file(connector, run_root)):
        if target.is_symlink():
            continue
        try:
            if target.exists():
                target.unlink()
                removed = True
        except OSError:
            pass
    if removed and reload_rules and runtime_dir is None and volatile_rules_dir is None:
        _reload_udev_rules()
    return removed


def run_live_udev_guard(
    connector: str,
    *,
    runtime_dir: str = DEFAULT_RUNTIME_DIR,
    volatile_rules_dir: str = DEFAULT_VOLATILE_RULES_DIR,
) -> str:
    """Handle a DRM hotplug change for a guarded temporary live override."""
    from . import system

    validate_connector(connector)
    run_root = Path(os.path.abspath(runtime_dir))
    rules_root = Path(os.path.abspath(volatile_rules_dir))
    state_path = _state_file(connector, run_root)
    if state_path.is_symlink() or not state_path.is_file():
        disarm_live_override_guard(
            connector, runtime_dir=str(run_root), volatile_rules_dir=str(rules_root), reload_rules=False,
        )
        return "inactive"
    try:
        state = json.loads(state_path.read_bytes().decode("utf-8"))
        applied_sha256 = str(state["applied_sha256"])
        baseline_identity = str(state["baseline_identity_hex"])
        drm_base = str(state["drm_base"])
        debug_base = str(state["debug_base"])
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
        disarm_live_override_guard(
            connector, runtime_dir=str(run_root), volatile_rules_dir=str(rules_root), reload_rules=False,
        )
        return "invalid"

    with system._locked(connector, drm_base, debug_base) as endpoint:
        current_slot = endpoint.read()
        if current_slot is None or hashlib.sha256(current_slot).hexdigest() != applied_sha256:
            disarm_live_override_guard(
                connector, runtime_dir=str(run_root), volatile_rules_dir=str(rules_root), reload_rules=False,
            )
            return "superseded"

        status_path = Path(drm_base) / connector / "status"
        try:
            status_bytes = _read_file(status_path, 64)
        except (OSError, ValueError):
            return "retained"

        if status_bytes == b"disconnected\n":
            time.sleep(_DISCONNECT_DEBOUNCE_SECONDS)
            try:
                status_bytes = _read_file(status_path, 64)
            except (OSError, ValueError):
                return "retained"
            if status_bytes == b"disconnected\n":
                recheck_slot = endpoint.read()
                if recheck_slot is None or hashlib.sha256(recheck_slot).hexdigest() != applied_sha256:
                    disarm_live_override_guard(
                        connector, runtime_dir=str(run_root), volatile_rules_dir=str(rules_root), reload_rules=False,
                    )
                    return "superseded"
                endpoint.send(None)
                disarm_live_override_guard(
                    connector, runtime_dir=str(run_root), volatile_rules_dir=str(rules_root), reload_rules=False,
                )
                return "cleared-on-disconnect"

        if status_bytes == b"connected\n":
            reported = endpoint.recovery_property()
            if reported:
                allowed_ids = {baseline_identity, str(state.get("applied_identity_hex", baseline_identity))}
                reported_id: str | None
                try:
                    reported_id = system._display_identity(reported).hex()
                except ValueError:
                    reported_id = None
                if reported_id is None or reported_id not in allowed_ids:
                    endpoint.send(None)
                    with suppress(OSError, ValueError):
                        endpoint.detect(None, expected_current=(reported, b""))
                    disarm_live_override_guard(
                        connector,
                        runtime_dir=str(run_root),
                        volatile_rules_dir=str(rules_root),
                        reload_rules=False,
                    )
                    return "cleared-on-identity-change" if reported_id is not None else "cleared-on-unreadable-edid"
    return "retained"
