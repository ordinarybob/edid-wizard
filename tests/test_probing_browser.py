"""Browser E2E tests for probing diagnostics, wizards, trials, test patterns, and probe log."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from edid_wizard import _signal
from edid_wizard._signal_contract import SignalReading
from edid_wizard.layout import checksum_block, encode_cta
from edid_wizard.modifier import program_timing
from edid_wizard.parser import parse_edid
from tests.browser_workspace import ALT, browser, display_page, open_header_menu_item  # noqa: F401
from tests.persist_lab import DISPLAY, PORT
from tests.test_cru_interchange_parity import _NAME, _SERIAL, _edid
from tests.test_displayid_records import _record, _section
from tests.test_video_references import _cta

pytestmark = pytest.mark.e2e

_RANGE2 = bytes.fromhex("ff0000 ffff0f 30 42 81")
_IF2 = bytes.fromhex("07 06 03 06 04 e0 54 00 02 68 69")
_RANGE_DESC_144 = bytes([
    0x00, 0x00, 0x00, 0xFD, 0x00,
    24, 144, 15, 255, 120,
    0x01, 0x0A, 0x20, 0x20, 0x20, 0x20, 0x20, 0x20,
])


def _track_console_errors(page) -> list[str]:
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    return errors


def _assert_clean(model, console_errors: list[str]) -> None:
    assert model.errors == []
    assert console_errors == []


def _patch_display_signal(monkeypatch: pytest.MonkeyPatch, reader: Callable[..., SignalReading]) -> None:
    from edid_wizard.web import _persistence, _trials
    from edid_wizard.web import app as web

    monkeypatch.setattr(_signal, "read_live_signal", reader)
    for module in (web, _persistence, _trials):
        if hasattr(module, "read_live_signal"):
            monkeypatch.setattr(module, "read_live_signal", reader)


def _close_inline(page) -> None:
    page.locator("#guided-inline-close").click()
    discard = page.locator("#modal-root[open]").get_by_role("button", name="Discard", exact=True)
    panel = page.locator("#guided-inline-panel")
    page.wait_for_function(
        """() => {
            const p = document.getElementById("guided-inline-panel");
            const m = document.getElementById("modal-root");
            return (p && p.hidden) || (m && m.open);
        }"""
    )
    if discard.count() and discard.is_visible():
        discard.click()
    panel.wait_for(state="hidden")


def _open_quick_card(page, wizard_id: str) -> None:
    card = page.locator(f'#guided-home [data-wizard-id="{wizard_id}"]')
    card.wait_for(state="visible")
    card.click()
    page.locator("#guided-inline-panel").wait_for(state="visible")
    assert page.locator("#guided-inline-error").is_hidden()


def _wait_modify_response(page, action, match=None) -> tuple[dict[str, Any], dict[str, Any]]:
    def _is_target(resp) -> bool:
        if "/api/modify" not in resp.url:
            return False
        if match is None:
            return True
        payload = resp.request.post_data_json
        return bool(isinstance(payload, dict) and match(payload.get("modifications", [])))

    with page.expect_response(_is_target) as resp_info:
        action()
    resp = resp_info.value
    assert resp.status == 200
    return resp.request.post_data_json, resp.json()


def _edid_8bpc_roomy_cta() -> bytes:
    raw = bytearray(_edid(_cta("41 10"), rev=4))
    # Byte 20 = 0xA0 marks a digital input at 8 bpc (bits 6:4 = 010) on EDID 1.4.
    raw[20] = 0xA0
    return checksum_block(bytes(raw[:128])) + bytes(raw[128:])


def _edid_hdr10plus_roomy() -> bytes:
    # VIC 16 + static HDR (PQ + SDR + SM1, no lum bytes) + BT.2020 colorimetry + valid HDR10+ VSDB.
    return _edid(_cta("41 10 e3 06 05 01 e3 05 c0 00 e5 01 8b 84 90 01"), rev=4)


def _edid_dv_before_hdr() -> bytes:
    # VIC 16 + Dolby Vision VSDB strictly preceding Static HDR (PQ + SDR + SM1).
    return _edid(_cta("41 10 eb 01 46 d0 00 40 00 00 00 00 00 00 e3 06 05 01"), rev=4)


def _edid_displayid_v2() -> bytes:
    return _edid(_section(_record(0x25, _RANGE2, 1), _record(0x26, _IF2), version=0x20), rev=4)


def _edid_audio_shortfall() -> bytes:
    # HDMI 2.1 FRL5 + 192 kHz 8ch LPCM + Speaker Allocation + 3840x2160@100 CVT-RB2 (80 px HBlank < 96 tri-byte min).
    vdb = encode_cta(2, bytes([16, 97]))
    hdmi_vsdb = encode_cta(3, bytes([0x03, 0x0C, 0x00, 0x10, 0x00, 0x00, 68]))
    hf_vsdb = encode_cta(3, bytes([0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x50]))
    lpcm_192k = encode_cta(1, bytes([0x0F, 0x7F, 0x07]))
    sadb = encode_cta(4, bytes([0x4F, 0x00, 0x00]))
    cta_body = vdb + hdmi_vsdb + hf_vsdb + lpcm_192k + sadb
    cta_block = checksum_block((bytes([2, 3, 4 + len(cta_body), 0xF0]) + cta_body).ljust(128, b"\x00"))
    base = parse_edid(_edid(cta_block, descriptors=_NAME + _SERIAL + _RANGE_DESC_144, rev=4))
    return program_timing(base, 3840, 2160, 100, method="cvt-rb2", target="auto").raw


def _edid_inverted_vrr() -> bytes:
    # HDMI 2.1 HF-VSDB with inverted VRR bounds (vrr_min=48 > vrr_max=40) and 1080p120 VIC 63.
    vdb = encode_cta(2, bytes([16, 63]))
    hdmi_vsdb = encode_cta(3, bytes([0x03, 0x0C, 0x00, 0x10, 0x00, 0x00, 68]))
    hf_inverted = encode_cta(3, bytes([0xD8, 0x5D, 0xC4, 1, 120, 0x80, 0x50, 0x00, 48, 40]))
    cta_body = vdb + hdmi_vsdb + hf_inverted
    cta_block = checksum_block((bytes([2, 3, 4 + len(cta_body), 0x00]) + cta_body).ljust(128, b"\x00"))
    return _edid(cta_block, rev=4)


def _with_distinct_serial(raw: bytes, numeric: int = 0x5A6B7C8D, ascii_serial: str = "SN90421PRIV") -> bytes:
    base = bytearray(raw[:128])
    base[12:16] = numeric.to_bytes(4, "little")
    text_payload = (ascii_serial + "\n").encode("ascii").ljust(13, b" ")
    for offset in (54, 72, 90, 108):
        if base[offset : offset + 4] in (b"\x00\x00\x00\xff", b"\x00\x00\x00\x10"):
            base[offset : offset + 18] = b"\x00\x00\x00\xff\x00" + text_payload
            break
    return checksum_block(bytes(base)) + raw[128:]


def _set_device_edid(model, connector: str, raw: bytes) -> None:
    model.devices[connector] = raw
    model.status[connector] = {"effective_hex": raw.hex()}
    model.page.evaluate("conn => EDIDWIZ.workspace.clearIdentity(conn)", connector)


def _read_device(model, connector: str, raw: bytes) -> None:
    _set_device_edid(model, connector, raw)
    with model.page.expect_response(f"**/api/read/{connector}") as resp_info:
        model.read(connector)
    assert resp_info.value.status == 200
    model.page.wait_for_function(
        "hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex",
        arg=raw.hex(),
    )


def _upload_edid(model, raw: bytes) -> None:
    with model.page.expect_response("**/api/parse") as resp_info:
        model.upload(raw)
    assert resp_info.value.status == 200
    model.page.wait_for_function(
        "hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex",
        arg=raw.hex(),
    )


def _install_trial_mock(
    model,
    *,
    signal_after: dict[str, Any] | None = None,
    refreshed_signal: dict[str, Any] | None = None,
    mode_switch: dict[str, Any] | Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    revert_mode_switch: (
        dict[str, Any] | Callable[[dict[str, Any], dict[str, Any]], dict[str, Any] | None] | None
    ) = None,
    update_device_on_keep: bool = False,
):
    state_box: dict[str, Any] = {"counter": 0, "edid_by_trial": {}, "orig_sha_by_trial": {}}
    default_after = signal_after or {
        "connector": PORT,
        "connected": True,
        "enabled": True,
        "width": 3840,
        "height": 2160,
        "refresh_hz": 120.0,
        "bpc": 10,
        "pixel_format": "RGB",
        "link_rate": "FRL5 (40 Gbit/s)",
        "link_status": "Good",
        "dsc_active": False,
        "summary": "3840×2160 @ 120.00 Hz · 10-bit RGB · FRL5",
    }
    after_refresh = refreshed_signal or {
        **default_after,
        "dsc_active": True,
        "summary": "3840×2160 @ 120.00 Hz · 10-bit RGB · FRL5 · DSC on",
    }
    signal_before = {
        "connector": PORT,
        "connected": True,
        "enabled": True,
        "width": 3840,
        "height": 2160,
        "refresh_hz": 60.0,
        "bpc": 8,
        "pixel_format": "RGB",
        "link_rate": "FRL5 (40 Gbit/s)",
        "link_status": "Good",
        "dsc_active": False,
        "summary": "3840×2160 @ 60.00 Hz · 8-bit RGB · FRL5",
    }

    def handle_write(body):
        state_box["counter"] += 1
        trial_id = f"probe-trial-{state_box['counter']}"
        state_box["edid_by_trial"][trial_id] = bytes.fromhex(body["edid_hex"])
        if body.get("original_hex"):
            state_box["orig_sha_by_trial"][trial_id] = hashlib.sha256(
                bytes.fromhex(body["original_hex"])
            ).hexdigest()
        trial: dict[str, Any] = {
            "trial_id": trial_id,
            "connector": body["connector"],
            "state": "pending",
            "apply_verified": True,
            "activation": "active",
            "pending_confirmation": True,
            "backup_path": "/simulated/backup.bin",
            "timeout_seconds": body["timeout_seconds"],
            "seconds_remaining": body["timeout_seconds"],
            "sha256": hashlib.sha256(bytes.fromhex(body["edid_hex"])).hexdigest(),
            "signal_before": dict(signal_before),
            "signal_after": dict(default_after),
            "signal_diff": {"changes": [], "downgrades": []},
        }
        ms = mode_switch(body) if callable(mode_switch) else mode_switch
        if ms is not None:
            trial["mode_switch"] = dict(ms)
        model.trials.insert(0, trial)
        return dict(trial)

    def handle_trial(body):
        trial = next(t for t in model.trials if t["trial_id"] == body["trial_id"])
        decision = body["decision"]
        if decision == "refresh_signal":
            trial["signal_after"] = dict(after_refresh)
            return dict(trial)
        if decision in ("keep", "undo"):
            next_state = "kept" if decision == "keep" else "reverted"
            trial.update(
                state=next_state,
                apply_verified=next_state == "kept",
                pending_confirmation=False,
                seconds_remaining=0,
            )
            if next_state == "reverted":
                orig_sha = state_box["orig_sha_by_trial"].get(trial["trial_id"])
                if orig_sha:
                    trial["restored_edid_sha256"] = orig_sha
                rev_ms = revert_mode_switch(trial, body) if callable(revert_mode_switch) else revert_mode_switch
                if rev_ms is not None:
                    base_ms = dict(trial.get("mode_switch") or {})
                    base_ms.update(rev_ms)
                    trial["mode_switch"] = base_ms
            elif update_device_on_keep:
                kept_bytes = state_box["edid_by_trial"].get(trial["trial_id"])
                if kept_bytes is not None:
                    model.devices[trial["connector"]] = kept_bytes
            return dict(trial)
        return dict(trial)

    model.replies["/api/write"] = handle_write
    model.replies["/api/trial"] = handle_trial


def _apply_hlg_edit(model) -> str:
    page = model.page
    model.read()
    _open_quick_card(page, "fix-hdr")
    _, resp = _wait_modify_response(page, lambda: page.locator("#wiz-hdr-eotf_hlg").uncheck())
    assert resp["review"]["can_draft"] is True
    assert resp["review"]["can_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    page.locator("#guided-inline-apply").click()
    page.locator("#guided-inline-panel").wait_for(state="hidden")
    page.locator("#guided-trial-btn:enabled").wait_for()
    return page.evaluate("() => EDIDWIZ.workspace.snapshot().data.edid_hex")


def test_diagnose_modal_payload_summary_pruned_table_and_unpaired_alert(display_page, monkeypatch):  # noqa: F811
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    def _frl3_signal(name, **kwargs):
        return SignalReading(
            connector=name,
            connected=True,
            enabled=True,
            dpms="On",
            width=3840,
            height=2160,
            refresh_hz=120.0,
            bpc=10,
            pixel_format="RGB",
            link_rate="FRL3",
            link_status="Good",
            dsc_active=False,
            kernel_modes=("1920x1080",),
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
            summary="3840×2160 @ 120.00 Hz · 10-bit RGB · FRL3",
        )

    _patch_display_signal(monkeypatch, _frl3_signal)

    assert page.locator("#guided-diagnose-btn").is_disabled()
    model.read()
    assert page.locator("#guided-diagnose-btn").is_enabled()

    with page.expect_response("**/api/diagnose") as init_resp_info:
        page.locator("#guided-diagnose-btn").click()
    assert init_resp_info.value.status == 200
    dialog = page.locator("#diagnose-dialog[open]")
    dialog.wait_for()
    assert dialog.locator("#diagnose-title").inner_text() == "Diagnose limits"
    assert dialog.locator("#diagnose-run-btn").get_attribute("type") == "submit"
    assert dialog.locator(".diagnose-results").get_attribute("aria-live") is None
    assert dialog.locator(".diagnose-status").get_attribute("role") == "status"

    initial_payload = model.bodies("/api/diagnose")[-1]
    assert initial_payload["connector"] == PORT
    assert initial_payload["edid_hex"] == DISPLAY.hex()
    assert initial_payload["target_bpc"] == 8

    # Submit via Enter key from #diagnose-hz (C1.24).
    page.locator("#diagnose-width").fill("3840")
    page.locator("#diagnose-height").fill("2160")
    page.locator("#diagnose-hz").fill("165")
    page.locator("#diagnose-bpc").select_option("10")
    with page.expect_response("**/api/diagnose") as target_resp_info:
        page.locator("#diagnose-hz").press("Enter")
    assert target_resp_info.value.status == 200

    target_payload = model.bodies("/api/diagnose")[-1]
    assert target_payload == {
        "edid_hex": DISPLAY.hex(),
        "connector": PORT,
        "target_width": 3840,
        "target_height": 2160,
        "target_hz": 165,
        "target_bpc": 10,
    }

    assert dialog.locator(".diagnose-finding").count() >= 2
    assert dialog.locator(".diagnose-rec-item").count() >= 1
    assert "Experimental" in dialog.locator(".diagnose-rec-list").inner_text()

    link_text = dialog.locator(".diagnose-link-summary").inner_text()
    assert "FRL5 (40 Gbit/s)" in link_text
    assert "192 kHz audio" in link_text

    pruned = dialog.locator("details.diagnose-pruned")
    pruned.locator("summary").click()
    rows = pruned.locator(".diagnose-pruned-table tbody tr")
    assert rows.count() >= 1
    assert "3840×2160" in pruned.locator(".diagnose-pruned-table tbody").inner_text()

    # Client-side bounds and unpaired validation show alerts locally without posting /api/diagnose (C1.24).
    before_count = len(model.bodies("/api/diagnose"))
    page.locator("#diagnose-hz").fill("0.5")
    page.locator("#diagnose-run-btn").click()
    alert = dialog.locator(".diagnose-alert")
    alert.wait_for(state="visible")
    assert "1 through 1000 Hz" in alert.inner_text()
    assert len(model.bodies("/api/diagnose")) == before_count

    page.locator("#diagnose-hz").fill("2000")
    page.locator("#diagnose-run-btn").click()
    assert "1 through 1000 Hz" in alert.inner_text()
    assert len(model.bodies("/api/diagnose")) == before_count

    page.locator("#diagnose-hz").fill("120")
    page.locator("#diagnose-width").fill("20000")
    page.locator("#diagnose-run-btn").click()
    assert "1 through 16384" in alert.inner_text()
    assert len(model.bodies("/api/diagnose")) == before_count

    page.locator("#diagnose-width").fill("3840")
    page.locator("#diagnose-hz").fill("")
    page.locator("#diagnose-run-btn").click()
    alert.wait_for(state="visible")
    assert "together" in alert.inner_text()
    assert len(model.bodies("/api/diagnose")) == before_count

    # HTTP error from /api/diagnose surfaces alert cleanly, clears results, and re-enables Analyze.
    assert console_errors == []
    model.failures["/api/diagnose"] = (500, {"error": "Simulated diagnostic backend failure"})
    page.locator("#diagnose-hz").fill("165")
    with page.expect_response("**/api/diagnose") as err_resp_info:
        page.locator("#diagnose-run-btn").click()
    assert err_resp_info.value.status == 500
    alert.wait_for(state="visible")
    assert "Simulated diagnostic backend failure" in alert.inner_text()
    assert dialog.locator(".diagnose-results").inner_text() == ""
    assert dialog.locator("#diagnose-run-btn").is_enabled()
    model.failures.pop("/api/diagnose")
    console_errors[:] = [
        err for err in console_errors if "Failed to load resource" not in err and "500" not in err
    ]

    dialog.get_by_role("button", name="Close", exact=True).click()
    page.locator("#diagnose-dialog").wait_for(state="hidden")

    # Open diagnose again via #signal-diagnose-btn from the expanded status bar.
    page.locator("#signal-strip").wait_for(state="visible")
    page.locator("#signal-details-toggle").click()
    assert page.locator("#signal-details-toggle").get_attribute("aria-expanded") == "true"
    with page.expect_response("**/api/diagnose") as strip_resp_info:
        page.locator("#signal-diagnose-btn").click()
    assert strip_resp_info.value.status == 200
    page.locator("#diagnose-dialog[open]").wait_for()
    page.locator("#diagnose-dialog .modal-close").click()
    page.locator("#diagnose-dialog").wait_for(state="hidden")

    # Expert mode on an offline file opens Diagnose limits via More -> #more-diagnose-btn (C1.27 / C2.15).
    model.upload(DISPLAY)
    page.locator("#mode-toggle-expert").click()
    page.wait_for_function('() => document.body.classList.contains("expert-mode")')
    assert page.locator("#signal-strip").is_hidden()
    with page.expect_response("**/api/diagnose") as expert_resp_info:
        open_header_menu_item(page, "#more-diagnose-btn")
    assert expert_resp_info.value.status == 200
    dialog.wait_for()
    offline_payload = model.bodies("/api/diagnose")[-1]
    assert offline_payload["edid_hex"] == DISPLAY.hex()
    assert "connector" not in offline_payload
    assert dialog.locator(".diagnose-status").inner_text().strip() != ""
    page.locator("#diagnose-width").fill("3840")
    page.locator("#diagnose-height").fill("2160")
    page.locator("#diagnose-hz").fill("165")
    with page.expect_response("**/api/diagnose") as expert_target_info:
        page.locator("#diagnose-run-btn").click()
    assert expert_target_info.value.status == 200
    assert dialog.locator(".diagnose-rec-btn").first.inner_text() == "Open guided task"
    dialog.get_by_role("button", name="Close", exact=True).click()
    page.locator("#diagnose-dialog").wait_for(state="hidden")

    _assert_clean(model, console_errors)


def test_diagnose_recommendation_jumps_with_prefill(display_page, monkeypatch):  # noqa: F811
    """Unstubbed Flask /api/diagnose -> .diagnose-rec-btn -> automatic /api/modify preview (C3.3, C3.11, C3.15)."""
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    # 1. widen-blanking: audio_blanking_shortfall -> blanking-power with cvt-rb & auto-preview (C3.11, C3.3).
    audio_shortfall_raw = _edid_audio_shortfall()
    _read_device(model, PORT, audio_shortfall_raw)
    with page.expect_response("**/api/diagnose") as resp_info:
        page.locator("#guided-diagnose-btn").click()
    assert resp_info.value.status == 200
    dialog = page.locator("#diagnose-dialog[open]")
    dialog.wait_for()
    widen_item = dialog.locator(".diagnose-rec-item", has_text="Switch target timing to CVT-RB v1")
    widen_item.wait_for(state="visible")

    widen_req, widen_resp = _wait_modify_response(
        page,
        lambda: widen_item.locator(".diagnose-rec-btn").click(),
        match=lambda mods: bool(mods and mods[0]["type"] == "program_timing"),
    )
    page.locator("#diagnose-dialog").wait_for(state="hidden")
    page.locator("#guided-inline-panel").wait_for(state="visible")
    assert page.locator("#wiz-blank-method").input_value() == "cvt-rb"
    assert page.locator("#wiz-blank-vtotal").is_hidden()
    assert widen_req["modifications"][0]["params"]["method"] == "cvt-rb"
    assert widen_req["modifications"][0]["params"]["width"] == 3840
    assert widen_req["modifications"][0]["params"]["height"] == 2160
    assert abs(widen_req["modifications"][0]["params"]["refresh_hz"] - 100.0) < 0.2
    assert widen_resp["review"]["can_draft"] is True
    assert widen_resp["review"]["valid_export"] is True
    assert widen_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    assert "HBlank: 160 px" in page.locator("#guided-inline-live").inner_text()
    _close_inline(page)

    # 2. fix-vrr-order: inverted HDMI VRR -> fix-vrr-range in expand mode with ordered bounds (B1.19, C3.15).
    inverted_vrr_raw = _edid_inverted_vrr()
    _read_device(model, PORT, inverted_vrr_raw)
    with page.expect_response("**/api/diagnose") as resp_info:
        page.locator("#guided-diagnose-btn").click()
    assert resp_info.value.status == 200
    dialog.wait_for()
    vrr_item = dialog.locator(".diagnose-rec-item", has_text="Repair inverted VRR range")
    vrr_item.wait_for(state="visible")

    vrr_req, vrr_resp = _wait_modify_response(
        page,
        lambda: vrr_item.locator(".diagnose-rec-btn").click(),
        match=lambda mods: any(m["type"] == "set_hdmi_forum_features" for m in mods),
    )
    page.locator("#diagnose-dialog").wait_for(state="hidden")
    page.locator("#guided-inline-panel").wait_for(state="visible")
    assert page.locator("#wiz-vrr-action").input_value() == "expand"
    assert page.locator("#wiz-vrr-target-hdmi").is_checked()
    min_val = int(page.locator("#wiz-vrr-expand-min").input_value())
    max_val = int(page.locator("#wiz-vrr-expand-max").input_value())
    assert 1 <= min_val < max_val <= 1023
    hf_op = next(m for m in vrr_req["modifications"] if m["type"] == "set_hdmi_forum_features")
    assert hf_op["params"]["vrr_min_hz"] == min_val
    assert hf_op["params"]["vrr_max_hz"] == max_val
    assert vrr_resp["review"]["can_draft"] is True
    assert vrr_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    _close_inline(page)

    # 3. dp-range: DisplayPort connector with DisplayID 2.0 timing range exceeded -> displayport-link auto-preview.
    def _dp_signal(name, **kwargs):
        return SignalReading(
            connector=name,
            connected=True,
            enabled=True,
            dpms="On",
            width=1920,
            height=1080,
            refresh_hz=60.0,
            bpc=8,
            pixel_format="RGB",
            dp_lanes=4,
            dp_rate="HBR3",
            dp_fec_capable=True,
            dp_dsc_capable=True,
            dp_mst=False,
            link_status="Good",
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
            summary="1920×1080 @ 60.00 Hz · 8-bit RGB · 4× HBR3",
        )

    _patch_display_signal(monkeypatch, _dp_signal)
    dp_raw = _edid_displayid_v2()
    _read_device(model, ALT, dp_raw)
    with page.expect_response("**/api/diagnose") as resp_info:
        page.locator("#guided-diagnose-btn").click()
    assert resp_info.value.status == 200
    dialog.wait_for()
    dp_link_text = dialog.locator(".diagnose-link-summary").inner_text()
    assert "4" in dp_link_text and "HBR3" in dp_link_text

    page.locator("#diagnose-width").fill("2560")
    page.locator("#diagnose-height").fill("1440")
    page.locator("#diagnose-hz").fill("360")
    with page.expect_response("**/api/diagnose") as dp_target_info:
        page.locator("#diagnose-run-btn").click()
    assert dp_target_info.value.status == 200
    dp_item = dialog.locator(".diagnose-rec-item", has_text="Expand DisplayPort timing range")
    dp_item.wait_for(state="visible")

    dp_req, dp_resp = _wait_modify_response(
        page,
        lambda: dp_item.locator(".diagnose-rec-btn").click(),
        match=lambda mods: any(m["type"] == "set_displayid_range" for m in mods),
    )
    page.locator("#diagnose-dialog").wait_for(state="hidden")
    page.locator("#guided-inline-panel").wait_for(state="visible")
    assert page.locator("#wiz-dp-range-hz").input_value() == "360"
    assert not page.locator("#wiz-dp-enable-as").is_checked()
    range_op = next(m for m in dp_req["modifications"] if m["type"] == "set_displayid_range")
    assert range_op["params"]["max_hz"] == 360
    assert dp_resp["review"]["can_draft"] is True
    assert dp_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    _close_inline(page)

    # 4. fix-hdr-dv: LG G4 with HDR inactive at 10 bpc -> fix-hdr removes Dolby Vision without touching colorimetry.
    def _hdr_inactive_signal(name, **kwargs):
        return SignalReading(
            connector=name,
            connected=True,
            enabled=True,
            dpms="On",
            width=3840,
            height=2160,
            refresh_hz=120.0,
            bpc=10,
            pixel_format="RGB",
            hdr_active=False,
            link_rate="FRL5 (40 Gbit/s)",
            link_status="Good",
            dsc_active=False,
            sources=("sysfs", "debugfs"),
            debugfs_enriched=True,
            summary="3840×2160 @ 120.00 Hz · 10-bit RGB · FRL5",
        )

    _patch_display_signal(monkeypatch, _hdr_inactive_signal)
    _read_device(model, PORT, DISPLAY)
    with page.expect_response("**/api/diagnose") as resp_info:
        page.locator("#guided-diagnose-btn").click()
    assert resp_info.value.status == 200
    dialog.wait_for()
    page.locator("#diagnose-bpc").select_option("10")
    with page.expect_response("**/api/diagnose") as hdr_diag_info:
        page.locator("#diagnose-run-btn").click()
    assert hdr_diag_info.value.status == 200
    hdr_item = dialog.locator(".diagnose-rec-item", has_text="Check HDR / Dolby Vision blocks")
    hdr_item.wait_for(state="visible")

    hdr_req, hdr_resp = _wait_modify_response(
        page,
        lambda: hdr_item.locator(".diagnose-rec-btn").click(),
        match=lambda mods: any(m["type"] == "remove_hdr_vendor_block" for m in mods),
    )
    page.locator("#diagnose-dialog").wait_for(state="hidden")
    page.locator("#guided-inline-panel").wait_for(state="visible")
    assert page.locator("#wiz-hdr-remove-dv").is_checked()
    assert hdr_req["modifications"] == [{"type": "remove_hdr_vendor_block", "params": {"kind": "dolby_vision"}}]
    assert hdr_resp["review"]["can_draft"] is True
    assert hdr_resp["review"]["can_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    _close_inline(page)

    # 5. push-refresh-range: 3840x2160@165 on LG G4 -> push-refresh opens with prefill & auto-preview.
    with page.expect_response("**/api/diagnose") as resp_info:
        page.locator("#guided-diagnose-btn").click()
    assert resp_info.value.status == 200
    dialog.wait_for()
    page.locator("#diagnose-width").fill("3840")
    page.locator("#diagnose-height").fill("2160")
    page.locator("#diagnose-hz").fill("165")
    page.locator("#diagnose-bpc").select_option("8")
    with page.expect_response("**/api/diagnose") as push_diag_info:
        page.locator("#diagnose-run-btn").click()
    assert push_diag_info.value.status == 200
    push_item = dialog.locator(".diagnose-rec-item", has_text="Add 3840x2160@165 with expanded range")
    push_item.wait_for(state="visible")

    push_req, push_resp = _wait_modify_response(
        page,
        lambda: push_item.locator(".diagnose-rec-btn").click(),
        match=lambda mods: any(m["type"] == "program_timing" for m in mods),
    )
    page.locator("#diagnose-dialog").wait_for(state="hidden")
    page.locator("#guided-inline-panel").wait_for(state="visible")
    assert page.locator("#wiz-push-width").input_value() == "3840"
    assert page.locator("#wiz-push-height").input_value() == "2160"
    assert page.locator("#wiz-push-hz").input_value() == "165"
    assert page.locator("#wiz-push-method").input_value() == "cvt-rb2"
    assert any(m["type"] == "set_display_range_limits" for m in push_req["modifications"])
    assert push_resp["review"]["can_draft"] is True
    assert push_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    _close_inline(page)

    _assert_clean(model, console_errors)


def test_vrr_card_default_narrow_and_expand_mode(display_page):  # noqa: F811
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)
    model.read()

    _open_quick_card(page, "fix-vrr-range")
    assert page.locator("#wiz-vrr-action").input_value() == "narrow"
    assert page.locator("#wiz-vrr-min").is_visible()
    assert page.locator("#wiz-vrr-max").is_visible()
    assert page.locator("#wiz-vrr-expand-min").is_hidden()

    # Toggling HDMI gaming flag (ALLM) in default narrow mode emits set_hdmi_forum_features without wiping VRR (C3.6).
    flag_details = page.locator("#guided-inline-settings details.wiz-advanced")
    flag_details.locator("summary").click()
    allm = page.locator("#wiz-vrr-flag-allm")
    assert allm.is_visible()
    was_allm = allm.is_checked()
    flag_payload, flag_resp = _wait_modify_response(
        page,
        lambda: allm.set_checked(not was_allm),
        match=lambda mods: any(m["type"] == "set_hdmi_forum_features" and "allm" in m["params"] for m in mods),
    )
    flag_mods = flag_payload["modifications"]
    assert all(m["type"] != "set_vrr_goal" for m in flag_mods)
    hf_flag_op = next(m for m in flag_mods if m["type"] == "set_hdmi_forum_features")
    assert hf_flag_op["params"] == {"allm": not was_allm}
    assert flag_resp["review"]["can_draft"] is True
    assert flag_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    live_flag_text = page.locator("#guided-inline-live").inner_text()
    assert "Resulting variable refresh" in live_flag_text
    assert "ALLM" in live_flag_text
    allm.set_checked(was_allm)

    page.locator("#wiz-vrr-action").select_option("expand")
    page.locator("#wiz-vrr-expand-min").wait_for(state="visible")
    assert page.locator("#wiz-vrr-min").is_hidden()
    assert page.locator("#wiz-vrr-target-hdmi").is_visible()
    assert page.locator("#wiz-vrr-target-freesync").is_visible()

    def _fill_expand():
        page.locator("#wiz-vrr-expand-min").fill("36")
        page.locator("#wiz-vrr-expand-max").fill("165")

    payload, resp = _wait_modify_response(
        page,
        _fill_expand,
        match=lambda mods: any(
            m["type"] == "set_hdmi_forum_features" and m["params"].get("vrr_min_hz") == 36
            for m in mods
        )
        and any(m["type"] == "set_freesync_range" and m["params"].get("max_hz") == 165 for m in mods),
    )
    mods = payload["modifications"]
    assert any(m["type"] == "set_hdmi_forum_features" and m["params"]["vrr_min_hz"] == 36 for m in mods)
    assert any(m["type"] == "set_freesync_range" and m["params"]["max_hz"] == 165 for m in mods)
    assert resp["review"]["can_draft"] is True
    assert resp["review"]["can_activate"] is False
    assert resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    live_expand_text = page.locator("#guided-inline-live").inner_text()
    assert "36 Hz" in live_expand_text and "165 Hz" in live_expand_text

    # Commit the experimental VRR expansion and verify #trial-allow-experimental gating on Test on display (D1.11).
    page.locator("#guided-inline-apply").click()
    page.locator("#guided-inline-panel").wait_for(state="hidden")
    page.locator("#guided-trial-btn:enabled").wait_for()
    page.locator("#guided-trial-btn").click()
    modal = page.locator("#modal-root[open]")
    modal.wait_for()
    exp_check = modal.locator("#trial-allow-experimental")
    start_btn = modal.locator("#start-display-trial")
    exp_check.wait_for(state="visible")
    assert not exp_check.is_checked()
    assert start_btn.is_disabled()
    exp_check.check()
    assert start_btn.is_enabled()
    modal.get_by_role("button", name="Cancel", exact=True).click()
    page.locator("#modal-root").wait_for(state="hidden")
    assert model.bodies("/api/write") == []

    _assert_clean(model, console_errors)


def test_color_depth_card_limit_unlock_and_force_rgb_modes(display_page):  # noqa: F811
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    model.upload(_edid_8bpc_roomy_cta())
    _open_quick_card(page, "limit-color-depth")
    assert page.locator("#guided-inline-title").inner_text() == "Color depth & RGB"
    assert page.locator("#wiz-depth-mode").input_value() == "limit"
    assert page.locator("#wiz-max-bpc").is_visible()
    assert page.locator("#wiz-unlock-bpc").is_hidden()
    assert page.locator("#wiz-strip-y422").is_hidden()

    page.locator("#wiz-depth-mode").select_option("unlock")
    page.locator("#wiz-unlock-bpc").wait_for(state="visible")
    assert page.locator("#wiz-max-bpc").is_hidden()
    unlock_payload, unlock_resp = _wait_modify_response(
        page,
        lambda: page.locator("#wiz-unlock-bpc").select_option("12"),
        match=lambda mods: any(
            m["type"] == "unlock_color_depth" and m["params"].get("target_bpc") == 12
            for m in mods
        ),
    )
    assert unlock_payload["modifications"] == [
        {
            "type": "unlock_color_depth",
            "params": {"target_bpc": 12, "include_y444": True, "include_displayid": True},
        }
    ]
    assert unlock_resp["review"]["can_draft"] is True
    assert unlock_resp["review"]["can_activate"] is False
    assert unlock_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    assert "12 bpc" in page.locator("#guided-inline-live").inner_text()
    _close_inline(page)

    model.read()
    _open_quick_card(page, "limit-color-depth")
    rgb_payload, rgb_resp = _wait_modify_response(
        page,
        lambda: page.locator("#wiz-depth-mode").select_option("force-rgb"),
        match=lambda mods: bool(mods and mods[0]["type"] == "force_rgb_444"),
    )
    page.locator("#wiz-strip-y422").wait_for(state="visible")
    assert page.locator("#wiz-strip-y420").is_visible()
    assert page.locator("#wiz-strip-y444").is_visible()
    assert rgb_payload["modifications"] == [
        {
            "type": "force_rgb_444",
            "params": {"strip_y422": True, "strip_y420": True, "strip_y444": False},
        }
    ]
    assert rgb_resp["review"]["can_draft"] is True
    assert rgb_resp["review"]["can_activate"] is True
    assert rgb_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    assert page.locator("#guided-inline-live").is_visible()
    _close_inline(page)
    _assert_clean(model, console_errors)


def test_hdr_card_presets_colorimetry_and_vendor_removals(display_page):  # noqa: F811
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    # Roomy CTA with Static HDR, BT.2020 colorimetry, and HDR10+ (no Dolby Vision).
    model.upload(_edid_hdr10plus_roomy())
    _open_quick_card(page, "fix-hdr")
    assert page.locator("#guided-inline-title").inner_text() == "HDR & colorimetry"
    assert page.locator("#wiz-hdr-remove-dv").count() == 0
    assert page.locator("#wiz-hdr-remove-hdr10plus").is_visible()
    assert page.locator("#wiz-hdr-bt2020-rgb").is_checked()
    assert page.locator("#wiz-hdr-bt2020-ycc").is_checked()
    assert not page.locator("#wiz-hdr-dci-p3").is_checked()

    _, lum_resp = _wait_modify_response(
        page,
        lambda: page.locator("#guided-inline-settings").get_by_role("button", name="1000 nits", exact=True).click(),
        match=lambda mods: any(
            m["type"] == "set_hdr_static" and m["params"].get("max_luminance_cd_m2") == 1000 for m in mods
        ),
    )
    assert lum_resp["review"]["can_draft"] is True
    assert page.locator("#wiz-hdr-max_luminance").input_value() == "1000"

    def _toggle_color_and_hdr10plus():
        page.locator("#wiz-hdr-dci-p3").check()
        page.locator("#wiz-hdr-remove-hdr10plus").check()

    combined_payload, combined_resp = _wait_modify_response(
        page,
        _toggle_color_and_hdr10plus,
        match=lambda mods: {"set_hdr_static", "set_colorimetry", "remove_hdr_vendor_block"}
        <= {m["type"] for m in mods},
    )
    mods = combined_payload["modifications"]
    assert any(m["type"] == "set_hdr_static" and m["params"]["max_luminance_cd_m2"] == 1000 for m in mods)
    assert any(m["type"] == "set_colorimetry" and m["params"] == {"dci_p3": True} for m in mods)
    assert any(m["type"] == "remove_hdr_vendor_block" and m["params"] == {"kind": "hdr10_plus"} for m in mods)
    assert combined_resp["review"]["can_draft"] is True
    assert combined_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    assert "HDR10+ block removed" in page.locator("#guided-inline-live").inner_text()
    _close_inline(page)

    # Combined static HDR edit + Dolby Vision removal where DV precedes Static HDR must not crash summarize() (C3.5).
    _upload_edid(model, _edid_dv_before_hdr())
    _open_quick_card(page, "fix-hdr")
    assert page.locator("#wiz-hdr-remove-dv").is_visible()

    def _edit_hdr_and_remove_dv():
        page.locator("#guided-inline-settings").get_by_role("button", name="1000 nits", exact=True).click()
        page.locator("#wiz-hdr-remove-dv").check()

    dv_hdr_payload, dv_hdr_resp = _wait_modify_response(
        page,
        _edit_hdr_and_remove_dv,
        match=lambda mods: {"set_hdr_static", "remove_hdr_vendor_block"} <= {m["type"] for m in mods},
    )
    assert any(m["type"] == "set_hdr_static" and m["params"]["max_luminance_cd_m2"] == 1000
               for m in dv_hdr_payload["modifications"])
    assert any(m["type"] == "remove_hdr_vendor_block" and m["params"] == {"kind": "dolby_vision"}
               for m in dv_hdr_payload["modifications"])
    assert dv_hdr_resp["review"]["can_draft"] is True
    assert dv_hdr_resp["review"]["can_experimental_activate"] is True
    assert page.locator("#guided-inline-error").is_hidden()
    page.locator("#guided-inline-apply:enabled").wait_for()
    dv_hdr_live = page.locator("#guided-inline-live").inner_text()
    assert "encoded HDR settings" in dv_hdr_live
    assert "Dolby Vision block removed" in dv_hdr_live
    _close_inline(page)

    # LG G4 has Dolby Vision and no HDR10+.
    model.read()
    _open_quick_card(page, "fix-hdr")
    assert page.locator("#wiz-hdr-remove-hdr10plus").count() == 0
    assert page.locator("#wiz-hdr-remove-dv").is_visible()
    dv_payload, dv_resp = _wait_modify_response(
        page,
        lambda: page.locator("#wiz-hdr-remove-dv").check(),
        match=lambda mods: mods == [{"type": "remove_hdr_vendor_block", "params": {"kind": "dolby_vision"}}],
    )
    assert dv_payload["modifications"] == [
        {"type": "remove_hdr_vendor_block", "params": {"kind": "dolby_vision"}}
    ]
    assert dv_resp["review"]["can_draft"] is True
    assert dv_resp["review"]["can_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    _close_inline(page)

    # Plain CTA with no HDR, Dolby Vision, or HDR10+ reports absence cleanly.
    model.upload(_edid(_cta("41 10"), rev=4))
    _open_quick_card(page, "fix-hdr")
    settings_text = page.locator("#guided-inline-settings").inner_text()
    assert "No static HDR record is present" in settings_text
    assert "None detected" in settings_text
    assert page.locator("#wiz-hdr-remove-dv").count() == 0
    assert page.locator("#wiz-hdr-remove-hdr10plus").count() == 0
    _close_inline(page)
    _assert_clean(model, console_errors)


def test_displayport_blanking_and_audio_cards(display_page):  # noqa: F811
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    # DisplayPort & DisplayID card on a DisplayID 2.0 EDID.
    model.upload(_edid_displayid_v2())
    _open_quick_card(page, "displayport-link")
    page.locator("#wiz-dp-range-hz").wait_for(state="visible")

    def _update_dp_controls():
        page.locator("#wiz-dp-enable-as").check()
        page.locator("#wiz-dp-range-hz").fill("240")
        page.locator("#guided-inline-settings").get_by_role("button", name="594 MHz", exact=True).click()

    dp_payload, dp_resp = _wait_modify_response(
        page,
        _update_dp_controls,
        match=lambda mods: {"set_displayid_adaptive_sync", "set_displayid_range", "set_displayid_interface"}
        <= {m["type"] for m in mods},
    )
    dp_types = {m["type"] for m in dp_payload["modifications"]}
    assert {"set_displayid_adaptive_sync", "set_displayid_range", "set_displayid_interface"} <= dp_types
    iface_op = next(m for m in dp_payload["modifications"] if m["type"] == "set_displayid_interface")
    assert iface_op["params"]["minimum_420_khz"] == 594000
    assert dp_resp["review"]["can_draft"] is True
    assert dp_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    dp_live = page.locator("#guided-inline-live").inner_text()
    assert "DisplayID 2.0" in dp_live and "594000 kHz" in dp_live
    _close_inline(page)

    # Blanking & idle power card auto-previews on open (C3.3); catch initial preview before clicking presets.
    model.read()
    init_blank_req, init_blank_resp = _wait_modify_response(
        page,
        lambda: _open_quick_card(page, "blanking-power"),
        match=lambda mods: bool(mods and mods[0]["type"] == "program_timing"),
    )
    assert init_blank_req["modifications"][0]["params"]["method"] == "manual-vtotal"
    assert init_blank_resp["review"]["can_draft"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    init_clock = init_blank_req["modifications"][0]["params"]["manual"]["pixel_clock_khz"]

    qft_payload, qft_resp = _wait_modify_response(
        page,
        lambda: page.locator("#guided-inline-settings")
        .get_by_role("button", name="Low-latency QFT (+15% vtotal)", exact=True)
        .click(),
        match=lambda mods: bool(
            mods
            and mods[0]["type"] == "program_timing"
            and mods[0]["params"].get("method") == "manual-vtotal"
            and mods[0]["params"].get("manual", {}).get("pixel_clock_khz") != init_clock
        ),
    )
    assert qft_payload["modifications"][0]["type"] == "program_timing"
    assert qft_payload["modifications"][0]["params"]["method"] == "manual-vtotal"
    assert qft_resp["review"]["can_draft"] is True
    assert qft_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    assert "Pixel clock:" in page.locator("#guided-inline-live").inner_text()

    rb2_payload, rb2_resp = _wait_modify_response(
        page,
        lambda: page.locator("#guided-inline-settings")
        .get_by_role("button", name="Tight reduced blanking (CVT-RB2)", exact=True)
        .click(),
        match=lambda mods: bool(
            mods and mods[0]["type"] == "program_timing" and mods[0]["params"].get("method") == "cvt-rb2"
        ),
    )
    assert rb2_payload["modifications"][0]["params"]["method"] == "cvt-rb2"
    assert rb2_resp["review"]["can_draft"] is True
    assert rb2_resp["review"]["can_experimental_activate"] is True
    assert page.locator("#wiz-blank-vtotal").is_hidden()
    page.locator("#guided-inline-apply:enabled").wait_for()
    rb2_live = page.locator("#guided-inline-live").inner_text()
    assert "cvt-rb2" in rb2_live and "Pixel clock:" in rb2_live and "HBlank:" in rb2_live
    _close_inline(page)

    # Audio & passthrough card on LG G4 auto-previews strip mode on open (C3.3).
    init_audio_req, init_audio_resp = _wait_modify_response(
        page,
        lambda: _open_quick_card(page, "audio-bandwidth"),
        match=lambda mods: mods == [{"type": "strip_audio_for_bandwidth", "params": {"keep_basic_stereo": True}}],
    )
    assert init_audio_req["modifications"] == [
        {"type": "strip_audio_for_bandwidth", "params": {"keep_basic_stereo": True}}
    ]
    assert init_audio_resp["review"]["can_draft"] is True
    assert init_audio_resp["review"]["can_activate"] is True
    assert page.locator("#wiz-audio-mode").input_value() == "strip"
    page.locator("#guided-inline-apply:enabled").wait_for()
    assert "Stripped extra audio" in page.locator("#guided-inline-live").inner_text()

    strip_payload, strip_resp = _wait_modify_response(
        page,
        lambda: page.locator("#wiz-audio-keep-stereo").uncheck(),
        match=lambda mods: mods == [{"type": "strip_audio_for_bandwidth", "params": {"keep_basic_stereo": False}}],
    )
    assert strip_payload["modifications"] == [
        {"type": "strip_audio_for_bandwidth", "params": {"keep_basic_stereo": False}}
    ]
    assert strip_resp["review"]["can_draft"] is True
    assert strip_resp["review"]["can_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    assert "Stripped all CTA audio blocks" in page.locator("#guided-inline-live").inner_text()
    _close_inline(page)

    # Unlock mode on roomy CTA.
    model.upload(_edid(_cta("41 10"), rev=4))
    _open_quick_card(page, "audio-bandwidth")

    def _select_unlock_lpcm51():
        page.locator("#wiz-audio-mode").select_option("unlock")
        page.locator("#guided-inline-settings").get_by_role(
            "button", name="LPCM 5.1 (48 kHz, 24-bit)", exact=True
        ).click()

    unlock_audio, unlock_resp = _wait_modify_response(
        page,
        _select_unlock_lpcm51,
        match=lambda mods: bool(
            mods and mods[0]["type"] == "add_audio_format" and mods[0]["params"].get("channels") == 6
        ),
    )
    assert unlock_audio["modifications"][0]["type"] == "add_audio_format"
    assert unlock_audio["modifications"][0]["params"]["channels"] == 6
    assert unlock_audio["modifications"][0]["params"]["speaker_layout"] == "linux-5.1"
    assert unlock_resp["review"]["can_draft"] is True
    assert unlock_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    assert "LPCM 5.1" in page.locator("#guided-inline-live").inner_text()
    _close_inline(page)
    _assert_clean(model, console_errors)


def test_probe_ladder_presets_preview_without_write_and_offline_note(display_page):  # noqa: F811
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    model.upload(DISPLAY)
    _open_quick_card(page, "probe-ladder")
    settings = page.locator("#guided-inline-settings")
    assert "Offline or unbound source" in settings.inner_text()

    rows = settings.locator("tbody tr.probe-ladder-row")
    assert rows.count() >= 4

    page.locator("#wiz-ladder-kind").select_option("vrr_floor")
    assert rows.count() == 5
    assert "VRR floor 48 Hz" in rows.nth(0).inner_text()
    assert "VRR floor 30 Hz" in rows.nth(4).inner_text()

    page.locator("#wiz-ladder-kind").select_option("frl_dsc")
    assert rows.count() == 5
    assert "FRL 6 (48G)" in rows.nth(0).inner_text()
    assert "FRL 2 (18G) + DSC" in rows.nth(4).inner_text()

    page.locator("#wiz-ladder-kind").select_option("refresh")
    preview_payload, preview_resp = _wait_modify_response(
        page,
        lambda: rows.nth(1).get_by_role("button", name="Preview step", exact=True).click(),
    )
    assert preview_payload["modifications"][0]["type"] == "program_timing"
    assert preview_resp["review"]["can_draft"] is True
    assert preview_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-live").wait_for(state="visible")
    assert model.bodies("/api/write") == []

    _close_inline(page)
    _assert_clean(model, console_errors)


def test_probe_ladder_bound_display_confirmation_undo_and_winner_apply(display_page):  # noqa: F811
    """Bound-display Guided limit ladder confirmation, experimental gating, Undo, Step 2 Keep & winner apply (D1.1)."""
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)
    _install_trial_mock(model, update_device_on_keep=True)

    model.read(PORT)
    _open_quick_card(page, "probe-ladder")
    settings = page.locator("#guided-inline-settings")
    assert "Offline or unbound source" not in settings.inner_text()

    page.locator("#wiz-ladder-kind").select_option("vrr_floor")
    lg_parsed = parse_edid(DISPLAY)
    assert lg_parsed.cta is not None and lg_parsed.cta.hf_vsdb is not None
    lg_vrr_min = lg_parsed.cta.hf_vsdb.vrr_min_hz
    assert lg_vrr_min > 36

    if (
        lg_parsed.cta.amd_vsdb is not None
        and lg_parsed.cta.amd_vsdb.min_refresh_rate_hz == lg_vrr_min
        and lg_vrr_min in (48, 44, 40)
    ):
        baseline_row = settings.locator(f'tr[data-step-id="vrr-floor-{lg_vrr_min}"]')
        assert "Current baseline" in baseline_row.inner_text()
        assert baseline_row.get_by_role("button", name="Test step", exact=True).is_disabled()

    step1_row = settings.locator('tr[data-step-id="vrr-floor-30"]')
    step2_row = settings.locator('tr[data-step-id="vrr-floor-36"]')

    # Clicking Test step on an experimental step MUST NOT post /api/write; opens confirmation modal gated on consent.
    step1_row.get_by_role("button", name="Test step", exact=True).click()
    modal = page.locator("#modal-root[open]")
    modal.wait_for()
    assert model.bodies("/api/write") == []
    assert page.locator("#wiz-ladder-kind").is_disabled()
    exp_check = modal.locator("#trial-allow-experimental")
    start_btn = modal.locator("#start-display-trial")
    exp_check.wait_for(state="visible")
    assert not exp_check.is_checked()
    assert start_btn.is_disabled()

    # Cancel closes modal with zero /api/write requests and leaves workspace & step state clean.
    modal.get_by_role("button", name="Cancel", exact=True).click()
    page.locator("#modal-root").wait_for(state="hidden")
    step1_row.locator(".status-badge", has_text="Pending").wait_for()
    assert model.bodies("/api/write") == []
    assert page.evaluate("() => EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert page.locator("#guided-inline-settings").evaluate("el => Boolean(el.inert)") is False
    assert page.locator("#wiz-ladder-kind").is_enabled()

    # Check #trial-allow-experimental + confirm Step 1 -> Undo (reverted).
    step1_row.get_by_role("button", name="Test step", exact=True).click()
    modal.wait_for()
    assert start_btn.is_disabled()
    exp_check.check()
    assert start_btn.is_enabled()
    with page.expect_response("**/api/write"):
        start_btn.click()
    step1_write = model.bodies("/api/write")[-1]
    assert step1_write["allow_experimental"] is True
    assert step1_write["confirm"] is True
    step1_write_hex = step1_write["edid_hex"]

    page.locator("#trial-dialog[open]").wait_for()
    with page.expect_response("**/api/trial"):
        page.locator('#trial-dialog button[data-decision="undo"]').click()
    page.locator("#trial-dialog", has_text="restored the previous EDID settings").wait_for()
    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")

    # After Step 1 Undo: ladder is NOT inert, NOT stale, stepStates intact, workspace unchanged & rebound (C2.2).
    step1_row.locator(".status-badge", has_text="Reverted").wait_for()
    assert page.locator("#guided-inline-settings").evaluate("el => Boolean(el.inert)") is False
    assert page.locator("#guided-inline-error").is_hidden()
    assert page.evaluate("() => EDIDWIZ.workspace.snapshot().data.edid_hex") == DISPLAY.hex()
    assert page.evaluate("() => EDIDWIZ.workspace.isBound()") is True
    assert step2_row.get_by_role("button", name="Test step", exact=True).is_enabled()

    # Step 2 prepares from clean DISPLAY baseline (no edit stacking from Step 1) and settles as Kept.
    mod_count_before_step2 = len(model.bodies("/api/modify"))
    step2_row.get_by_role("button", name="Test step", exact=True).click()
    modal.wait_for()
    step2_mods = model.bodies("/api/modify")[mod_count_before_step2:]
    assert step2_mods and step2_mods[0]["edid_hex"] == DISPLAY.hex()
    exp_check.check()
    with page.expect_response("**/api/write"):
        start_btn.click()
    step2_write_hex = model.bodies("/api/write")[-1]["edid_hex"]
    assert step2_write_hex != step1_write_hex
    step2_parsed = parse_edid(bytes.fromhex(step2_write_hex))
    assert step2_parsed.cta is not None and step2_parsed.cta.hf_vsdb is not None
    assert step2_parsed.cta.hf_vsdb.vrr_min_hz == 36

    page.locator("#trial-dialog[open]").wait_for()
    with page.expect_response("**/api/trial"):
        page.locator('#trial-dialog button[data-decision="keep"]:not([disabled])').click()
    page.locator("#trial-dialog", has_text="temporary override was kept").wait_for()
    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")

    # Both stepStates survive; Load best winner enables and completes Apply to browser copy (C2.2).
    step2_row.locator(".status-badge", has_text="Kept").wait_for()
    assert "Reverted" in step1_row.inner_text()
    assert page.locator("#guided-inline-settings").evaluate("el => Boolean(el.inert)") is False
    winner_box = settings.locator(".probe-ladder-winner")
    winner_box.wait_for(state="visible")
    assert "VRR floor 36 Hz" in winner_box.inner_text()

    load_winner_btn = winner_box.get_by_role("button", name="Load best winner", exact=True)
    assert load_winner_btn.is_enabled()
    _, winner_resp = _wait_modify_response(page, lambda: load_winner_btn.click())
    assert winner_resp["review"]["can_draft"] is True
    assert winner_resp["review"]["can_experimental_activate"] is True
    page.locator("#guided-inline-apply:enabled").wait_for()
    page.locator("#guided-inline-apply").click()
    page.locator("#guided-inline-panel").wait_for(state="hidden")
    assert page.evaluate("() => EDIDWIZ.workspace.snapshot().data.edid_hex") == step2_write_hex

    _assert_clean(model, console_errors)


def test_trial_auto_modeset_signal_refresh_and_visual_patterns(display_page):  # noqa: F811
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)
    _install_trial_mock(model)
    _apply_hlg_edit(model)

    # First check default unchecked auto-modeset omits target_mode.
    page.locator("#guided-trial-btn").click()
    page.locator("#modal-root[open]").wait_for()
    auto_check = page.locator("#trial-auto-modeset")
    mode_select = page.locator("#trial-modeset-select")
    assert not auto_check.is_checked()
    assert mode_select.is_disabled()
    assert mode_select.locator("option").count() > 1

    with page.expect_response("**/api/write"):
        page.locator("#start-display-trial").click()
    assert "target_mode" not in model.bodies("/api/write")[-1]
    page.locator("#trial-dialog[open]").wait_for()

    # Refresh signal posts decision=refresh_signal to /api/trial and updates reading.
    with page.expect_response("**/api/trial"):
        page.locator("#trial-refresh-signal-btn").click()
    assert model.bodies("/api/trial")[-1]["decision"] == "refresh_signal"
    page.locator("#trial-dialog", has_text="DSC on").wait_for()

    # Wrap requestAnimationFrame / cancelAnimationFrame to detect leaked motion loops.
    page.evaluate(
        """() => {
            window.__activeRafIds = new Set();
            const origRaf = window.requestAnimationFrame.bind(window);
            const origCancel = window.cancelAnimationFrame.bind(window);
            window.requestAnimationFrame = cb => {
                const id = origRaf(ts => {
                    window.__activeRafIds.delete(id);
                    cb(ts);
                });
                window.__activeRafIds.add(id);
                return id;
            };
            window.cancelAnimationFrame = id => {
                window.__activeRafIds.delete(id);
                return origCancel(id);
            };
        }"""
    )

    visual = page.locator("#trial-visual-checks")
    visual.locator("summary").click()
    visual.locator('[data-pattern-panel="chroma"] canvas').wait_for(state="visible")

    # Verify WAI-ARIA tablist semantics: valid aria-selected/aria-controls, zero aria-pressed on role=tab (C1.22).
    tabs = visual.locator('[role="tablist"] [role="tab"]')
    assert tabs.count() == 3
    for idx in range(3):
        tab = tabs.nth(idx)
        assert tab.get_attribute("aria-pressed") is None
        assert tab.get_attribute("aria-selected") == ("true" if idx == 0 else "false")
        controls_id = tab.get_attribute("aria-controls")
        tab_id = tab.get_attribute("id")
        assert controls_id and tab_id
        panel = visual.locator(f"#{controls_id}")
        assert panel.get_attribute("role") == "tabpanel"
        assert panel.get_attribute("aria-labelledby") == tab_id

    # Honest 8-bit gradient label (C2.4).
    grad_tab = visual.locator('[data-pattern="gradient"]')
    assert grad_tab.inner_text() == "Gradient & banding (8-bit canvas)"
    grad_tab.click()
    assert grad_tab.get_attribute("aria-selected") == "true"
    visual.locator('[data-pattern-panel="gradient"] canvas').wait_for(state="visible")
    assert "Gradient & banding (8-bit canvas)" in visual.locator('[data-pattern-panel="gradient"]').inner_text()

    visual.locator('[data-pattern="motion"]').click()
    visual.locator('[data-pattern-panel="motion"] canvas').wait_for(state="visible")
    page.wait_for_function("() => window.__activeRafIds.size > 0")

    # Flicker patch pause/resume toggle (C1.22).
    flicker_btn = visual.locator(".test-pattern-flicker-btn")
    assert flicker_btn.inner_text() == "Pause flicker patch"
    assert flicker_btn.get_attribute("aria-pressed") == "false"
    flicker_btn.click()
    assert flicker_btn.inner_text() == "Resume flicker patch"
    assert flicker_btn.get_attribute("aria-pressed") == "true"
    flicker_btn.click()
    assert flicker_btn.inner_text() == "Pause flicker patch"
    assert flicker_btn.get_attribute("aria-pressed") == "false"

    # Collapsing unmounts all canvases and cancels active rAF loops.
    visual.locator("summary").click()
    page.wait_for_function(
        """() => document.querySelectorAll("#trial-visual-checks canvas").length === 0
            && window.__activeRafIds.size === 0"""
    )

    # Reopen Motion, then close #trial-dialog directly: must cancel rAF loop AND pause 2.5 s polling (C1.10, D1.10).
    visual.locator("summary").click()
    visual.locator('[data-pattern="motion"]').click()
    page.wait_for_function("() => window.__activeRafIds.size > 0")
    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")
    page.wait_for_function(
        """() => document.querySelectorAll("#trial-dialog canvas").length === 0
            && window.__activeRafIds.size === 0"""
    )

    refreshes_when_closed = sum(1 for b in model.bodies("/api/trial") if b.get("decision") == "refresh_signal")
    page.wait_for_timeout(3100)
    refreshes_after_wait = sum(1 for b in model.bodies("/api/trial") if b.get("decision") == "refresh_signal")
    assert refreshes_after_wait == refreshes_when_closed

    # Reopening #trial-dialog via #trial-status-btn resumes automatic 2.5 s signal polling (D1.10).
    with page.expect_response(
        lambda r: "/api/trial" in r.url
        and isinstance(r.request.post_data_json, dict)
        and r.request.post_data_json.get("decision") == "refresh_signal",
        timeout=6000,
    ) as auto_poll_info:
        page.locator("#trial-status-btn").click()
    assert auto_poll_info.value.status == 200
    page.locator("#trial-dialog[open]").wait_for()

    # Reopen on motion tab, then settle trial with Keep and confirm clean unmount.
    visual.locator("summary").click()
    visual.locator('[data-pattern="motion"]').click()
    page.wait_for_function("() => window.__activeRafIds.size > 0")
    with page.expect_response("**/api/trial"):
        page.locator('#trial-dialog button[data-decision="keep"]').click()
    page.wait_for_function(
        """() => {
            const box = document.getElementById("trial-visual-checks");
            return (!box || box.hidden)
                && document.querySelectorAll("#trial-dialog canvas").length === 0
                && window.__activeRafIds.size === 0;
        }"""
    )

    _assert_clean(model, console_errors)


def test_trial_auto_modeset_sends_target_mode_when_checked(display_page):  # noqa: F811
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)
    _install_trial_mock(
        model,
        mode_switch={
            "applied": True,
            "status": "applied",
            "compositor": "kde",
            "previous_mode": {"width": 3840, "height": 2160, "refresh_hz": 60.0},
            "applied_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            "message": "Switched to 3840x2160@120.00Hz via kscreen-doctor.",
        },
    )
    _apply_hlg_edit(model)

    page.locator("#guided-trial-btn").click()
    page.locator("#modal-root[open]").wait_for()
    auto_check = page.locator("#trial-auto-modeset")
    mode_select = page.locator("#trial-modeset-select")
    assert not auto_check.is_checked()
    assert mode_select.is_disabled()

    auto_check.check()
    assert mode_select.is_enabled()
    assert mode_select.locator("option").count() > 1
    mode_select.select_option("0")

    with page.expect_response("**/api/write"):
        page.locator("#start-display-trial").click()
    target_mode = model.bodies("/api/write")[-1].get("target_mode")
    assert isinstance(target_mode, dict)
    assert {"width", "height", "refresh_hz", "retrain_only"} == set(target_mode.keys())
    assert target_mode["width"] >= 320 and target_mode["height"] >= 320 and target_mode["refresh_hz"] >= 10
    assert target_mode["retrain_only"] is False

    page.locator("#trial-dialog[open]").wait_for()
    mode_banner = page.locator("#trial-dialog .trial-mode-switch").first
    mode_banner.wait_for(state="visible")
    banner_text = mode_banner.inner_text()
    assert "Switched to 3840x2160@120.00Hz via kscreen-doctor." in banner_text
    assert "Switched mode via KDE" not in banner_text

    with page.expect_response("**/api/trial"):
        page.locator('#trial-dialog button[data-decision="keep"]').click()
    page.locator("#trial-dialog", has_text="temporary override was kept").wait_for()
    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")

    # Probe log displays the "Mode switch" badge for applied mode switches (D1.10).
    page.locator("#probe-log-btn").click()
    dlg = page.locator("#probe-log-dialog[open]")
    dlg.wait_for()
    assert "Mode switch" in dlg.locator(".probe-log-row").first.inner_text()
    dlg.get_by_role("button", name="Close", exact=True).click()
    page.locator("#probe-log-dialog").wait_for(state="hidden")

    _assert_clean(model, console_errors)


def test_trial_mode_switch_variants_retrain_and_failed_revert(display_page):  # noqa: F811
    """Cover retrain_only, applied/skipped/failed/uncertain banners, and revert_ok=False alert (C1.4, D1.10)."""
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    next_ms: dict[str, Any] = {
        "apply": {
            "applied": True,
            "status": "applied",
            "compositor": "kde",
            "previous_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            "applied_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            "message": "Retrained 3840x2160@120.00Hz via kscreen-doctor.",
        },
        "revert": {
            "revert_attempted": True,
            "revert_ok": False,
            "reverted": False,
            "revert_message": "kscreen-doctor exited 1",
        },
    }
    _install_trial_mock(
        model,
        mode_switch=lambda _body: next_ms["apply"],
        revert_mode_switch=lambda _trial, _body: next_ms["revert"],
    )
    _apply_hlg_edit(model)
    page.locator("#signal-summary-text", has_text="3840×2160").wait_for()

    # 1. Retrain current mode (retrain_only=True) + Undo with revert_ok=False alert.
    page.locator("#guided-trial-btn").click()
    modal = page.locator("#modal-root[open]")
    modal.wait_for()
    modal.locator("#trial-auto-modeset").check()
    retrain_value = modal.locator("#trial-modeset-select").evaluate(
        """el => {
            const opt = [...el.options].find(o => o.text.startsWith("Retrain current mode"));
            return opt ? opt.value : null;
        }"""
    )
    assert retrain_value is not None
    modal.locator("#trial-modeset-select").select_option(retrain_value)
    with page.expect_response("**/api/write"):
        modal.locator("#start-display-trial").click()
    assert model.bodies("/api/write")[-1]["target_mode"] == {
        "width": 3840,
        "height": 2160,
        "refresh_hz": 120,
        "retrain_only": True,
    }

    card = page.locator("#trial-dialog[open] .trial-card").first
    card.wait_for()
    ms_line = card.locator(".trial-mode-switch")
    assert "Retrained 3840x2160@120.00Hz via kscreen-doctor." in ms_line.inner_text()
    with page.expect_response("**/api/trial"):
        card.locator('button[data-decision="undo"]').click()
    err_ms = card.locator('.trial-mode-switch.is-error[role="alert"]')
    err_ms.wait_for(state="visible")
    err_text = err_ms.inner_text()
    assert "Failed to revert KDE compositor mode" in err_text
    assert "kscreen-doctor exited 1" in err_text
    assert "display settings" in err_text.lower()
    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")

    # 2. Skipped, failed, and uncertain mode_switch banners render distinct copy & severity.
    cases = [
        (
            {
                "applied": False,
                "status": "skipped",
                "compositor": "gnome",
                "message": "Multi-monitor GNOME layout left unchanged.",
            },
            ".trial-mode-switch.is-warning",
            "Mode switch skipped: Multi-monitor GNOME layout left unchanged.",
            None,
        ),
        (
            {
                "applied": False,
                "status": "failed",
                "compositor": "x11",
                "message": "xrandr exited with status 1",
            },
            '.trial-mode-switch.is-error[role="alert"]',
            "Mode switch via X11 failed: xrandr exited with status 1",
            "Mode switch skipped",
        ),
        (
            {
                "applied": False,
                "status": "uncertain",
                "uncertain": True,
                "compositor": "sway",
                "message": "swaymsg timed out after 5s",
            },
            ".trial-mode-switch.is-warning",
            "Mode switch via Sway timed out (uncertain)",
            "Mode switch skipped",
        ),
    ]
    next_ms["revert"] = None
    for payload, selector, must_contain, must_not_contain in cases:
        next_ms["apply"] = payload
        page.locator("#guided-trial-btn:enabled").wait_for()
        page.locator("#guided-trial-btn").click()
        modal.wait_for()
        with page.expect_response("**/api/write"):
            modal.locator("#start-display-trial").click()
        card = page.locator("#trial-dialog[open] .trial-card").first
        card.wait_for()
        banner = card.locator(selector)
        banner.wait_for(state="visible")
        text = banner.inner_text()
        assert must_contain in text
        if must_not_contain is not None:
            assert must_not_contain not in text
        with page.expect_response("**/api/trial"):
            card.locator('button[data-decision="undo"]').click()
        page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
        page.locator("#trial-dialog").wait_for(state="hidden")

    # Probe log shows "Mode switch" only for the applied trial (#1, bottom row) and not skipped/failed/uncertain.
    page.locator("#probe-log-btn").click()
    dlg = page.locator("#probe-log-dialog[open]")
    dlg.wait_for()
    rows = dlg.locator(".probe-log-row")
    assert rows.count() == 4
    assert "Mode switch" in rows.nth(3).inner_text()
    for i in range(3):
        assert "Mode switch" not in rows.nth(i).inner_text()
    dlg.get_by_role("button", name="Close", exact=True).click()
    page.locator("#probe-log-dialog").wait_for(state="hidden")

    _assert_clean(model, console_errors)


def test_trial_default_harness_refresh_signal_and_stale_refresh_race(display_page):  # noqa: F811
    """Default browser_workspace /api/trial handles refresh_signal, and stale pending reply cannot resurrect (C1.5)."""
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    # Use default browser_workspace.py /api/write and /api/trial without custom replies.
    _apply_hlg_edit(model)
    page.locator("#guided-trial-btn").click()
    page.locator("#modal-root[open]").wait_for()
    with page.expect_response("**/api/write"):
        page.locator("#start-display-trial").click()
    page.locator("#trial-dialog[open]").wait_for()

    # Clicking Refresh signal hits default browser_workspace.py stub cleanly (D1.10).
    with page.expect_response("**/api/trial") as refresh_info:
        page.locator("#trial-refresh-signal-btn").click()
    assert refresh_info.value.status == 200
    assert model.bodies("/api/trial")[-1] == {"trial_id": "sandbox-trial", "decision": "refresh_signal"}
    page.locator("#trial-dialog .trial-signal-status", has_text="Signal refreshed at").wait_for(state="visible")

    # Hold a refresh_signal request in flight while /api/trials settles the trial to reverted, then release stale reply.
    stale_pending = dict(model.trials[0])
    assert stale_pending["state"] == "pending"
    model.delay.add("/api/trial")
    with page.expect_request("**/api/trial"):
        page.locator("#trial-refresh-signal-btn").click()
    page.wait_for_function(
        '() => document.getElementById("trial-refresh-signal-btn")?.getAttribute("aria-busy") === "true"'
    )
    for _ in range(100):
        if any(path == "/api/trial" for path, _route, _body in model.held):
            break
        page.wait_for_timeout(20)
    held_idx = next(i for i, (path, _route, _body) in enumerate(model.held) if path == "/api/trial")
    _path, held_route, held_body = model.held.pop(held_idx)
    assert held_body["decision"] == "refresh_signal"
    model.delay.discard("/api/trial")

    # Server settles the trial via timeout before the held refresh_signal finishes.
    model.trials[0].update(
        state="reverted",
        apply_verified=False,
        pending_confirmation=False,
        seconds_remaining=0,
        revert_reason="timeout",
    )
    page.locator("#trial-dialog", has_text="Countdown expired").wait_for()
    page.wait_for_function("() => !EDIDWIZ.workspace.trialStatus().busy")

    # Release the stale pending refresh_signal response and verify it does NOT resurrect the settled trial (C1.5).
    held_route.fulfill(status=200, json=stale_pending)
    page.wait_for_function(
        """() => {
            const btn = document.querySelector('#trial-dialog button[data-decision="refresh_signal"]');
            return btn && btn.getAttribute("aria-busy") === "false";
        }"""
    )
    trial_status = page.evaluate("() => EDIDWIZ.workspace.trialStatus()")
    assert trial_status["busy"] is False
    assert trial_status["active"] is False
    assert "Countdown expired" in page.locator("#trial-dialog").inner_text()
    assert page.locator('#trial-dialog button[data-decision="keep"]').is_hidden()

    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")
    _assert_clean(model, console_errors)


def test_probe_log_reload_added_displayid_extension(display_page):  # noqa: F811
    """Reloading a candidate with an added DisplayID 2.0 extension succeeds after Reset to 1-ext original (C1.6)."""
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    base_1ext = _edid(_cta("41 10"), rev=4)
    assert len(base_1ext) == 256
    _install_trial_mock(model)
    _read_device(model, PORT, base_1ext)

    _wait_modify_response(
        page,
        lambda: _open_quick_card(page, "blanking-power"),
        match=lambda mods: bool(mods and mods[0]["type"] == "program_timing"),
    )

    def _add_4k120_did():
        page.locator("#wiz-blank-width").fill("3840")
        page.locator("#wiz-blank-height").fill("2160")
        page.locator("#wiz-blank-hz").fill("120")
        page.locator("#guided-inline-settings").get_by_role(
            "button", name="Tight reduced blanking (CVT-RB2)", exact=True
        ).click()

    _, added_resp = _wait_modify_response(
        page,
        _add_4k120_did,
        match=lambda mods: bool(
            mods
            and mods[0]["type"] == "program_timing"
            and mods[0]["params"].get("width") == 3840
            and mods[0]["params"].get("method") == "cvt-rb2"
        ),
    )
    assert len(bytes.fromhex(added_resp["edid_hex"])) == 384
    page.locator("#guided-inline-apply:enabled").wait_for()
    page.locator("#guided-inline-apply").click()
    page.locator("#guided-inline-panel").wait_for(state="hidden")
    candidate_384_hex = page.evaluate("() => EDIDWIZ.workspace.snapshot().data.edid_hex")
    assert len(bytes.fromhex(candidate_384_hex)) == 384

    page.locator("#guided-trial-btn").click()
    modal = page.locator("#modal-root[open]")
    modal.wait_for()
    modal.locator("#trial-allow-experimental").check()
    with page.expect_response("**/api/write"):
        modal.locator("#start-display-trial").click()
    page.locator("#trial-dialog[open]").wait_for()
    with page.expect_response("**/api/trial"):
        page.locator('#trial-dialog button[data-decision="undo"]').click()
    page.locator("#trial-dialog", has_text="restored the previous EDID settings").wait_for()
    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")

    # Reset back to 256-byte 1-extension original, then reload 384-byte candidate from Probe log.
    page.locator("#guided-reset-btn").click()
    page.locator("#modal-root[open]").get_by_role("button", name="Reset", exact=True).click()
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=base_1ext.hex())

    page.locator("#probe-log-btn").click()
    dlg = page.locator("#probe-log-dialog[open]")
    dlg.wait_for()
    with page.expect_response("**/api/modify") as reload_info:
        dlg.locator(".probe-log-load-btn").first.click()
    assert reload_info.value.status == 200
    page.locator("#probe-log-dialog").wait_for(state="hidden")
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=candidate_384_hex)
    reloaded_meta = page.evaluate(
        """() => {
            const d = EDIDWIZ.workspace.snapshot().data;
            return {origins: d.blockOrigins, excluded: d.excludedProperties};
        }"""
    )
    assert reloaded_meta["origins"] == [1, None]
    assert reloaded_meta["excluded"] == {}

    _assert_clean(model, console_errors)


def test_probe_log_rebind_warning_and_cross_connector_fallback(display_page):  # noqa: F811
    """Cover kept-trial rebind warning preservation (C1.15, C2.10) and cross-connector offline fallback (D1.10)."""
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)

    # 1. Preserving rebindCurrent warning after a kept trial when DRM reports the kept EDID (C1.15, C2.10).
    _install_trial_mock(model, update_device_on_keep=True)
    kept_hex = _apply_hlg_edit(model)
    page.locator("#guided-trial-btn").click()
    modal = page.locator("#modal-root[open]")
    modal.wait_for()
    with page.expect_response("**/api/write"):
        modal.locator("#start-display-trial").click()
    page.locator("#trial-dialog[open]").wait_for()
    with page.expect_response("**/api/trial"):
        page.locator('#trial-dialog button[data-decision="keep"]:not([disabled])').click()
    page.locator("#trial-dialog", has_text="temporary override was kept").wait_for()
    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")
    assert model.devices[PORT] == bytes.fromhex(kept_hex)

    page.locator("#guided-reset-btn").click()
    page.locator("#modal-root[open]").get_by_role("button", name="Reset", exact=True).click()
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=DISPLAY.hex())

    page.locator("#probe-log-btn").click()
    dlg = page.locator("#probe-log-dialog[open]")
    dlg.wait_for()
    with page.expect_response(f"**/api/read/{PORT}"):
        dlg.locator(".probe-log-load-btn").first.click()
    page.locator("#probe-log-dialog").wait_for(state="hidden")
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=kept_hex)
    page.locator("#warning-text", has_text=f"The EDID on {PORT} changed").wait_for(state="visible")
    page.locator("#status-text", has_text="Loaded probe candidate copy into editor.").wait_for(state="visible")
    assert page.evaluate("() => EDIDWIZ.workspace.isBound()") is False
    assert page.locator("#guided-trial-btn").is_disabled()
    assert page.locator("#guided-persist-btn").is_disabled()

    # 2. Cross-connector offline fallback loads via /api/parse and disables Test/Install (D1.10, C1.15).
    page.locator("#guided-reset-btn").click()
    page.locator("#modal-root[open]").get_by_role("button", name="Reset", exact=True).click()
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=DISPLAY.hex())
    _read_device(model, ALT, _edid_8bpc_roomy_cta())
    assert page.evaluate("() => EDIDWIZ.workspace.snapshot().origin.connector") == ALT

    page.locator("#probe-log-btn").click()
    dlg.wait_for()
    with page.expect_response("**/api/parse") as parse_info:
        dlg.locator(".probe-log-load-btn").first.click()
    assert parse_info.value.status == 200
    page.locator("#probe-log-dialog").wait_for(state="hidden")
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=kept_hex)
    assert page.evaluate("() => EDIDWIZ.workspace.snapshot().origin.connector") is None
    assert page.evaluate("() => EDIDWIZ.workspace.isBound()") is False
    page.locator("#status-text", has_text="offline file").wait_for(state="visible")
    page.locator("#workspace-source", has_text="Offline file").wait_for(state="attached")
    assert page.locator("#guided-trial-btn").is_disabled()
    assert page.locator("#guided-persist-btn").is_disabled()
    assert page.locator("#mod-write-btn").is_disabled()
    assert page.locator("#mod-persist-btn").is_disabled()

    _assert_clean(model, console_errors)


def test_probe_log_scorecard_dedupe_load_export_and_clear(display_page):  # noqa: F811
    model = display_page
    page = model.page
    console_errors = _track_console_errors(page)
    source_raw = _with_distinct_serial(DISPLAY, numeric=0x5A6B7C8D, ascii_serial="SN90421PRIV")
    _set_device_edid(model, PORT, source_raw)
    _install_trial_mock(
        model,
        signal_after={
            "connector": PORT,
            "connected": True,
            "enabled": True,
            "width": 3840,
            "height": 2160,
            "refresh_hz": 120.0,
            "bpc": 10,
            "pixel_format": "RGB",
            "link_rate": "FRL5 (40 Gbit/s)",
            "link_status": "Good",
            "dsc_active": True,
            "summary": "3840×2160 @ 120.00 Hz · 10-bit RGB · FRL5 · DSC on",
        },
    )
    edited_hex = _apply_hlg_edit(model)

    page.locator("#guided-trial-btn").click()
    page.locator("#modal-root[open]").wait_for()
    with page.expect_response("**/api/write"):
        page.locator("#start-display-trial").click()
    page.locator("#trial-dialog[open]").wait_for()
    with page.expect_response("**/api/trial"):
        page.locator('#trial-dialog button[data-decision="keep"]:not([disabled])').click()
    page.locator("#trial-dialog", has_text="temporary override was kept").wait_for()
    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")

    # Poll /api/trials again for the same settled trial to verify deduplication.
    with page.expect_response("**/api/trials"):
        page.locator("#trial-status-btn").click()
    page.locator("#trial-dialog[open]").wait_for()
    page.locator("#trial-dialog").get_by_role("button", name="Close", exact=True).click()
    page.locator("#trial-dialog").wait_for(state="hidden")

    assert page.locator("#probe-log-btn").inner_text() == "Probe log (1)"
    page.locator("#probe-log-btn").click()
    dlg = page.locator("#probe-log-dialog[open]")
    dlg.wait_for()

    headers = dlg.locator(".probe-log-table thead th").all_text_contents()
    assert headers == ["#", "Edit", "Outcome", "Negotiated signal", "Link / DSC", "Actions"]
    rows = dlg.locator(".probe-log-table tbody tr.probe-log-row")
    assert rows.count() == 1
    row_text = rows.first.inner_text()
    assert "Kept" in row_text
    assert "DSC on" in row_text
    assert "FRL5 (40 Gbit/s)" in row_text

    # Close, reset working copy back to original, then reload candidate from More -> Probe log.
    dlg.get_by_role("button", name="Close", exact=True).click()
    page.locator("#probe-log-dialog").wait_for(state="hidden")
    page.locator("#guided-reset-btn").click()
    page.locator("#modal-root[open]").get_by_role("button", name="Reset", exact=True).click()
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=source_raw.hex())

    open_header_menu_item(page, "#more-probe-log-btn")
    dlg.wait_for()
    assert page.locator("#more-probe-log-btn").text_content() == "Probe log (1)"
    with page.expect_response("**/api/modify"):
        dlg.locator(".probe-log-load-btn").click()
    page.locator("#probe-log-dialog").wait_for(state="hidden")
    page.wait_for_function("hex => EDIDWIZ.workspace.snapshot()?.data.edid_hex === hex", arg=edited_hex)

    # Reopen, export JSON without any API request, parse & verify privacy (D1.2).
    page.locator("#probe-log-btn").click()
    dlg.wait_for()
    api_count = len(model.requests)
    with page.expect_download() as dl_info:
        dlg.locator("#probe-log-export-btn").click()
    assert dl_info.value.suggested_filename == "probe-log.json"
    assert len(model.requests) == api_count

    raw_export = Path(dl_info.value.path()).read_text(encoding="utf-8")
    exported = json.loads(raw_export)
    assert exported["version"] == 1
    assert exported["includes_raw_edid"] is False
    assert exported["count"] == 1
    assert len(exported["entries"]) == 1
    entry = exported["entries"][0]
    assert entry["seq"] == 1
    assert entry["trial_id"] == "probe-trial-1"
    assert entry["connector"] == PORT
    assert entry["state"] == "kept"
    assert entry["outcome"] == "Kept"
    assert entry["dsc"] is True
    assert entry["edid_sha256"] == hashlib.sha256(bytes.fromhex(edited_hex)).hexdigest()
    assert entry["original_sha256"] == hashlib.sha256(source_raw).hexdigest()
    assert entry["signal_summary"]
    assert entry["link_summary"]
    assert entry["diff_summary"]
    assert entry["timestamp"]
    assert "edid_hex" not in entry
    assert "original_hex" not in entry
    assert "edid_hex" not in raw_export
    assert "original_hex" not in raw_export
    assert source_raw.hex() not in raw_export.lower()
    assert edited_hex.lower() not in raw_export.lower()
    assert "8d7c6b5a" not in raw_export.lower()
    assert str(0x5A6B7C8D) not in raw_export
    assert "SN90421PRIV" not in raw_export
    assert b"SN90421PRIV".hex() not in raw_export.lower()
    parsed_src = parse_edid(source_raw)
    if parsed_src.base.monitor_serial:
        assert parsed_src.base.monitor_serial not in raw_export
        assert parsed_src.base.monitor_serial.encode("ascii").hex() not in raw_export.lower()

    # Clear log requires explicit confirmation in #modal-root[open] (C1.32).
    dlg.locator("#probe-log-clear-btn").click()
    confirm_modal = page.locator("#modal-root[open]")
    confirm_modal.wait_for()
    assert dlg.locator(".probe-log-table tbody tr.probe-log-row").count() == 1
    confirm_modal.get_by_role("button", name="Cancel", exact=True).click()
    page.locator("#modal-root").wait_for(state="hidden")
    assert dlg.locator(".probe-log-table tbody tr.probe-log-row").count() == 1

    dlg.locator("#probe-log-clear-btn").click()
    confirm_modal.wait_for()
    assert dlg.locator(".probe-log-table tbody tr.probe-log-row").count() == 1
    confirm_modal.locator("#probe-log-clear-confirm-btn").click()
    page.locator("#modal-root").wait_for(state="hidden")
    dlg.locator(".probe-log-table tbody", has_text="No display trials recorded").wait_for()

    assert dlg.locator(".probe-log-table tbody tr.probe-log-row").count() == 0
    assert "No display trials recorded" in dlg.locator(".probe-log-table tbody").inner_text()
    assert dlg.locator("#probe-log-export-btn").is_disabled()
    assert dlg.locator("#probe-log-clear-btn").is_disabled()
    assert page.locator("#probe-log-btn").inner_text() == "Probe log"
    dlg.get_by_role("button", name="Close", exact=True).click()
    page.locator("#probe-log-dialog").wait_for(state="hidden")

    _assert_clean(model, console_errors)
