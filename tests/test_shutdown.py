"""Exercise clean editor and terminal shutdown while a display trial is still pending."""

import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from edid_wizard import system
from tests import test_direct_activation
from tests.test_direct_transactions import DP, HDMI

live = test_direct_activation.live


def _trials():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app

    return create_app().extensions["edid_wizard_trials"]


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("during_write", [True, False])
def test_shutdown_restores_pending_and_inflight_trials(live, monkeypatch, count, during_write):
    from functools import partial

    trials = _trials()
    device = live.device
    launch = threading.Event()
    cancel = threading.Event()
    name = "write_trial" if count == 1 else "write_group_trial"
    original = partial(getattr(system, name), **device.options)

    @contextmanager
    def writing(*args, **kwargs):
        with original(*args, **kwargs) as started:
            launch.set()
            if during_write:
                assert cancel.wait(10)
            yield started

    monkeypatch.setattr(system, name, writing)
    edits = [
        system.DisplayEdit(DP, device.original, device.candidate),
        system.DisplayEdit(HDMI, device.original, device.previous),
    ][:count]
    trial = trials.start("browser", edits, 60, authorize=lambda: None)
    assert launch.wait(10)
    if during_write:
        abort = trial.cancel_unconfirmed

        def canceled():
            abort()
            cancel.set()

        monkeypatch.setattr(trial, "cancel_unconfirmed", canceled)
    else:
        assert trial.result(wait_start=True)[0]["pending_confirmation"]
    trials.shutdown()
    assert trial.result()[0]["state"] == "reverted"
    for edit in edits:
        assert (device.drm / edit.connector / "edid").read_bytes() == edit.original
        assert not device.node(edit.connector).read_bytes()
    from werkzeug.exceptions import Conflict

    with pytest.raises(Conflict, match="shutting down"):
        trials.start("browser", edits, 60, authorize=lambda: pytest.fail("Consumed a new review"))
    with pytest.raises(Conflict, match="shutting down"), trials.reserve(HDMI):
        pytest.fail("Accepted installation after shutdown")


def test_shutdown_preserves_an_accepted_keep(live, monkeypatch):
    from functools import partial

    trials = _trials()
    device = live.device
    monkeypatch.setattr(system, "write_trial", partial(system.write_trial, **device.options))
    trial = trials.start(
        "browser", [system.DisplayEdit(DP, device.original, device.candidate)], 60, authorize=lambda: None,
    )
    assert trial.result(wait_start=True)[0]["pending_confirmation"]
    assert trial.result("keep")[0]["state"] == "kept"
    trials.shutdown()
    assert live.active.read_bytes() == device.node().read_bytes() == device.candidate


def test_shutdown_waits_for_a_started_installation():
    trials = _trials()
    closing = threading.Event()
    done = threading.Event()

    def shutdown():
        closing.set()
        trials.shutdown()
        done.set()

    with trials.reserve(HDMI):
        worker = threading.Thread(target=shutdown)
        worker.start()
        assert closing.wait(10)
        assert not done.wait(0.05)
    worker.join(timeout=10)
    assert done.is_set()


def test_shutdown_surfaces_incomplete_rollback(live, monkeypatch):
    from functools import partial

    trials = _trials()
    device = live.device
    monkeypatch.setattr(system, "write_trial", partial(system.write_trial, **device.options))
    trial = trials.start(
        "browser", [system.DisplayEdit(DP, device.original, device.candidate)], 60, authorize=lambda: None,
    )
    result = trial.result(wait_start=True)[0]
    live.actions.append("ignore")
    with pytest.raises(system.OverrideRollbackError) as caught:
        trials.shutdown()
    assert result["backup_path"] in str(caught.value)
    assert trial.result()[0]["state"] == "rollback_failed"


@pytest.mark.skipif(os.name != "posix", reason="Linux process signals")
@pytest.mark.parametrize("kind", ["SIGHUP", "SIGTERM"])
def test_terminal_exit_runs_compensation_and_restores_default_handlers(kind):
    # Only the child receives the signal. A regression cannot stop the test runner.
    program = """
import os, signal, sys
from edid_wizard import cli
kind = getattr(signal, sys.argv[1])
signal.signal(kind, signal.SIG_DFL)
def interrupt(args):
    try:
        os.kill(os.getpid(), kind)
    finally:
        print("unwound", flush=True)
    raise AssertionError("signal was ignored")
cli.cmd_write_group = interrupt
code = cli.main(["write-group","--display","card0-DP-1","source","candidate","--confirm"])
assert code != 0 and signal.getsignal(kind) == signal.SIG_DFL
signal.signal(kind, signal.SIG_IGN)
with cli._interruptible():
    assert signal.getsignal(kind) == signal.SIG_IGN
"""
    result = subprocess.run(
        [sys.executable, "-c", program, kind], cwd=Path(__file__).resolve().parents[1],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "unwound"
