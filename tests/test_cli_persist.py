"""Linux lifecycle commands against isolated connector, service and boot models."""

import hashlib
import json
import shlex
import uuid
from functools import partial
from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard.cli import build_parser, main
from edid_wizard.modifier.goals import cap_refresh
from edid_wizard.parser import parse_edid
from edid_wizard.persist.apply import apply_installed
from tests.persist_lab import DISPLAY, PORT, Lab, display_variant

METHODS = ("firmware", "systemd", "udev")


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    room = Lab(tmp_path, monkeypatch)
    room.file = tmp_path / "display candidate.bin"
    room.file.write_bytes(display_variant())
    roots = room.roots
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: room.active)
    monkeypatch.setattr(system, "list_drm_connectors", lambda: [PORT])
    monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=roots))
    monkeypatch.setattr(persist, "list_installations", partial(persist.list_installations, state_dir=roots.state))
    monkeypatch.setattr(persist, "detect_desktop_environment", lambda: "GNOME")
    for method in METHODS:
        suffix = "edid" if method == "firmware" else "override"
        for action in ("install", "remove"):
            name = f"{action}_{method}_{suffix}"
            options = room.options(method)
            if action == "install" and method == "firmware":
                options["grace_service_dir"] = roots.services
            monkeypatch.setattr(persist, name, partial(getattr(persist, name), **options))
    for name in ("is_oneshot_install_pending", "confirm_grace", "confirm_oneshot", "installed_method"):
        monkeypatch.setattr(persist, name, partial(getattr(persist, name), state_dir=roots.state))
    monkeypatch.setattr(persist, "get_persistence_status", partial(
        persist.get_persistence_status, state_dir=roots.state, firmware_dir=roots.firmware,
        edid_dir=roots.overrides, service_dir=roots.services, rules_dir=roots.rules,
    ))
    return room


def install(lab, method, *flags):
    assert main(["persist", PORT, str(lab.file), "--method", method, "--confirm", *flags]) == 0
    return persist.get_persistence_status(PORT)["installation_id"]


@pytest.mark.parametrize("method", METHODS)
def test_previewed_occupancy_checked_under_installation_lock(lab, method):
    def commit(previous):
        return lab.install(method, data=display_variant(), expected_original=DISPLAY,
                           expected_previous_installation_id=previous)

    with pytest.raises(persist.ConfirmGateError, match="prior installation changed"):
        commit("1" * 32)
    assert persist.installed_method(PORT) is None
    first = commit("")
    assert first.success and first.installation_id
    for stale in ("", "1" * 32):
        with pytest.raises(persist.ConfirmGateError, match="prior installation changed"):
            commit(stale)
        assert persist.get_persistence_status(PORT)["installation_id"] == first.installation_id
    second = commit(first.installation_id)
    assert second.success and second.installation_id != first.installation_id


def forbid(*args, **kwargs):
    pytest.fail("Unexpected side effect or method selection")


@pytest.fixture()
def boot_group(lab, monkeypatch, tmp_path):
    ports = [PORT, "card1-DP-2"]
    monkeypatch.setattr(system, "list_drm_connectors", lambda: ports)
    for name in ("preflight_group", "install_group"):
        monkeypatch.setattr(persist, name, partial(getattr(persist, name), roots=lab.roots))
    for name in ("confirm_grace", "confirm_oneshot", "install_firmware_edid", "install_udev_override"):
        monkeypatch.setattr(persist, name, forbid)
    monkeypatch.setattr(system, "write_edid_to_drm", forbid)
    original = tmp_path / "original display.bin"
    original.write_bytes(DISPLAY)
    args = ["persist-group"]
    for index, port in enumerate(ports, 1):
        candidate = tmp_path / f"{port} 'candidate'.bin"
        candidate.write_bytes(display_variant(index))
        args.extend(["--display", port, str(original), str(candidate)])
    return args


