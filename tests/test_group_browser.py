"""Exercise group confirmation through the browser, authenticated HTTP and simulated DRM endpoints."""

import hashlib
import re
from functools import partial

import pytest

from edid_wizard import system
from edid_wizard.persist import _state
from tests import browser_workspace, test_direct_activation
from tests.test_direct_transactions import DP, HDMI
from tests.test_display_drafts import _open, _source

pytestmark = pytest.mark.e2e
browser = browser_workspace.browser
display_page = browser_workspace.display_page
live = test_direct_activation.live


@pytest.fixture
def group(display_page, live, monkeypatch):
    screen = display_page
    device = live.device
    screen.devices = {name: device.original for name in (DP, HDMI)}
    screen.forward.update({"/api/read/" + name for name in screen.devices})
    screen.forward.update({"/api/write-group", "/api/trial", "/api/trials", "/api/trial/recovery"})
    read = partial(system.read_edid_from_drm, drm_base=device.options["drm_base"])
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", read)
    monkeypatch.setattr(system, "read_edid_from_drm", read)
    for name in ("override_status", "review_restore_override", "restore_override", "review_bypass", "bypass_override",
                 "write_group_trial"):
        monkeypatch.setattr(system, name, partial(getattr(system, name), **device.options))
    monkeypatch.setattr(_state, "read_installation", lambda connector: None)
    screen.page.evaluate("EDIDWIZ.workspace.refreshConnectors()")
    try:
        yield screen
    finally:
        for trial in screen.client.get("/api/trials").json["trials"]:
            if trial["pending_confirmation"]:
                csrf = screen.client.get("/api/csrf-token").json["csrf_token"]
                screen.client.post("/api/trial", json={"trial_id": trial["trial_id"], "decision": "undo"},
                                   headers={"X-CSRF-Token": csrf})


def _review(screen):
    page = screen.page
    candidate = {DP: _source(page, DP, 2.3), HDMI: _source(page, HDMI, 2.4)}
    rows = _open(page)
    for name in candidate:
        rows.filter(has_text=name).get_by_role("checkbox").check()
    page.locator("#drafts-review").click()
    page.locator("#start-group-trial").wait_for()
    assert page.locator("#trial-timeout").input_value() == "30"
    reviews = page.locator("#modal-body .trial-card")
    assert reviews.count() == 2
    for name in candidate:
        section = reviews.filter(has_text=name)
        digest = hashlib.sha256(bytes.fromhex(candidate[name])).hexdigest()
        assert digest == section.locator(
            ".workspace-review dt:text-is('SHA-256') + dd code.workspace-digest"
        ).text_content().strip()
        inherited = section.locator(".workspace-review details", has_text="Warnings from the original")
        assert not inherited.evaluate("el => el.open")
        assert inherited.text_content().count("horizontal rates span") == 1
        assert section.locator(".diff-row-changed").count() > 0
        assert section.locator(".diff-byte-pane").count() == 1
    assert not screen.bodies("/api/write-group")
    return candidate


@pytest.mark.parametrize("operation", ["restore", "bypass", "stale"])
def test_retained_trial_recovery_needs_an_explicit_fresh_review(group, live, operation):
    page, device = group.page, live.device
    _review(group)
    page.locator("#start-group-trial").click()
    panel = page.locator("#trial-dialog[open]")
    panel.locator("[data-decision=keep]").click()
    panel.locator("[role=status]", has_text="kept").wait_for()
    endpoint = "/api/trial/recovery"
    button = panel.get_by_role("button", name=("Review restore" if operation == "restore" else "Review bypass")
                               + " for " + DP, exact=True)
    writes, scans = device.commands.copy(), live.notices.copy()
    button.click()
    confirm = page.locator("#confirm-trial-recovery")
    confirm.wait_for()
    assert hashlib.sha256(device.node().read_bytes()).hexdigest() in page.locator("#modal-body").inner_text()
    first, = group.bodies(endpoint)
    assert first["dry_run"] and first["connector"] == DP and "backup_path" not in first
    page.get_by_role("button", name="Cancel", exact=True).click()
    button.click()
    confirm.wait_for()
    assert writes == device.commands and scans == live.notices
    if operation == "stale":
        device.node().write_bytes(device.previous)
    confirm.click()
    if operation == "stale":
        page.locator('#modal-root[role="alertdialog"][open]').wait_for()
        assert writes == device.commands and scans == live.notices
        assert device.node().read_bytes() == device.previous
    else:
        message = "Previous settings restored" if operation == "restore" else "Live override bypassed"
        panel.locator("p", has_text=message + " on " + DP).wait_for()
        assert not device.node().read_bytes() and live.active.read_bytes() == device.original
        assert device.node(HDMI).read_bytes() and button.count() == 0
    preview, repeated, applied = group.bodies(endpoint)
    assert preview == repeated and applied["confirm"] and len(applied["review_sha256"]) == 64
    assert applied["connector"] == DP and "backup_path" not in applied


