"""Reviewed recovery of multiple live overrides on isolated DRM and debugfs endpoints."""

import json
import os
from contextlib import contextmanager

import pytest

from edid_wizard import system
from tests import test_direct_activation
from tests.test_direct_transactions import DP, HDMI, _change

live = test_direct_activation.live


@pytest.fixture
def pair(live):
    device = live.device
    # The first override is active, the second only staged. Recovery order
    # deliberately differs from lock order.
    device.node(HDMI).write_bytes(device.candidate)
    (device.drm / HDMI / "edid").write_bytes(device.candidate)
    device.node(DP).write_bytes(device.previous)
    return HDMI, DP


def test_group_bypass_locks_in_order_and_verifies_all_backups_before_reset(pair, live, monkeypatch):
    device = live.device
    acquire = system._locked
    held = []
    calls = []

    @contextmanager
    def track(name, *args, **kwargs):
        with acquire(name, *args, **kwargs) as target:
            calls.append((name, kwargs["read_only"]))
            held.append(name)
            try:
                yield target
            finally:
                assert held.pop() == name

    monkeypatch.setattr(system, "_locked", track)
    reviews = system.review_group_bypass(list(pair), **device.options)
    assert [item.connector for item in reviews] == list(pair)
    assert reviews[0].current.active and not reviews[1].current.active
    assert not held and not device.backup.exists() and not device.commands and not live.notices
    assert calls == [(DP, True), (HDMI, True)]

    def reset(fd, command):
        assert held == [DP, HDMI] and command == b"reset"
        saved = [system.load_override_snapshot(path) for path in device.backup.glob("*.bin")]
        assert {item.connector: item.previous for item in saved} == {HDMI: device.candidate, DP: device.previous}
        assert {item.connector: item.original for item in saved} == {HDMI: device.candidate, DP: device.original}
        assert all(not item.activate and not item.applied for item in saved)
        device.program(fd, command)

    monkeypatch.setattr(system, "_write_once", reset)
    results = system.bypass_group(reviews, confirm=True, **device.options)
    assert not held and calls[2:] == [(DP, False), (HDMI, False)]
    assert [row.connector for row in results] == live.notices == list(pair)
    assert device.commands == [b"reset", b"reset"]
    for row in results:
        assert row.cleared and row.issue is None
        assert row.status == system.OverrideStatus(True, device.original, None)
        assert not device.node(row.connector).read_bytes()
        assert system.load_override_snapshot(row.backup_path).connector == row.connector


def test_group_bypass_requires_distinct_reviewed_targets_privilege_and_confirmation(pair, live, monkeypatch):
    device = live.device
    for names in ([], [DP], [DP, DP], [HDMI, "../DP-1"], [HDMI, None], [f"card0-DP-{i}" for i in range(1, 18)]):
        with pytest.raises(ValueError):
            system.review_group_bypass(names, **device.options)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    reviews = system.review_group_bypass(pair, **device.options)
    with pytest.raises(PermissionError):
        system.bypass_group(reviews, confirm=True, **device.options)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    for options in ({}, {"confirm": 1}, {"confirm": False}):
        with pytest.raises(ValueError, match="confirm=True"):
            system.bypass_group(reviews, **options, **device.options)
    for bad in ([], reviews[:1], [reviews[1]] * 2, [reviews[1], None], reviews * 9):
        with pytest.raises(ValueError):
            system.bypass_group(bad, confirm=True, **device.options)
    assert not device.backup.exists() and not device.commands and not live.notices


def test_group_review_rechecks_earlier_peers_before_returning(pair, live, monkeypatch):
    device = live.device
    inspect = system._bypass_review

    def swap(target):
        review = inspect(target)
        if target.connector == DP:
            device.node(HDMI).write_bytes(device.previous)
        return review

    monkeypatch.setattr(system, "_bypass_review", swap)
    with pytest.raises(ValueError, match="changed"):
        system.review_group_bypass(pair, **device.options)
    assert not device.backup.exists() and not device.commands and not live.notices


@pytest.mark.parametrize("change", ["slot", "display", "force", "empty", "status", "endpoint"])
def test_group_bypass_refuses_stale_member_before_saving_anything(pair, live, change):
    device = live.device
    reviews = system.review_group_bypass(pair, **device.options)
    if change == "slot":
        device.node().write_bytes(device.candidate)
    elif change == "display":
        live.active.write_bytes(_change(device.original, index=12))
    elif change == "force":
        live.force.write_bytes(b"on\n")
    elif change == "empty":
        device.node().write_bytes(b"")
    else:
        node = live.status if change == "status" else device.node()
        previous = node.rename(node.with_name("before"))
        node.write_bytes(previous.read_bytes())
    with pytest.raises(ValueError):
        system.bypass_group(reviews, confirm=True, **device.options)
    assert not device.backup.exists() and not device.commands and not live.notices