def _group_approval(args, capsys):
    assert main([*args, "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert output and all(line.startswith("# ") for line in output.splitlines())
    words = output.split()
    pos = words.index("--review-sha256")
    key = words[pos + 1]
    assert len(key) == 64 and bytes.fromhex(key).hex() == key
    assert words[pos + 2] == "--confirm"
    return output, ["--review-sha256", key, "--confirm"]


def _review_boot_group(args, capsys):
    output, approval = _group_approval(args, capsys)
    for start in (1, 5):
        _, port, original, candidate = args[start:start + 4]
        assert port in output
        for path in (original, candidate):
            assert hashlib.sha256(Path(path).read_bytes()).hexdigest() in output
    return approval


def test_unpersist_group_keeps_backups_and_live_state_when_disconnected(lab, capsys, monkeypatch):
    ports = ["card1-DP-2", PORT]
    monkeypatch.setattr(system, "list_drm_connectors", lambda: ports)
    edits = [system.DisplayEdit(port, DISPLAY, display_variant(i)) for i, port in enumerate(ports, 1)]
    results = persist.install_group(edits, confirm=True, roots=lab.roots)
    first = results[0].installation_id
    lab.boot = str(uuid.uuid4())
    assert persist.run_grace_revert(
        ports[0], state_dir=lab.roots.state, installation_id=first,
    ) == "record-test-boot"
    assert apply_installed(ports[0], first, state_dir=lab.roots.state)
    assert main(["confirm", ports[0], "--installation-id", first, "--confirm"]) == 0
    assert not lab.status(ports[0])["pending_confirmation"] and lab.status(ports[1])["pending_confirmation"]
    capsys.readouterr()

    backups = {path: path.read_bytes() for path in (Path(item.backup_path) for item in results)}
    live = (lab.active, lab.override, list(lab.writes))
    lab.connected = False
    for module in (system, persist):
        monkeypatch.setattr(module, "list_drm_connectors", lambda: [])
        monkeypatch.setattr(module, "read_edid_from_drm", forbid)
    for name in ("preflight_removal", "remove_group"):
        monkeypatch.setattr(persist, name, partial(getattr(persist, name), roots=lab.roots))
    args = ["unpersist-group"]
    for port, item in zip(ports, results, strict=True):
        args.extend(["--installation", port, item.installation_id])
    enabled = lab.services.enabled.copy()
    output, approval = _group_approval(args, capsys)
    assert _group_approval(args, capsys) == (output, approval)
    assert output.index(ports[0]) < output.index(ports[1])
    assert "backups" in output and "reboot" in output
    for port, item in zip(ports, results, strict=True):
        assert f"{port}  {item.installation_id}" in output
    assert main([args[0], *args[4:], *args[1:4], *approval]) != 0
    assert not capsys.readouterr().out
    assert lab.services.enabled == enabled
    assert all(persist.installed_method(port) == "systemd" for port in ports)
    assert main([*args, *approval]) == 0
    message = capsys.readouterr().out
    assert "Existing backups are unchanged" in message and "Reboot" in message
    for port, item in zip(ports, results, strict=True):
        assert port in message and item.installation_id in message
        assert persist.installed_method(port) is None
    assert not lab.services.enabled and not lab.restores
    assert (lab.active, lab.override, lab.writes) == live
    assert all(path.read_bytes() == original for path, original in backups.items())


def test_unpersist_group_rejects_incomplete_or_ambiguous_review_before_access(monkeypatch):
    monkeypatch.setattr(persist, "preflight_removal", forbid)
    monkeypatch.setattr(persist, "remove_group", forbid)
    one = ["--installation", PORT, "1" * 32]
    two = ["--installation", "card1-DP-2", "2" * 32]
    pair = [*one, *two]
    key = ["--review-sha256", "a" * 64]
    with pytest.raises(SystemExit) as caught:
        build_parser().parse_args(["unpersist-group", *pair, *key, "--yes"])
    assert caught.value.code == 2
    for tail in (
        [], ["--confirm"], key, [*key, "--dry-run"], [*key, "--confirm", "--dry-run"],
        ["--confirm", "--review-sha256", "A" * 64], ["--confirm", "--review-sha256", "a" * 63],
    ):
        assert main(["unpersist-group", *pair, *tail]) == 64
    for items in (
        one, [*one, *one], [*one, "--installation", PORT, two[2]], [*one, *two[:2], one[2]],
        [*one, *two[:2], "g" * 32], [*one, *two[:2], "a" * 31],
    ):
        assert main(["unpersist-group", *items, "--dry-run"]) == 64
    assert main(["unpersist-group", *one, "--installation", "invalid", two[2], "--dry-run"]) == 1


def test_unpersist_group_limits_and_review_handoff(monkeypatch, capsys):
    pairs = [(f"card0-DP-{i}", f"{i:032x}") for i in range(16, 0, -1)]
    args = ["unpersist-group"]
    for port, identifier in pairs:
        args.extend(["--installation", port, identifier])
    monkeypatch.setattr(persist, "preflight_removal", forbid)
    monkeypatch.setattr(persist, "remove_group", forbid)
    assert main([*args, "--installation", PORT, "f" * 32, "--dry-run"]) == 64

    def preview(installations):
        assert installations == pairs
        return "a" * 64

    calls = []
    monkeypatch.setattr(system, "require_root", calls.append)
    monkeypatch.setattr(persist, "preflight_removal", preview)
    _, approval = _group_approval(args, capsys)
    assert not calls
    assert approval == ["--review-sha256", "a" * 64, "--confirm"]

    def remove(installations, *, confirm, review_sha256):
        calls.append((installations, confirm, review_sha256))

    monkeypatch.setattr(persist, "remove_group", remove)
    assert main([*args, *approval]) == 0
    assert calls == ["unpersist-group", (pairs, True, "a" * 64)]


def test_boot_group_preview_is_repeatable_and_read_only(boot_group, lab, monkeypatch, capsys):
    monkeypatch.setattr(persist, "install_group", forbid)
    assert main(boot_group) == 1
    capsys.readouterr()
    approval = _review_boot_group(boot_group, capsys)
    assert _review_boot_group(boot_group, capsys) == approval
    assert not Path(lab.roots.state).exists()
    assert not lab.services.enabled and not lab.writes and not lab.loader.args


def test_boot_group_rejects_incomplete_or_changed_review(boot_group, lab, monkeypatch, capsys):
    approval = _review_boot_group(boot_group, capsys)
    monkeypatch.setattr(persist, "install_group", forbid)
    first = boot_group[1:5]
    for args in (
        ["persist-group", *first, "--dry-run"],
        ["persist-group", *first, *first, "--dry-run"],
        [*boot_group, "--confirm"],
        [*boot_group, "--review-sha256", "a" * 64, "--confirm"],
        [*boot_group, *approval, "--dry-run"],
        [*boot_group, "--dry-run", *approval[:2]],
    ):
        assert main(args) == 64
    swapped = boot_group.copy()
    swapped[4], swapped[8] = swapped[8], swapped[4]
    assert main([*swapped, *approval]) == 64
    Path(boot_group[8]).write_bytes(display_variant(3))
    assert main([*boot_group, *approval]) == 64
    lab.active = display_variant(4)
    assert main([*boot_group, *approval]) == 1
    assert not Path(lab.roots.state).exists()
    assert not lab.services.enabled and not lab.writes


def test_boot_group_stages_distinct_grace_trials_without_live_apply(boot_group, lab, capsys):
    approval = _review_boot_group(boot_group, capsys)
    assert main([*boot_group, *approval]) == 0
    output = capsys.readouterr().out
    ids = set()
    for start in (1, 5):
        _, port, _, candidate = boot_group[start:start + 4]
        status = lab.status(port)
        identifier = status["installation_id"]
        assert identifier and identifier in output and port in output
        ids.add(identifier)
        assert status["installed_method"] == "systemd"
        assert status["pending_confirmation"] and not status["apply_verified"]
        assert status["effective_hex"] == DISPLAY.hex()
        assert status["persisted_hex"] == Path(candidate).read_bytes().hex()
        assert bytes.fromhex(json.loads(Path(status["backup_path"]).read_bytes())["original"]) == DISPLAY
        assert persist._service_name(port) in lab.services.enabled
        assert persist._grace_unit_name(port) in lab.services.enabled
        assert f"verify {port} {shlex.quote(candidate)} --installation-id {identifier}" in output
        assert f"unpersist {port} --installation-id {identifier} --confirm" in output
    assert len(ids) == 2
    assert not lab.writes and not lab.restores and lab.override is None
    assert not lab.loader.args and not lab.image.registered
    assert main([*boot_group, *approval]) != 0


def _settled_group_member(lab, connector, data):
    from edid_wizard.persist import _manage

    # Use the same isolated path set for the original and replacement.
    return _manage.install(
        connector, data, "systemd", lab.roots, confirm=True, grace=False, expected_original=DISPLAY,
    )


def test_boot_group_refuses_existing_owner_after_preview(boot_group, lab, capsys):
    approval = _review_boot_group(boot_group, capsys)
    second = boot_group[6]
    prior = _settled_group_member(lab, second, display_variant(3))
    assert main([*boot_group, *approval]) != 0
    assert persist.installed_method(PORT) is None
    status = lab.status(second)
    assert status["installation_id"] == prior.installation_id
    assert status["persisted_hex"] == display_variant(3).hex()
    assert not status["pending_confirmation"] and not lab.writes


def test_boot_group_rejects_ambiguous_replacement_ids_before_display_access(boot_group, monkeypatch):
    monkeypatch.setattr(system, "read_edid_from_drm", forbid)
    monkeypatch.setattr(persist, "preflight_group", forbid)
    monkeypatch.setattr(persist, "install_group", forbid)
    one = ["--replace", PORT, "1" * 32]
    for flags in (
        ["--replace", "card0-DP-1", "2" * 32],
        ["--replace", PORT, "A" * 32], ["--replace", PORT, "a" * 31],
        [*one, *one], [*one, "--replace", PORT, "2" * 32],
        [*one, "--replace", boot_group[6], one[2]],
    ):
        assert main([*boot_group, *flags, "--dry-run"]) == 64


def test_boot_group_binds_mixed_review_to_the_prior_owner(boot_group, lab, monkeypatch, capsys):
    other = boot_group[6]
    prior = _settled_group_member(lab, other, display_variant(3))
    args = [*boot_group, "--replace", other, prior.installation_id]
    output, approval = _group_approval(args, capsys)
    assert output.index(PORT) < output.index("First installation.") < output.index(other)
    assert output.index(other) < output.index(f"Replaces installation {prior.installation_id}.")
    assert "restore the prior installation" in output
    assert _group_approval(args, capsys) == (output, approval)
    assert main([*boot_group, *approval]) != 0
    newer = _settled_group_member(lab, other, display_variant(3))
    assert main([*args, *approval]) != 0
    args[-1] = newer.installation_id
    assert main([*args, *approval]) == 64
    assert persist.installed_method(PORT) is None
    assert lab.status(other)["installation_id"] == newer.installation_id
    capsys.readouterr()
    _, fresh = _group_approval(args, capsys)
    assert fresh != approval
    install_group = persist.install_group
    calls = []

    def commit(edits, *, previous_ids, confirm, review_sha256):
        calls.append((previous_ids, confirm, review_sha256))
        return install_group(edits, previous_ids=previous_ids, confirm=confirm, review_sha256=review_sha256)

    monkeypatch.setattr(persist, "install_group", commit)
    assert main([*args, *fresh]) == 0
    assert calls == [({other: newer.installation_id}, True, fresh[1])]
    assert lab.status(other)["installation_id"] != newer.installation_id
    assert all(lab.status(port)["pending_confirmation"] for port in (PORT, other))
    assert not lab.writes and not lab.restores and lab.override is None


def test_boot_group_checks_owned_replacements_against_the_saved_original(boot_group, lab, capsys):
    ports = [PORT, boot_group[6]]
    reduced = cap_refresh(parse_edid(DISPLAY), 100).raw
    owners = {port: _settled_group_member(lab, port, reduced).installation_id for port in ports}
    lab.active = lab.override = reduced
    args = boot_group.copy()
    for port in reversed(ports):
        args.extend(["--replace", port, owners[port]])
    # The file supplied for each target must describe its active bytes.
    assert main([*args, "--dry-run"]) == 1
    capsys.readouterr()
    Path(boot_group[3]).write_bytes(reduced)  # Both targets use the same input in this fixture.
    output, approval = _group_approval(args, capsys)
    assert output.index(PORT) < output.index(owners[PORT]) < output.index(ports[1]) < output.index(owners[ports[1]])
    assert hashlib.sha256(reduced).hexdigest() in output
    assert main([*args, *approval]) == 0
    for port in ports:
        status = lab.status(port)
        assert status["installation_id"] != owners[port]
        assert bytes.fromhex(json.loads(Path(status["backup_path"]).read_bytes())["original"]) == DISPLAY
    assert lab.active == lab.override == reduced and not lab.writes and not lab.restores


def test_boot_group_second_recovery_failure_restores_every_target(boot_group, lab, capsys):
    approval = _review_boot_group(boot_group, capsys)
    second = boot_group[6]
    failure = ("systemctl", "enable", persist._grace_unit_name(second))
    lab.services.failures[failure] = 1
    assert main([*boot_group, *approval]) == 1
    assert failure not in lab.services.failures
    assert not lab.services.enabled and not lab.writes and not lab.restores
    for port in (PORT, second):
        assert persist.installed_method(port) is None
        assert not any(path.exists() for path in lab.roots.primary(port, "systemd"))
        assert not any(path.exists() for path in lab.roots.grace_files(port))
        assert not lab.roots.journal(port).exists()


class TestPersistArgParsing:
    def test_persist_firmware_args(self):
        p = build_parser()
        args = p.parse_args([
            "persist", "card0-HDMI-A-1", "test.bin", "--method", "firmware",
        ])
        assert args.command == "persist"
        assert args.connector == "card0-HDMI-A-1"
        assert args.edid_file == "test.bin"
        assert args.method == "firmware"

    def test_persist_systemd_args(self):
        p = build_parser()
        args = p.parse_args([
            "persist", "card0-DP-1", "edid.bin", "--method", "systemd",
        ])
        assert args.command == "persist"
        assert args.connector == "card0-DP-1"
        assert args.method == "systemd"

    def test_persist_confirm_flag(self):
        p = build_parser()
        args = p.parse_args([
            "persist", "card0-HDMI-A-1", "test.bin", "--method", "firmware",
            "--confirm",
        ])
        assert args.confirm is True

    def test_unpersist_args(self):
        p = build_parser()
        args = p.parse_args([
            "unpersist", "card0-HDMI-A-1", "--method", "firmware",
        ])
        assert args.command == "unpersist"
        assert args.connector == "card0-HDMI-A-1"
        assert args.method == "firmware"

    def test_persist_status_args(self):
        p = build_parser()
        args = p.parse_args(["persist-status"])
        assert args.command == "persist-status"

    def test_persist_status_with_connector(self):
        p = build_parser()
        args = p.parse_args(["persist-status", "card0-HDMI-A-1"])
        assert args.connector == "card0-HDMI-A-1"


@pytest.mark.parametrize("method", (*METHODS, "auto"))
@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize("grace", [True, False])
def test_preview_is_comment_only_and_never_mutates(lab, capsys, method, explicit, grace, monkeypatch):
    for name in ("install_firmware_edid", "install_udev_override", "install_systemd_override"):
        monkeypatch.setattr(persist, name, forbid)
    args = ["persist", PORT, str(lab.file), "--method", method]
    if explicit:
        args.append("--dry-run")
    if grace:
        args.append("--grace")
    assert main(args) == (0 if explicit else 1)
    captured = capsys.readouterr()
    assert captured.out and all(line.startswith("# ") for line in captured.out.splitlines())
    if not explicit:
        assert "--confirm" in captured.err
    resolved = "udev" if method == "auto" else method
    assert f"Method: {resolved}" in captured.out
    for file in persist.planned_paths(PORT, resolved, grace=grace):
        assert str(file) in captured.out
    if method == "firmware":
        assert persist.get_firmware_kernel_param(PORT) in captured.out
        assert lab.loader.preflights and "Recovery entry supported: True" in captured.out
    if grace:
        assert "grace-revert" in captured.out and "--installation-id=preview" in captured.out
    assert not lab.writes and not lab.loader.args and not lab.services.enabled
    assert not Path(lab.roots.state).exists()


@pytest.mark.parametrize("method", METHODS)
def test_persist_check_identity_verify_all_bytes_and_remove(lab, method, monkeypatch, capsys):
    identifier = install(lab, method)
    output = capsys.readouterr().out
    assert identifier in output and "Reboot to test" in output and "Backup:" in output
    verify_hint = next(line for line in output.splitlines() if line.startswith("To verify: "))
    verify = shlex.split(verify_hint)[4:]
    assert verify == ["verify", PORT, str(lab.file), "--installation-id", identifier]
    assert main([*verify, "--json"]) == 1
    assert not json.loads(capsys.readouterr().out)["ok"]
    lab.active = display_variant()
    if method != "firmware":
        lab.override = lab.active
    assert main([*verify, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] and report["expected_sha256"] == hashlib.sha256(lab.active).hexdigest()
    assert main([*verify[:-1], "a" * 32]) != 0
    lab.active = display_variant(2)
    assert main(verify) != 0
    lab.active = display_variant()
    lab.file.write_bytes(display_variant(2))
    assert main(verify) != 0
    lab.file.write_bytes(lab.active)
    monkeypatch.setattr(persist, "auto_select_method", forbid)
    remove = ["unpersist", PORT, "--installation-id", identifier]
    assert main(remove) == 1
    assert main([*remove, "--dry-run"]) == 0
    assert main([*remove, "--method", "firmware" if method != "firmware" else "udev", "--confirm"]) != 0
    assert main([*remove[:-1], "0" * 32, "--confirm"]) != 0
    assert persist.installed_method(PORT) == method
    assert main([*remove, "--confirm"]) == 0
    assert persist.installed_method(PORT) is None
    assert main([*remove, "--confirm"]) != 0
    assert not lab.loader.args and not lab.image.registered and not lab.services.enabled


@pytest.mark.parametrize("method", METHODS)
def test_status_explains_active_and_pending_without_raw_edid(lab, method, capsys):
    identifier = install(lab, method)
    capsys.readouterr()
    assert main(["persist-status", PORT, "--json"]) == 0
    text = capsys.readouterr().out
    status = json.loads(text)
    assert len(status["connectors"]) == 1
    assert status["recommended_method"] == "udev"
    assert status["desktop_environment"] == "GNOME"
    item = status["connectors"][0]
    assert item["installation_id"] == identifier and item["installed_method"] == method
    assert item["backup_path"] and not item["apply_verified"]
    assert item["effective_sha256"] == hashlib.sha256(DISPLAY).hexdigest()
    assert item["persisted_sha256"] == hashlib.sha256(display_variant()).hexdigest()
    assert DISPLAY.hex() not in text and display_variant().hex() not in text
    if method == "firmware":
        assert item["firmware_edid"] and item["firmware_image_verified"]
        assert item["firmware_kernel_arg_next_boot"] and item["firmware_kernel_supported"]
    if method == "systemd":
        assert item["systemd_service_enabled"]
    if method == "udev":
        assert item["udev_rule"]
    assert main(["persist-status"]) == 0
    text = capsys.readouterr().out
    assert PORT in text and identifier in text and "GNOME" in text


@pytest.mark.parametrize("error", [
    persist.NoSupportedBootloaderError("no supported bootloader manager"),
    persist.NoSupportedInitramfsError("no supported initramfs manager"),
])
def test_status_distinguishes_recommendation_failures_from_installed_state(lab, capsys, monkeypatch, error):
    def unavailable(*args):
        raise error

    identifier = install(lab, "systemd")
    monkeypatch.setattr(persist, "auto_select_method", unavailable)
    capsys.readouterr()
    assert main(["persist-status", PORT, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["recommended_method"] is None and result["recommendation_error"] == str(error)
    assert result["connectors"][0]["installation_id"] == identifier
    assert main(["persist-status", PORT]) == 0
    assert str(error) in capsys.readouterr().out


def test_status_no_connectors(capsys, monkeypatch):
    monkeypatch.setattr(system, "list_drm_connectors", lambda: [])
    monkeypatch.setattr(persist, "list_installations", lambda: [])
    monkeypatch.setattr(persist, "auto_select_method", forbid)
    assert main(["persist-status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["connectors"] == []
    assert main(["persist-status"]) == 0
    assert "No connectors" in capsys.readouterr().out


@pytest.mark.parametrize("method", METHODS)
def test_grace_service_and_confirm_share_bound_generation(lab, method, capsys, monkeypatch):
    identifier = install(lab, method, "--grace")
    keep = ["confirm", PORT, "--installation-id", identifier, "--confirm"]
    verify = ["verify", PORT, str(lab.file), "--installation-id", identifier]
    assert main(keep) == 64
    assert main(verify) != 0
    unit = lab.roots.grace_files(PORT)[-1].read_text()
    program = next(line.removeprefix("ExecStart=") for line in unit.splitlines() if line.startswith("ExecStart="))
    service = shlex.split(program, posix=False)[4:]
    assert service[:2] == ["grace-revert", PORT]
    assert f"--installation-id={identifier}" in service
    assert main(service) == 0
    assert "skip-install-boot" in capsys.readouterr().out
    lab.boot = str(uuid.uuid4())
    assert main(service) == 0
    assert "record-test-boot" in capsys.readouterr().out
    assert main(keep) == 64
    if method == "firmware":
        lab.active = display_variant()
    else:
        assert apply_installed(PORT, identifier, state_dir=lab.roots.state)
    monkeypatch.setattr(persist, "confirm_oneshot", forbid)
    assert main(verify) == 0
    assert main([*keep[:3], "0" * 32, "--confirm"]) == 64
    assert main(keep) == 0
    assert not any(file.exists() for file in lab.roots.grace_files(PORT))
    assert "Confirmed" in capsys.readouterr().out
    assert main(keep) != 0
    assert main(service) == 0
    assert "not-installed" in capsys.readouterr().out


def test_recovery_command_rejects_other_generation_and_directories(lab, tmp_path):
    identifier = install(lab, "systemd", "--grace")
    command = ["grace-revert", PORT, "--state-dir", lab.roots.state, "--installation-id"]
    assert main([*command, "0" * 32]) == 64
    for directory in ("service", "firmware", "edid", "rules", "rehearsal-marker"):
        assert main([*command, identifier, f"--{directory}-dir", str(tmp_path / "different")]) == 64
    assert main([*command, identifier, "--rehearse"]) == 64
    assert persist.installed_method(PORT) == "systemd"


@pytest.mark.parametrize("method", ["udev", "auto"])
def test_one_shot_requires_active_evidence_and_same_generation(lab, capsys, monkeypatch, method):
    identifier = install(lab, method, "--oneshot")
    out = capsys.readouterr().out
    assert "One-shot EDID verified on this boot" in out
    assert "trigger" not in out.lower()
    assert lab.writes == [(PORT, display_variant())]
    assert persist.get_persistence_status(PORT)["pending_confirmation"]
    monkeypatch.setattr(persist, "confirm_grace", forbid)
    keep = ["confirm", PORT, "--installation-id", identifier, "--confirm"]
    assert main([*keep[:3], "0" * 32, "--confirm"]) == 64
    lab.active = DISPLAY
    assert main(keep) == 64
    lab.active = display_variant()
    assert main(keep) == 0
    assert not persist.get_persistence_status(PORT)["pending_confirmation"]
    assert main(keep) == 0
    assert "Confirmed" in capsys.readouterr().out


def test_one_shot_no_verified_readback_unwinds_without_success_message(lab, capsys):
    lab.activate = False
    assert main(["persist", PORT, str(lab.file), "--method", "udev", "--oneshot", "--confirm"]) == 1
    out = capsys.readouterr().out
    assert "verified on this boot" not in out and "Installed" not in out
    assert not persist.installed_method(PORT)


def test_all_flag_conflicts_reported_together(monkeypatch, capsys):
    monkeypatch.setattr(system, "read_edid_from_drm", forbid)
    cmd = ["persist", PORT, "missing", "--method", "firmware", "--oneshot", "--rehearse", "--grace"]
    assert main(cmd) == 64
    text = capsys.readouterr().err
    for phrase in ("--oneshot and --grace", "--oneshot and --rehearse", "--oneshot requires --method=udev"):
        assert phrase in text


@pytest.mark.parametrize("method", ["firmware", "systemd"])
def test_oneshot_requires_udev(lab, method, monkeypatch):
    monkeypatch.setattr(persist, "auto_select_method", lambda c: (method, lab.loader, lab.image, True))
    for requested in ("auto", method):
        assert main(["persist", PORT, str(lab.file), "--oneshot", "--method", requested, "--confirm"]) == 64
    assert not lab.writes and not lab.loader.args and not persist.installed_method(PORT)


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_lockdown_and_missing_debugfs_block_explicit_preview(lab, method, monkeypatch, capsys):
    args = ["persist", PORT, str(lab.file), "--method", method, "--dry-run"]
    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: "integrity")
    assert main(args) == 1
    assert "--method=firmware" in capsys.readouterr().err
    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: None)
    monkeypatch.setattr(persist, "probe_debugfs_writable", lambda path: False)
    assert main(args) == 1
    assert "debugfs" in capsys.readouterr().err
    assert not lab.writes


def test_firmware_preview_refuses_unavailable_target_kernel(lab, capsys):
    config = lab.kernel_root / "boot" / f"config-{lab.image.releases[0]}"
    config.write_text("# CONFIG_DRM_LOAD_EDID_FIRMWARE is not set\n")
    for gate in ("--dry-run", "--confirm"):
        assert main(["persist", PORT, str(lab.file), "--method", "firmware", gate]) == 1
        assert "CONFIG_DRM_LOAD_EDID_FIRMWARE" in capsys.readouterr().err
    assert not lab.loader.args and not lab.image.registered and not persist.installed_method(PORT)


def test_bad_input_and_missing_files_never_reach_selection(lab, monkeypatch, capsys):
    monkeypatch.setattr(persist, "preflight_install", forbid)
    for bad in (None, b"bad", DISPLAY[:-1]):
        if bad is not None:
            lab.file.write_bytes(bad)
        else:
            lab.file.unlink()
        assert main(["persist", PORT, str(lab.file), "--confirm"]) == 1
        assert "Error" in capsys.readouterr().err


@pytest.mark.parametrize("command", [
    ["persist", "invalid", "file"], ["unpersist", "invalid"], ["persist-status", "invalid"],
    ["confirm", "invalid", "--confirm"], ["grace-revert", "invalid"], ["verify", "invalid", "file"],
])
def test_commands_validate_connector_before_access(command, monkeypatch, capsys):
    monkeypatch.setattr(persist, "preflight_install", forbid)
    monkeypatch.setattr(persist, "installed_method", forbid)
    monkeypatch.setattr(persist, "is_oneshot_install_pending", forbid)
    monkeypatch.setattr(system, "read_edid_from_drm", forbid)
    assert main(command) == 1
    assert "connector" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("condition", [ValueError("read error"), persist.ConfirmGateError("stale trial")])
def test_confirmation_guard_errors_are_distinct(lab, condition, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise condition

    monkeypatch.setattr(persist, "is_oneshot_install_pending", lambda c: True)
    monkeypatch.setattr(persist, "confirm_oneshot", fail)
    assert main(["confirm", PORT, "--installation-id", "f" * 32, "--confirm"]) == (
        64 if isinstance(condition, persist.ConfirmGateError) else 1
    )
    assert str(condition) in capsys.readouterr().err


def test_mixed_boot_group_replaces_installs_and_removes_a_pending_owner(boot_group, lab, capsys, monkeypatch):
    from edid_wizard.persist import _manage

    replace = _settled_group_member(lab, PORT, display_variant(3))
    dropped = lab.connectors[2]
    pending = _manage.install(
        dropped, display_variant(4), "systemd", lab.roots, confirm=True, grace=True, expected_original=DISPLAY,
    )
    before = {item.backup_path: item.backup_path.read_bytes() for item in (replace, pending)}
    assert lab.status(dropped)["pending_confirmation"]
    initial = lab.services.enabled.copy()

    def read(name):
        assert name in (PORT, boot_group[6])  # The removed monitor is disconnected.
        return DISPLAY

    for module in (system, persist):
        monkeypatch.setattr(module, "read_edid_from_drm", read)
    args = [*boot_group, "--replace", PORT, replace.installation_id, "--remove", dropped, pending.installation_id]
    output, approval = _group_approval(args, capsys)
    assert f"Replaces installation {replace.installation_id}." in output
    assert f"# {dropped}  {pending.installation_id}" in output.splitlines()
    assert "First installation." in output and lab.services.enabled == initial
    assert main([*args[:-3], *approval]) == 64
    assert lab.services.enabled == initial
    capsys.readouterr()
    assert main([*args, *approval]) == 0
    message = capsys.readouterr().out
    assert f"Removed systemd installation {pending.installation_id} for {dropped}." in message
    assert persist.installed_method(dropped) is None
    assert not pending.path.exists() and persist._grace_unit_name(dropped) not in lab.services.enabled
    assert lab.status(PORT)["installation_id"] != replace.installation_id
    assert all(lab.status(port)["pending_confirmation"] for port in (PORT, boot_group[6]))
    assert len(lab.services.enabled) == 4 and not lab.roots.journal("group").exists()
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not lab.writes and not lab.restores and lab.override is None


def test_mixed_boot_group_pins_removal_order_and_replaced_owner(boot_group, lab, capsys):
    first, second = lab.connectors[2], lab.connectors[1]
    remove = _settled_group_member(lab, first, display_variant(3))
    original = _settled_group_member(lab, second, display_variant(4))
    add = boot_group[:5]
    one = ["--remove", first, remove.installation_id]
    two = ["--remove", second, original.installation_id]
    args = [*add, *one, *two]
    output, approval = _group_approval(args, capsys)
    assert output.index(remove.installation_id) < output.index(original.installation_id)
    assert _group_approval(args, capsys) == (output, approval)
    assert main([*add, *two, *one, *approval]) == 64
    assert main([*add, *one, *approval]) == 64
    changed = _settled_group_member(lab, second, display_variant(5))
    assert main([*args, *approval]) != 0
    args[-1] = changed.installation_id
    assert main([*args, *approval]) == 64
    assert persist.installed_method(PORT) is None
    assert lab.status(first)["installation_id"] == remove.installation_id
    assert lab.status(second)["installation_id"] == changed.installation_id
    capsys.readouterr()
    _, fresh = _group_approval(args, capsys)
    assert fresh != approval and main([*args, *fresh]) == 0
    assert lab.status(PORT)["pending_confirmation"]
    assert all(persist.installed_method(port) is None for port in (first, second))
    assert not lab.writes and not lab.restores


def test_mixed_boot_group_checks_selection_and_combined_limit_before_access(boot_group, monkeypatch, capsys):
    add = boot_group[:5]
    pairs = [(f"card1-DP-{i}", f"{i:032x}") for i in range(1, 17)]
    flags = [word for name, token in pairs for word in ("--remove", name, token)]
    one = flags[:3]
    with monkeypatch.context() as blocked:
        blocked.setattr(system, "read_edid_from_drm", forbid)
        blocked.setattr(persist, "preflight_group", forbid)
        blocked.setattr(persist, "install_group", forbid)
        for invalid in (
            ["--remove", PORT, one[2]], ["--remove", one[1], "A" * 32], ["--remove", one[1], "a" * 31],
            [*one, *one], [*one, "--remove", one[1], "b" * 32], [*one, "--remove", "card2-DP-2", one[2]],
            [*one, "--replace", PORT, one[2]], [*one, "--replace", one[1], "a" * 32], flags,
        ):
            assert main([*add, *invalid, "--dry-run"]) == 64
        assert main([*add, "--remove", "invalid", one[2], "--dry-run"]) == 1
        assert main([*add, *one]) == 64
        assert main([*add, *one, "--confirm"]) == 64
        assert main([*add, *one, "--confirm", "--review-sha256", "A" * 64]) == 64
    capsys.readouterr()
    checks = []

    def preflight(edits, *, removals, previous_ids):
        assert [edit.connector for edit in edits] == [PORT]
        assert removals == pairs[:15] and not previous_ids
        return "ab" * 32

    def deny_removal(action):
        checks.append(action)
        if action == "unpersist-group":
            raise PermissionError

    monkeypatch.setattr(system, "require_root", deny_removal)
    monkeypatch.setattr(persist, "preflight_group", preflight)
    monkeypatch.setattr(persist, "install_group", forbid)
    args = [*add, *flags[:-3]]
    _, approval = _group_approval(args, capsys)
    assert not checks
    assert main([*args, *approval]) != 0
    assert checks == ["persist-group", "unpersist-group"]