def test_group_review_identifies_the_existing_override_per_connector(group, live):
    device = live.device
    device.node().write_bytes(device.previous)
    _review(group)
    cards = group.page.locator("#modal-body .trial-card")
    prior = cards.filter(has_text=DP).inner_text()
    assert "differs from the reported EDID" in prior and hashlib.sha256(device.previous).hexdigest() in prior
    assert "Existing override slot is empty" in cards.filter(has_text=HDMI).inner_text()
    group.page.keyboard.press("Escape")
    assert not group.bodies("/api/write-group") and not device.commands and not live.notices


def test_single_trial_displays_the_fresh_review_instead_of_the_saved_draft(group, live):
    page, device = group.page, live.device
    page.locator("#mode-toggle-expert").click()
    _source(page, DP, 2.3)
    device.node().write_bytes(device.previous)
    page.locator("#mod-write-btn").click()
    page.locator("#start-display-trial").wait_for()
    assert hashlib.sha256(device.previous).hexdigest() in page.locator("#modal-body").inner_text()
    page.keyboard.press("Escape")
    assert not group.bodies("/api/write") and not device.commands and not live.notices


@pytest.mark.parametrize("decision", ["undo", "keep"])
def test_group_trial_round_trip(group, live, decision, monkeypatch):
    page, device = group.page, live.device
    monkeypatch.setattr(system, "override_status", partial(system.override_status, **device.options))
    expected = _review(group)
    page.locator("#trial-timeout").fill("45")
    page.locator("#start-group-trial").click()
    panel = page.locator("#trial-dialog[open]")
    panel.wait_for()
    writes = group.bodies("/api/write-group")
    assert len(writes) == 1 and writes[0]["confirm"] is True and writes[0]["timeout_seconds"] == 45
    assert {d["connector"]: d["edid_hex"] for d in writes[0]["displays"]} == expected
    assert [h.split(" ")[0] for h in panel.locator("h4").all_inner_texts()] == [
        d["connector"] for d in writes[0]["displays"]
    ]
    digests = panel.locator(".workspace-digest").all_inner_texts()
    assert all(hashlib.sha256(bytes.fromhex(h)).hexdigest() in digests for h in expected.values())
    for name in expected:
        assert device.node(name).read_bytes().hex() == expected[name]
        assert (device.drm / name / "edid").read_bytes().hex() == expected[name]
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 2
    if decision == "undo":
        page.reload()
        panel.wait_for()
    else:
        page.keyboard.press("Escape")
        page.locator("#trial-status-btn").click()
    panel.locator(f"[data-decision={decision}]").click()
    panel.locator("[role=status]", has_text="kept" if decision == "keep" else "restored").wait_for()
    assert len(group.bodies("/api/trial")) == 1
    assert group.bodies("/api/trial")[0]["decision"] == decision
    assert not group.bodies("/api/write") and not group.bodies("/api/persist")
    for name in expected:
        current = bytes.fromhex(expected[name]) if decision == "keep" else device.original
        assert (device.drm / name / "edid").read_bytes() == current
        assert device.node(name).read_bytes() == (current if decision == "keep" else b"")
    commands = panel.locator("code.workspace-command")
    assert commands.count() == (2 if decision == "keep" else 0)
    assert all("restore-override" in text and "--dry-run" in text for text in commands.all_inner_texts())
    if decision == "keep":
        assert "--confirm" not in panel.inner_text() and "Recorded backup" in panel.inner_text()
        writes, scans = device.commands.copy(), live.notices.copy()
        check = panel.get_by_role("button", name="Check current state")
        check.click()
        matches = panel.locator("p", has_text="both the reported EDID and the staged override matched")
        matches.first.wait_for()
        assert matches.count() == 2
        device.node(DP).write_bytes(b"")
        check.click()
        panel.locator("p", has_text="staged override was missing or different").wait_for()
        assert matches.count() == 1 and writes == device.commands and scans == live.notices
        (device.drm / HDMI / "status").write_bytes(b"unknown\n")
        (device.drm / DP / "status").write_bytes(b"disconnected\n")
        check.click()
        unknown = panel.locator("p", has_text="could not determine whether the display was connected")
        unknown.wait_for()
        assert HDMI in unknown.inner_text() and "The staged override matched this trial." in unknown.inner_text()
        disconnected = panel.locator("p", has_text="The display was disconnected.")
        assert DP in disconnected.inner_text() and "No override was staged." in disconnected.inner_text()
        assert not matches.count() and writes == device.commands and scans == live.notices
        requests = group.bodies("/api/trial")
        assert requests[1:] == [{"trial_id": requests[0]["trial_id"], "decision": "observe"}] * 3
        page.keyboard.press("Escape")
        page.locator("#trial-status-btn").click()
        panel.wait_for()
        assert "Checked at" not in panel.inner_text()


