"""Firmware may start without debugfs, but a verified empty slot must stay observable."""

from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard._errors import ConfirmGateError
from edid_wizard.persist import _state

from . import test_delivery_integrity
from .persist_lab import DISPLAY, PORT, display_variant

live = test_delivery_integrity.live
delivery = test_delivery_integrity.delivery


@pytest.mark.parametrize("replacement", [False, True])
@pytest.mark.parametrize("fallback", ["missing", "integrity", "confidentiality"])
def test_firmware_lost_observation_rolls_back_but_stable_fallback_works(delivery, monkeypatch, replacement, fallback):
    lab = delivery
    roots = lab.roots
    if replacement:
        lab.install("firmware", display_variant())
    previous = _state.read_installation(PORT)
    assert (previous is not None) == replacement
    assert lab.node.read_bytes() == b""

    def installed_files():
        paths = [roots.record(PORT), *roots.primary(PORT, "firmware"), *roots.grace_files(PORT)]
        paths.extend((Path(roots.state) / "backups").glob("*.json"))
        return {p: p.read_bytes() for p in paths if p.exists()}

    before = installed_files()
    images = lab.image.registered.copy(), lab.image.images.copy()
    loader = lab.loader.args.copy(), lab.loader.recovery
    regenerate = lab.image.regenerate
    read = system._read_file

    def restricted(path, limit):
        if path == lab.node:
            raise PermissionError(path)
        return read(path, limit)

    def lose_observation():
        regenerate()
        if fallback == "missing":
            lab.node.unlink()
        else:
            monkeypatch.setattr(system, "_read_file", restricted)
            monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: fallback)

    monkeypatch.setattr(lab.image, "regenerate", lose_observation)
    with pytest.raises(ConfirmGateError, match="active override changed"):
        lab.install("firmware", display_variant(2), install_grace=True)
    assert installed_files() == before
    assert (lab.image.registered, lab.image.images) == images
    assert (lab.loader.args, lab.loader.recovery) == loader
    assert not lab.services.enabled and not roots.journal(PORT).exists()
    assert lab.edid_path.read_bytes() == DISPLAY and not lab.device.commands

    # A fresh install observes the same unavailable interface at both boundaries.
    monkeypatch.setattr(lab.image, "regenerate", regenerate)
    trial = lab.install("firmware", display_variant(2), install_grace=True)
    record = _state.read_installation(PORT)
    assert trial.success and record is not None and record.installation_id == trial.installation_id
    archive, predecessor = record.recovery_generation()
    assert archive == record.recovery_data() and predecessor == previous
