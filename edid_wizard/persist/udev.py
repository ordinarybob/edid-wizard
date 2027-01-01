"""Exact DRM event routing and per-installation apply helpers."""

from __future__ import annotations

import os
import re

from .._naming import extract_card_number, extract_connector_suffix, validate_connector
from ._paths import (
    GRACE_SCRIPT_DIR,
    GRACE_STATE_DIR,
    OVERRIDE_DIR,
    RULES_DIR,
    SERVICE_DIR,
    Paths,
    _udev_apply_script_name,
)
from ._result import InstallResult
from ._state import checked_path

# DRM can issue an event on the connector itself or HOTPLUG on its card.
# DRM property updates (including HDCP state) also carry HOTPLUG=1 on the card.
# A targeted card event must name this output. Linux 6.1 sends the number
# without a connector_id attribute. Only in that case, match the entire
# atomic connector line on the same card. No match means no dispatch.
# A generic hotplug is narrowed further by checking the display identity in apply.
# SYSTEMD_WANTS alone only runs on first device activation. Queue a short,
# nonblocking request also on change events (systemd.device and udev manuals).
_UDEV_RULE_TEMPLATE = (
    '# EDID Wizard override for {connector}\n'
    'SUBSYSTEM=="drm", ACTION=="add|change", KERNEL=="{connector}", RUN+="{dispatch}"\n'
    'SUBSYSTEM=="drm", ACTION=="change", KERNEL=="card{card_num}", ENV{{HOTPLUG}}=="1", '
    'ENV{{PROPERTY}}=="", ENV{{CONNECTOR}}=="", RUN+="{dispatch}"\n'
    'SUBSYSTEM=="drm", ACTION=="change", KERNEL=="card{card_num}", ENV{{HOTPLUG}}=="1", '
    'ENV{{PROPERTY}}=="", ENV{{CONNECTOR}}=="[1-9]*", ENV{{CONNECTOR}}!="*[!0-9]*", '
    'TEST=="/sys/class/drm/{connector}/connector_id", '
    'PROGRAM=="/usr/bin/test $env{{CONNECTOR}} = $attr{{{connector}/connector_id}}", '
    'RUN+="{dispatch}"\n'
    'SUBSYSTEM=="drm", ACTION=="change", KERNEL=="card{card_num}", ENV{{HOTPLUG}}=="1", '
    'ENV{{PROPERTY}}=="", ENV{{CONNECTOR}}=="[1-9]*", ENV{{CONNECTOR}}!="*[!0-9]*", '
    'TEST!="/sys/class/drm/{connector}/connector_id", '
    'PROGRAM=="/bin/grep -Fxq \'connector[$env{{CONNECTOR}}]: {suffix}\' /sys/kernel/debug/dri/{card_num}/state", '
    'RUN+="{dispatch}"\n'
)
_UDEV_ONESHOT_RULE_TEMPLATE = _UDEV_RULE_TEMPLATE.replace("Wizard override", "Wizard one-shot override")

_UDEV_APPLY_SERVICE_UNIT_TEMPLATE = """\
[Unit]
Description=EDID Wizard apply for {connector}
After=local-fs.target edid-wizard-grace-revert-{connector}.service
RequiresMountsFor={state_dir} {edid_dir} {script_dir}

[Service]
Type=oneshot
RemainAfterExit=no
ExecStart={script_dir}/edid-wizard-apply-{connector}
"""


def render_udev_apply_script(
    connector: str, *, state_dir: str = GRACE_STATE_DIR, edid_dir: str = OVERRIDE_DIR,
    python: str = "/usr/bin/python3", installation_id: str = "",
) -> str:
    """The helper handles locking, identity, backup, readback, and durable one-shot claims."""
    validate_connector(connector)
    state = checked_path(os.path.abspath(state_dir))
    edid = checked_path(os.path.abspath(edid_dir))
    checked_path(python)
    if installation_id and not re.fullmatch("[0-9a-f]{32}", installation_id):
        raise ValueError("Invalid installation ID")
    return (
        "#!/bin/sh\n"
        f"# EDID Wizard apply for {connector} from {edid}/{connector}.bin\n"
        f"exec {python} -I -m edid_wizard.persist.apply {connector} "
        f"--state-dir={state} --installation-id={installation_id}\n"
    )