@pytest.mark.parametrize("action", ["cancel", "fraction", "changed"])
def test_group_cannot_write_without_a_fresh_confirmed_review(group, live, action):
    page = group.page
    _review(group)
    if action == "cancel":
        page.keyboard.press("Escape")
    else:
        if action == "fraction":
            page.locator("#trial-timeout").fill("1.5")
        else:
            page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", DP)
        page.locator("#start-group-trial").click()
    page.locator("#modal-root").wait_for(state="hidden")
    assert not group.bodies("/api/write-group") and not live.device.commands
    assert page.evaluate("EDIDWIZ.workspace.displayDrafts().length") == 2


def test_f8_undo_restores_the_entire_pending_group_once(group, live):
    page, device = group.page, live.device
    _review(group)
    assert "F8" in page.locator("#modal-body").inner_text()
    page.locator("#start-group-trial").click()
    panel = page.locator("#trial-dialog[open]")
    panel.locator('[data-decision=undo][aria-keyshortcuts="F8"]').wait_for()
    trial, = group.client.get("/api/trials").json["trials"]
    page.keyboard.press("F8")
    panel.locator("[role=status]", has_text="restored").wait_for()
    page.keyboard.press("F8")
    assert group.bodies("/api/trial") == [{"trial_id": trial["trial_id"], "decision": "undo", "shortcut": "F8"}]
    assert not group.bodies("/api/trial/recovery")
    for name in (DP, HDMI):
        assert not device.node(name).read_bytes()
        assert (device.drm / name / "edid").read_bytes() == device.original


def test_group_reports_server_timeout_and_restores_both(group, live):
    page = group.page
    _review(group)
    page.locator("#trial-timeout").fill("1")
    page.locator("#start-group-trial").click()
    page.locator("#trial-dialog [role=status]", has_text="restored").wait_for(timeout=8000)
    assert not group.bodies("/api/trial")
    assert all(not live.device.node(name).read_bytes() for name in (DP, HDMI))


