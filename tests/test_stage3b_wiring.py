"""Integration tests for Stage 3B Lane 4: exports, dispatch, preview, diff, review, web, and CLI wiring."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from edid_wizard import _cli_files, modifier
from edid_wizard.diff import compare_documents
from edid_wizard.editor import (
    MAX_PLAN_BYTES,
    OperationError,
    edit_document,
    parse_operations,
    preview_timing,
    review_document,
)
from edid_wizard.layout import encode_cta, pack_cta
from edid_wizard.modifier import PlannedTiming, move_video_encoding, plan_timing, quantize_displayid_luminance
from edid_wizard.modifier._parameters import parameters
from edid_wizard.modifier.dispatch import MODIFIER_REGISTRY, apply_modification_from_op, apply_modifications_from_args
from edid_wizard.modifier.goals import cap_refresh
from edid_wizard.parser import parse_edid
from tests.test_signal_limits_checks import FULL_HD, cta, displayid, edid


def _dtd(
    pixel_clock_khz: int,
    h_active: int,
    h_blank: int,
    v_active: int,
    v_blank: int,
    *,
    h_fp: int = 16,
    h_sync: int = 32,
    v_fp: int = 3,
    v_sync: int = 5,
    h_size_mm: int = 530,
    v_size_mm: int = 300,
) -> bytes:
    """Encode an 18-byte progressive separate-sync DTD."""
    buf = bytearray(18)
    buf[0:2] = (pixel_clock_khz // 10).to_bytes(2, "little")
    buf[2] = h_active & 0xFF
    buf[3] = h_blank & 0xFF
    buf[4] = ((h_active >> 8) << 4) | (h_blank >> 8)
    buf[5] = v_active & 0xFF
    buf[6] = v_blank & 0xFF
    buf[7] = ((v_active >> 8) << 4) | (v_blank >> 8)
    buf[8] = h_fp & 0xFF
    buf[9] = h_sync & 0xFF
    buf[10] = ((v_fp & 0x0F) << 4) | (v_sync & 0x0F)
    buf[11] = (
        (((h_fp >> 8) & 3) << 6)
        | (((h_sync >> 8) & 3) << 4)
        | (((v_fp >> 4) & 3) << 2)
        | ((v_sync >> 4) & 3)
    )
    buf[12] = h_size_mm & 0xFF
    buf[13] = v_size_mm & 0xFF
    buf[14] = ((h_size_mm >> 8) << 4) | (v_size_mm >> 8)
    buf[15] = 0
    buf[16] = 0
    buf[17] = 0x1E
    return bytes(buf)


def _edid_with_vblank(v_blank: int) -> bytes:
    # 148.5 MHz, h_total = 2000: v_blank=9 -> 121.2 us (error), v_blank=16 -> 215.5 us (warning).
    extra = _dtd(148_500, 1920, 80, 1080, v_blank)
    return edid(timings=(FULL_HD, extra))


def test_modifier_reexports_and_registry() -> None:
    assert modifier.move_video_encoding is move_video_encoding
    assert modifier.plan_timing is plan_timing
    assert modifier.PlannedTiming is PlannedTiming
    assert modifier.quantize_displayid_luminance is quantize_displayid_luminance
    assert "move_video_encoding" in MODIFIER_REGISTRY
    spec = MODIFIER_REGISTRY["move_video_encoding"]
    assert spec.section == "cta"
    assert spec.error_label == "Move video encoding"
    assert "_" not in MODIFIER_REGISTRY["set_cta_header"].error_label
    assert "CTA" in MODIFIER_REGISTRY["set_cta_header"].error_label


def test_parameters_error_messages_list_valid_keys_and_timing_deltas() -> None:
    with pytest.raises(ValueError) as exc_info:
        parameters(modifier.set_model_code, {"bogus_key": 1})
    msg = str(exc_info.value)
    assert "set_model_code" not in msg
    assert "Valid parameters:" in msg
    assert "model_code" in msg

    with pytest.raises(ValueError) as row_exc:
        parameters(
            modifier.set_standard_timings,
            {"timings": [{"h_active": 1280, "aspect_ratio": "16:9", "extra_field": 1}]},
        )
    row_msg = str(row_exc.value)
    assert "missing refresh_rate" in row_msg
    assert "unexpected extra_field" in row_msg

    with pytest.raises(ValueError) as type_exc:
        parameters(modifier.cap_refresh, {"max_hz": "120"})
    assert "must be int" in str(type_exc.value)


def test_dispatch_errors_are_clear_and_hide_python_internals() -> None:
    source = edid(cta(), displayid("81 00 02 41 10"))
    doc = parse_edid(source)

    with pytest.raises(ValueError) as header_exc:
        apply_modification_from_op(
            doc,
            {"type": "set_cta_header", "extension": 2, "collection": 0, "params": {"ycbcr444": True}},
        )
    header_msg = str(header_exc.value)
    assert "CTA header flags" in header_msg
    assert "nested DisplayID CTA collection" in header_msg

    with pytest.raises(ValueError) as unknown_exc:
        apply_modification_from_op(doc, {"type": "nonexistent_edit", "params": {}})
    assert "edid-wizard catalog" in str(unknown_exc.value)
    assert str(unknown_exc.value).startswith("Unknown modification type")

    with pytest.raises(ValueError) as vrr_exc:
        apply_modifications_from_args(
            parse_edid(edid(cta())),
            argparse.Namespace(vrr_min=48, vrr_max=120),
        )
    vrr_msg = str(vrr_exc.value)
    assert "VRR requires HF-VSDB" in vrr_msg
    assert "HDMI Forum block" in vrr_msg
    assert "add_hdmi_forum" in vrr_msg

    multi_cta = parse_edid(edid(cta(), cta()))
    with pytest.raises(ValueError) as ext_exc:
        apply_modifications_from_args(multi_cta, argparse.Namespace(add_resolution="1920x1080@60", target="cta"))
    assert "--extension N" in str(ext_exc.value)

    damaged = bytearray(edid(cta()))
    damaged[-1] ^= 1
    with pytest.raises(ValueError) as bad_ext_exc:
        apply_modifications_from_args(
            parse_edid(bytes(damaged)),
            argparse.Namespace(add_resolution="1920x1080@60", target="cta", extension=1),
        )
    assert "readable" in str(bad_ext_exc.value)
    assert "checksum" in str(bad_ext_exc.value).lower()

    with pytest.raises(ValueError) as flag_exc:
        apply_modifications_from_args(doc, argparse.Namespace(profile=1, bitrate=640))
    assert "--profile" in str(flag_exc.value)
    assert "--bitrate" in str(flag_exc.value)
    assert "--add-audio" in str(flag_exc.value)


def test_strict_json_reports_nonfinite_token_and_utf8_byte_count() -> None:
    for token in ("NaN", "Infinity", "-Infinity"):
        with pytest.raises(ValueError) as exc_info:
            parse_operations(f'[{{"params":{{"x":{token}}}}}]')
        assert token in str(exc_info.value)

    oversized = "é" * (MAX_PLAN_BYTES // 2 + 10)
    expected_bytes = len(oversized.encode("utf-8"))
    assert expected_bytes > MAX_PLAN_BYTES
    with pytest.raises(ValueError) as size_exc:
        parse_operations(oversized)
    assert str(expected_bytes) in str(size_exc.value)
    assert str(MAX_PLAN_BYTES) in str(size_exc.value)


def test_reset_error_suggests_copy_alternatives() -> None:
    from edid_wizard.editor import edit_with_origins

    source = edid(cta("41 10"))
    other = edid(cta("41 04"))
    with pytest.raises(OperationError) as exc_info:
        edit_with_origins(
            source,
            [{"type": "edit_list", "params": {"group": "extensions", "action": "reset", "source": other.hex()}}],
            original=source,
        )
    msg = str(exc_info.value)
    assert "copy_resolutions" in msg or "copy_extension" in msg


def test_preview_timing_delegates_to_plan_timing_and_includes_resolved_metadata(lg_g4_raw: bytes) -> None:
    preview = preview_timing(
        lg_g4_raw,
        {"type": "program_timing", "params": {"width": 1920, "height": 1080, "refresh_hz": 60, "target": "base"}},
    )
    for key in (
        "resolved_target",
        "resolved_extension_index",
        "resolved_method",
        "created_displayid",
        "constraint_issues",
        "auto_notes",
        "edit_refresh_hz",
        "refresh_rate",
        "frame_rate",
    ):
        assert key in preview
    assert preview["resolved_target"] == "base"
    assert preview["resolved_method"] == "cvt-rb2"
    assert preview["created_displayid"] is False
    assert isinstance(preview["constraint_issues"], list)
    assert isinstance(preview["auto_notes"], list)

    with pytest.raises(ValueError) as wrong_op:
        preview_timing(lg_g4_raw, {"type": "set_model_code", "params": {"model_code": 1}})
    assert "program_timing" not in str(wrong_op.value)

    # Preview and edit_document must share identical error text from plan_timing.
    for params in (
        {"width": 1920, "height": 1080, "refresh_hz": 60, "target": "bogus"},
        {"width": 1920, "height": 1080, "refresh_hz": 60, "position": 0, "replace_index": 0},
    ):
        op = {"type": "program_timing", "params": params}
        with pytest.raises(ValueError) as prev_exc:
            preview_timing(lg_g4_raw, op)
        with pytest.raises(OperationError) as edit_exc:
            edit_document(lg_g4_raw, [op])
        assert str(prev_exc.value) == edit_exc.value.reason


def test_diff_reports_cta_non_dtd_descriptors_alongside_other_cta_edits() -> None:
    desc_fa = b"\x00\x00\x00\xfa\x00" + b"\x61\x4f" + b"\x01\x01" * 5 + b"\x0a"  # 1024x768@75
    desc_f7 = b"\x00\x00\x00\xf7\x00\x0a" + bytes([0x80]) + bytes(11)  # Established III bit 0
    desc_f8 = b"\x00\x00\x00\xf8\x00\x01" + bytes([0x67, 0x14, 0x44]) + bytes(9)  # 720p@75 16:9
    cta_raw = pack_cta(cta(), [encode_cta(2, bytes([118]))], [desc_fa, desc_f7, desc_f8])
    orig = parse_edid(edid(cta_raw))
    capped = cap_refresh(orig, 60)
    report = compare_documents(orig, capped)
    fields = [row["field"] for row in report["field_diffs"]]
    assert any("video_data_block" in f for f in fields)
    assert any(".descriptors[0]" in f for f in fields)
    assert any(".descriptors[1]" in f for f in fields)
    assert any(".descriptors[2]" in f for f in fields)


def test_review_document_reports_structured_tiers_and_signal_stress() -> None:
    from tests.test_signal_limits_checks import limits

    span = limits()
    original = edid(span=span, continuous=True)
    hard_fail = edid(timings=(FULL_HD, _dtd(148_500, 1920, 80, 1080, 9)), span=span, continuous=True)
    warn_only = edid(timings=(FULL_HD, _dtd(148_500, 1920, 80, 1080, 16)), span=span, continuous=True)

    review_err = review_document(original, hard_fail)
    assert review_err["can_draft"] is True
    assert review_err["valid_export"] is True
    assert review_err["can_activate"] is False
    assert review_err["ok_for_supervised_trial"] is True
    assert review_err["signal_stress_errors"]
    assert any(item["severity"] == "error" for item in review_err["signal_stress"])
    assert any("vertical blanking" in msg for msg in review_err["activation_errors"])
    assert review_err["trial_confirmable_issues"]
    for key in (
        "draft_issues",
        "export_issues",
        "activation_issues",
        "trial_confirmable_issues",
        "ok_for_supervised_trial",
        "signal_stress",
        "signal_stress_errors",
        "signal_stress_warnings",
        "categorized_observations",
    ):
        assert key in review_err

    review_override = review_document(original, hard_fail, allow_trial_overrides=True)
    assert review_override["can_activate"] is True
    assert review_override["signal_stress_errors"]

    review_warn = review_document(original, warn_only)
    assert review_warn["can_activate"] is True
    assert not review_warn["signal_stress_errors"]
    assert review_warn["signal_stress_warnings"]


def test_cli_validate_reports_signal_stress_and_observation_categories(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    lg_g4_raw: bytes,
) -> None:
    orig_path = tmp_path / "orig.bin"
    bad_path = tmp_path / "tight.bin"
    orig_path.write_bytes(edid())
    bad_path.write_bytes(_edid_with_vblank(9))

    args_json = argparse.Namespace(
        command="validate",
        file=str(bad_path),
        original=str(orig_path),
        input_format="bin",
        json=True,
    )
    assert _cli_files.cmd_validate(args_json) == 1
    result: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert result["ok"] is False
    assert result["signal_stress_errors"]
    assert any(item["severity"] == "error" for item in result["signal_stress"])
    assert isinstance(result["categorized_observations"], list)
    assert any("vertical blanking" in issue for issue in result["issues"])

    lg_path = tmp_path / "lg.bin"
    lg_path.write_bytes(lg_g4_raw)
    args_text = argparse.Namespace(command="validate", file=str(lg_path), input_format="bin", json=False)
    assert _cli_files.cmd_validate(args_text) == 0
    text = capsys.readouterr().out
    assert "Note:" in text
    assert "Warning:" in text


def test_web_modify_formats_single_and_multistep_operation_errors(lg_g4_raw: bytes) -> None:
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    client = authenticated_client(create_app())

    single = client.post(
        "/api/modify",
        json={
            "edid_hex": lg_g4_raw.hex(),
            "modifications": [{"type": "set_model_code", "params": {"bogus": 1}}],
        },
    )
    assert single.status_code == 400
    s_data = single.get_json()
    assert not s_data["error"].startswith("Operation 1")
    assert s_data["operation_index"] == 1
    assert s_data["operation_type"] == "set_model_code"
    assert "set_model_code" not in s_data["error"]

    multi = client.post(
        "/api/modify",
        json={
            "edid_hex": lg_g4_raw.hex(),
            "modifications": [
                {"type": "set_serial_number", "params": {"serial": 42}},
                {"type": "set_cta_header", "params": {"bogus": 1}},
            ],
        },
    )
    assert multi.status_code == 400
    m_data = multi.get_json()
    assert "Operation 2 (Set CTA header):" in m_data["error"]
    assert "set_cta_header" not in m_data["error"]
    assert m_data["operation_index"] == 2
    assert m_data["operation_type"] == "set_cta_header"
    assert m_data["applied_before_error"] == ["set_serial_number"]
    assert m_data["committed"] is False


def test_step4b_review_and_preview_regressions() -> None:
    from edid_wizard.editor import preview_timing as _preview
    from edid_wizard.layout import encode_displayid
    from tests.test_displayid_records import _TIMING
    from tests.test_signal_limits_checks import limits

    # P0 #4: export trial_confirmable (DSC 1.2) must still run validate_candidate_report.
    hdmi = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44"))
    forum = encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 20 00 00 00 83 25 3f"))
    span = bytearray(limits(low=24, high=144, h_low=15, h_high=255, mhz=2500))
    span[4] |= 0x08
    span[8] = 300 - 255  # 8K60 h_rate is 264 kHz
    orig = edid(
        pack_cta(cta(), [encode_cta(2, bytes([16])), hdmi, forum], [], flags=0x30),
        span=bytes(span), continuous=True,
    )
    cand = edid(
        pack_cta(cta(), [encode_cta(2, bytes([16, 199])), hdmi, forum], [], flags=0x30),
        span=bytes(span), continuous=True,
    )
    rev = review_document(orig, cand, allow_trial_overrides=False)
    assert rev["trial_confirmable_issues"]
    assert rev["ok_for_supervised_trial"] is True

    # P2 #10: preview_timing and edit_document agree on Type VII rev 0 -> 2 ycbcr420 switch.
    did_raw = edid(displayid(encode_displayid(0x22, 0, _TIMING).hex()))
    op = {
        "type": "program_timing",
        "params": {
            "width": 1920, "height": 1080, "refresh_hz": 60,
            "target": "displayid", "replace_index": 0, "ycbcr420": True, "preferred": False,
        },
    }
    prev = _preview(did_raw, op)
    assert prev["revision"] == 2
    assert prev["ycbcr420"] is True
    assert prev["preferred"] is False
    applied = edit_document(did_raw, [op]).displayid.timings[0]
    assert (applied.revision, applied.ycbcr420, applied.preferred) == (2, True, False)