def render_udev_apply_service_unit(
    *, state_dir: str = GRACE_STATE_DIR, edid_dir: str = OVERRIDE_DIR,
    apply_script_dir: str = GRACE_SCRIPT_DIR, connector: str | None = None,
) -> str:
    """Give each connector a separate unit so removal never deletes another connector's template."""
    if connector:
        validate_connector(connector)
    return _UDEV_APPLY_SERVICE_UNIT_TEMPLATE.format(
        state_dir=checked_path(os.path.abspath(state_dir)),
        edid_dir=checked_path(os.path.abspath(edid_dir)),
        script_dir=checked_path(os.path.abspath(apply_script_dir)),
        connector=connector or "%i",
    )


def render_rule(
    connector: str, *, oneshot: bool, systemd: bool = True, apply_script_dir: str = GRACE_SCRIPT_DIR,
) -> str:
    validate_connector(connector)
    if systemd:
        dispatch = f"/usr/bin/systemctl --no-block start edid-wizard-apply@{connector}.service"
    else:
        dispatch = f"{checked_path(apply_script_dir)}/{_udev_apply_script_name(connector)}"
    template = _UDEV_ONESHOT_RULE_TEMPLATE if oneshot else _UDEV_RULE_TEMPLATE
    return template.format(
        connector=connector, card_num=extract_card_number(connector),
        suffix=extract_connector_suffix(connector), dispatch=dispatch,
    )


def render_udev_oneshot_rule(connector: str) -> str:
    return render_rule(connector, oneshot=True)


def install_udev_override(
    connector: str, edid_data: bytes, *, confirm: bool = False, edid_dir: str = OVERRIDE_DIR,
    rules_dir: str = RULES_DIR, install_grace: bool = False, oneshot: bool = False,
    grace_service_dir: str = SERVICE_DIR, grace_script_dir: str = GRACE_SCRIPT_DIR,
    grace_state_dir: str = GRACE_STATE_DIR, apply_script_dir: str = GRACE_SCRIPT_DIR,
    expected_original: bytes | None = None,
    expected_previous_installation_id: str | None = None,
    allow_experimental: bool = False,
) -> InstallResult:
    """Install an event-driven override. One-shot trials also apply once synchronously."""
    from ._manage import install

    roots = Paths(
        state=grace_state_dir, overrides=edid_dir, rules=rules_dir,
        services=grace_service_dir, scripts=apply_script_dir,
    )
    if allow_experimental:
        return install(
            connector, edid_data, "udev", roots, confirm=confirm, grace=install_grace,
            oneshot=oneshot, expected_original=expected_original,
            expected_previous_installation_id=expected_previous_installation_id,
            allow_experimental=True,
        )
    return install(
        connector, edid_data, "udev", roots, confirm=confirm, grace=install_grace,
        oneshot=oneshot, expected_original=expected_original,
        expected_previous_installation_id=expected_previous_installation_id,
    )


def remove_udev_override(
    connector: str, *, confirm: bool = False, edid_dir: str = OVERRIDE_DIR, rules_dir: str = RULES_DIR,
    apply_script_dir: str = GRACE_SCRIPT_DIR, grace_state_dir: str = GRACE_STATE_DIR,
    grace_service_dir: str = SERVICE_DIR, expected_installation_id: str | None = None,
) -> bool:
    from ._manage import remove

    roots = Paths(
        state=grace_state_dir, overrides=edid_dir, rules=rules_dir,
        services=grace_service_dir, scripts=apply_script_dir,
    )
    return remove(connector, "udev", roots, confirm=confirm, expected_installation_id=expected_installation_id)