def test_group_failure_offers_recovery_only_for_unverified_targets(group, live):
    page = group.page
    _review(group)
    live.actions.extend(["adopt", "adopt", "ignore", "adopt"])
    page.locator("#start-group-trial").click()
    panel = page.locator("#trial-dialog[open]")
    panel.wait_for()
    panel.locator("[data-decision=undo]").click()
    page.locator('#modal-root[role="alertdialog"][open]').wait_for()
    page.keyboard.press("Escape")
    panel.locator("[role=status]", has_text="Recovery failed").wait_for()
    failed, restored = live.notices[-2:]
    assert failed != restored and (live.device.drm / restored / "edid").read_bytes() == live.device.original
    panel.locator("p", has_text="Previous settings restored on " + restored).wait_for()
    assert panel.locator("code.workspace-command").count() == 1
    for label in ("Review restore for ", "Review bypass for "):
        assert panel.get_by_role("button", name=label + failed, exact=True).count() == 1
        assert panel.get_by_role("button", name=label + restored, exact=True).count() == 0
    assert panel.locator("[data-decision=keep]").is_hidden()


def test_reviewed_group_recheck_after_a_transient_final_read_failure(group, live, monkeypatch):
    page, device = group.page, live.device
    _review(group)
    page.locator("#start-group-trial").click()
    panel = page.locator("#trial-dialog[open]")
    panel.locator("[data-decision=undo]").wait_for()
    verify = system._Endpoint.verify_restored
    count = 0

    def transient(target, saved):
        nonlocal count
        verify(target, saved)
        if target.connector == DP:
            count += 1
            if count == 2:
                raise OSError("Final read unavailable")

    monkeypatch.setattr(system._Endpoint, "verify_restored", transient)
    page.keyboard.press("F8")
    page.locator('#modal-root[role="alertdialog"][open]').wait_for()
    page.keyboard.press("Escape")
    panel.locator("[role=status]", has_text="Recovery failed").wait_for()
    assert count == 2 and live.active.read_bytes() == device.original and not device.node().read_bytes()
    button = panel.get_by_role("button", name="Review restore for " + DP, exact=True)
    writes, scans = device.commands.copy(), live.notices.copy()
    button.click()
    confirm = page.locator("#confirm-trial-recovery")
    confirm.wait_for()
    assert confirm.inner_text() == "Verify previous settings"
    page.get_by_role("button", name="Cancel", exact=True).click()
    button.click()
    confirm.wait_for()
    assert device.commands == writes and live.notices == scans
    confirm.click()
    panel.locator("[role=status]", has_text="Recovery verified").wait_for()
    assert device.commands == writes and live.notices == scans + [DP]
    first, second, applied = group.bodies("/api/trial/recovery")
    assert first == second and first["dry_run"] and applied["confirm"] and applied["connector"] == DP
    assert not panel.locator("code.workspace-command").count()


def _owner(identifier, active):
    return {
        "installation_id": identifier, "installed_method": "systemd", "pending_confirmation": False,
        "backup_path": "/simulated/" + identifier, "backup_verified": True, "systemd_service_enabled": True,
        "apply_verified": True, "effective_hex": active.hex(), "persisted_hex": active.hex(),
    }


def _pending_owner(identifier, active, candidate):
    return dict(
        _owner(identifier, active), activation="enabled", pending_confirmation=True, trial_boot_id=None,
        transaction_pending=False, service_reload_id=None, apply_verified=False, persisted_hex=candidate,
    )


