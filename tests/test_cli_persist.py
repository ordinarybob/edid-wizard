"""Linux lifecycle commands against isolated connector, service and boot models."""

import hashlib
import json
import re
import shlex
import uuid
from functools import partial
from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard._bootloader_backends import BootTarget
from edid_wizard.cli import build_parser, main
from edid_wizard.modifier.goals import cap_refresh
from edid_wizard.parser import parse_edid
from edid_wizard.persist import _state
from edid_wizard.persist._io import Transaction, encode_json
from edid_wizard.persist._paths import Paths
from edid_wizard.persist.apply import apply_installed
from tests.persist_lab import DISPLAY, PORT, Lab, display_variant

METHODS = ("firmware", "systemd", "udev")


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    room = Lab(tmp_path, monkeypatch)
    room.file = tmp_path / "display candidate.bin"
    room.file.write_bytes(display_variant())
    roots = room.roots
    # Ownership records include every directory, even for other methods. Use the same
    # isolated defaults for the planned paths, the preflight and each backend.
    local_paths = partial(Paths, **vars(roots))
    monkeypatch.setattr("edid_wizard.persist._paths.Paths", local_paths)
    monkeypatch.setattr("edid_wizard._cli_persist.Paths", local_paths)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: room.active)
    monkeypatch.setattr(system, "list_drm_connectors", lambda: [PORT])
    monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=roots))
    monkeypatch.setattr(persist, "list_installations", partial(persist.list_installations, state_dir=roots.state))
    monkeypatch.setattr(persist, "detect_desktop_environment", lambda: "GNOME")
    for method in METHODS:
        monkeypatch.setattr(f"edid_wizard.persist.{method}.Paths", local_paths)
        suffix = "edid" if method == "firmware" else "override"
        for action in ("install", "remove"):
            name = f"{action}_{method}_{suffix}"
            options = room.options(method)
            if action == "install" and method != "udev":
                options["grace_script_dir"] = roots.scripts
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


def test_firmware_review_preserves_release_only_backend_contract(lab, monkeypatch):
    monkeypatch.setattr(lab.image, "probe", lambda: True, raising=False)
    assert isinstance(lab.image, persist.InitramfsBackend)

    def preview():
        return persist.installation_review(
            PORT, DISPLAY, display_variant(), previous=None, method="firmware",
            grace=True, oneshot=False, loader=lab.loader, image=lab.image, recovery=True,
        )

    original = preview()
    assert original.boot_targets == ("Linux release 6.18.0-lab",)
    monkeypatch.setattr(lab.image, "releases", ("6.19.0-lab",))
    changed = preview()
    assert changed.boot_targets == ("Linux release 6.19.0-lab",)
    assert original.sha256 != changed.sha256


