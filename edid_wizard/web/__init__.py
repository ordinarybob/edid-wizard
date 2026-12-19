"""EDID Wizard Web UI package."""


def listener_config(port: int) -> dict[str, int | str]:
    """Keep independent editor sessions on one host. Browsers share cookies across ports."""
    return {"EDID_WIZARD_PORT": port, "SESSION_COOKIE_NAME": f"edid_wizard_session_{port}"}