@pytest.mark.parametrize("outcome", ["success", "cancel", "lost", "incomplete", "broken-recovery"])
def test_group_next_boot_review_and_recovery(group, live, outcome):
    page = group.page
    endpoint = "/api/persist-group"
    expected = _review(group)
    digest = "ab" * 32
    planned = [
        {"connector": name, "paths": [f"/simulated/{name}.bin", f"/simulated/{name}.service"]}
        for name in expected
    ]
    group.replies[endpoint] = lambda body: {"review_sha256": digest, "displays": planned}
    page.locator("#check-group-boot").click()
    confirm = page.locator("#confirm-group-boot")
    confirm.wait_for()
    preview, = group.bodies(endpoint)
    displays = preview["displays"]
    assert preview == {"displays": displays, "dry_run": True}
    assert {d["connector"]: d["edid_hex"] for d in displays} == expected
    assert len({d["review_token"] for d in displays}) == 2
    assert page.locator("#trial-timeout").is_hidden()
    for row in planned:
        card = page.locator("#modal-body .trial-card").filter(has_text=row["connector"])
        assert all(path in card.inner_text() for path in row["paths"])
        assert card.locator(".diff-byte-pane").count() == 1

    if outcome == "cancel":
        page.keyboard.press("Escape")
        page.locator("#modal-root").wait_for(state="hidden")
        page.locator("#drafts-btn:enabled").wait_for(state="attached")
        assert group.bodies(endpoint) == [preview]
        assert not group.status
    else:
        group.delay.add(endpoint)
        with page.expect_request("**/api/persist-group"):
            confirm.click()
        page.locator("#modal-root").wait_for(state="hidden")
        path, route, submitted = group.held.pop(0)
        assert path == endpoint
        assert submitted == {"displays": displays, "confirm": True, "review_sha256": digest}
        installed = []
        for index, row in enumerate(planned, 1):
            name = row["connector"]
            identifier = f"{index:032x}"
            record = _pending_owner(identifier, live.device.original, expected[name])
            group.status[name] = record
            installed.append(dict(row, success=True, installation_id=identifier, backup_path=record["backup_path"]))
        if outcome == "broken-recovery":
            # The owner and installed bytes still match, even though recovery is no longer safe.
            group.status[DP].update(
                activation="incomplete", issues=["Original EDID backup changed"], backup_verified=False,
            )

        # Both installations exist before the transport failure.
        if outcome in ("lost", "incomplete"):
            if outcome == "lost":
                route.abort()
            else:
                route.fulfill(status=200, json={"displays": installed[:1]})
            page.locator("#warning-text", has_text="Installations").wait_for(state="attached")
        else:
            route.fulfill(status=200, json={"displays": installed})
            page.locator("#modal-root[open] #modal-body", has_text=installed[0]["installation_id"]).wait_for()
            text = page.locator("#modal-body").inner_text()
            for row in installed:
                assert row["installation_id"] in text
                assert row["backup_path"] in text
            unsafe = int(outcome == "broken-recovery")
            assert text.count("Next-boot trial pending.") == len(installed) - unsafe
            assert text.count("Refresh Installations to verify this record before restarting.") == unsafe
            page.keyboard.press("Escape")
            page.locator("#modal-root").wait_for(state="hidden")

        page.locator("#status-manage-btn", has_text="2 pending").click()
        for row in installed:
            page.locator("#guided-recovery-select:enabled").select_option(row["connector"])
            page.locator("#guided-recovery-details details.guided-tech-details > summary").click()
            details = page.locator("#guided-recovery-details").inner_text()
            assert row["installation_id"] in details and row["backup_path"] in details
            assert page.locator("#guided-confirm-btn").is_disabled()
            assert page.locator("#guided-revert-btn").is_enabled()
        assert group.bodies(endpoint) == [preview, submitted]

    assert not live.device.commands
    assert not any(group.bodies(path) for path in (
        "/api/write", "/api/write-group", "/api/trial", "/api/persist", "/api/confirm",
    ))