@pytest.mark.parametrize("drift", ["kernel", "microcode", "image", "release", "auxiliary", "order"])
def test_firmware_review_binds_kernel_and_all_builder_outputs(lab, capsys, monkeypatch, drift):
    kernel = Path("/boot/vmlinuz-6.1")
    initrd = Path("/boot/initramfs-6.1.img")
    early = Path("/boot/early.img")
    fallback = Path("/boot/fallback.img")
    entries = [BootTarget(kernel, initrd, (early,))]
    outputs = [(initrd, "6.1"), (fallback, "6.1")]
    monkeypatch.setattr(lab.loader, "boot_targets", lambda: tuple(entries), raising=False)
    monkeypatch.setattr(lab.image, "target_image_releases", lambda: tuple(outputs), raising=False)
    args = ["persist", PORT, str(lab.file), "--method", "firmware", "--grace"]
    assert main([*args, "--dry-run"]) == 0
    preview = capsys.readouterr().out
    assert all(str(name) in preview for name in (kernel, initrd, early, fallback))
    pin, = re.findall(r"--review-sha256 ([0-9a-f]{64}) --confirm$", preview, re.M)
    if drift == "kernel":
        entries[0] = BootTarget(Path("/boot/vmlinuz-6.2"), initrd, (early,))
    elif drift == "microcode":
        entries[0] = BootTarget(kernel, initrd, ())
    elif drift == "order":
        entries[0] = BootTarget(kernel, initrd, (early,), canonical_first=True)
    elif drift == "image":
        outputs[0] = (Path("/boot/initramfs-new.img"), "6.1")
    elif drift == "release":
        outputs[0] = (initrd, "6.2")
    else:
        outputs.pop()
    monkeypatch.setattr(persist, "install_firmware_edid", forbid)
    assert main([*args, "--review-sha256", pin, "--confirm"]) == 64
    assert not lab.image.registered and not lab.loader.args and not Path(lab.roots.state).exists()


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
    assert output and all(not line.startswith("# ") for line in output.splitlines())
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
    assert build_parser().parse_args(["unpersist-group", *pair, *key, "--yes"]).confirm is True
    with pytest.raises(SystemExit) as caught:
        build_parser().parse_args(["unpersist-group", *pair, *key, "--force"])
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
    assert main(["unpersist-group", *one, "--installation", "invalid", two[2], "--dry-run"]) == 65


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
    assert main(boot_group) == 64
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
    assert main([*boot_group, *approval]) == 65
    assert not Path(lab.roots.state).exists()
    assert not lab.services.enabled and not lab.writes


@pytest.mark.parametrize("incomplete", ["missing_result", "missing_backup"])
def test_boot_group_checks_all_results_before_offering_actions(boot_group, monkeypatch, capsys, tmp_path, incomplete):
    approval = _review_boot_group(boot_group, capsys)
    results = [
        persist.InstallResult(True, tmp_path / "first.bin", "configured", method="systemd",
                              installation_id="1" * 32, backup_path=tmp_path / "saved.bin"),
    ]
    if incomplete == "missing_backup":
        results.append(persist.InstallResult(True, tmp_path / "second.bin", "configured", method="systemd",
                                             installation_id="2" * 32))
    monkeypatch.setattr(persist, "install_group", lambda *args, **kwargs: results)
    assert main([*boot_group, *approval]) == 1
    report = capsys.readouterr()
    assert not report.out and "persist-status" in report.err
    assert "--confirm" not in report.err
    assert "1" * 32 in report.err and str(tmp_path / "saved.bin") in report.err
    if incomplete == "missing_backup":
        assert boot_group[6] in report.err and "2" * 32 in report.err and "backup" in report.err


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
    assert main([*args, "--dry-run"]) == 65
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
    assert main(args) == (0 if explicit else 64)
    captured = capsys.readouterr()
    if explicit:
        assert captured.out and all(not line.startswith("# ") for line in captured.out.splitlines())
        resolved = "systemd" if method == "auto" else method
        assert f"Method: {resolved}" in captured.out
        for file in persist.planned_paths(PORT, resolved, grace=grace):
            assert str(file) in captured.out
        if method == "firmware":
            assert persist.get_firmware_kernel_param(PORT) in captured.out
            assert lab.loader.preflights and "Recovery entry supported: True" in captured.out
        if grace:
            assert "grace-revert" in captured.out and "--installation-id=preview" not in captured.out
            assert "--verbose" in captured.out
            assert main(["--verbose", *args]) == 0
            assert "--installation-id=preview" in capsys.readouterr().out
    else:
        assert not captured.out
        assert "--dry-run" in captured.err and "--confirm" in captured.err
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
    lab.boot = str(uuid.uuid4())
    assert persist.run_grace_revert(PORT, state_dir=lab.roots.state, installation_id=identifier) == "record-test-boot"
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
    assert main(remove) == 64
    assert main([*remove, "--dry-run"]) == 0
    assert main([*remove, "--method", "firmware" if method != "firmware" else "udev", "--confirm"]) != 0
    assert main([*remove[:-1], "0" * 32, "--confirm"]) != 0
    assert persist.installed_method(PORT) == method
    assert main([*remove, "--confirm"]) == 0
    assert persist.installed_method(PORT) is None
    assert main([*remove, "--confirm"]) != 0
    assert not lab.loader.args and not lab.image.registered and not lab.services.enabled


