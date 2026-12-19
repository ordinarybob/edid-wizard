"""Recovery advice uses a canonical administrative launcher, never an arbitrary search path."""

from pathlib import Path

import pytest

from edid_wizard._errors import PersistError
from edid_wizard._naming import validate_connector
from edid_wizard.persist import _state


@pytest.mark.parametrize("name", ["card٠-HDMI-A-1", "card0-DP-９", "card0-DP-1\n"])
def test_only_linux_device_components(name):
    with pytest.raises(ValueError, match="Invalid connector"):
        validate_connector(name)


def test_recovery_never_recommends_a_personal_launcher(tmp_path, monkeypatch):
    script = tmp_path / "edid-wizard"
    script.touch(mode=0o755)
    monkeypatch.setattr(_state.sys, "argv", [str(script)])
    monkeypatch.setattr(_state.shutil, "which", lambda name: str(script))
    assert _state.admin_cli() == "/opt/edid-wizard/bin/edid-wizard"


@pytest.mark.parametrize("via_cli", [False, True])
def test_administrator_path_does_not_rely_on_sudos_search_path(monkeypatch, via_cli):
    selected = Path("/srv/display/edid-wizard")
    monkeypatch.setattr(_state.sys, "argv", [str(selected) if via_cli else "python"])
    monkeypatch.setattr(_state.shutil, "which", lambda name: "/usr/bin/edid-wizard" if via_cli else str(selected))
    monkeypatch.setattr(Path, "is_file", lambda path: True)
    monkeypatch.setattr(_state.os, "access", lambda path, mode: True)
    approved = []

    def check(path):
        approved.append(path)
        if path != selected.resolve():
            raise PersistError("unexpected path")

    monkeypatch.setattr(_state, "_trusted_paths", check)
    # The helper only accepts unambiguous POSIX shell paths.
    if _state.os.name == "posix":
        assert _state.admin_cli() == str(selected)
    else:
        assert _state.admin_cli() == "/opt/edid-wizard/bin/edid-wizard"
    assert approved == [selected.resolve()]