@pytest.mark.parametrize("case", ["mixed", "both", "cancel", "drift", "wrong-plan", "pending"])
def test_group_boot_checks_each_previous_installation(group, live, case):
    page = group.page
    endpoint = "/api/persist-group"
    expected = _review(group)
    previous = {DP: "ab" * 16}
    if case == "both":
        previous[HDMI] = "cd" * 16
    for name, identifier in previous.items():
        group.status[name] = _owner(identifier, live.device.original)
    group.status[DP]["pending_confirmation"] = case == "pending"
    files = [{"connector": name, "paths": [f"/simulated/{name}.service"]} for name in expected]
    plan = [dict(row) for row in files]
    for row in plan:
        if row["connector"] in previous:
            row["previous_installation_id"] = previous[row["connector"]]
    if case == "wrong-plan":
        plan[0]["previous_installation_id"] = "ef" * 16
    digest = "fd" * 32

    def reply(body):
        if body.get("dry_run"):
            return {"review_sha256": digest, "displays": plan}
        results = []
        for i, row in enumerate(files, 1):
            name = row["connector"]
            record = _pending_owner(f"{i:032x}", live.device.original, expected[name])
            group.status[name] = record
            results.append({**row, "success": True, "installation_id": record["installation_id"],
                            "backup_path": record["backup_path"]})
        return {"displays": results}

    group.replies[endpoint] = reply
    page.locator("#check-group-boot").click()
    confirm = page.locator("#confirm-group-boot")
    if case in ("pending", "wrong-plan"):
        reason = f"no pending trial. Check {DP}." if case == "pending" else "installations changed"
        page.locator("#warning-text", has_text=reason).wait_for(state="attached")
        assert confirm.count() == 0
        assert len(group.bodies(endpoint)) == int(case == "wrong-plan")
        assert all(body.get("dry_run") for body in group.bodies(endpoint))
        return

    confirm.wait_for()
    preview, = group.bodies(endpoint)
    packet = {"previous_ids": previous, "displays": preview["displays"]}
    assert preview == {**packet, "dry_run": True}
    assert {item["connector"]: item["edid_hex"] for item in preview["displays"]} == expected
    assert "restore the previous configuration" in page.locator("#modal-body").inner_text()
    for name in expected:
        card = page.locator("#modal-body .trial-card").filter(has_text=name)
        if name in previous:
            box = _approval_box(card, "Replace", name, previous[name])
            assert not box.is_checked() and confirm.is_disabled()
            box.check()
        else:
            assert "New systemd installation" in card.inner_text()
            assert card.get_by_role("checkbox").count() == 0
    assert confirm.is_enabled()
    first = _approval_box(page.locator("#modal-body .trial-card").filter(has_text=DP), "Replace", DP, previous[DP])
    first.uncheck()
    assert confirm.is_disabled()
    first.check()
    if case == "cancel":
        page.keyboard.press("Escape")
    else:
        if case == "drift":
            group.status[DP]["installation_id"] = "11" * 16
        confirm.click()
    if case == "drift":
        page.locator("#warning-text", has_text="installations changed").wait_for(state="attached")
    if case in ("drift", "cancel"):
        page.locator("#drafts-btn:enabled").wait_for(state="attached")
        assert group.bodies(endpoint) == [preview]
    else:
        page.locator("#modal-title", has_text="Systemd installation results").wait_for()
        assert group.bodies(endpoint) == [preview, {**packet, "review_sha256": digest, "confirm": True}]
        assert all(group.status[name]["installation_id"] in page.locator("#modal-body").inner_text()
                   for name in expected)
        page.keyboard.press("Escape")
    assert not group.bodies("/api/write-group") and not live.device.commands


def test_group_saved_original_only_permits_matching_boot_replacement(group, live, monkeypatch):
    from edid_wizard.modifier.hdmi import set_vrr_range
    from edid_wizard.parser import parse_edid
    from edid_wizard.validation import validate_candidate

    # A confirmed override hides the original upper refresh limit.
    original = live.device.original
    reduced = set_vrr_range(parse_edid(original), 40, 100).raw
    live.active.write_bytes(reduced)
    identifier = "ca" * 16
    group.status[DP] = _owner(identifier, reduced)

    def review(connector, active, candidate):
        assert connector == DP and active == reduced
        validate_candidate(original, candidate)
        return identifier

    monkeypatch.setattr("edid_wizard.web.app.validate_delivery", review)
    page = group.page
    page.evaluate("""async name => {
        const w = EDIDWIZ.workspace;
        await w.loadConnector(name);
        await w.commit(await w.prepare([{type:"set_vrr_range",extension:2,params:{min_hz:48,max_hz:120}}]));
    }""", DP)
    _source(page, HDMI, 2.4)
    rows = _open(page)
    for name in (DP, HDMI):
        rows.filter(has_text=name).get_by_role("checkbox").check()
    page.locator("#drafts-review").click()
    page.locator("#check-group-boot").wait_for()
    assert page.locator("#start-group-trial").is_disabled() and page.locator("#trial-timeout").is_hidden()
    # Changing the owner invalidates the special authorization before preview.
    group.status[DP]["installation_id"] = "cb" * 16
    page.locator("#check-group-boot").click()
    page.locator("#warning-text", has_text="active installation on " + DP).wait_for(state="attached")
    assert not group.bodies("/api/persist-group") and not group.bodies("/api/write-group")
    assert not live.device.commands