def test_global_status_discovers_detached_journals_before_owner_publication(lab, monkeypatch, capsys):
    roots = lab.roots
    Path(roots.state).mkdir()
    single = Transaction(roots, PORT, [*roots.primary(PORT, "systemd"), roots.record(PORT)], "systemd")
    members = ["card1-DP-1", "card1-DP-2"]
    group = Transaction.systemd_group(roots, {
        port: [*roots.primary(port, "systemd"), roots.record(port)] for port in members
    })
    before = {tx.journal: encode_json(tx.serialize()) for tx in (single, group)}
    for path, content in before.items():
        path.write_bytes(content)
    lab.connected = False
    monkeypatch.setattr(system, "list_drm_connectors", lambda: [])
    assert main(["persist-status", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["discovery_error"] is None
    assert [row["connector"] for row in report["connectors"]] == sorted([PORT, *members])
    for row in report["connectors"]:
        assert row["transaction_pending"] and not row["apply_verified"]
        assert row["installation_id"] is None and row["service_reload_id"] is None
        journal = single.journal if row["connector"] == PORT else group.journal
        assert any(str(journal) in issue for issue in row["issues"])
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("method", METHODS)
def test_status_explains_active_and_pending_without_raw_edid(lab, method, capsys):
    identifier = install(lab, method)
    capsys.readouterr()
    assert main(["persist-status", PORT, "--json"]) == 0
    text = capsys.readouterr().out
    status = json.loads(text)
    assert len(status["connectors"]) == 1
    assert status["recommended_method"] == "systemd"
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
    assert main(keep) == 1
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
    assert main(keep) == 1
    if method == "firmware":
        lab.active = display_variant()
    else:
        assert apply_installed(PORT, identifier, state_dir=lab.roots.state)
    monkeypatch.setattr(persist, "confirm_oneshot", forbid)
    assert main(verify) == 0
    assert main([*keep[:3], "0" * 32, "--confirm"]) == 1
    assert main(keep) == 0
    assert not any(file.exists() for file in lab.roots.grace_files(PORT))
    assert "Confirmed" in capsys.readouterr().out
    assert main(keep) != 0
    assert main(service) == 0
    assert "not-installed" in capsys.readouterr().out


def test_recovery_command_rejects_other_generation_and_directories(lab, tmp_path):
    identifier = install(lab, "systemd", "--grace")
    command = ["grace-revert", PORT, "--state-dir", lab.roots.state, "--installation-id"]
    assert main([*command, "0" * 32]) == 1
    for directory in ("service", "firmware", "edid", "rules", "rehearsal-marker"):
        assert main([*command, identifier, f"--{directory}-dir", str(tmp_path / "different")]) == 1
    assert main([*command, identifier, "--rehearse"]) == 1
    assert persist.installed_method(PORT) == "systemd"


@pytest.mark.parametrize("method", ["udev", "auto"])
def test_one_shot_requires_active_evidence_and_same_generation(lab, capsys, monkeypatch, method):
    if method == "auto":
        monkeypatch.setattr(persist, "auto_select_method", lambda _c: ("udev", None, None, False))
    identifier = install(lab, method, "--oneshot")
    out = capsys.readouterr().out
    assert "One-shot EDID verified on this boot" in out
    assert "For this boot only, reboot without confirming" in out
    assert "remove the used trial with unpersist" in out
    assert "keep the udev rule for later display events and boots" in out
    assert f"confirm {PORT} --installation-id {identifier} --confirm" in out
    assert "trigger" not in out.lower()
    assert lab.writes == [(PORT, display_variant())]
    assert persist.get_persistence_status(PORT)["pending_confirmation"]
    monkeypatch.setattr(persist, "confirm_grace", forbid)
    keep = ["confirm", PORT, "--installation-id", identifier, "--confirm"]
    assert main([*keep[:3], "0" * 32, "--confirm"]) == 1
    lab.active = DISPLAY
    assert main(keep) == 1
    lab.active = display_variant()
    assert main(keep) == 0
    assert not persist.get_persistence_status(PORT)["pending_confirmation"]
    assert main(keep) == 0
    confirmed = capsys.readouterr().out
    assert "Confirmed" in confirmed and "apply the override again on later display events and boots" in confirmed


def test_cli_replaces_a_confirmed_one_shot_using_its_verified_display_baseline(lab, capsys, monkeypatch):
    monkeypatch.setattr(_state, "read_installation", partial(_state.read_installation, state_dir=lab.roots.state))
    reduced = cap_refresh(parse_edid(DISPLAY), 100).raw
    assert reduced != DISPLAY
    lab.file.write_bytes(reduced)
    prior = install(lab, "udev", "--oneshot")
    assert main(["confirm", PORT, "--installation-id", prior, "--confirm"]) == 0
    capsys.readouterr()
    lab.file.write_bytes(DISPLAY)
    args = ["persist", PORT, str(lab.file), "--method", "udev", "--grace"]
    assert main([*args, "--dry-run"]) == 0
    preview = capsys.readouterr().out
    assert f"--previous-installation-id {prior}" in preview
    assert "restore the prior installation" in preview
    pin, = re.findall(r"--review-sha256 ([0-9a-f]{64}) --confirm$", preview, re.M)
    assert main([*args, "--confirm"]) == 64
    assert main([*args, "--previous-installation-id", "0" * 32, "--confirm"]) == 64
    assert lab.status()["installation_id"] == prior and lab.status()["apply_verified"]
    assert main([*args, "--previous-installation-id", prior, "--review-sha256", pin, "--confirm"]) == 0
    status = lab.status()
    assert status["installation_id"] != prior and status["pending_confirmation"] and not status["udev_oneshot"]
    assert status["backup_verified"] and not status["apply_verified"] and status["persisted_hex"] == DISPLAY.hex()
    assert lab.active == reduced and lab.writes == [(PORT, reduced)] and not lab.restores


def test_one_shot_owner_boot_must_match_both_witnesses_and_current_boot(lab, capsys):
    identifier = install(lab, "udev", "--oneshot")
    capsys.readouterr()
    path = lab.roots.record(PORT)
    owner = json.loads(path.read_bytes())
    owner["boot"] = str(uuid.uuid4())
    path.write_bytes(encode_json(owner))
    report = persist.get_persistence_status(PORT)
    assert report["persisted_hex"] == report["effective_hex"] == display_variant().hex()
    assert report["state_label"] == "mismatch_needs_investigation"
    assert not report["apply_verified"] and report["pending_confirmation"]
    assert main(["verify", PORT, str(lab.file), "--installation-id", identifier, "--json"]) == 1
    assert not json.loads(capsys.readouterr().out)["ok"]
    assert main(["confirm", PORT, "--installation-id", identifier, "--confirm"]) == 1
    assert not lab.roots.trial_files(PORT)[3].exists()


@pytest.mark.parametrize("connected", [False, True])
def test_consumed_one_shot_directs_removal_instead_of_reboot(lab, capsys, connected):
    identifier = install(lab, "udev", "--oneshot")
    capsys.readouterr()
    lab.active, lab.override, lab.connected = DISPLAY, None, connected
    assert main(["persist-status", PORT, "--json"]) == 0
    row = json.loads(capsys.readouterr().out)["connectors"][0]
    assert row["state_label"] == "oneshot_consumed"
    assert not row["apply_verified"] and row["pending_confirmation"]
    assert row["recommended_method"] is None and "unpersist" in row["recommendation_error"]
    assert main(["verify", PORT, str(lab.file), "--installation-id", identifier, "--json"]) == 1
    assert any("unpersist" in issue for issue in json.loads(capsys.readouterr().out)["issues"])
    assert lab.writes == [(PORT, display_variant())]


@pytest.mark.parametrize("failure", ["rolled_back", "missing_id", "malformed_id", "unverified_application"])
def test_unverified_installation_reports_recovery_without_offering_actions(lab, capsys, monkeypatch, failure):
    once = failure == "unverified_application"
    identifier = {"missing_id": "", "malformed_id": "bad"}.get(failure, "3" * 32)
    backup = lab.file.with_name("recovery archive.json")
    result = persist.InstallResult(
        failure != "rolled_back", lab.file, "configured", method="udev", installation_id=identifier,
        backup_path=backup, rolled_back=failure == "rolled_back",
        errors=["rule reload failed"] if failure == "rolled_back" else [],
    )
    monkeypatch.setattr(persist, "install_udev_override", lambda *args, **kwargs: result)
    args = ["persist", PORT, str(lab.file), "--method", "udev", "--confirm"]
    if once:
        args.append("--oneshot")
    assert main(args) == 1
    report = capsys.readouterr()
    assert not report.out and "--confirm" not in report.err
    assert f"persist-status {PORT}" in report.err and str(backup) in report.err
    assert ("Current-boot application" if once else "Installation") + " was not verified" in report.err
    if identifier:
        assert identifier in report.err
    if failure == "rolled_back":
        assert "rule reload failed" in report.err and "rollback" in report.err


def test_one_shot_no_verified_readback_unwinds_without_success_message(lab, capsys):
    lab.activate = False
    assert main(["persist", PORT, str(lab.file), "--method", "udev", "--oneshot", "--confirm"]) == 1
    out = capsys.readouterr().out
    assert "verified on this boot" not in out and "Installed" not in out
    assert not persist.installed_method(PORT)


def test_all_flag_conflicts_reported_together(monkeypatch, capsys):
    monkeypatch.setattr(system, "read_edid_from_drm", forbid)
    cmd = ["persist", PORT, "missing", "--method", "firmware", "--oneshot", "--rehearse", "--grace", "--dry-run"]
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
    assert main(args) == 77
    assert "firmware installation" in capsys.readouterr().err
    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: None)
    monkeypatch.setattr(persist, "probe_debugfs_writable", lambda path: False)
    assert main(args) == 65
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
        assert main(["persist", PORT, str(lab.file), "--confirm"]) == (74 if bad is None else 65)
        assert "edid-wizard:" in capsys.readouterr().err


@pytest.mark.parametrize("command", [
    ["persist", "invalid", "file"], ["unpersist", "invalid"], ["persist-status", "invalid"],
    ["confirm", "invalid", "--confirm"], ["grace-revert", "invalid"], ["verify", "invalid", "file"],
])
def test_commands_validate_connector_before_access(command, monkeypatch, capsys):
    monkeypatch.setattr(persist, "preflight_install", forbid)
    monkeypatch.setattr(persist, "installed_method", forbid)
    monkeypatch.setattr(persist, "is_oneshot_install_pending", forbid)
    monkeypatch.setattr(system, "read_edid_from_drm", forbid)
    assert main(command) == 65
    assert "connector" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("condition", [ValueError("read error"), persist.ConfirmGateError("stale trial")])
def test_confirmation_guard_errors_are_distinct(lab, condition, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise condition

    monkeypatch.setattr(persist, "is_oneshot_install_pending", lambda c: True)
    monkeypatch.setattr(persist, "confirm_oneshot", fail)
    assert main(["confirm", PORT, "--installation-id", "f" * 32, "--confirm"]) == (
        1 if isinstance(condition, persist.ConfirmGateError) else 65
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
    assert f"{dropped}  {pending.installation_id}" in output.splitlines()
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


def _approved_mixed_pair(boot_group, lab, capsys):
    dropped = lab.connectors[2]
    prior = _settled_group_member(lab, dropped, display_variant(3))
    args = [*boot_group[:5], "--remove", dropped, prior.installation_id]
    _, approval = _group_approval(args, capsys)
    return [*args, *approval], dropped, prior


def test_mixed_boot_group_recovery_covers_requested_removal(boot_group, lab, monkeypatch, capsys):
    command, dropped, prior = _approved_mixed_pair(boot_group, lab, capsys)
    # One edit returns one result, even with a removal. The backup is missing.
    result = persist.InstallResult(True, lab.file, "configured", method="systemd", installation_id="1" * 32)
    monkeypatch.setattr(persist, "install_group", lambda *args, **kwargs: [result])
    assert main(command) == 1
    report = capsys.readouterr()
    assert not report.out and "--confirm" not in report.err
    assert "did not report a recovery backup" in report.err and PORT in report.err
    assert f"requested removal of installation {prior.installation_id} on {dropped}" in report.err
    assert " persist-status" in report.err and "persist-status " not in report.err


@pytest.mark.parametrize("incomplete", [False, True])
def test_mixed_boot_group_reports_failure_after_retirement(boot_group, lab, capsys, incomplete):
    command, dropped, prior = _approved_mixed_pair(boot_group, lab, capsys)
    roots = lab.roots
    journal = roots.journal("group")
    record = roots.record(dropped)
    before = record.read_bytes()
    writer = roots.primary(dropped, "systemd")[1]

    def fail_reload(args, **kwargs):
        # Fail after the old installation is gone and the new trial is published.
        if args == ["systemctl", "daemon-reload"] and not record.exists():
            assert journal.exists() and roots.record(PORT).exists()
            lab.services.failures[tuple(args)] = 1
            if incomplete:
                lab.services.failures[("systemctl", "enable", writer.name)] = 7
        return lab.services.dispatch(args, **kwargs)

    lab.services.run.side_effect = fail_reload
    assert main(command) == 1
    report = capsys.readouterr()
    assert not report.out and "--confirm" not in report.err
    assert "systemctl daemon-reload failed (exit 1) injected failure" in report.err
    assert f"Requested installations on {PORT}." in report.err
    assert f"requested removal of installation {prior.installation_id} on {dropped}" in report.err
    assert " persist-status" in report.err and "persist-status " not in report.err
    assert ("Recovery incomplete" in report.err) is incomplete
    assert journal.exists() is incomplete and record.read_bytes() == before
    assert not roots.record(PORT).exists() and not lab.writes and not lab.restores
    if incomplete:
        assert str(journal) in report.err and f"enable {writer.name} failed (exit 7)" in report.err
        assert not lab.services.enabled
    else:
        assert lab.services.enabled == {writer.name}


def test_mixed_boot_group_preserves_locked_review_refusal(boot_group, lab, monkeypatch, capsys):
    command, dropped, prior = _approved_mixed_pair(boot_group, lab, capsys)
    install = persist.install_group

    def changed_after_preflight(*args, **kwargs):
        lab.services.enabled.remove(lab.roots.primary(dropped, "systemd")[1].name)
        return install(*args, **kwargs)

    monkeypatch.setattr(persist, "install_group", changed_after_preflight)
    assert main(command) == 1
    report = capsys.readouterr()
    assert not report.out and "The reviewed group changed" in report.err
    assert PORT in report.err and dropped in report.err and prior.installation_id in report.err
    assert "persist-status" in report.err and "rollback" not in report.err.lower()
    assert "Recovery incomplete" not in report.err and not lab.roots.journal("group").exists()
    assert not lab.roots.record(PORT).exists() and lab.roots.record(dropped).exists()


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
        assert main([*add, "--remove", "invalid", one[2], "--dry-run"]) == 65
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


def test_grace_revert_ignores_invocation_id_env(monkeypatch):
    seen: list[bool] = []

    def fake_revert(connector, **kwargs):
        seen.append(kwargs["emergency_fallback"])
        return "ok"

    monkeypatch.setenv("INVOCATION_ID", "unit-invocation-123")
    monkeypatch.setattr(persist, "run_grace_revert", fake_revert)
    assert main(["grace-revert", PORT, "--installation-id", "a" * 32]) == 0
    assert main(["grace-revert", PORT, "--installation-id", "a" * 32, "--emergency-fallback"]) == 0
    assert seen == [False, True]


def test_persist_status_text_formats_contract_d_without_raw_dicts_or_tokens(monkeypatch, capsys):
    second = "card1-DP-2"
    sha_full = "ab" * 32
    monkeypatch.setattr(system, "list_drm_connectors", lambda: [PORT, second])
    monkeypatch.setattr(persist, "list_installations", lambda: [])
    monkeypatch.setattr(persist, "preflight_install", lambda connector: ("systemd", None, None, False))

    def fake_status(connector):
        base = {
            "installation_id": None,
            "installed_method": None,
            "activation": "none",
            "pending_confirmation": False,
            "apply_verified": False,
            "backup_verified": None,
            "backup_path": None,
            "issues": [],
            "access_notes": [],
            "desktop_environment": "XFCE",
            "host_environment": {
                "kind": "steamos",
                "ostree_booted": False,
                "steamos": True,
                "usr_readonly": True,
                "firmware_dir_readonly": True,
                "recommended_install_prefix": "/var/opt/edid-wizard",
                "firmware_supported": False,
                "firmware_refusal_reason": "SteamOS replaces /lib/firmware on updates.",
            },
            "secure_boot": {
                "enabled": True,
                "uki_signer": "sbctl",
                "can_rebuild_uki": False,
                "reason": "Keys not enrolled.",
            },
            "persisted_hex": None,
            "effective_hex": None,
            "loaded_hex": None,
            "state_label": "mismatch_needs_investigation",
            "display_state_label": "Needs attention",
            "quarantined_trials": [{"path": "/var/lib/edid-wizard/q", "reason": "link failed"}],
            "reboot_witnesses": [{"kind": "deadline_reboot", "path": "/var/lib/edid-wizard/w"}],
            "temporary_override_active": True if connector == PORT else None,
            "temporary_override_sha256": sha_full if connector == PORT else None,
            "edid_read_error": "display returned empty EDID" if connector == second else None,
        }
        return base

    monkeypatch.setattr(persist, "get_persistence_status", fake_status)
    assert main(["persist-status"]) == 0
    text = capsys.readouterr().out
    assert text.count("Desktop environment: XFCE") == 1
    assert text.count("Host environment: SteamOS") == 1
    assert text.count("Secure Boot: enabled") == 1
    assert "Needs attention" in text
    assert "mismatch_needs_investigation" not in text
    assert "{'" not in text
    assert "unknown" not in text.lower()
    assert sha_full not in text and sha_full[:12] in text
    assert "Temporary override: active" in text
    assert "Temporary override: not checked" in text
    assert "display returned empty EDID" in text
    assert "link failed" in text
    assert "deadline reboot" in text

    assert main(["persist-status", PORT, "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    item = payload["connectors"][0]
    assert item["state_label"] == "mismatch_needs_investigation"
    assert item["display_state_label"] == "Needs attention"
    assert item["temporary_override_active"] is True
    assert item["temporary_override_sha256"] == sha_full
    assert item["quarantined_trials"] and item["reboot_witnesses"]


def test_persist_formats_empty_edid_error(tmp_path, monkeypatch, caplog):
    candidate = tmp_path / "cand.bin"
    candidate.write_bytes(display_variant())
    monkeypatch.setattr(system, "read_edid_from_drm", lambda c: (_ for _ in ()).throw(
        system._EmptyEdid(f"EDID file is empty for connector: {c}"),
    ))
    monkeypatch.setattr(system, "connector_connected", lambda c: False)
    assert main(["persist", PORT, str(candidate), "--dry-run"]) == 65
    message = " ".join(r.getMessage() for r in caplog.records)
    assert f"No display is currently detected on {PORT}" in message
    assert "EDID file is empty" not in message