@pytest.mark.parametrize("change", ["space", "backup", "offline", "slot", "display", "force", "status"])
def test_group_bypass_rechecks_the_first_target_after_the_last_backup(pair, live, change, monkeypatch):
    device = live.device
    if change == "offline":
        device.node(HDMI).write_bytes(device.candidate[:91])
    reviews = system.review_group_bypass(pair, **device.options)
    prepare = system._prepare_bypass
    paths = []

    def race(target, review, directory):
        path = prepare(target, review, directory)
        paths.append(path)
        if target.connector == DP:
            if change == "space":
                raise OSError("Out of space")
            if change in ("backup", "offline"):
                paths[0].write_bytes(b"")
            elif change == "slot":
                device.node(HDMI).write_bytes(device.previous)
            elif change == "display":
                (device.drm / HDMI / "edid").write_bytes(device.original)
            elif change == "force":
                device.node(HDMI).with_name("force").write_bytes(b"on\n")
            else:
                status = device.drm / HDMI / "status"
                status.rename(status.with_name("before"))
                status.write_bytes(b"connected\n")
        return path

    monkeypatch.setattr(system, "_prepare_bypass", race)
    with pytest.raises((ValueError, OSError)):
        system.bypass_group(reviews, confirm=True, **device.options)
    assert len(paths) == 2 and not device.commands and not live.notices


@pytest.mark.parametrize("change", ["slot", "display", "force", "backup"])
@pytest.mark.parametrize("earlier", [True, False])
def test_group_bypass_rechecks_peers_across_each_scan(pair, live, monkeypatch, earlier, change):
    device = live.device
    reviews = system.review_group_bypass(pair, **device.options)
    detect = system._Endpoint.detect
    victim, trigger = pair if earlier else reversed(pair)

    def race(target, *args, **kwargs):
        detect(target, *args, **kwargs)
        if target.connector != trigger:
            return
        if change == "slot":
            device.node(victim).write_bytes(device.candidate)
        elif change == "display":
            (device.drm / victim / "edid").write_bytes(_change(device.original, index=12))
        elif change == "force":
            device.node(victim).with_name("force").write_bytes(b"on\n")
        else:
            path, = [p for p in device.backup.glob("*.bin") if system.load_override_snapshot(p).connector == victim]
            path.with_suffix(".override.json").write_bytes(b"{}")

    monkeypatch.setattr(system._Endpoint, "detect", race)
    results = system.bypass_group(reviews, confirm=True, **device.options)
    failed, ok = results if earlier else reversed(results)
    assert failed.connector == victim and failed.issue and failed.status is None
    assert failed.cleared is earlier
    assert ok.connector == trigger and ok.status and ok.cleared and ok.issue is None
    assert live.notices == (list(pair) if earlier else [trigger])
    assert device.commands == [b"reset"] * len(live.notices)
    assert device.node(victim).read_bytes() == (
        device.candidate if change == "slot" else b"" if earlier else device.previous
    )


@pytest.mark.parametrize("failure", ["denied", "short", "ignore", "interrupt", "reset"])
def test_group_bypass_never_replays_a_failed_override(pair, live, monkeypatch, failure):
    device = live.device
    reviews = system.review_group_bypass(pair, **device.options)
    if failure == "reset":
        def fail_first(fd, value):
            if os.path.samestat(os.fstat(fd), device.node(HDMI).stat()):
                raise PermissionError("Reset denied")
            device.program(fd, value)

        monkeypatch.setattr(system, "_write_once", fail_first)
    else:
        live.actions.append(failure)
    first, second = system.bypass_group(reviews, confirm=True, **device.options)
    assert first.connector == HDMI and first.status is None and first.issue
    assert first.cleared == (failure != "reset")
    assert system.load_override_snapshot(first.backup_path).previous == device.candidate
    assert system.load_override_snapshot(second.backup_path).previous == device.previous
    assert device.node(HDMI).read_bytes() == (device.candidate if failure == "reset" else b"")
    if failure == "interrupt":
        assert not second.cleared and second.status is None and "Not attempted" in second.issue
        assert live.notices == [HDMI] and device.node().read_bytes() == device.previous
    else:
        assert second.cleared and second.status and second.issue is None
        assert live.notices == ([DP] if failure == "reset" else list(pair))
        assert not device.node().read_bytes()
    assert device.commands == [b"reset"] * len(live.notices)


def test_group_bypass_preserves_damaged_slots_and_marks_unknown_identity_unverified(pair, live):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate[:91])
    live.active.write_bytes(b"")
    reviews = system.review_group_bypass(pair, **device.options)
    assert not any(item.snapshot_ready for item in reviews)
    first, second = system.bypass_group(reviews, confirm=True, **device.options)
    assert first.status and first.cleared and not first.issue
    assert second.status is None and second.cleared and "unreadable" in second.issue
    assert live.notices == list(pair) and device.commands == [b"reset", b"reset"]
    for row, review in zip((first, second), reviews, strict=True):
        assert row.backup_path.name.endswith(".recovery.json")
        assert json.loads(row.backup_path.read_bytes()) == {
            "connector": row.connector, "offline_only": True, "override_hex": review.current.override.hex(),
            "edid_hex": review.current.original.hex(),
        }
