"""Systemd service for a single, identified EDID installation."""

from __future__ import annotations

from ._paths import GRACE_SCRIPT_DIR, GRACE_STATE_DIR, OVERRIDE_DIR, SERVICE_DIR, Paths, _debugfs_path_for_connector
from ._result import InstallResult
from ._state import Installation, checked_path

_SYSTEMD_SERVICE_TEMPLATE = """\
[Unit]
Description=EDID Wizard override for {connector}
After=local-fs.target systemd-udevd.service edid-wizard-grace-revert-{connector}.service
Before=display-manager.service
RequiresMountsFor={edid_path} {state_dir} {python}
ConditionPathExists={edid_path}

[Service]
Type=oneshot
ExecStart={exec_start}
# The helper validates the original EDID and backs up {endpoint} before writing.

[Install]
WantedBy=multi-user.target
"""


def render_service(record: Installation, python: str) -> str:
    return _SYSTEMD_SERVICE_TEMPLATE.format(
        connector=record.connector, edid_path=checked_path(str(record.primary[0])),
        endpoint=_debugfs_path_for_connector(record.connector),
        state_dir=checked_path(record.roots.state), python=checked_path(python),
        exec_start=(
            f"{python} -I -m edid_wizard.persist.apply {record.connector} "
            f"--state-dir={record.roots.state} --installation-id={record.installation_id}"
        ),
    )


def install_systemd_override(
    connector: str, edid_data: bytes, *, confirm: bool = False, edid_dir: str = OVERRIDE_DIR,
    service_dir: str = SERVICE_DIR, install_grace: bool = False, grace_script_dir: str = GRACE_SCRIPT_DIR,
    grace_state_dir: str = GRACE_STATE_DIR, expected_original: bytes | None = None,
    expected_previous_installation_id: str | None = None, allow_experimental: bool = False,
) -> InstallResult:
    from ._manage import install

    roots = Paths(state=grace_state_dir, overrides=edid_dir, services=service_dir, scripts=grace_script_dir)
    if allow_experimental:
        return install(
            connector, edid_data, "systemd", roots, confirm=confirm, grace=install_grace,
            expected_original=expected_original,
            expected_previous_installation_id=expected_previous_installation_id,
            allow_experimental=True,
        )
    return install(
        connector, edid_data, "systemd", roots, confirm=confirm, grace=install_grace,
        expected_original=expected_original,
        expected_previous_installation_id=expected_previous_installation_id,
    )


def remove_systemd_override(
    connector: str, *, confirm: bool = False, edid_dir: str = OVERRIDE_DIR, service_dir: str = SERVICE_DIR,
    grace_state_dir: str = GRACE_STATE_DIR, expected_installation_id: str | None = None,
) -> bool:
    from ._manage import remove

    return remove(
        connector, "systemd", Paths(state=grace_state_dir, overrides=edid_dir, services=service_dir),
        confirm=confirm, expected_installation_id=expected_installation_id,
    )
