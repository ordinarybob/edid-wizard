"""Shared fixtures for edid_wizard tests."""

import os

import pytest

# Globally suppress Hypothesis differing_executors health check.
# Mutmut 3.x runs tests via forked subprocesses with a trampoline import
# that triggers this false positive for all @given-decorated tests.
try:
    from hypothesis import HealthCheck, settings
    settings.register_profile(
        "default",
        suppress_health_check=[HealthCheck.differing_executors],
    )
    settings.load_profile("default")
except ImportError:
    pass

from edid_wizard.parser import parse_edid

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "..", "fixtures")
LG_G4_BIN = os.path.join(FIXTURE_DIR, "lg-g4-oled.bin")


@pytest.fixture(scope="session", autouse=True)
def isolate_debugfs(tmp_path_factory):
    """Leave simulated endpoints intact, even when the host also has a matching connector."""
    from edid_wizard import system

    empty = str(tmp_path_factory.mktemp("debugfs"))
    resolve = system._override_path

    def isolated_path(connector, debug_base):
        return resolve(connector, empty if debug_base == system._DEBUG else debug_base)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(system, "_override_path", isolated_path)
        yield


@pytest.fixture
def lg_g4_raw():
    """Load the LG G4 OLED fixture as raw bytes."""
    with open(LG_G4_BIN, "rb") as f:
        return f.read()


@pytest.fixture
def lg_g4(lg_g4_raw):
    """Parse the LG G4 OLED fixture."""
    return parse_edid(lg_g4_raw)
