"""
EDID Wizard Web UI — Flask application with EDID display and modification APIs.

Safety: No hardware writes are performed. Modifications operate on in-memory
EDID data only. Export returns binary for the user to apply externally.
All endpoints return JSON error objects on failure.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from flask import Flask, Response, jsonify, request, send_from_directory

from edid_wizard.modifier import (
    add_audio_format,
    add_resolution_preset,
    insert_cta_block,
    remove_audio_format,
    remove_video_mode,
    serialize,
    set_allm,
    set_base_features,
    set_colorimetry,
    set_display_range_limits,
    set_dsc_1p2,
    set_dsc_frl_rate,
    set_dsc_max_chunk_bytes,
    set_dsc_max_slices,
    set_established_timings,
    set_fapa,
    set_hdmi_content_types,
    set_hdmi_deep_color,
    set_hdmi_physical_address,
    set_hdmi_tmds_clock,
    set_hdr_static,
    set_manufacturer_id,
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_model_code,
    set_monitor_name,
    set_serial_number,
    set_speaker_allocation,
    set_video_capability,
    set_vrr_range,
)
from edid_wizard.parser import EdidData, parse_edid
from edid_wizard.parser.cta import resolve_vic
from edid_wizard.system import list_drm_connectors, read_edid_from_drm


def edid_to_dict(edid: EdidData) -> dict[str, Any]:
    """Convert an EdidData dataclass tree to a JSON-serializable dict.

    Handles bytes (-> hex strings), nested dataclasses, lists, and None.
    """
    return _convert(edid)  # type: ignore[return-value]


def _convert(obj: Any) -> Any:
    """Recursively convert dataclass / bytes / primitive to JSON-safe form."""
    if obj is None:
        return None
    if isinstance(obj, bytes):
        return obj.hex()
    if isinstance(obj, (str, int, float, bool)):
        return obj
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        result: dict[str, Any] = {}
        for f in dataclasses.fields(obj):
            result[f.name] = _convert(getattr(obj, f.name))
        return result
    if isinstance(obj, list):
        return [_convert(item) for item in obj]
    if isinstance(obj, dict):
        return {str(k): _convert(v) for k, v in obj.items()}
    # Fallback — repr
    return repr(obj)


def _hex_dump(data: bytes) -> list[dict[str, str]]:
    """Build a hex dump as a list of {offset, hex, ascii} dicts."""
    lines: list[dict[str, str]] = []
    for offset in range(0, len(data), 16):
        chunk = data[offset : offset + 16]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in chunk)
        lines.append(
            {"offset": f"{offset:04X}", "hex": hex_part, "ascii": ascii_part}
        )
    return lines


def _enrich_video_modes(parsed: dict[str, Any]) -> None:
    """Add resolved resolution info to video data block entries in-place."""
    cta = parsed.get("cta")
    if cta is None:
        return
    vdb = cta.get("video_data_block")
    if not vdb:
        return
    for svd in vdb:
        vic = svd.get("vic")
        if vic is not None:
            res = resolve_vic(vic)
            if res is not None:
                svd["resolution"] = {
                    "width": res.width,
                    "height": res.height,
                    "refresh_hz": res.refresh_hz,
                    "interlaced": res.interlaced,
                }


def _build_response(edid: EdidData) -> dict[str, Any]:
    """Build the full JSON response for a parsed EDID."""
    parsed = edid_to_dict(edid)
    _enrich_video_modes(parsed)
    return {
        "parsed": parsed,
        "hex_dump": _hex_dump(edid.raw),
        "warnings": list(edid.parse_warnings),
        "size_bytes": len(edid.raw),
        "block_count": len(edid.raw) // 128,
    }


def create_app() -> Flask:
    """Create and configure the Flask application."""
    app = Flask(
        __name__,
        static_folder="static",
        template_folder="templates",
    )

    @app.route("/")
    def index():  # type: ignore[no-untyped-def]
        """Serve the single-page application."""
        return send_from_directory(app.template_folder, "index.html")  # type: ignore[arg-type]

    @app.route("/api/connectors")
    def api_connectors():  # type: ignore[no-untyped-def]
        """List available DRM connectors."""
        try:
            connectors = list_drm_connectors()
            return jsonify({"connectors": connectors})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route("/api/read/<connector>", methods=["POST"])
    def api_read(connector: str):  # type: ignore[no-untyped-def]
        """Read and parse EDID from a DRM connector."""
        try:
            raw = read_edid_from_drm(connector)
        except FileNotFoundError as e:
            return jsonify({"error": str(e)}), 404
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

        try:
            edid = parse_edid(raw)
        except ValueError as e:
            return jsonify({"error": f"Parse error: {e}"}), 400

        return jsonify(_build_response(edid))

    @app.route("/api/parse", methods=["POST"])
    def api_parse():  # type: ignore[no-untyped-def]
        """Parse an uploaded EDID binary file."""
        if "file" not in request.files:
            return jsonify({"error": "No file uploaded"}), 400

        f = request.files["file"]
        if f.filename == "":
            return jsonify({"error": "No file selected"}), 400

        data = f.read()
        if len(data) == 0:
            return jsonify({"error": "Uploaded file is empty"}), 400

        try:
            edid = parse_edid(data)
        except ValueError as e:
            return jsonify({"error": f"Parse error: {e}"}), 400

        return jsonify(_build_response(edid))

    @app.route("/api/status")
    def api_status():  # type: ignore[no-untyped-def]
        """Return system status: connector count, connected displays."""
        try:
            connectors = list_drm_connectors()
            connected: list[dict[str, str]] = []
            for c in connectors:
                try:
                    raw = read_edid_from_drm(c)
                    edid = parse_edid(raw)
                    connected.append(
                        {
                            "connector": c,
                            "manufacturer": edid.base.manufacturer_id,
                            "model_code": str(edid.base.model_code),
                            "monitor_name": edid.base.monitor_name or "",
                        }
                    )
                except (FileNotFoundError, ValueError):
                    pass
            return jsonify(
                {
                    "connector_count": len(connectors),
                    "connected_displays": connected,
                }
            )
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    # ------------------------------------------------------------------
    # Modification dispatch table
    # ------------------------------------------------------------------

    def _apply_modification(edid: EdidData, mod: dict[str, Any]) -> EdidData:
        """Apply a single modification dict to an EdidData, return new EdidData."""
        mod_type = mod.get("type")
        params = mod.get("params", {})

        if mod_type == "set_manufacturer_id":
            return set_manufacturer_id(edid, params["manufacturer_id"])
        elif mod_type == "set_model_code":
            return set_model_code(edid, int(params["model_code"]))
        elif mod_type == "set_serial_number":
            return set_serial_number(edid, int(params["serial"]))
        elif mod_type == "set_monitor_name":
            return set_monitor_name(edid, params["name"])
        elif mod_type == "set_base_features":
            kwargs: dict[str, Any] = {}
            if "screen_width_cm" in params:
                kwargs["screen_width_cm"] = int(params["screen_width_cm"])
            if "screen_height_cm" in params:
                kwargs["screen_height_cm"] = int(params["screen_height_cm"])
            if "gamma" in params:
                kwargs["gamma"] = float(params["gamma"])
            return set_base_features(edid, **kwargs)
        elif mod_type == "set_display_range_limits":
            kwargs = {}
            for key in ("min_v_rate_hz", "max_v_rate_hz", "min_h_rate_khz",
                        "max_h_rate_khz", "max_pixel_clock_mhz"):
                if key in params:
                    kwargs[key] = int(params[key])
            return set_display_range_limits(edid, **kwargs)
        elif mod_type == "set_established_timings":
            return set_established_timings(edid, params["timings"])
        elif mod_type == "set_max_frl_rate":
            return set_max_frl_rate(edid, int(params["new_frl_rate"]))
        elif mod_type == "set_vrr_range":
            return set_vrr_range(edid, int(params["min_hz"]), int(params["max_hz"]))
        elif mod_type == "set_dsc_1p2":
            return set_dsc_1p2(edid, bool(params["enabled"]))
        elif mod_type == "set_allm":
            return set_allm(edid, bool(params["enabled"]))
        elif mod_type == "set_fapa":
            return set_fapa(edid, bool(params["enabled"]))
        elif mod_type == "set_max_tmds_character_rate":
            return set_max_tmds_character_rate(edid, int(params["rate_mhz"]))
        elif mod_type == "set_dsc_max_slices":
            return set_dsc_max_slices(edid, int(params["slices"]))
        elif mod_type == "set_dsc_max_chunk_bytes":
            return set_dsc_max_chunk_bytes(edid, int(params["chunk_kb"]))
        elif mod_type == "set_dsc_frl_rate":
            return set_dsc_frl_rate(edid, int(params["rate"]))
        elif mod_type == "set_hdmi_physical_address":
            return set_hdmi_physical_address(edid, params["address"])
        elif mod_type == "set_hdmi_deep_color":
            kwargs = {}
            for key in ("dc_30bit", "dc_36bit", "dc_48bit", "dc_y444"):
                if key in params:
                    kwargs[key] = bool(params[key])
            return set_hdmi_deep_color(edid, **kwargs)
        elif mod_type == "set_hdmi_tmds_clock":
            return set_hdmi_tmds_clock(edid, int(params["clock_mhz"]))
        elif mod_type == "set_hdmi_content_types":
            kwargs = {}
            for key in ("graphics", "photo", "cinema", "game"):
                if key in params:
                    kwargs[key] = bool(params[key])
            return set_hdmi_content_types(edid, **kwargs)
        elif mod_type == "set_speaker_allocation":
            kwargs = {}
            for key in ("fl_fr", "lfe", "fc", "bl_br", "bc", "flc_frc", "rlc_rrc"):
                if key in params:
                    kwargs[key] = bool(params[key])
            return set_speaker_allocation(edid, **kwargs)
        elif mod_type == "set_hdr_static":
            kwargs = {}
            for key in ("eotf_sdr", "eotf_hdr", "eotf_pq", "eotf_hlg"):
                if key in params:
                    kwargs[key] = bool(params[key])
            return set_hdr_static(edid, **kwargs)
        elif mod_type == "set_colorimetry":
            kwargs = {}
            for key in ("bt2020_rgb", "bt2020_ycc", "dci_p3"):
                if key in params:
                    kwargs[key] = bool(params[key])
            return set_colorimetry(edid, **kwargs)
        elif mod_type == "set_video_capability":
            kwargs = {}
            for key in ("ce_overunderscan", "it_overunderscan", "pt_overunderscan"):
                if key in params:
                    kwargs[key] = int(params[key])
            for key in ("qs", "qy"):
                if key in params:
                    kwargs[key] = bool(params[key])
            return set_video_capability(edid, **kwargs)
        elif mod_type == "add_audio_format":
            add_kwargs: dict[str, Any] = {
                "format_code": int(params["format_code"]),
                "channels": int(params["channels"]),
                "sample_rates_khz": [int(r) for r in params["sample_rates_khz"]],
            }
            if "max_bitrate_kbps" in params:
                add_kwargs["max_bitrate_kbps"] = int(params["max_bitrate_kbps"])
            if "bit_depths" in params:
                add_kwargs["bit_depths"] = [int(d) for d in params["bit_depths"]]
            return add_audio_format(edid, **add_kwargs)
        elif mod_type == "remove_audio_format":
            return remove_audio_format(edid, int(params["index"]))
        elif mod_type == "remove_video_mode":
            return remove_video_mode(edid, int(params["vic"]))
        elif mod_type == "add_resolution_preset":
            return add_resolution_preset(
                edid,
                int(params["width"]),
                int(params["height"]),
                float(params["refresh_hz"]),
                method=params.get("method", "cvt-rb2"),
                target=params.get("target", "base"),
            )
        elif mod_type == "insert_cta_block":
            return insert_cta_block(edid)
        else:
            raise ValueError(f"Unknown modification type: {mod_type!r}")

    # ------------------------------------------------------------------
    # POST /api/modify — apply modifications to EDID
    # ------------------------------------------------------------------

    @app.route("/api/modify", methods=["POST"])
    def api_modify():  # type: ignore[no-untyped-def]
        """Apply a sequence of modifications to an EDID hex string."""
        body = request.get_json(silent=True)
        if body is None:
            return jsonify({"error": "Request body must be JSON"}), 400

        edid_hex = body.get("edid_hex")
        if not edid_hex:
            return jsonify({"error": "Missing edid_hex field"}), 400

        modifications = body.get("modifications", [])
        if not isinstance(modifications, list):
            return jsonify({"error": "modifications must be a list"}), 400

        try:
            raw = bytes.fromhex(edid_hex)
        except ValueError:
            return jsonify({"error": "Invalid hex string in edid_hex"}), 400

        try:
            edid = parse_edid(raw)
        except ValueError as e:
            return jsonify({"error": f"Parse error: {e}"}), 400

        applied: list[str] = []
        for i, mod in enumerate(modifications):
            try:
                edid = _apply_modification(edid, mod)
                applied.append(mod.get("type", f"step_{i}"))
            except (ValueError, KeyError, TypeError) as e:
                return jsonify({
                    "error": f"Modification {i} ({mod.get('type', '?')}): {e}",
                    "applied_before_error": applied,
                }), 400

        response = _build_response(edid)
        response["edid_hex"] = serialize(edid).hex()
        response["applied"] = applied
        return jsonify(response)

    # ------------------------------------------------------------------
    # POST /api/diff — field-by-field comparison of two EDID hex strings
    # ------------------------------------------------------------------

    @app.route("/api/diff", methods=["POST"])
    def api_diff():  # type: ignore[no-untyped-def]
        """Return a field-by-field diff between two EDID hex strings."""
        body = request.get_json(silent=True)
        if body is None:
            return jsonify({"error": "Request body must be JSON"}), 400

        original_hex = body.get("original_hex", "")
        modified_hex = body.get("modified_hex", "")

        if not original_hex or not modified_hex:
            return jsonify({"error": "Both original_hex and modified_hex required"}), 400

        try:
            orig_raw = bytes.fromhex(original_hex)
            mod_raw = bytes.fromhex(modified_hex)
        except ValueError:
            return jsonify({"error": "Invalid hex string"}), 400

        try:
            orig_edid = parse_edid(orig_raw)
            mod_edid = parse_edid(mod_raw)
        except ValueError as e:
            return jsonify({"error": f"Parse error: {e}"}), 400

        orig_dict = edid_to_dict(orig_edid)
        mod_dict = edid_to_dict(mod_edid)

        diffs = _compute_diff(orig_dict, mod_dict)

        # Byte-level diff
        byte_changes: list[dict[str, Any]] = []
        min_len = min(len(orig_raw), len(mod_raw))
        for offset in range(min_len):
            if orig_raw[offset] != mod_raw[offset]:
                byte_changes.append({
                    "offset": f"0x{offset:04X}",
                    "original": f"0x{orig_raw[offset]:02X}",
                    "modified": f"0x{mod_raw[offset]:02X}",
                })

        return jsonify({
            "field_diffs": diffs,
            "byte_changes": byte_changes,
            "total_field_changes": len(diffs),
            "total_byte_changes": len(byte_changes),
        })

    # ------------------------------------------------------------------
    # POST /api/export — download modified EDID as binary
    # ------------------------------------------------------------------

    @app.route("/api/export", methods=["POST"])
    def api_export():  # type: ignore[no-untyped-def]
        """Export an EDID hex string as a downloadable binary file."""
        body = request.get_json(silent=True)
        if body is None:
            return jsonify({"error": "Request body must be JSON"}), 400

        edid_hex = body.get("edid_hex", "")
        if not edid_hex:
            return jsonify({"error": "Missing edid_hex"}), 400

        try:
            raw = bytes.fromhex(edid_hex)
        except ValueError:
            return jsonify({"error": "Invalid hex string"}), 400

        return Response(
            raw,
            mimetype="application/octet-stream",
            headers={"Content-Disposition": "attachment; filename=edid-modified.bin"},
        )

    # ------------------------------------------------------------------
    # POST /api/import — upload binary file, return hex string
    # ------------------------------------------------------------------

    @app.route("/api/import", methods=["POST"])
    def api_import():  # type: ignore[no-untyped-def]
        """Accept a binary EDID file upload and return its hex string."""
        if "file" not in request.files:
            return jsonify({"error": "No file uploaded"}), 400

        f = request.files["file"]
        if f.filename == "":
            return jsonify({"error": "No file selected"}), 400

        data = f.read()
        if len(data) == 0:
            return jsonify({"error": "Uploaded file is empty"}), 400

        try:
            edid = parse_edid(data)
        except ValueError as e:
            return jsonify({"error": f"Parse error: {e}"}), 400

        response = _build_response(edid)
        response["edid_hex"] = data.hex()
        return jsonify(response)

    return app


def _compute_diff(
    orig: Any, modified: Any, path: str = ""
) -> list[dict[str, Any]]:
    """Recursively compare two dicts and return a list of field diffs."""
    diffs: list[dict[str, Any]] = []

    if isinstance(orig, dict) and isinstance(modified, dict):
        all_keys = set(list(orig.keys()) + list(modified.keys()))
        for key in sorted(all_keys):
            child_path = f"{path}.{key}" if path else key
            o_val = orig.get(key)
            m_val = modified.get(key)
            if o_val != m_val:
                if isinstance(o_val, dict) and isinstance(m_val, dict):
                    diffs.extend(_compute_diff(o_val, m_val, child_path))
                elif isinstance(o_val, list) and isinstance(m_val, list):
                    diffs.extend(_compute_diff_lists(o_val, m_val, child_path))
                else:
                    diffs.append({
                        "field": child_path,
                        "original": o_val,
                        "modified": m_val,
                    })
    elif orig != modified:
        diffs.append({"field": path or "(root)", "original": orig, "modified": modified})

    return diffs


def _compute_diff_lists(
    orig: list[Any], modified: list[Any], path: str
) -> list[dict[str, Any]]:
    """Compare two lists element-by-element."""
    diffs: list[dict[str, Any]] = []
    max_len = max(len(orig), len(modified))
    for i in range(max_len):
        child_path = f"{path}[{i}]"
        if i >= len(orig):
            diffs.append({"field": child_path, "original": None, "modified": modified[i]})
        elif i >= len(modified):
            diffs.append({"field": child_path, "original": orig[i], "modified": None})
        elif orig[i] != modified[i]:
            if isinstance(orig[i], dict) and isinstance(modified[i], dict):
                diffs.extend(_compute_diff(orig[i], modified[i], child_path))
            else:
                diffs.append({"field": child_path, "original": orig[i], "modified": modified[i]})
    return diffs


def main() -> None:
    """Launch the web UI on localhost:5000."""
    import webbrowser

    app = create_app()
    webbrowser.open("http://localhost:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)


if __name__ == "__main__":
    main()
