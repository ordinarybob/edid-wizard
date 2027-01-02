"""One explicit edit registry for the CLI, operation plans and browser."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..parser import EdidData
from ..parser._common import AUDIO_FORMAT_NAMES, SPEAKER_LAYOUTS, SPEAKERS
from ..parser.cta import forum_version_issue
from . import (
    add_audio_format,
    add_detailed_timing,
    add_displayid_timing,
    add_extension,
    add_hdmi_forum,
    add_hdmi_support,
    add_localized_table,
    add_resolution_preset,
    add_video_mode,
    cap_refresh,
    copy_extension,
    copy_resolutions,
    edit_list,
    edit_record,
    force_rgb_444,
    insert_cta_block,
    limit_color_depth,
    move_audio_format,
    move_cta_timing,
    move_detailed_timing,
    move_displayid_descriptor,
    move_displayid_timing,
    move_extension,
    move_video_encoding,
    move_video_mode,
    program_timing,
    remove_audio_format,
    remove_cta_timing,
    remove_detailed_timing,
    remove_display_descriptor,
    remove_displayid_descriptor,
    remove_displayid_timing,
    remove_extension,
    remove_hdr_vendor_block,
    remove_localized_table,
    remove_video_mode,
    set_allm,
    set_audio_format,
    set_base_features,
    set_block_map,
    set_chromaticity,
    set_colorimetry,
    set_cta_header,
    set_cta_type7,
    set_cta_type8,
    set_cta_type10,
    set_cvt_timings,
    set_detailed_timing,
    set_display_color_management,
    set_display_device,
    set_display_range_limits,
    set_display_text,
    set_display_transfer,
    set_displayid_adaptive_sync,
    set_displayid_brightness,
    set_displayid_codes,
    set_displayid_compact_timing,
    set_displayid_formula,
    set_displayid_interface,
    set_displayid_parameters,
    set_displayid_product_identity,
    set_displayid_product_type,
    set_displayid_range,
    set_displayid_tiled_topology,
    set_displayid_timing,
    set_dolby_audio,
    set_dolby_vision,
    set_dsc_1p2,
    set_dsc_frl_rate,
    set_dsc_max_chunk_bytes,
    set_dsc_max_slices,
    set_established_timings,
    set_established_timings_iii,
    set_extension_override,
    set_fapa,
    set_freesync_range,
    set_hdmi_3d,
    set_hdmi_audio,
    set_hdmi_content_types,
    set_hdmi_deep_color,
    set_hdmi_forum_features,
    set_hdmi_latency,
    set_hdmi_physical_address,
    set_hdmi_tmds_clock,
    set_hdmi_vics,
    set_hdr10_plus,
    set_hdr_dynamic,
    set_hdr_static,
    set_infoframes,
    set_localized_strings,
    set_manufacturer_id,
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_model_code,
    set_monitor_name,
    set_monitor_serial,
    set_native_video_resolution,
    set_property_inclusion,
    set_room_configuration,
    set_serial_number,
    set_speaker_allocation,
    set_speaker_locations,
    set_standard_timings,
    set_video_capability,
    set_video_formats,
    set_video_mode,
    set_video_preferences,
    set_vrr_goal,
    set_vrr_range,
    set_y420_capability_map,
    set_y420_video_modes,
    strip_audio_for_bandwidth,
    unlock_color_depth,
)
from ._common import EXTENSION_TAG_NAMES
from ._parameters import Setter, parameters

CliApply = Callable[[Any, EdidData], "dict[str, Any] | None"]

_LABEL_TOKENS: dict[str, str] = {
    "cta": "CTA",
    "hdmi": "HDMI",
    "hf": "HF",
    "hdr": "HDR",
    "hdr10": "HDR10",
    "vrr": "VRR",
    "dsc": "DSC",
    "frl": "FRL",
    "tmds": "TMDS",
    "allm": "ALLM",
    "fapa": "FAPA",
    "vics": "VICs",
    "vic": "VIC",
    "dtd": "DTD",
    "dtds": "DTDs",
    "cvt": "CVT",
    "displayid": "DisplayID",
    "y420": "YCbCr 4:2:0",
    "rgb": "RGB",
    "444": "4:4:4",
    "3d": "3D",
    "1p2": "1.2",
    "iii": "III",
    "vsdb": "VSDB",
    "freesync": "FreeSync",
    "dolby": "Dolby",
    "edid": "EDID",
    "vtb": "VTB",
    "id": "ID",
    "type7": "Type VII",
    "type8": "Type VIII",
    "type10": "Type X",
    "bt2020": "BT.2020",
}


def _human_op_label(name: str) -> str:
    words = [_LABEL_TOKENS.get(part, part) for part in name.split("_") if part]
    if not words:
        return name
    words[0] = words[0][0].upper() + words[0][1:]
    return " ".join(words)


@dataclass(frozen=True)
class ModifierSpec:
    setter_fn: Setter
    section: str
    cli_apply: CliApply | None = None

    @property
    def name(self) -> str:
        return self.setter_fn.__name__

    @property
    def error_label(self) -> str:
        return _human_op_label(self.name)

    def web_apply(self, params: dict[str, Any], _edid: EdidData) -> dict[str, Any]:
        return parameters(self.setter_fn, params, label=self.error_label)


def _bool_val(s: str) -> bool:
    if s.lower() == "on":
        return True
    if s.lower() == "off":
        return False
    raise ValueError(f"Expected 'on' or 'off', got {s!r}")


def _kv_to_kwargs(arg_list: list[str], allowed_keys: set[str]) -> dict[str, str]:
    """Parse ``["key=val", ...]`` (including comma-separated pairs) strictly: typo keys raise."""
    result: dict[str, str] = {}
    for raw_item in arg_list:
        parts = raw_item.split(",") if "," in raw_item else [raw_item]
        for item in parts:
            if "=" not in item:
                raise ValueError(f"Expected KEY=VALUE format, got {item!r}")
            k, v = item.split("=", 1)
            if k not in allowed_keys:
                valid = ", ".join(sorted(allowed_keys))
                raise ValueError(f"Unknown key {k!r}; valid keys are: {valid}")
            if k in result:
                raise ValueError(f"Repeated key {k!r}")
            result[k] = v
    return result


def _kv_bools(arg: list[str], allowed: set[str]) -> dict[str, bool]:
    return {k: _bool_val(v) for k, v in _kv_to_kwargs(arg, allowed).items()}


def _parse_resolution_spec(spec: str) -> tuple[int, int, float]:
    m = re.fullmatch(r"([0-9]+)x([0-9]+)@([0-9]+(?:\.[0-9]+)?)", spec)
    if not m:
        raise ValueError(
            f"Resolution must be WIDTHxHEIGHT@REFRESH (e.g. 1920x1080@60), got {spec!r}"
        )
    return int(m.group(1)), int(m.group(2)), float(m.group(3))


# ---------------------------------------------------------------------------
# CLI adapter factories — encapsulate the common shapes so registry entries
# stay declarative.
# ---------------------------------------------------------------------------

def _cli_simple(attr: str, kwarg: str, coerce: Callable[[Any], Any] = lambda v: v) -> CliApply:
    """Single optional flag -> single kwarg (skip when None)."""
    def adapter(args: Any, _edid: EdidData) -> dict[str, Any] | None:
        v = getattr(args, attr, None)
        if v is None:
            return None
        return {kwarg: coerce(v)}
    return adapter


def _cli_onoff(attr: str, kwarg: str = "enabled") -> CliApply:
    """``--foo on|off`` -> ``foo_kwarg=bool``."""
    def adapter(args: Any, _edid: EdidData) -> dict[str, Any] | None:
        v = getattr(args, attr, None)
        if v is None:
            return None
        return {kwarg: _bool_val(v)}
    return adapter


def _cli_kv_bools(
    attr: str,
    allowed: set[str],
    *,
    remap: dict[str, str] | None = None,
) -> CliApply:
    """``--foo k=on k=off ...`` -> setter kwargs (with optional key rename).

    The CLI's short keys (e.g. ``dc_30``) sometimes differ from the
    setter's keyword names (``dc_30bit``); ``remap`` lets a spec spell
    out only the deltas while shared keys pass through unchanged.
    """
    def adapter(args: Any, _edid: EdidData) -> dict[str, Any] | None:
        arg = getattr(args, attr, None)
        if not arg:
            return None
        parsed = _kv_bools(arg, allowed)
        if remap is None:
            return parsed
        return {remap.get(k, k): v for k, v in parsed.items()}
    return adapter


# ---------------------------------------------------------------------------
# Knob-specific CLI adapters (where the shape doesn't fit a factory)
# ---------------------------------------------------------------------------

def _cli_base_features(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    keys = ("screen_width", "screen_height", "gamma", "digital_bit_depth")
    if all(getattr(args, k, None) is None for k in keys):
        return None
    return {
        "screen_width_cm": getattr(args, "screen_width", None),
        "screen_height_cm": getattr(args, "screen_height", None),
        "gamma": getattr(args, "gamma", None),
        "digital_bit_depth": getattr(args, "digital_bit_depth", None),
    }


def _cli_vrr(args: Any, edid: EdidData) -> dict[str, Any] | None:
    if getattr(args, "vrr_min", None) is None and getattr(args, "vrr_max", None) is None:
        return None
    if edid.cta is None or edid.cta.hf_vsdb is None:
        raise ValueError(
            "VRR requires HF-VSDB (HDMI Forum block) in this EDID. "
            "Add one first with add_hdmi_forum (or the HDMI Forum section in the web editor)."
        )
    hf = edid.cta.hf_vsdb
    if issue := forum_version_issue(hf.version):
        raise ValueError(issue)
    return {
        "min_hz": args.vrr_min if args.vrr_min is not None else hf.vrr_min_hz,
        "max_hz": args.vrr_max if args.vrr_max is not None else hf.vrr_max_hz,
    }


def _normalize_audio_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


_AUDIO_CODEC_ALIASES: dict[str, int] = {
    _normalize_audio_key(label): code for code, label in AUDIO_FORMAT_NAMES.items()
}
_AUDIO_CODEC_ALIASES.update({
    "pcm": 1,
    "ac3": 2,
    "dd": 2,
    "mpeg1": 3,
    "mpeg2": 5,
    "aac": 6,
    "aaclc": 6,
    "eac3": 10,
    "ddplus": 10,
    "ddp": 10,
    "dtshd": 11,
    "truehd": 12,
    "mat": 12,
    "wmapro": 14,
    "ext": 15,
})


def _parse_audio_format(token: str) -> int:
    raw = token.strip()
    try:
        return int(raw, 0)
    except ValueError:
        pass
    key = _normalize_audio_key(raw)
    if key in _AUDIO_CODEC_ALIASES:
        return _AUDIO_CODEC_ALIASES[key]
    valid = ", ".join(f"{code} ({name})" for code, name in AUDIO_FORMAT_NAMES.items())
    raise ValueError(f"Unknown audio format {token!r}. Use a CTA code (1-15) or codec name: {valid}")


def _cli_add_audio(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    if getattr(args, "add_audio", None) is None:
        return None
    format_code = _parse_audio_format(args.add_audio[0])
    channels = None if args.add_audio[1] == "none" else int(args.add_audio[1])
    rates = [float(r) for r in args.add_audio[2].split(",")]
    bit_depths = (
        [int(b) for b in args.bit_depths.split(",")]
        if getattr(args, "bit_depths", None) is not None
        else None
    )
    result: dict[str, Any] = {
        "format_code": format_code,
        "channels": channels,
        "sample_rates_khz": rates,
        "max_bitrate_kbps": getattr(args, "bitrate", None),
        "bit_depths": bit_depths,
    }
    for key in ("format_flags", "level"):
        if getattr(args, key, None) is not None:
            result[key] = getattr(args, key)
    profile = getattr(args, "profile", None)
    if profile is not None:
        result["profile"] = int(profile)
    fce = getattr(args, "format_code_extension", None)
    if fce is not None:
        result["format_code_extension"] = int(fce)
    return result


def _cli_video_capability(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    arg = getattr(args, "video_capability", None)
    if not arg:
        return None
    kv = _kv_to_kwargs(arg, {"ce", "it", "pt", "qs", "qy"})
    return {
        "ce_overunderscan": int(kv["ce"]) if "ce" in kv else None,
        "it_overunderscan": int(kv["it"]) if "it" in kv else None,
        "pt_overunderscan": int(kv["pt"]) if "pt" in kv else None,
        "qs": _bool_val(kv["qs"]) if "qs" in kv else None,
        "qy": _bool_val(kv["qy"]) if "qy" in kv else None,
    }


def _cli_hdr_static(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    eotf_raw = getattr(args, "hdr_eotf", None)
    meta = getattr(args, "hdr_metadata_type1", None)
    max_lum = getattr(args, "hdr_max_luminance", None)
    avg_lum = getattr(args, "hdr_max_frame_avg_luminance", None)
    min_lum = getattr(args, "hdr_min_luminance", None)
    if not (eotf_raw or meta is not None
            or max_lum is not None or avg_lum is not None or min_lum is not None):
        return None
    bools = _kv_bools(eotf_raw, {"sdr", "hdr", "pq", "hlg"}) if eotf_raw else {}
    return {
        "eotf_sdr": bools.get("sdr"),
        "eotf_hdr": bools.get("hdr"),
        "eotf_pq": bools.get("pq"),
        "eotf_hlg": bools.get("hlg"),
        "metadata_type1": meta == "on" if meta is not None else None,
        "max_luminance_cd_m2": max_lum,
        "max_frame_avg_luminance_cd_m2": avg_lum,
        "min_luminance_cd_m2": min_lum,
    }


def _cli_speaker_allocation(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    speaker = getattr(args, "speaker", None)
    layout = getattr(args, "speaker_layout", None)
    if not speaker and layout is None:
        return None
    if speaker and layout is not None:
        raise ValueError("Choose either --speaker or --speaker-layout, not both")
    if layout is not None:
        if not isinstance(layout, str) or layout not in SPEAKER_LAYOUTS:
            raise ValueError(f"Unknown speaker layout {layout!r}; valid layouts: {', '.join(SPEAKER_LAYOUTS)}")
        return {"layout": layout}
    if speaker is None:
        return None
    return _kv_bools(speaker, _SPEAKERS)


def _cli_cap_refresh(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    max_hz = getattr(args, "cap_refresh", None)
    if max_hz is None:
        return None
    return {"max_hz": max_hz, "strict": bool(getattr(args, "cap_refresh_strict", False))}


def _cli_vrr_goal(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    span = getattr(args, "vrr_goal", None)
    if span is None:
        return None
    if len(span) != 2:
        raise ValueError("--vrr-goal requires MIN and MAX refresh rates in Hz")
    return {
        "min_hz": span[0],
        "max_hz": span[1],
        "cap_refresh_first": bool(getattr(args, "vrr_goal_cap_refresh", False)),
    }


def _cli_limit_color_depth(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    max_bpc = getattr(args, "limit_color_depth", None)
    if max_bpc is None:
        return None
    return {
        "max_bpc": max_bpc,
        "remove_dolby_vision": bool(getattr(args, "remove_dolby_vision", False)),
    }


def _cli_add_resolution(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    spec = getattr(args, "add_resolution", None)
    if spec is None:
        return None
    width, height, refresh = _parse_resolution_spec(spec)
    return {
        "width": width,
        "height": height,
        "refresh_hz": refresh,
        "method": getattr(args, "method", None) or "auto",
        "interlaced": getattr(args, "interlaced", False),
        "video_optimized": getattr(args, "video_optimized", False),
        "target": getattr(args, "target", None) or "auto",
    }


def _cli_remove_dtd(args: Any, _edid: EdidData) -> dict[str, Any] | None:
    idx = getattr(args, "remove_dtd", None)
    if idx is None:
        return None
    return {"index": idx, "target": getattr(args, "target", None) or "base"}


# Order matters only for legacy flags. Free space before allocating replacement
# rows. Plans always execute in the order specified by their author.
_SPEAKERS = set(SPEAKERS)
_CLI: dict[Setter, CliApply] = {
    limit_color_depth: _cli_limit_color_depth,
    set_vrr_goal: _cli_vrr_goal,
    cap_refresh: _cli_cap_refresh,
    set_manufacturer_id: _cli_simple("manufacturer_id", "manufacturer_id"),
    set_model_code: _cli_simple("model_code", "model_code"),
    set_serial_number: _cli_simple("serial", "serial"),
    set_monitor_name: _cli_simple("monitor_name", "name"),
    set_base_features: _cli_base_features,
    set_max_frl_rate: _cli_simple("frl_rate", "new_frl_rate"),
    set_vrr_range: _cli_vrr,
    set_dsc_1p2: _cli_onoff("dsc"),
    set_allm: _cli_onoff("allm"),
    set_fapa: _cli_onoff("fapa"),
    set_max_tmds_character_rate: _cli_simple("tmds_rate", "rate_mhz"),
    set_dsc_max_slices: _cli_simple("dsc_max_slices", "slices"),
    set_dsc_max_chunk_bytes: _cli_simple("dsc_max_chunk", "chunk_kb"),
    set_dsc_frl_rate: _cli_simple("dsc_frl_rate", "rate"),
    set_hdmi_physical_address: _cli_simple("hdmi_address", "address"),
    set_hdmi_deep_color: _cli_kv_bools(
        "hdmi_deep_color", {"dc_30", "dc_36", "dc_48", "dc_y444"},
        remap={"dc_30": "dc_30bit", "dc_36": "dc_36bit", "dc_48": "dc_48bit"},
    ),
    set_hdmi_tmds_clock: _cli_simple("hdmi_tmds_clock", "clock_mhz"),
    set_hdmi_content_types: _cli_kv_bools("hdmi_content_type", {"graphics", "photo", "cinema", "game"}),
    set_speaker_allocation: _cli_speaker_allocation,
    set_hdr_static: _cli_hdr_static,
    set_colorimetry: _cli_kv_bools("colorimetry", {
        "xvycc601", "xvycc709", "sycc601", "opycc601", "oprgb", "bt2020_cycc", "bt2020_ycc", "bt2020_rgb",
        "md0", "default_rgb", "srgb", "ictcp", "dci_p3",
    }),
    set_video_capability: _cli_video_capability,
    add_audio_format: _cli_add_audio,
    remove_audio_format: _cli_simple("remove_audio", "index"),
    program_timing: _cli_add_resolution,
    remove_detailed_timing: _cli_remove_dtd,
}

_GROUPS: dict[str, tuple[Setter, ...]] = {
    "document": (
        limit_color_depth,
        set_vrr_goal,
        cap_refresh,
        force_rgb_444,
        unlock_color_depth,
        remove_hdr_vendor_block,
        strip_audio_for_bandwidth,
        copy_extension,
        edit_list,
        copy_resolutions,
        set_block_map,
        add_localized_table, set_localized_strings, remove_localized_table,
        add_extension, move_extension, remove_extension, set_extension_override, insert_cta_block, edit_record,
    ),
    "base": (
        set_manufacturer_id, set_model_code, set_serial_number, set_monitor_name, set_monitor_serial,
        set_property_inclusion, set_display_text, remove_display_descriptor, set_base_features, set_chromaticity,
        set_display_color_management,
        set_display_range_limits, set_established_timings, set_established_timings_iii,
    ),
    "timing": (
        remove_detailed_timing, set_detailed_timing, add_detailed_timing, move_detailed_timing,
        set_standard_timings, set_cvt_timings, add_resolution_preset, program_timing,
    ),
    "cta": (
        set_display_transfer,
        set_display_device,
        set_dolby_audio,
        set_hdr10_plus,
        set_infoframes,
        remove_cta_timing,
        move_cta_timing,
        set_cta_type10,
        set_cta_type8,
        set_cta_type7,
        set_hdr_dynamic,
        set_y420_video_modes,
        set_y420_capability_map,
        set_video_preferences,
        set_native_video_resolution,
        set_video_mode,
        set_video_formats,
        move_video_encoding,
        move_video_mode,
        set_speaker_locations,
        set_room_configuration,
        set_hdmi_audio,
        set_audio_format,
        move_audio_format,
        set_dolby_vision,
        set_freesync_range,
        set_hdmi_3d,
        set_hdmi_vics,
        set_hdmi_forum_features,
        add_hdmi_forum,
        add_hdmi_support,
        remove_audio_format, remove_video_mode, set_cta_header,
        set_max_frl_rate, set_vrr_range, set_dsc_1p2, set_allm, set_fapa, set_max_tmds_character_rate,
        set_dsc_max_slices, set_dsc_max_chunk_bytes, set_dsc_frl_rate, set_hdmi_physical_address,
        set_hdmi_deep_color, set_hdmi_tmds_clock, set_hdmi_content_types, set_hdmi_latency,
        set_speaker_allocation, set_hdr_static, set_colorimetry, set_video_capability,
        add_audio_format, add_video_mode,
    ),
    "displayid": (
        remove_displayid_descriptor,
        move_displayid_descriptor,
        set_displayid_compact_timing,
        set_displayid_formula,
        set_displayid_adaptive_sync,
        set_displayid_range,
        set_displayid_interface,
        set_displayid_product_type,
        set_displayid_codes,
        set_displayid_tiled_topology,
        set_displayid_parameters,
        set_displayid_brightness,
        move_displayid_timing,
        remove_displayid_timing,
        add_displayid_timing, set_displayid_product_identity, set_displayid_timing,
    ),
}
MODIFIER_REGISTRY = {
    fn.__name__: ModifierSpec(fn, section, _CLI.get(fn)) for section, functions in _GROUPS.items() for fn in functions
}
_TAGS = {"cta": 2, "displayid": 0x70, "vtb": 0x10}


def iter_modifier_specs() -> list[ModifierSpec]:
    return list(MODIFIER_REGISTRY.values())


def _select(
    edid: EdidData, section: str, params: dict[str, Any], index: int | None,
) -> EdidData:
    target = params.get("target", "base") if section == "timing" else section
    if not isinstance(target, str):
        raise ValueError("Target must be a timing list name: base, cta, vtb, displayid, or auto")
    if section == "timing" and "extension_index" in params:
        if index is not None:
            raise ValueError(
                "Choose the source extension only once "
                "(do not pass both --extension / top-level extension and extension_index)"
            )
        index = params["extension_index"]
    if target == "auto":
        if index is None:
            return edid
        ext = edid.extension(index)
        if ext.error or ext.tag not in _TAGS.values():
            actual_tag = EXTENSION_TAG_NAMES.get(ext.tag, f"unknown tag 0x{ext.tag:02X}")
            detail = f": {ext.error}" if ext.error else f" (found {actual_tag})"
            raise ValueError(f"Extension {index} is not a readable timing extension{detail}")
        params["extension_index"] = index
        return edid.with_extension(index) if ext.tag in (2, 0x70) else edid
    if target not in _TAGS:
        if index is not None:
            raise ValueError(
                f"Target '{target}' cannot use --extension N "
                "(only cta, vtb, displayid, and auto select an extension block)"
            )
        return edid
    tag = _TAGS[target]
    if index is None:
        matches = [e.index for e in edid.extensions if e.tag == tag]
        if len(matches) > 1:
            raise ValueError(
                f"Multiple {target.upper()} extensions found ({matches}). "
                f"Choose a physical {target} extension with --extension N (or set top-level 'extension' in a plan)"
            )
        if not matches:
            hint = (
                "add_extension(edid, 'cta') or insert_cta_block"
                if target == "cta"
                else f"add_extension(edid, '{target}')"
            )
            raise ValueError(f"No {target.upper()} extension in this display. Add one first with {hint}")
        index = matches[0]
    ext = edid.extension(index)
    if ext.tag != tag or ext.error:
        actual_tag = EXTENSION_TAG_NAMES.get(ext.tag, f"unknown tag 0x{ext.tag:02X}")
        detail = f": {ext.error}" if ext.error else f" (found {actual_tag})"
        raise ValueError(f"Extension {index} is not a readable {target.upper()} section{detail}")
    if section == "timing":
        params["extension_index"] = index
    return edid.with_extension(index) if tag in (2, 0x70) else edid


def apply_modifications_from_args(
    edid: EdidData, args: Any,
    on_error: Callable[[Setter, str, dict[str, Any]], EdidData] | None = None,
) -> EdidData:
    """Apply unordered legacy flags as one edit. No side effects."""
    index = getattr(args, "extension", None)
    used = False
    # Removing the only base timing first would temporarily erase the required
    # preferred timing. Both flags share a destination, so replace it in place.
    # Longer lists retain their established remove-then-append order.
    replace_sole_base = (
        getattr(args, "remove_dtd", None) == 0 and getattr(args, "add_resolution", None) is not None
        and (getattr(args, "target", None) or "base") == "base" and len(edid.base.detailed_timings) == 1
    )
    if getattr(args, "cap_refresh", None) is None and getattr(args, "cap_refresh_strict", False):
        raise ValueError("--cap-refresh-strict requires --cap-refresh")
    if getattr(args, "vrr_goal", None) is None and getattr(args, "vrr_goal_cap_refresh", False):
        raise ValueError("--vrr-goal-cap-refresh requires --vrr-goal")
    if getattr(args, "limit_color_depth", None) is None and getattr(args, "remove_dolby_vision", False):
        raise ValueError("--remove-dolby-vision requires --limit-color-depth")
    audio_flags = (
        ("profile", "--profile"),
        ("format_code_extension", "--format-code-extension"),
        ("bit_depths", "--bit-depths"),
        ("bitrate", "--bitrate"),
        ("format_flags", "--format-flags"),
        ("level", "--level"),
    )
    used_audio_flags = [flag for attr, flag in audio_flags if getattr(args, attr, None) is not None]
    if getattr(args, "add_audio", None) is None and used_audio_flags:
        raise ValueError(f"{', '.join(used_audio_flags)} require --add-audio")
    for spec in iter_modifier_specs():
        if spec.cli_apply is None or (replace_sole_base and spec.setter_fn is remove_detailed_timing):
            continue
        source = edid
        if spec.section == "cta" and index is not None and edid.extension(index).tag == 2:
            source = edid.with_extension(index)
        kwargs = spec.cli_apply(args, source)
        if kwargs is None:
            continue
        if replace_sole_base and spec.setter_fn is program_timing:
            kwargs["replace_index"] = 0
            kwargs["target"] = "base"
        kwargs = {k: v for k, v in kwargs.items() if v is not None or k == "channels"}
        if spec.section in ("cta", "timing"):
            source = _select(edid, spec.section, kwargs, index)
            used = True
        if on_error is not None:
            edid = on_error(spec.setter_fn, spec.error_label, kwargs)
        else:
            edid = spec.setter_fn(source, **kwargs)
    if index is not None and not used:
        raise ValueError(
            f"No operation used --extension {index}. Specify a CTA, VTB, or DisplayID edit "
            f"(for example --add-resolution with --target cta/displayid, or an audio/HDMI/VRR flag) "
            f"or omit --extension {index}."
        )
    return edid


def apply_modification_from_op(edid: EdidData, mod: dict[str, Any]) -> EdidData:
    """Execute one typed operation on its explicitly selected physical section."""
    if not isinstance(mod, dict):
        raise ValueError("Expected an operation object with type, params, and optional extension or collection")
    extra_keys = sorted(set(mod) - {"type", "params", "extension", "collection"})
    if extra_keys:
        raise ValueError(
            f"Unexpected operation field(s): {', '.join(extra_keys)}. "
            "Allowed fields are: type, params, extension, collection"
        )
    name = mod.get("type")
    if not isinstance(name, str) or name not in MODIFIER_REGISTRY:
        raise ValueError(f"Unknown modification type: {name!r}. Run 'edid-wizard catalog' to list supported operations")
    params = mod.get("params", {})
    if not isinstance(params, dict) or any(not isinstance(k, str) for k in params):
        raise ValueError("Operation 'params' must be a JSON object mapping parameter names to values")
    if "extension" in mod and type(mod["extension"]) is not int:
        raise ValueError("Operation 'extension' must be a physical block number (integer)")
    spec = MODIFIER_REGISTRY[name]
    kwargs = spec.web_apply(params, edid)
    if "collection" in mod:
        if spec.setter_fn is set_cta_header:
            raise ValueError(
                "CTA header flags apply to the physical CTA extension, not a nested DisplayID CTA collection; "
                "omit 'collection' or target the physical CTA extension with 'extension'"
            )
        if spec.section != "cta":
            raise ValueError(
                f"'{spec.error_label}' does not operate on a nested DisplayID CTA collection; omit 'collection'"
            )
        if "extension" not in mod:
            raise ValueError(
                "A nested DisplayID CTA collection edit requires 'extension' set to the DisplayID block number"
            )
        source = edid.with_cta_collection(mod["extension"], mod["collection"])
    else:
        source = _select(edid, spec.section, kwargs, mod.get("extension"))
    try:
        return spec.setter_fn(source, **kwargs)
    except OverflowError as exc:
        raise ValueError(
            f"Invalid parameters for {spec.error_label}: a numeric value is outside the supported range"
        ) from exc
    except TypeError as exc:
        raise ValueError(
            f"Invalid parameters for {spec.error_label}: parameter types or arguments do not match "
            "the operation schema (run 'edid-wizard catalog --json' to inspect expected types)"
        ) from exc