def _choose_mixed_draft(group):
    page = group.page
    expected = _source(page, DP, 2.3)
    draft = _open(page).filter(has_text=DP)
    combine = page.locator("#drafts-combine")
    assert combine.is_disabled()
    draft.get_by_role("checkbox").check()
    assert page.locator("#drafts-review").is_disabled()
    combine.click()
    page.locator("#review-mixed-boot").wait_for()
    return expected


def _approval_box(card, verb, connector, installation_id):
    found = card.locator("dt:text-is('Installation ID') + dd code.workspace-digest").text_content().strip()
    assert found == installation_id
    return card.get_by_role("checkbox", name=re.compile(rf"^{verb}.*{re.escape(connector)}"))


def _approve_mixed_review(page, unplugged, removed_id, old_id):
    confirm = page.locator("#confirm-group-boot")
    cards = page.locator("#modal-body .trial-card")
    assert cards.count() == 2 and confirm.is_disabled()
    assert page.locator("#trial-timeout, #start-group-trial").count() == 0
    assert cards.filter(has_text=DP).locator(".diff-byte-pane").count() == 1
    removed = cards.filter(has_text=unplugged)
    assert "pending trial" in removed.inner_text().lower()
    assert "backup" in page.locator("#modal-body").inner_text().lower()
    assert removed.locator(".diff-byte-pane").count() == 0
    approval = _approval_box(removed, "Remove", unplugged, removed_id)
    assert not approval.is_checked()
    approval.check()
    if old_id:
        assert confirm.is_disabled()
        _approval_box(cards.filter(has_text=DP), "Replace", DP, old_id).check()
    assert confirm.is_enabled()
    approval.uncheck()
    assert confirm.is_disabled()
    approval.check()


@pytest.mark.parametrize("case", [
    "new", "replace", "cancel", "owner", "pending", "wrong-preview", "incomplete", "backup-drift", "interrupted",
])
def test_mixed_boot_binds_unplugged_removal_to_the_reviewed_draft(group, live, case):
    page, original = group.page, live.device.original
    endpoint = "/api/persist-group"
    unplugged = "card3-DP-4"
    assert unplugged not in group.devices
    old_id, removed_id, new_id = "a1" * 16, "b2" * 16, "c3" * 16
    group.status[unplugged] = dict(
        _owner(removed_id, original), pending_confirmation=True, effective_hex=None, apply_verified=False,
    )
    group.status[HDMI] = dict(_owner("d4" * 16, original), installed_method="firmware")
    if case != "new":
        group.status[DP] = _owner(old_id, original)
    expected = _choose_mixed_draft(group)
    choices = page.locator("#modal-body .workspace-removal")
    review = page.locator("#review-mixed-boot")
    assert review.is_disabled() and choices.count() == 1
    option = choices.get_by_role("checkbox")
    assert option.input_value() == unplugged and removed_id in choices.inner_text()
    assert not option.is_checked() and not group.bodies(endpoint)
    option.check()
    assert review.is_enabled()

    digest = "af" * 32
    removals = [{"connector": unplugged, "installation_id": removed_id}]
    files = {"connector": DP, "paths": [f"/simulated/{DP}.service"]}
    plan = dict(files)
    if case != "new":
        plan["previous_installation_id"] = old_id
    echo = [dict(removals[0], installation_id="ee" * 16)] if case == "wrong-preview" else removals
    group.replies[endpoint] = lambda body: {"displays": [plan], "removals": echo, "review_sha256": digest}
    review.click()
    confirm = page.locator("#confirm-group-boot")
    stale = page.locator("#warning-text", has_text="The selected installations changed")
    if case == "wrong-preview":
        stale.wait_for(state="attached")
        assert confirm.count() == 0
    else:
        confirm.wait_for()
    preview, = group.bodies(endpoint)
    display, = preview["displays"]
    packet = {"displays": [display], "removals": removals}
    if case != "new":
        packet["previous_ids"] = {DP: old_id}
    assert preview == {**packet, "dry_run": True}
    assert display["connector"] == DP and display["edid_hex"] == expected and display["review_token"]
    assert len(group.bodies("/api/read/" + DP)) == 2
    calls = [preview]
    if case != "wrong-preview":
        _approve_mixed_review(page, unplugged, removed_id, None if case == "new" else old_id)
        if case == "cancel":
            page.keyboard.press("Escape")
        elif case in ("owner", "pending"):
            if case == "owner":
                group.status[unplugged]["installation_id"] = "ef" * 16
            else:
                group.status[unplugged]["pending_confirmation"] = False
            confirm.click()
            stale.wait_for(state="attached")
        else:
            def install(body):
                del group.status[unplugged]
                record = _pending_owner(new_id, original, expected)
                group.status[DP] = record
                result = dict(files, success=True, installation_id=new_id, backup_path=record["backup_path"])
                if case == "backup-drift":
                    record["backup_path"] += ".moved"
                if case == "interrupted":
                    record.update(transaction_pending=True, activation="incomplete", issues=["Operation interrupted"])
                return {"displays": [result], **({} if case == "incomplete" else {"removals": removals})}

            group.replies[endpoint] = install
            calls.append({**packet, "confirm": True, "review_sha256": digest})
            confirm.click()
            if case == "incomplete":
                stale.wait_for(state="attached")
                assert "Check every connector in Installations" in stale.inner_text()
            else:
                page.locator("#modal-title", has_text="Systemd installation results").wait_for()
                result = page.locator("#modal-body").inner_text()
                values = (DP, new_id, "/simulated/" + new_id, unplugged, removed_id)
                assert all(value in result for value in values)
                assert "Startup override removed. The active display is unchanged." in result
                unsafe = case in ("backup-drift", "interrupted")
                assert ("Refresh Installations to verify this record before restarting." in result) == unsafe
                assert ("Next-boot trial pending." in result) != unsafe
                page.keyboard.press("Escape")
    page.locator("#drafts-btn:enabled").wait_for(state="attached")
    assert group.bodies(endpoint) == calls
    assert not group.bodies("/api/read/" + unplugged) and not live.device.commands
    assert not any(group.bodies(path) for path in (
        "/api/write", "/api/write-group", "/api/trial", "/api/confirm", "/api/persist",
        "/api/unpersist", "/api/unpersist-group",
    ))


def test_mixed_boot_limit_counts_drafts_and_removals_together(group, live):
    for number in range(1, 17):
        group.status[f"card3-DP-{number}"] = dict(
            _owner(f"{number:032x}", live.device.original), effective_hex=None, apply_verified=False,
        )
    _choose_mixed_draft(group)
    choices = group.page.locator("#modal-body .workspace-removal input[type=checkbox]")
    review = group.page.locator("#review-mixed-boot")
    assert choices.count() == 16
    for index in range(15):
        choices.nth(index).check()
    assert review.is_enabled()
    choices.last.check()
    assert review.is_disabled()
    choices.first.uncheck()
    assert review.is_enabled()
    group.page.keyboard.press("Escape")
    group.page.locator("#drafts-btn:enabled").wait_for(state="attached")
    assert not group.bodies("/api/persist-group") and not live.device.commands
