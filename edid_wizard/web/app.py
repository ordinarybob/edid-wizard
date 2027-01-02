"""Loopback EDID editor. Every outside effect revalidates the bytes displayed for review."""

from __future__ import annotations

import hashlib
import math
import os
import re
import shlex
import stat
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, TypeVar

from flask import Flask, Response, g, jsonify, render_template, request, session

from .. import _extra_bootloaders, _immutable, _polkit, _signal, backup, editor, interchange, persist, system
from .._diagnose import analyze_connector_bottlenecks
from .._errors import PersistError, format_empty_edid_error
from .._logging import get_logger
from .._modeset import ModeTarget, validate_mode_target
from .._naming import validate_connector
from ..diff import compare_documents
from ..format import hex_dump
from ..layout import EDID_HEADER
from ..modifier.cta import _decode_max_lum
from ..modifier.dispatch import MODIFIER_REGISTRY
from ..modifier.transfer import cru_extension_copy
from ..parser import EdidData, parse_edid
from ..parser._common import BIT_DEPTHS, SAMPLE_RATES_KHZ
from ..parser.cta import iter_vic_table, resolve_vic
from ..persist import cascade as _persist_cascade
from ..persist._state import admin_cli, digest, validate_delivery
from ..system import list_drm_connectors, read_edid_from_drm
from ..validation import DSC_SLICES, FRL_GBPS, validate_draft, validate_export
from ._http import (
    DELIVERY,
    Reviews,
    body,
    confirmed,
    conflict,
    describe_polkit_reason_safe,
    fields,
    flag,
    group_entries,
    hex_data,
    is_permission_error,
    owner,
    privilege_or_polkit,
    protect,
    sudo_remediation,
    use_polkit,
)
from ._http import LocalRequestHandler as LocalRequestHandler
from ._http import privilege as privilege
from ._lifecycle import ClientLifecycle, validate_client_id
from ._persistence import _installation_id, register_persistence
from ._trials import (
    Trial,
    Trials,
    merge_signal_readings_safe,
    read_local_compositor_signal,
)


def edid_to_dict(edid: EdidData) -> dict[str, Any]:
    """Preserve all nested physical sections, including repeats and byte arrays."""
    result: dict[str, Any] = editor._json_value(edid)
    _enrich_video_modes(result)
    return result


def _enrich_video_modes(parsed: dict[str, Any]) -> None:
    """Attach human-readable CTA mode names to the selected collection."""
    for svd in (parsed.get("cta") or {}).get("video_data_block", []):
        vic = svd.get("vic")
        resolution = resolve_vic(vic)
        if resolution is None:
            svd.update(description=f"VIC {vic} (not in CTA-861 table)", resolution=None)
            continue
        scan = "i" if resolution.interlaced else "p"
        svd.update(
            resolution={"width": resolution.width, "height": resolution.height,
                        "refresh_hz": resolution.refresh_hz, "interlaced": resolution.interlaced},
            description=f"{resolution.width}×{resolution.height}{scan} @ {resolution.refresh_hz:g} Hz",
        )


def _build_response(edid: EdidData) -> dict[str, Any]:
    """Report byte ranges with inclusive bounds in physical EDID order."""
    field_byte_ranges: dict[str, dict[str, int]] = {
        "Header": {"start": 0, "end": 7},
        "Manufacturer": {"start": 8, "end": 9},
        "Model Code": {"start": 10, "end": 11},
        "Serial": {"start": 12, "end": 15},
        "Manufacture Date": {"start": 16, "end": 17},
        "EDID Version": {"start": 18, "end": 19},
        "Video Input": {"start": 20, "end": 20},
        "Screen Size": {"start": 21, "end": 22},
        "Gamma": {"start": 23, "end": 23},
        "Features": {"start": 24, "end": 24},
        "Chromaticity": {"start": 25, "end": 34},
        "Established Timings": {"start": 35, "end": 37},
        "Standard Timings": {"start": 38, "end": 53},
        "DTD 1": {"start": 54, "end": 71},
        "DTD 2": {"start": 72, "end": 89},
        "Descriptor 3": {"start": 90, "end": 107},
        "Descriptor 4": {"start": 108, "end": 125},
        "Extension Count": {"start": 126, "end": 126},
        "Checksum": {"start": 127, "end": 127},
    }

    raw = edid.raw
    for block_idx in range(1, len(raw) // 128):
        block_start = block_idx * 128
        name = {2: "CTA", 0x10: "VTB", 0x70: "DisplayID", 0xF0: "Map"}.get(raw[block_start], "Extension")
        field_byte_ranges[f"{name} Block {block_idx}"] = {"start": block_start, "end": block_start + 127}

    return {
        "parsed": edid_to_dict(edid),
        "hex_dump": hex_dump(edid.raw),
        "warnings": list(edid.parse_warnings),
        "size_bytes": len(edid.raw),
        "block_count": len(edid.raw) // 128,
        "field_byte_ranges": field_byte_ranges,
    }


def _vic_ranges() -> list[list[int]]:
    codes = [vic for vic, _ in iter_vic_table()]
    if not codes:
        return []
    ranges: list[list[int]] = [[codes[0], codes[0]]]
    for code in codes[1:]:
        if code == ranges[-1][1] + 1:
            ranges[-1][1] = code
        else:
            ranges.append([code, code])
    return ranges


_VIC_RANGES = _vic_ranges()
_HDR_MAX_LUM_FLOOR = 50
_HDR_MAX_LUM_CEIL = _decode_max_lum(255)
_HDR_MIN_LUM_CEIL = _HDR_MAX_LUM_CEIL / 100
_DID_TYPE_VII_CLOCK_MAX = 1 << 24
_DID_TYPE_I_CLOCK_MAX = _DID_TYPE_VII_CLOCK_MAX * 10


# Read-only reference endpoint (/api/hw-limits) derived from modifier, parser,
# and validation constants; HTML templates do not duplicate these via data-limit-key.
# Presentation hints only. The editor checks dependent fields and the actual display.
# Bounds are inclusive unless marked exclusive. Ranges and values narrow the bounds.
HW_LIMITS: dict[str, dict[str, Any]] = {
    # -- Base block: identity (EDID 1.4) ----------------------------------
    "model_code": {"min": 0, "max": 65535, "recommended": 0, "unit": "uint16"},
    "serial_number": {"min": 0, "max": 4294967295, "recommended": 0, "unit": "uint32"},
    "monitor_name_length": {"min": 1, "max": 13, "recommended": 13, "unit": "printable ASCII characters"},
    "manufacturer_id_length": {"min": 3, "max": 3, "recommended": 3, "unit": "uppercase letters A-Z"},

    # -- Base block: display range limits (descriptor tag 0xFD) -----------
    "min_v_rate_hz": {"min": 1, "max": 510, "recommended": 24, "unit": "Hz (up to 255 before EDID 1.4)"},
    "max_v_rate_hz": {"min": 1, "max": 510, "recommended": 144, "unit": "Hz (up to 255 before EDID 1.4)"},
    "min_h_rate_khz": {"min": 1, "max": 510, "recommended": 15, "unit": "kHz (up to 255 before EDID 1.4)"},
    "max_h_rate_khz": {"min": 1, "max": 510, "recommended": 255, "unit": "kHz (up to 255 before EDID 1.4)"},
    "max_pixel_clock_mhz": {
        "min": 0.25, "max": 2550, "recommended": 600, "step": 0.25,
        "unit": "MHz (step 0.25 with CVT, otherwise 10..2550 in steps of 10)",
    },

    # -- Base block: chromaticity (10-bit fixed-point fractions) ----------
    "chromaticity_red_x": {"min": 0.0, "max": 1.0, "recommended": 0.640, "unit": "fraction"},
    "chromaticity_red_y": {"min": 0.0, "max": 1.0, "recommended": 0.330, "unit": "fraction"},
    "chromaticity_green_x": {"min": 0.0, "max": 1.0, "recommended": 0.300, "unit": "fraction"},
    "chromaticity_green_y": {"min": 0.0, "max": 1.0, "recommended": 0.600, "unit": "fraction"},
    "chromaticity_blue_x": {"min": 0.0, "max": 1.0, "recommended": 0.150, "unit": "fraction"},
    "chromaticity_blue_y": {"min": 0.0, "max": 1.0, "recommended": 0.060, "unit": "fraction"},
    "chromaticity_white_x": {"min": 0.0, "max": 1.0, "recommended": 0.3127, "unit": "fraction (D65)"},
    "chromaticity_white_y": {"min": 0.0, "max": 1.0, "recommended": 0.3290, "unit": "fraction (D65)"},

    # -- Base block: features ---------------------------------------------
    "screen_width_cm": {"min": 0, "max": 255, "recommended": 122, "unit": "cm"},
    "screen_height_cm": {"min": 0, "max": 255, "recommended": 69, "unit": "cm"},
    "gamma": {"min": 1.00, "max": 3.54, "recommended": 2.20, "step": 0.01, "unit": "gamma (step 0.01)"},
    "video_input_digital": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "standby_supported": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "suspend_supported": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "active_off_supported": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "srgb_default": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "preferred_native": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "continuous_frequency": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},

    # -- Base block: standard timings -------------------------------------
    "standard_timing_count": {"min": 0, "max": 8, "recommended": 8, "unit": "base block entries"},
    "standard_timing_h_active": {"min": 256, "max": 2288, "recommended": 1920, "step": 8, "unit": "pixels (step 8)"},
    "standard_timing_refresh_rate": {"min": 60, "max": 123, "recommended": 60, "unit": "Hz"},

    # -- EDID detailed timing descriptors ---------------------------------
    "pixel_clock_khz": {"min": 10, "max": 655350, "recommended": 594000, "step": 10, "unit": "kHz (step 10)"},
    "h_active": {"min": 1, "max": 4095, "recommended": 3840, "unit": "pixels"},
    "h_blanking": {"min": 1, "max": 4095, "recommended": 560, "unit": "pixels"},
    "h_front_porch": {"min": 0, "max": 1023, "recommended": 176, "unit": "pixels"},
    "h_sync_width": {"min": 1, "max": 1023, "recommended": 88, "unit": "pixels"},
    "v_active": {"min": 1, "max": 4095, "recommended": 2160, "unit": "lines"},
    "v_blanking": {"min": 1, "max": 4095, "recommended": 90, "unit": "lines"},
    "v_front_porch": {"min": 0, "max": 63, "recommended": 8, "unit": "lines"},
    "v_sync_width": {"min": 1, "max": 63, "recommended": 10, "unit": "lines"},
    "h_image_size_mm": {"min": 0, "max": 4095, "recommended": 1220, "unit": "mm"},
    "v_image_size_mm": {"min": 0, "max": 4095, "recommended": 690, "unit": "mm"},
    "h_sync_positive": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "v_sync_positive": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "interlaced": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},

    # -- CTA-861 video data block -----------------------------------------
    "vic": {
        "min": _VIC_RANGES[0][0], "max": _VIC_RANGES[-1][1], "recommended": 97, "ranges": _VIC_RANGES,
        "unit": "CTA-861-I VIC (1..127 or 193..219)",
    },
    "vic_native": {"min": 0, "max": 1, "recommended": 0, "unit": "bool (native flag only for VICs 1..64)"},
    "video_data_block_count": {"min": 0, "max": 31, "recommended": 16, "unit": "entries per video data block"},

    # -- CTA-861 audio data block (LPCM/compressed) -----------------------
    "audio_format_code": {"min": 1, "max": 15, "recommended": 1, "unit": "CTA code (15 requires an extension)"},
    "audio_channels": {
        "min": 1, "max": 32, "recommended": 2, "default_max": 8,
        "unit": "channels (1..8, 1..32 for LPCM 3D extension 13, null for extensions 11, 12 and 14)",
    },
    "audio_sample_rate_khz": {
        "min": min(SAMPLE_RATES_KHZ), "max": max(SAMPLE_RATES_KHZ), "recommended": 48,
        "values": SAMPLE_RATES_KHZ, "unit": "kHz (subject to codec support)",
    },
    "audio_lpcm_bit_depth": {
        "min": min(BIT_DEPTHS), "max": max(BIT_DEPTHS), "recommended": 24, "values": BIT_DEPTHS,
        "unit": "bits (16/20/24 for LPCM or LPCM 3D)",
    },
    "audio_max_bitrate_kbps": {
        "min": 0, "max": 2040, "recommended": 0, "step": 8, "unit": "kbps (step 8 for formats 2..8)",
    },

    # -- CTA-861 speaker allocation (one bit per channel pair) ------------
    "speaker_front_left_right": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "speaker_lfe": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "speaker_front_center": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "speaker_rear_left_right": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "speaker_rear_center": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "speaker_front_left_right_center": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "speaker_rear_left_right_center": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},

    # -- CTA-861 HDR static metadata (eotf bitmap + nits) ------------------
    "hdr_eotf_sdr": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdr_eotf_hdr_gamma": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdr_eotf_smpte_st2084": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdr_eotf_hlg": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdr_max_luminance_cd_m2": {
        "min": _HDR_MAX_LUM_FLOOR, "max": _HDR_MAX_LUM_CEIL, "recommended": 1000, "unit": "cd/m²",
    },
    "hdr_max_frame_avg_luminance_cd_m2": {
        "min": _HDR_MAX_LUM_FLOOR, "max": _HDR_MAX_LUM_CEIL, "recommended": 400, "unit": "cd/m²",
    },
    "hdr_min_luminance_cd_m2": {
        "min": 0, "exclusive_min": True, "max": _HDR_MIN_LUM_CEIL, "recommended": 0.0001,
        "unit": "cd/m² (positive, at most 1% of peak, requires peak luminance)",
    },

    # -- CTA-861 colorimetry data block -----------------------------------
    "colorimetry_xvycc_601": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "colorimetry_xvycc_709": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "colorimetry_sycc_601": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "colorimetry_opycc_601": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "colorimetry_oprgb": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "colorimetry_bt2020_cycc": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "colorimetry_bt2020_ycc": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "colorimetry_bt2020_rgb": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "colorimetry_dci_p3": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "colorimetry_ictcp": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},

    # -- CTA-861 video capability data block ------------------------------
    "video_cap_quant_range_rgb": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "video_cap_quant_range_ycc": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "video_cap_pt_overscan": {"min": 0, "max": 3, "recommended": 0, "unit": "2-bit code"},
    "video_cap_it_overscan": {"min": 0, "max": 3, "recommended": 0, "unit": "2-bit code"},
    "video_cap_ce_overscan": {"min": 0, "max": 3, "recommended": 0, "unit": "2-bit code"},

    # -- HDMI VSDB (legacy 1.4b) ------------------------------------------
    "hdmi_physical_address_part": {"min": 0, "max": 15, "recommended": 0, "unit": "nibble (X.Y.Z.W, each 0..15)"},
    "hdmi_deep_color_30": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdmi_deep_color_36": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdmi_deep_color_48": {"min": 0, "max": 1, "recommended": 0, "unit": "bool"},
    "hdmi_deep_color_y444": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdmi_tmds_clock_mhz": {
        "min": 0, "max": 340, "recommended": 340, "step": 5, "unit": "MHz (0 unspecified, step 5)",
    },
    "hdmi_content_type_graphics": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdmi_content_type_photo": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdmi_content_type_cinema": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdmi_content_type_game": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "hdmi_video_latency_ms": {"min": 0, "max": 500, "recommended": 20, "step": 2, "unit": "ms (step 2)"},
    "hdmi_audio_latency_ms": {"min": 0, "max": 500, "recommended": 20, "step": 2, "unit": "ms (step 2)"},
    "hdmi_interlaced_video_latency_ms": {"min": 0, "max": 500, "recommended": 20, "step": 2, "unit": "ms (step 2)"},
    "hdmi_interlaced_audio_latency_ms": {"min": 0, "max": 500, "recommended": 20, "step": 2, "unit": "ms (step 2)"},

    # -- HDMI Forum records (HF-VSDB, HF-SCDB) ----------------------------
    "frl_rate": {
        "min": 0, "max": len(FRL_GBPS) - 1, "recommended": 6, "unit": "FRL selector (0 means unavailable)",
    },
    "max_tmds_character_rate_mhz": {
        "min": 0, "max": 600, "recommended": 600, "step": 5, "ranges": [[0, 0], [345, 600]],
        "unit": "MHz (0 or 345..600 in steps of 5)",
    },
    "vrr_min_hz": {"min": 0, "max": 48, "recommended": 48, "unit": "Hz (0 requires a zero maximum and disables VRR)"},
    "vrr_max_hz": {
        "min": 0, "max": 1023, "recommended": 144, "ranges": [[0, 0], [100, 1023]],
        "unit": "Hz (0 for mode-dependent VRR or 100..1023 with a nonzero minimum)",
    },
    "allm": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "fapa": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "dsc_1p2": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "dsc_max_slices": {
        "min": 0, "max": len(DSC_SLICES) - 1, "recommended": 4, "unit": "DSC slice code (0–7 supported)",
    },
    "dsc_max_chunk_bytes_kb": {
        "min": 0, "max": 64, "recommended": 24, "unit": "KiB (1..64, 0 resets the code)",
    },
    "dsc_frl_rate": {
        "min": 0, "max": len(FRL_GBPS) - 1, "recommended": 6, "unit": "DSC FRL selector (at most the main FRL code)",
    },
    "scdc_present": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "lte_340mcsc_scramble": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},

    # -- DisplayID product identity (1.x tag 0x00, 2.x tag 0x20) ----------
    "displayid_product_code": {"min": 0, "max": 65535, "recommended": 0, "unit": "uint16"},
    "displayid_serial_number": {"min": 0, "max": 4294967295, "recommended": 0, "unit": "uint32"},
    "displayid_model_year": {"min": 2000, "max": 2255, "recommended": 2024, "unit": "year (1.x)"},
    "displayid_v2_model_year": {"min": 2015, "max": 2255, "recommended": 2024, "unit": "year (2.x)"},
    "displayid_v2_manufacture_week": {
        "min": 0, "max": 255, "recommended": 1, "ranges": [[0, 52], [255, 255]],
        "unit": "week (0 unspecified, 1..52, 255 for model year)",
    },
    "displayid_manufacture_week": {
        "min": 0, "max": 255, "recommended": 1, "ranges": [[0, 54], [255, 255]],
        "unit": "week (0 unspecified, 1..54, 255 for model year)",
    },

    # -- DisplayID Type I/VII detailed timing -----------------------------
    "displayid_pixel_clock_khz": {
        "min": 1, "max": _DID_TYPE_VII_CLOCK_MAX, "recommended": 594000, "step": 1, "unit": "kHz (Type VII, step 1)",
    },
    "displayid_type_i_pixel_clock_khz": {
        "min": 10, "max": _DID_TYPE_I_CLOCK_MAX, "recommended": 594000, "step": 10, "unit": "kHz (Type I, step 10)",
    },
    # Both front porch and sync width require one unit and must fit inside blanking.
    "displayid_h_active": {"min": 1, "max": 65536, "recommended": 3840, "unit": "pixels"},
    "displayid_h_blank": {"min": 2, "max": 65536, "recommended": 560, "unit": "pixels"},
    "displayid_h_front_porch": {"min": 1, "max": 32768, "recommended": 176, "unit": "pixels"},
    "displayid_h_sync_width": {"min": 1, "max": 65535, "recommended": 88, "unit": "pixels"},
    "displayid_v_active": {"min": 1, "max": 65536, "recommended": 2160, "unit": "lines"},
    "displayid_v_blank": {"min": 2, "max": 65536, "recommended": 90, "unit": "lines"},
    "displayid_v_front_porch": {"min": 1, "max": 32768, "recommended": 8, "unit": "lines"},
    "displayid_v_sync_width": {"min": 1, "max": 65535, "recommended": 10, "unit": "lines"},

    "digital_bit_depth": {"min": 0, "max": 6, "recommended": 2, "unit": "code (0 unspecified, 1..6 for 6..16 bpc)"},
    "hdr_metadata_type1": {"min": 0, "max": 1, "recommended": 1, "unit": "bool"},
    "refresh_hz": {
        "min": 1, "max": 480, "recommended": 60, "suggested_range": True,
        "unit": "Hz (suggested range only, actual limits depend on timing method, totals and clock)",
    },
}

# Keep existing template spellings tied to their canonical hints.
_LIMIT_ALIASES = {
    "serial": "serial_number",
    "red_x": "chromaticity_red_x",
    "red_y": "chromaticity_red_y",
    "green_x": "chromaticity_green_x",
    "green_y": "chromaticity_green_y",
    "blue_x": "chromaticity_blue_x",
    "blue_y": "chromaticity_blue_y",
    "white_x": "chromaticity_white_x",
    "white_y": "chromaticity_white_y",
    "refresh_rate": "standard_timing_refresh_rate",
    "audio_format_channels": "audio_channels",
    "audio_format_sample_rates": "audio_sample_rate_khz",
    "speaker_alloc_fl_fr": "speaker_front_left_right",
    "speaker_alloc_lfe": "speaker_lfe",
    "speaker_alloc_fc": "speaker_front_center",
    "speaker_alloc_rl_rr": "speaker_rear_left_right",
    "speaker_alloc_rc": "speaker_rear_center",
    "speaker_alloc_fl_fr_high": "speaker_front_left_right_center",
    "speaker_alloc_tpsil": "speaker_rear_left_right_center",
    "hdr_eotf_hdr": "hdr_eotf_hdr_gamma",
    "hdr_eotf_smpte2084": "hdr_eotf_smpte_st2084",
    "colorimetry_bt2020rgb": "colorimetry_bt2020_rgb",
    "colorimetry_bt2020ycc": "colorimetry_bt2020_ycc",
    "video_capability_qs": "video_cap_quant_range_rgb",
    "video_capability_qy": "video_cap_quant_range_ycc",
    "physical_address": "hdmi_physical_address_part",
    "deep_color_30": "hdmi_deep_color_30",
    "deep_color_36": "hdmi_deep_color_36",
    "deep_color_48": "hdmi_deep_color_48",
    "deep_color_y444": "hdmi_deep_color_y444",
    "tmds_clock_mhz": "hdmi_tmds_clock_mhz",
    "content_type_graphics": "hdmi_content_type_graphics",
    "content_type_photo": "hdmi_content_type_photo",
    "content_type_cinema": "hdmi_content_type_cinema",
    "content_type_game": "hdmi_content_type_game",
    "latency_video": "hdmi_video_latency_ms",
    "latency_audio": "hdmi_audio_latency_ms",
    "interlaced_latency_video": "hdmi_interlaced_video_latency_ms",
    "interlaced_latency_audio": "hdmi_interlaced_audio_latency_ms",
    "max_tmds_char_rate_mhz": "max_tmds_character_rate_mhz",
    "dsc_1p2_supported": "dsc_1p2",
    "fapa_start_location": "fapa",
    "did_product_code": "displayid_product_code",
    "did_serial_number": "displayid_serial_number",
    "did_model_year": "displayid_model_year",
    "dtd_h_active": "h_active",
    "dtd_v_active": "v_active",
    "h_blank": "h_blanking",
    "v_blank": "v_blanking",
    "did_pixel_clock_khz": "displayid_pixel_clock_khz",
    "did_h_active": "displayid_h_active",
    "did_h_blank": "displayid_h_blank",
    "did_v_active": "displayid_v_active",
    "did_v_blank": "displayid_v_blank",
}
HW_LIMITS.update({alias: HW_LIMITS[key] for alias, key in _LIMIT_ALIASES.items()})


def _edit_request() -> dict[str, Any]:
    """Use the CLI's plan decoder on the original bytes, without a JS number conversion."""
    if request.mimetype != "multipart/form-data":
        return body("edid_hex", "modifications", optional=("original_hex", "origin"))
    expected = {"document", "plan"}
    if request.form or set(request.files) != expected or any(len(request.files.getlist(k)) != 1 for k in expected):
        raise ValueError("Supply one document and one plan")
    try:
        files = {
            key: request.files[key].stream.read(editor.MAX_PLAN_BYTES + 1).decode("utf-8")
            for key in ("document", "plan")
        }
    except UnicodeDecodeError as exc:
        raise ValueError("Expected UTF-8 JSON for both document and plan") from exc
    account = fields(editor.strict_json(files["document"]), ("edid_hex",), ("original_hex", "origin"))
    account["modifications"] = editor.parse_operations(files["plan"])
    return account


def _upload(*, context: str | None) -> tuple[bytes, str]:
    expected = {"file", context} if context else {"file"}
    if set(request.files) != expected or any(len(request.files.getlist(key)) != 1 for key in expected):
        if context == "complete":
            raise ValueError("Supply one complete EDID and one original display read")
        if context == "inf_extension":
            raise ValueError("Supply one INF file and one target document")
        if context == "copy_extensions":
            raise ValueError("Supply one extension-only INF or DAT file and one original document")
        if context == "cru_indexed_copy":
            raise ValueError("Supply one extension-only INF or DAT file and one working document")
        if context == "cru_file_copy":
            raise ValueError("Supply one file with a base EDID and one working document")
        if context == "cru_extension_copy":
            raise ValueError("Supply one complete EDID file and one working document")
        raise ValueError("Supply one override and one original document" if context else "Upload exactly one file")
    if set(request.form) - {"format", "csrf_token"} or len(request.form.getlist("format")) > 1:
        raise ValueError("Only one optional file format is allowed")
    upload = request.files["file"]
    if not upload.filename:
        raise ValueError("No file selected")
    data = upload.stream.read(interchange.MAX_INPUT_BYTES + 1)
    if not data:
        raise ValueError("Uploaded file is empty")
    return data, request.form.get("format", "auto")


def _trial_response(trial: Trial, decision: str = "status", *, wait: bool = False) -> tuple[Response, int]:
    result, code = trial.result(decision, wait_start=wait)
    if code >= 400:
        result["request_id"] = g.request_id
    return jsonify(result), code


_PROFILE_BASELINE = "Open an independent original EDID to resolve or export checked default blocks."
_MAX_RETAINED_BACKUPS = 5
_MAX_BACKUP_SCAN_ENTRIES = 4096
_MAX_SIDECAR_BYTES = 6 * 256 * 128 + 4096
logger = get_logger(__name__)


def _discover_retained_backups(
    connector: str, current_override_sha256: str | None,
) -> tuple[list[dict[str, Any]], bool]:
    """Best-effort read-only discovery of up to 5 newest override backups for connector."""
    access_limited = False
    try:
        backup_dir = backup._directory(system._DEFAULT_BACKUP_DIR, create=False)
        dir_stat = backup_dir.lstat()
        if not stat.S_ISDIR(dir_stat.st_mode):
            return [], False
        resolved_dir = backup_dir.resolve(strict=True)
    except PermissionError:
        return [], True
    except (FileNotFoundError, NotADirectoryError, OSError, ValueError):
        return [], False

    dir_fd: int | None = None
    metadata_entries: list[tuple[float, str]] = []
    prefix = f"{connector}_"
    try:
        o_directory = getattr(os, "O_DIRECTORY", 0)
        if os.name == "posix" and o_directory:
            flags = (
                os.O_RDONLY
                | o_directory
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            dir_fd = os.open(backup_dir, flags)
            scandir_target: int | Path = dir_fd
        else:
            scandir_target = backup_dir
        with os.scandir(scandir_target) as stream:
            for index, entry in enumerate(stream):
                if index >= _MAX_BACKUP_SCAN_ENTRIES:
                    break
                name = entry.name
                if not name.startswith(prefix) or not name.endswith(".override.json"):
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    st_info = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(st_info.st_mode):
                        continue
                    metadata_entries.append((st_info.st_mtime, name))
                except PermissionError:
                    access_limited = True
                except OSError:
                    continue
    except PermissionError:
        return [], True
    except OSError:
        return [], False
    finally:
        if dir_fd is not None:
            os.close(dir_fd)

    metadata_entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    found: list[dict[str, Any]] = []
    cli = admin_cli()
    for _, name in metadata_entries:
        if len(found) >= _MAX_RETAINED_BACKUPS:
            break
        sidecar_path = backup_dir / name
        expected_bin_name = f"{name.removesuffix('.override.json')}.bin"
        try:
            resolved_sidecar = sidecar_path.resolve(strict=True)
            if resolved_sidecar.parent != resolved_dir:
                continue
            raw = backup._read_file(sidecar_path, _MAX_SIDECAR_BYTES)
            record = editor.strict_json(raw.decode("utf-8"))
            if not isinstance(record, dict) or record.get("connector") != connector:
                continue
            bin_name = record.get("file")
            orig_sha = record.get("original_sha256")
            applied_hex = record.get("applied")
            if (
                not isinstance(bin_name, str)
                or bin_name != expected_bin_name
                or "/" in bin_name
                or "\\" in bin_name
                or bin_name in (".", "..")
                or not isinstance(orig_sha, str)
                or not re.fullmatch("[0-9a-f]{64}", orig_sha)
                or not isinstance(applied_hex, str)
                or not applied_hex
                or len(applied_hex) % 2
                or not re.fullmatch("[0-9a-fA-F]+", applied_hex)
            ):
                continue
            bin_path = backup_dir / bin_name
            if bin_path.is_symlink():
                continue
            resolved_bin = bin_path.resolve(strict=True)
            if resolved_bin.parent != resolved_dir or not stat.S_ISREG(bin_path.lstat().st_mode):
                continue
            applied_sha = hashlib.sha256(bytes.fromhex(applied_hex)).hexdigest()
            backup_path_str = str(resolved_bin)
            quoted = shlex.quote(backup_path_str)
            found.append({
                "backup_path": backup_path_str,
                "applied_sha256": applied_sha,
                "original_sha256": orig_sha,
                "matches_current_override": bool(
                    current_override_sha256 is not None and applied_sha == current_override_sha256
                ),
                "recovery_preview_command": f"sudo {cli} restore-override {quoted} --dry-run",
                "recovery_command": f"sudo {cli} restore-override {quoted} --confirm",
            })
        except PermissionError:
            access_limited = True
        except (OSError, UnicodeDecodeError, ValueError, TypeError):
            continue
    return found, access_limited


def _host_environment_info() -> dict[str, Any] | None:
    """Best-effort host immutability probe for read-only capability queries."""
    try:
        return _immutable.detect_host_environment().to_dict()
    except (OSError, ValueError):
        return None


def _secure_boot_info() -> dict[str, Any] | None:
    """Best-effort UEFI Secure Boot probe for read-only capability queries."""
    try:
        return _extra_bootloaders.assess_uki_safety().to_dict()
    except (OSError, ValueError):
        return None


def _live_method_status(
    method: str,
    available: Sequence[str],
    skip_reasons: Sequence[str],
) -> dict[str, Any]:
    """Return read-only availability and filtered reason for one live method."""
    if method in available:
        return {"available": True, "reason": ""}
    filtered: list[str] = []
    for reason in skip_reasons:
        if not reason:
            continue
        low = reason.lower()
        skip_for_systemd = method == "systemd" and "udevadm" in low
        skip_for_udev = method == "udev" and (
            "systemctl" in low or ("systemd" in low and "udev" not in low and "lockdown" not in low)
        )
        if not skip_for_systemd and not skip_for_udev:
            filtered.append(reason)
    text = "; ".join(dict.fromkeys(filtered))
    if not text:
        tool = "systemctl" if method == "systemd" else "udevadm"
        text = f"{method} ({tool}) is unavailable on this host."
    return {"available": False, "reason": text}


def _persistence_capabilities(
    host_environment: dict[str, Any] | None,
    secure_boot: dict[str, Any] | None,
) -> dict[str, Any]:
    """Best-effort read-only persistence preflight without prompting Polkit."""
    try:
        uses_systemd_udev = bool(persist._paths.uses_systemd_udev())
    except (OSError, ValueError):
        uses_systemd_udev = False

    try:
        lockdown_mode: str | None = persist.detect_lockdown_mode()
    except (OSError, ValueError):
        lockdown_mode = None

    live_available: list[str] = []
    live_skip_reasons: list[str] = []
    try:
        live_available, live_skip_reasons = _persist_cascade._probe_live_eligibility(
            connector=None,
            propagate_permission_errors=False,
        )
    except (OSError, ValueError) as exc:
        live_skip_reasons = [str(exc) or "Could not inspect live persistence methods on this host."]

    systemd_status = _live_method_status("systemd", live_available, live_skip_reasons)
    udev_status = _live_method_status("udev", live_available, live_skip_reasons)

    fw_available = True
    fw_reason = ""
    if host_environment is not None and host_environment.get("firmware_supported") is False:
        fw_available = False
        raw_reason = host_environment.get("firmware_refusal_reason")
        fw_reason = (
            raw_reason.strip()
            if isinstance(raw_reason, str) and raw_reason.strip()
            else "Firmware persistence is not supported on this immutable host."
        )
    elif (
        secure_boot is not None
        and secure_boot.get("enabled") is True
        and secure_boot.get("can_rebuild_uki") is False
    ):
        fw_available = False
        raw_sb_reason = secure_boot.get("reason")
        fw_reason = (
            raw_sb_reason.strip()
            if isinstance(raw_sb_reason, str) and raw_sb_reason.strip()
            else "UEFI Secure Boot is enabled without verified UKI signing keys."
        )
    else:
        try:
            bootloader = persist._resolve_status_bootloader_backend()
        except (OSError, ValueError):
            bootloader = None
        try:
            initramfs = persist._resolve_status_initramfs_backend()
        except (OSError, ValueError):
            initramfs = None
        if bootloader is None and initramfs is None:
            fw_available = False
            fw_reason = "No supported bootloader or initramfs manager was detected on this host."
        elif bootloader is None:
            fw_available = False
            fw_reason = "No supported bootloader manager was detected on this host."
        elif initramfs is None:
            fw_available = False
            fw_reason = "No supported initramfs manager was detected on this host."

    first_live = next((m for m in live_available if m in ("systemd", "udev")), None)
    if first_live is not None:
        default_method = first_live
    elif fw_available:
        default_method = "firmware"
    else:
        default_method = "auto"

    return {
        "uses_systemd_udev": uses_systemd_udev,
        "lockdown_mode": lockdown_mode,
        "default_method": default_method,
        "persist_methods": {
            "firmware": {"available": fw_available, "reason": fw_reason},
            "systemd": systemd_status,
            "udev": udev_status,
        },
    }


def _connector_status_code(connector: str) -> str:
    try:
        return "connected" if system.connector_connected(connector) else "disconnected"
    except PermissionError:
        return "unreadable"
    except (OSError, ValueError):
        return "unknown"


def _empty_edid_message(connector: str) -> str:
    state = _connector_status_code(connector)
    connected: bool | None = True if state == "connected" else (False if state == "disconnected" else None)
    return format_empty_edid_error(connector, connected=connected)


_HARDWARE_SIGNAL_CACHE_TTL = 60.0
_LIVE_SIGNAL_CACHE_TTL = 3.0
_MAX_SIGNAL_CACHE_ENTRIES = 32
_CacheValue = TypeVar("_CacheValue")


class _SignalCache:
    """Thread-safe, bounded per-app caches for privileged and short-TTL live signal telemetry."""

    def __init__(
        self,
        *,
        hardware_ttl: float | None = None,
        live_ttl: float | None = None,
        max_entries: int = _MAX_SIGNAL_CACHE_ENTRIES,
    ) -> None:
        self._hardware_ttl = hardware_ttl
        self._live_ttl = live_ttl
        self._max_entries = max(1, max_entries)
        self._lock = threading.Lock()
        self._hardware: dict[tuple[str, str], tuple[float, _signal.SignalReading]] = {}
        self._live: dict[tuple[str, str], tuple[float, tuple[_signal.SignalReading, object]]] = {}

    def _effective_hardware_ttl(self) -> float:
        return _HARDWARE_SIGNAL_CACHE_TTL if self._hardware_ttl is None else self._hardware_ttl

    def _effective_live_ttl(self) -> float:
        return _LIVE_SIGNAL_CACHE_TTL if self._live_ttl is None else self._live_ttl

    @staticmethod
    def _is_fresh(now: float, stored_at: float, ttl: float) -> bool:
        return 0.0 <= now - stored_at < ttl

    def _prune_locked(
        self,
        store: dict[tuple[str, str], tuple[float, _CacheValue]],
        now: float,
        ttl: float,
    ) -> None:
        expired = [key for key, (stored_at, _) in store.items() if not self._is_fresh(now, stored_at, ttl)]
        for key in expired:
            del store[key]

    def _put_bounded_locked(
        self,
        store: dict[tuple[str, str], tuple[float, _CacheValue]],
        key: tuple[str, str],
        value: _CacheValue,
        now: float,
        ttl: float,
    ) -> None:
        self._prune_locked(store, now, ttl)
        store.pop(key, None)
        while len(store) >= self._max_entries:
            del store[next(iter(store))]
        store[key] = (now, value)

    @staticmethod
    def _evict_connectors_locked(
        store: dict[tuple[str, str], _CacheValue],
        targets: set[str],
    ) -> None:
        stale = [key for key in store if key[1] in targets]
        for key in stale:
            del store[key]

    def get_hardware(self, user: str, connector: str) -> _signal.SignalReading | None:
        key = (user, connector)
        now = time.monotonic()
        ttl = self._effective_hardware_ttl()
        with self._lock:
            entry = self._hardware.get(key)
            if entry is None:
                return None
            stored_at, reading = entry
            if not self._is_fresh(now, stored_at, ttl) or reading.debugfs_access_limited:
                self._hardware.pop(key, None)
                return None
            return reading

    def put_hardware(self, user: str, connector: str, reading: _signal.SignalReading) -> None:
        if reading.debugfs_access_limited:
            return
        key = (user, connector)
        now = time.monotonic()
        ttl = self._effective_hardware_ttl()
        with self._lock:
            self._put_bounded_locked(self._hardware, key, reading, now, ttl)
            self._live.pop(key, None)

    def get_live(self, user: str, connector: str, reader: object) -> _signal.SignalReading | None:
        key = (user, connector)
        now = time.monotonic()
        ttl = self._effective_live_ttl()
        with self._lock:
            entry = self._live.get(key)
            if entry is None:
                return None
            stored_at, (reading, cached_reader) = entry
            if cached_reader is not reader or not self._is_fresh(now, stored_at, ttl):
                self._live.pop(key, None)
                return None
            return reading

    def put_live(self, user: str, connector: str, reading: _signal.SignalReading, reader: object) -> None:
        key = (user, connector)
        now = time.monotonic()
        ttl = self._effective_live_ttl()
        with self._lock:
            self._put_bounded_locked(self._live, key, (reading, reader), now, ttl)

    def invalidate_session(self, user: str, connector: str) -> None:
        key = (user, connector)
        with self._lock:
            self._hardware.pop(key, None)
            self._live.pop(key, None)

    def invalidate_connectors(self, connectors: Iterable[str]) -> None:
        targets = set(connectors)
        if not targets:
            return
        with self._lock:
            self._evict_connectors_locked(self._hardware, targets)
            self._evict_connectors_locked(self._live, targets)


def create_app() -> Flask:
    """Create a new authenticated editor with its own review and trial state."""
    app = Flask(__name__)
    protect(app)
    reviews = Reviews()
    trials = Trials()
    signal_cache = _SignalCache()
    app.extensions["edid_wizard_trials"] = trials
    app.extensions["edid_wizard_signal_cache"] = signal_cache
    register_persistence(app, reviews, trials)

    def document(
        edid: EdidData, *, original: bytes | None = None, connector: str | None = None,
        model_profile: bool = False,
    ) -> dict[str, Any]:
        original = edid.raw if original is None else original
        origin = reviews.origin(original, connector, model_profile=model_profile)
        info = editor.inspect_document(edid)
        review = editor.review_document(original, edid.raw)
        review["default_extension_indices"] = (
            interchange.default_extension_indices(original, edid.raw)
            if review["valid_export"] and not model_profile else []
        )
        if model_profile:
            review["can_activate"] = False
            review["can_experimental_activate"] = False
            review["requires_experimental_override"] = False
            review["ok_for_supervised_trial"] = False
            review["activation_errors"] = [
                "A model profile opens offline. Read the intended display before applying any change.",
                *review["activation_errors"],
            ]
        if connector and (review["can_activate"] or review["can_experimental_activate"]):
            # File export remains available even if this card cannot take the override.
            try:
                system.validate_driver_capacity(connector, edid.raw)
            except (OSError, ValueError) as exc:
                msg = str(exc) if isinstance(exc, ValueError) else "Cannot check the display driver's EDID limit."
                review["can_activate"] = False
                review["can_experimental_activate"] = False
                review["requires_experimental_override"] = False
                review["ok_for_supervised_trial"] = False
                review["activation_errors"] = [msg]
                review["hard_blocking_errors"] = list(dict.fromkeys([*review["hard_blocking_errors"], msg]))
        if connector and not review["can_activate"] and review["changed"] and review["can_draft"]:
            # Keep direct trials and exports tied to this exact read. An
            # independently verified replacement is a separate action.
            try:
                replacement = validate_delivery(connector, original, edid.raw)
            except (OSError, ValueError, PersistError) as exc:
                replacement = None
                if is_permission_error(exc):
                    logger.warning("Cannot check replacement owner on %s without administrator access", connector)
                    review["replacement_check_limited"] = True
                    review["replacement_check_error"] = (
                        "Administrator verification is required to check this edit against the saved original."
                    )
                elif not isinstance(exc, ValueError):
                    logger.warning("Replacement check failed on %s: %s", connector, type(exc).__name__)
                    review["replacement_check_error"] = (
                        "Could not check whether this edit can replace the active installation."
                    )
            if replacement:
                review["replacement_id"] = replacement
        prior = None
        if connector and (review["can_activate"] or review["can_experimental_activate"]):
            # A read-only editor may lack debugfs access. Such a review
            # permits a live trial only if the locked slot proves empty.
            try:
                current = system.override_status(connector)
            except (OSError, ValueError):
                current = None
            if current and current.connected and current.original == original:
                prior = digest(current.override) if current.override is not None else None
                review["live_override"] = {
                    "override_sha256": prior, "active": current.active,
                    "replayable": current.activation_issue is None,
                }
        result = _build_response(edid)
        result.update(
            edid_hex=edid.raw.hex(), document=info, review=review, origin=origin,
            review_token=reviews.issue(
                origin, edid.raw, prior, original=original, connector=connector, model_profile=model_profile,
            ),
            warnings=info["warnings"],
        )
        return result

    def _lifecycle() -> ClientLifecycle | None:
        value = app.config.get("EDID_WIZARD_AUTO_SHUTDOWN")
        return value if isinstance(value, ClientLifecycle) else None

    @app.get("/")
    def index() -> str:
        if session.get("owner") and (lc := _lifecycle()) is not None:
            lc.touch_activity()
        template = "index.html" if session.get("owner") else "login.html"
        return render_template(template, csrf_token=session["csrf_token"], admin_cli=admin_cli(), frl_gbps=FRL_GBPS)

    @app.get("/favicon.ico")
    def favicon() -> Response:
        icon = Path(__file__).resolve().parent.parent / "data" / "icon.svg"
        return Response(icon.read_bytes(), mimetype="image/svg+xml") if icon.is_file() else Response(status=204)

    @app.get("/api/catalog")
    def api_catalog() -> Response:
        return jsonify(
            **editor.editor_catalog(),
            import_formats=interchange.IMPORT_FORMATS, export_formats=interchange.EXPORT_FORMATS,
            default_export_formats=interchange.DEFAULT_EXPORT_FORMATS,
        )

    @app.get("/api/hw-limits")
    def api_hw_limits() -> Response:
        return jsonify(HW_LIMITS)

    @app.get("/api/vic-table")
    def api_vic_table() -> Response:
        entries = []
        for vic, (width, height, rate, interlaced) in iter_vic_table():
            scan = "i" if interlaced else "p"
            entries.append({
                "vic": vic, "width": width, "height": height, "refresh_hz": rate, "interlaced": interlaced,
                "description": f"{width}×{height}{scan} @ {rate:g} Hz",
            })
        return jsonify(entries=entries)

    @app.get("/api/connectors")
    def api_connectors() -> Response:
        connectors = list_drm_connectors()
        connected: list[str] = []
        statuses: dict[str, str] = {}
        for name in connectors:
            status = _connector_status_code(name)
            statuses[name] = status
            if status == "connected":
                connected.append(name)
        return jsonify(connectors=connectors, connected=connected, statuses=statuses)

    @app.get("/api/signal")
    def api_signal_all() -> Response:
        return jsonify(signals=[r.to_dict() for r in _signal.read_all_live_signals()])

    @app.get("/api/signal/<connector>")
    def api_signal(connector: str) -> Response:
        validate_connector(connector)
        return jsonify(_signal.read_live_signal(connector).to_dict())

    def _diagnose_signal(
        user: str,
        connector: str,
        *,
        refresh: bool = False,
    ) -> _signal.SignalReading | None:
        if refresh:
            signal_cache.invalidate_session(user, connector)
        else:
            cached_hw = signal_cache.get_hardware(user, connector)
            if cached_hw is not None:
                return cached_hw
            reader = _signal.read_live_signal
            cached_live = signal_cache.get_live(user, connector, reader)
            if cached_live is not None:
                return cached_live
        reader = _signal.read_live_signal
        try:
            sig = reader(connector)
        except Exception:
            return None
        signal_cache.put_live(user, connector, sig, reader)
        return sig

    @app.post("/api/signal/<connector>/hardware")
    def api_signal_hardware(connector: str) -> tuple[Response, int]:
        validate_connector(connector)
        if request.content_length or request.get_data():
            body()
        user = owner()
        reading = _signal.read_live_signal(connector)
        is_root = bool(hasattr(os, "geteuid") and os.geteuid() == 0)
        if reading.debugfs_enriched or is_root:
            if not reading.debugfs_access_limited:
                signal_cache.put_hardware(user, connector, reading)
            return jsonify(reading.to_dict()), 200
        if use_polkit():
            helper_data = _polkit.invoke_signal_helper(connector)
            try:
                root_reading = _signal.SignalReading.from_dict(helper_data)
            except (KeyError, TypeError, ValueError) as exc:
                raise _polkit.PolkitHelperError(
                    "Polkit helper returned invalid signal telemetry.",
                    status_code=502,
                    code="polkit_protocol_error",
                ) from exc
            local_reading = read_local_compositor_signal(connector) or reading
            merged = merge_signal_readings_safe(root_reading, local_reading)
            if not root_reading.debugfs_access_limited and merged.debugfs_access_limited:
                merged = replace(merged, debugfs_access_limited=False)
            if not merged.debugfs_access_limited:
                signal_cache.put_hardware(user, connector, merged)
            return jsonify(merged.to_dict()), 200
        cmd = f"sudo {admin_cli()} status {connector}"
        g.needs_sudo = True
        g.sudo_command = cmd
        remediation = sudo_remediation(cmd)
        return jsonify(
            error=f"Reading hardware link details for {connector} requires administrator access.",
            code="permission_denied",
            status=403,
            success=False,
            request_id=getattr(g, "request_id", None),
            **remediation,
        ), 403

    @app.post("/api/diagnose")
    def api_diagnose() -> tuple[Response, int]:
        data = body(
            "edid_hex",
            optional=(
                "connector",
                "target_width",
                "target_height",
                "target_hz",
                "target_bpc",
                "refresh_signal",
            ),
        )
        edid = parse_edid(hex_data(data, "edid_hex"))
        raw_connector = data.get("connector")
        connector: str | None = None
        if raw_connector is not None:
            if not isinstance(raw_connector, str):
                raise ValueError("connector must be a string")
            validate_connector(raw_connector)
            connector = raw_connector

        def _opt_dim(name: str) -> int | None:
            value = data.get(name)
            if value is None:
                return None
            if type(value) is not int or not 1 <= value <= 16384:
                raise ValueError(f"{name} must be an integer from 1 through 16384")
            return int(value)

        target_width = _opt_dim("target_width")
        target_height = _opt_dim("target_height")
        raw_hz = data.get("target_hz")
        target_hz: float | None = None
        if raw_hz is not None:
            if type(raw_hz) not in (int, float):
                raise ValueError("target_hz must be a finite number from 1 through 1000")
            try:
                hz_val = float(raw_hz)
            except OverflowError as exc:
                raise ValueError("target_hz must be a finite number from 1 through 1000") from exc
            if not math.isfinite(hz_val) or not 1.0 <= hz_val <= 1000.0:
                raise ValueError("target_hz must be a finite number from 1 through 1000")
            target_hz = hz_val
        provided_targets = (target_width is not None, target_height is not None, target_hz is not None)
        if any(provided_targets) and not all(provided_targets):
            raise ValueError("Provide target_width, target_height, and target_hz together, or omit all three.")
        raw_bpc = data.get("target_bpc")
        target_bpc = 8
        if raw_bpc is not None:
            if type(raw_bpc) is not int or raw_bpc not in (8, 10, 12):
                raise ValueError("target_bpc must be one of 8, 10, or 12")
            target_bpc = int(raw_bpc)
        refresh_signal = flag(data, "refresh_signal")

        sig = _diagnose_signal(owner(), connector, refresh=refresh_signal) if connector is not None else None
        kernel_modes = (
            sig.kernel_modes
            if sig is not None and (sig.kernel_modes or sig.kernel_modes_present)
            else None
        )
        report = analyze_connector_bottlenecks(
            edid,
            connector=connector,
            signal=sig,
            kernel_modes=kernel_modes,
            target_width=target_width,
            target_height=target_height,
            target_hz=target_hz,
            target_bpc=target_bpc,
        )
        return jsonify(report.to_dict()), 200

    @app.get("/api/capabilities")
    def api_capabilities() -> Response:
        polkit_info = _polkit.polkit_status()
        host_environment = _host_environment_info()
        secure_boot = _secure_boot_info()
        persistence = _persistence_capabilities(host_environment, secure_boot)
        lc = _lifecycle()
        return jsonify(
            polkit_available=_polkit.is_polkit_available(),
            polkit_reason=polkit_info.reason,
            polkit_detail=describe_polkit_reason_safe(polkit_info.reason),
            admin_cli=admin_cli(),
            is_root=bool(hasattr(os, "geteuid") and os.geteuid() == 0),
            can_shutdown=callable(app.config.get("EDID_WIZARD_SHUTDOWN")),
            auto_shutdown=lc is not None,
            heartbeat_interval_ms=lc.heartbeat_interval_ms if lc is not None else 15_000,
            host_environment=host_environment,
            secure_boot=secure_boot,
            **persistence,
        )

    @app.post("/api/shutdown")
    def api_shutdown() -> tuple[Response, int]:
        if request.content_length or request.get_data():
            body()
        shutdown_fn = app.config.get("EDID_WIZARD_SHUTDOWN")
        if not callable(shutdown_fn):
            return jsonify(
                error="Stopping the server from the browser is not available in this launch mode.",
                code="shutdown_unsupported",
                status=501,
                success=False,
                request_id=getattr(g, "request_id", None),
            ), 501
        if not trials.try_begin_shutdown():
            conflict(
                "operation_busy",
                "A display trial or installation is still active. Finish or cancel it before stopping the server.",
            )
        try:
            shutdown_fn()
        except BaseException:
            trials.abort_shutdown()
            raise
        return jsonify(shutting_down=True), 200

    @app.post("/api/session/heartbeat")
    def api_session_heartbeat() -> tuple[Response, int]:
        cid = validate_client_id(body("client_id")["client_id"])
        lc = _lifecycle()
        if lc is not None:
            lc.heartbeat(cid)
        return jsonify(active=lc is not None), 200

    @app.post("/api/session/leave")
    def api_session_leave() -> tuple[Response, int]:
        if request.mimetype == "multipart/form-data":
            if request.files:
                raise ValueError("Unexpected file upload.")
            unknown = set(request.form.keys()) - {"csrf_token", "client_id"}
            if unknown:
                raise ValueError("The request contained an unrecognized setting. Reload the page and try again.")
            client_ids = request.form.getlist("client_id")
            if len(client_ids) != 1:
                raise ValueError("Invalid browser tab client identifier.")
            raw_cid: Any = client_ids[0]
        else:
            raw_cid = body("client_id")["client_id"]
        cid = validate_client_id(raw_cid)
        lc = _lifecycle()
        if lc is not None:
            lc.leave(cid)
        return jsonify(left=True), 200

    @app.get("/api/status")
    def api_status() -> Response:
        connectors = list_drm_connectors()
        connected: list[dict[str, Any]] = []
        errors: dict[str, str] = {}
        error_kinds: dict[str, str] = {}
        statuses: dict[str, str] = {}
        connector_entries: list[dict[str, Any]] = []
        for connector in connectors:
            try:
                display = parse_edid(read_edid_from_drm(connector))
                base = display.base
                connected.append({
                    "connector": connector, "manufacturer": base.manufacturer_id,
                    "model_code": str(base.model_code), "monitor_name": display.display_name or "",
                    "display_id": f"{base.manufacturer_id}{base.model_code:04X}", "edid_sha256": digest(display.raw),
                    "status": "connected", "connected": True, "edid_error": None,
                })
                statuses[connector] = "connected"
                connector_entries.append({
                    "connector": connector, "status": "connected", "connected": True,
                    "edid_error": None, "error_kind": None,
                })
            except (OSError, ValueError) as exc:
                conn_status = _connector_status_code(connector)
                conn_bool: bool | None = (
                    True if conn_status == "connected" else (False if conn_status == "disconnected" else None)
                )
                if isinstance(exc, system._EmptyEdid):
                    err_msg = format_empty_edid_error(connector, connected=conn_bool)
                    kind = "disconnected" if conn_status == "disconnected" else "empty"
                elif isinstance(exc, PermissionError):
                    err_msg = "Permission denied reading EDID on this connector"
                    kind = "permission_denied"
                elif conn_status == "disconnected":
                    err_msg = "No readable EDID on this connector"
                    kind = "disconnected"
                elif isinstance(exc, ValueError):
                    err_msg = "No readable EDID on this connector"
                    kind = "parse_error"
                else:
                    err_msg = "No readable EDID on this connector"
                    kind = "unreadable"
                errors[connector] = err_msg
                error_kinds[connector] = kind
                statuses[connector] = conn_status
                connector_entries.append({
                    "connector": connector, "status": conn_status, "connected": conn_bool,
                    "edid_error": err_msg, "error_kind": kind,
                })
        return jsonify(
            connector_count=len(connectors),
            connected_displays=connected,
            read_errors=errors,
            read_error_kinds=error_kinds,
            statuses=statuses,
            connectors=connector_entries,
        )

    def source_request(*, installation: bool = False) -> dict[str, Any]:
        if installation:
            data = body("connector", "installation_id", "sha256")
            _installation_id(data["installation_id"])
        else:
            data = body("connector", optional=("sha256",))
        validate_connector(data["connector"])
        if "sha256" in data and (not isinstance(data["sha256"], str)
                                 or not re.fullmatch("[0-9a-f]{64}", data["sha256"])):
            raise ValueError("Expected the SHA-256 from the selected display source")
        return data

    @app.post("/api/override-status")
    def api_override_status() -> Response:
        data = source_request()
        connector = data["connector"]
        try:
            current = system.override_status(connector, allow_empty=True)
        except PermissionError:
            if use_polkit():
                return jsonify(**_polkit.invoke_override_status_helper(connector, sha256=data.get("sha256")))
            conn_status = _connector_status_code(connector)
            g.needs_sudo = True
            g.sudo_command = f"sudo {admin_cli()} override-status {connector}"
            g.error_extra = {
                "connector": connector,
                "connected": (
                    True if conn_status == "connected" else (False if conn_status == "disconnected" else None)
                ),
                "connection_status": conn_status,
            }
            raise
        result = current.summary(connector)
        if "sha256" in data:
            if current.override is None or result["override_sha256"] != data["sha256"]:
                conflict(
                    "override_changed",
                    "The temporary override changed or was cleared. Check the display sources again.",
                )
            parse_edid(current.override)
            result["override_hex"] = current.override.hex()
        raw_ov_sha = result.get("override_sha256")
        ov_sha = raw_ov_sha if isinstance(raw_ov_sha, str) else None
        retained, limited = _discover_retained_backups(connector, ov_sha)
        result["retained_backups"] = retained
        result["retained_backups_access_limited"] = limited
        return jsonify(result)

    @app.post("/api/installation-original")
    def api_installation_original() -> Response:
        data = source_request(installation=True)
        connector = data["connector"]
        # Only the status check knows whether the backup and its owner still verify.
        try:
            state = persist.get_persistence_status(connector, include_pre_install=True)
        except (PermissionError, PersistError) as exc:
            if not is_permission_error(exc):
                raise
            if use_polkit():
                return jsonify(
                    **_polkit.invoke_installation_original_helper(
                        connector, data["installation_id"], data["sha256"],
                    )
                )
            g.needs_sudo = True
            g.sudo_command = f"sudo {admin_cli()} persist-status {connector}"
            if isinstance(exc, PermissionError):
                raise
            raise PermissionError("Administrator access is required to read the saved backup.") from exc
        if not state.get("pre_install_hex") and (
            state.get("state_label") == "access_limited"
            or state.get("backup_access_limited")
            or state.get("owner_unreadable")
        ):
            if use_polkit():
                return jsonify(
                    **_polkit.invoke_installation_original_helper(
                        connector, data["installation_id"], data["sha256"],
                    )
                )
            g.needs_sudo = True
            g.sudo_command = f"sudo {admin_cli()} persist-status {connector}"
            raise PermissionError("Administrator access is required to read the saved backup.")
        if (not state.get("pre_install_hex") or state["installation_id"] != data["installation_id"]
                or state["pre_install_sha256"] != data["sha256"]):
            conflict(
                "installation_changed",
                "The installation changed or its backup is unavailable. Refresh the installation status.",
            )
        return jsonify(connector=connector, installation_id=state["installation_id"],
                       sha256=state["pre_install_sha256"], edid_hex=state["pre_install_hex"])

    @app.post("/api/read/<connector>")
    def api_read(connector: str) -> Response:
        validate_connector(connector)
        if request.content_length or request.get_data():
            body()
        try:
            raw = read_edid_from_drm(connector)
        except system._EmptyEdid as exc:
            raise ValueError(_empty_edid_message(connector)) from exc
        except PermissionError:
            g.needs_sudo = True
            g.sudo_command = f"sudo {admin_cli()} read {connector}"
            raise
        return jsonify(document(parse_edid(raw), connector=connector))

    @app.post("/api/import/recovery")
    def api_recovery() -> Response:
        data, fmt = _upload(context=None)
        report, draft = interchange.review_file_recovery(data, fmt)
        # Recovery cannot mint an origin, review ticket or connector binding.
        return jsonify(**report, draft_hex=draft.hex() if draft is not None else None)

    def _handle_import(*, inspect: bool = False, fixed_context: str | None = None) -> Response:
        if inspect and request.is_json:
            return jsonify(document(parse_edid(hex_data(body("edid_hex"), "edid_hex"))))
        if fixed_context is not None:
            context: str | None = fixed_context
        else:
            contexts = () if inspect else (
                "defaults", "inf_extension", "copy_extensions", "replace_extensions", "complete",
                "cru_file_copy", "cru_extension_copy", "cru_indexed_copy",
            )
            context = next((key for key in contexts if key in request.files), None)
        data, fmt = _upload(context=context)
        if context:
            try:
                source = request.files[context].stream.read(editor.MAX_PLAN_BYTES + 1).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError("Expected UTF-8 JSON for the document") from exc
            packet = editor.strict_json(source)
            if context == "cru_indexed_copy":
                working = reviews.check(fields(packet, DELIVERY)).candidate
                draft, copied, defaults, count = interchange.cru_indexed_copy(working, data, fmt)
                # A sparse file has no complete document or display comparison.
                detail = {} if defaults else {"diff": compare_documents(parse_edid(working), parse_edid(draft))}
                return jsonify(
                    input_sha256=digest(data), target_sha256=digest(working), draft_sha256=digest(draft),
                    draft_hex=draft.hex(), copied_blocks=copied, default_extensions=defaults,
                    declared_count=count, complete=not defaults, can_activate=False, **detail,
                )
            if context in ("cru_file_copy", "cru_extension_copy"):
                # Use the authenticated working bytes without issuing a review ticket for the draft.
                copy_info: dict[str, Any] = {}
                if context == "cru_extension_copy":
                    selection = fields(packet, (*DELIVERY, "source_index"), ("index",))
                    if "index" in selection and selection["index"] is None:
                        raise ValueError("Omit the destination index to add a block")
                    copy_info = {"source_index": selection["source_index"], "index": selection.get("index")}
                else:
                    selection = fields(packet, DELIVERY, ("retained_name", "retained_serial"))
                working = reviews.check(selection).candidate
                if context == "cru_extension_copy":
                    donor, profile = interchange.open_document(data, fmt)
                    draft = cru_extension_copy(working, donor, selection["source_index"], index=selection.get("index"))
                else:
                    transfer = interchange.cru_file_transfer(
                        working, data, fmt, retained_name=selection.get("retained_name"),
                        retained_serial=selection.get("retained_serial"),
                    )
                    draft = transfer.draft
                    if transfer.donor is None:
                        return jsonify(
                            input_sha256=digest(data), target_sha256=digest(working), draft_sha256=digest(draft),
                            draft_hex=draft.hex(), copied_blocks=transfer.copied_blocks,
                            default_extensions=transfer.default_extensions, declared_count=transfer.declared_count,
                            complete=False, can_activate=False,
                        )
                    donor, profile = transfer.donor, transfer.model_profile
                if profile is not None:
                    copy_info["model_profile"] = profile
                return jsonify(
                    input_sha256=digest(data), target_sha256=digest(working), donor_sha256=digest(donor),
                    draft_sha256=digest(draft), draft_hex=draft.hex(), can_activate=False,
                    diff=compare_documents(parse_edid(working), parse_edid(draft)), **copy_info,
                )
            if context == "inf_extension":
                if fmt not in ("auto", "inf"):
                    raise ValueError("Expected an INF file for the selected block")
                target = fields(packet, ("edid_hex", "index"))
                donor = interchange.inf_extension_source(hex_data(target, "edid_hex"), data, target["index"])
                # Only a source for copy_extension. Never issue an origin or a review for a synthetic EDID.
                return jsonify(source=donor.hex())
            # Keep the authenticated original as the baseline, including when checking a fresh read.
            if context == "replace_extensions":
                # Previous edits supply the working base. Never use those edits to fill a default.
                source_edit = reviews.check(fields(packet, DELIVERY))
                original, before, connector = source_edit.original, source_edit.candidate, source_edit.connector
                model_profile = source_edit.model_profile
            else:
                account = fields(packet, ("original_hex", "origin"))
                original = before = hex_data(account, "original_hex")
                origin = reviews.verify(account, original)
                connector = origin["connector"]
                model_profile = origin.get("model_profile", False)
            if context == "complete":
                if not connector:
                    raise ValueError("Read the intended display before comparing a complete EDID")
                raw = interchange.import_edid(data, fmt)
                try:
                    current = read_edid_from_drm(connector)
                except system._EmptyEdid:
                    conflict("display_changed", _empty_edid_message(connector))
                except PermissionError:
                    g.needs_sudo = True
                    g.sudo_command = f"sudo {admin_cli()} read {connector}"
                    raise
                except (OSError, ValueError):
                    conflict(
                        "display_changed",
                        f"Cannot verify {connector}. Check the connection and read the display again.",
                    )
                if current != original:
                    conflict(
                        "display_changed",
                        f"The EDID on {connector} changed. Read the display again before comparing this file.",
                    )
                positions: dict[str, tuple[int, ...]] = {}
            elif context == "replace_extensions":
                raw, indices, restored = interchange.replace_indexed_extensions(
                    original, data, fmt, current=before, allow_defaults=not model_profile,
                )
                positions = {"copied_blocks": indices, "restored_blocks": restored}
            elif context == "copy_extensions":
                raw, indices, relinked = interchange.review_indexed_extensions(original, data, fmt)
                positions = {"copied_blocks": indices, "relinked_blocks": relinked}
            else:
                if model_profile:
                    raise ValueError(_PROFILE_BASELINE)
                raw, indices = interchange.resolve_defaults(original, data, fmt)
                positions = {"restored_blocks": indices}
            resolved = parse_edid(raw)
            result = document(resolved, original=original, connector=connector, model_profile=model_profile)
            result.update(positions)
            result["diff"] = compare_documents(parse_edid(before), resolved)
            return jsonify(result)
        # Passive inspection can preserve extension errors. Ordinary imports remain strict.
        profile = None
        if not (inspect and fmt in ("auto", "bin") and data.startswith(EDID_HEADER)):
            data, profile = interchange.open_document(data, fmt)
        # Reset and subsequent editing start at the candidate. A profile is never a display read.
        result = document(parse_edid(data), model_profile=profile is not None)
        if profile is not None:
            result["model_profile"] = profile
        return jsonify(result)

    @app.post("/api/parse")
    @app.post("/api/import")
    def api_import() -> Response:
        return _handle_import(inspect=request.path == "/api/parse")

    @app.post("/api/import/complete")
    def api_import_complete() -> Response:
        return _handle_import(fixed_context="complete")

    @app.post("/api/import/defaults")
    def api_import_defaults() -> Response:
        return _handle_import(fixed_context="defaults")

    @app.post("/api/import/copy-extensions")
    def api_import_copy_extensions() -> Response:
        return _handle_import(fixed_context="copy_extensions")

    @app.post("/api/import/replace-extensions")
    def api_import_replace_extensions() -> Response:
        return _handle_import(fixed_context="replace_extensions")

    @app.post("/api/import/inf-extension")
    def api_import_inf_extension() -> Response:
        return _handle_import(fixed_context="inf_extension")

    @app.post("/api/import/cru-file-copy")
    def api_import_cru_file_copy() -> Response:
        return _handle_import(fixed_context="cru_file_copy")

    @app.post("/api/import/cru-extension-copy")
    def api_import_cru_extension_copy() -> Response:
        return _handle_import(fixed_context="cru_extension_copy")

    @app.post("/api/import/cru-indexed-copy")
    def api_import_cru_indexed_copy() -> Response:
        return _handle_import(fixed_context="cru_indexed_copy")

    @app.post("/api/timing-preview")
    def api_timing_preview() -> Response:
        data = body("edid_hex", "operation")
        operation = fields(data["operation"], ("type", "params"), ("extension",))
        return jsonify(timing=editor.preview_timing(hex_data(data, "edid_hex"), operation))

    @app.post("/api/modify")
    def api_modify() -> Response:
        g.applied_before_error = []
        data = _edit_request()
        raw = hex_data(data, "edid_hex")
        original, connector, model_profile = raw, None, False
        if "origin" in data or "original_hex" in data:
            if "original_hex" not in data or "origin" not in data:
                raise ValueError("Supply both original_hex and origin")
            original = hex_data(data, "original_hex")
            origin = reviews.verify(data, original)
            connector = origin["connector"]
            model_profile = origin.get("model_profile", False)
        # Unbound edit requests are always an offline file, never a connector.
        try:
            excluded: dict[str, Any] = {}
            modified, positions, from_original = editor.edit_with_origins(
                raw, data["modifications"], original=original, excluded=excluded,
            )
        except editor.OperationError as exc:
            g.applied_before_error = [step["type"] for step in data["modifications"][:exc.index - 1]]
            name = data["modifications"][exc.index - 1].get("type")
            extra = dict(getattr(g, "error_extra", None) or {})
            extra.update(
                operation_index=exc.index,
                operation_type=name if isinstance(name, str) else None,
            )
            g.error_extra = extra
            if len(data["modifications"]) == 1:
                raise ValueError(exc.reason) from exc
            if isinstance(name, str):
                spec = MODIFIER_REGISTRY.get(name)
                label = spec.error_label if spec is not None else name.replace("_", " ")
                raise ValueError(f"Operation {exc.index} ({label}): {exc.reason}") from exc
            raise
        result = document(modified, original=original, connector=connector, model_profile=model_profile)
        result["applied"] = [step["type"] for step in data["modifications"]]
        if request.mimetype == "multipart/form-data" and excluded:
            # Only the values still hidden after the entire validated plan.
            result["property_inclusion"] = excluded
        result["block_origins"] = positions
        if from_original:
            result["block_origins_from_original"] = True
        result["diff"] = compare_documents(parse_edid(raw), modified)
        return jsonify(result)

    @app.post("/api/diff")
    def api_diff() -> Response:
        data = body("original_hex", "modified_hex")
        return jsonify(compare_documents(
            parse_edid(hex_data(data, "original_hex")), parse_edid(hex_data(data, "modified_hex")),
        ))

    @app.post("/api/export")
    def api_export() -> Response:
        data = body(
            *DELIVERY,
            optional=("format", "draft", "default_extensions", "template_extensions", "allow_experimental"),
        )
        delivery = reviews.check(data)
        fmt, draft = data.get("format", "bin"), flag(data, "draft")
        if "template_extensions" in data:
            if not draft or "default_extensions" in data:
                raise ValueError("Choose only template extensions and acknowledge the offline draft")
            content = interchange.encode_default_template(
                delivery.candidate, data["template_extensions"], fmt, edited_from=delivery.original,
            )
            suffix = "bin" if fmt == "cru-bin" else fmt
            filename = f"edid-cru-template-draft.{suffix}"
        elif "default_extensions" in data:
            if delivery.model_profile:
                raise ValueError(_PROFILE_BASELINE)
            if fmt not in interchange.DEFAULT_EXPORT_FORMATS or draft:
                raise ValueError("CRU defaults require CRU partial BIN, DAT, TXT, CSV or INF with draft mode off")
            # The encoder rechecks normal export validity and the requested original positions.
            content = interchange.encode_default_export(
                delivery.original, delivery.candidate, data["default_extensions"], fmt,
            )
            suffix = "bin" if fmt == "cru-bin" else fmt
            filename = f"edid-cru-defaults.{suffix}"
        else:
            if fmt == "cru-bin":
                raise ValueError("Choose at least one default extension for a CRU partial binary")
            if fmt not in interchange.EXPORT_FORMATS:
                raise ValueError("Unsupported export format")
            if draft:
                validate_draft(delivery.candidate, edited_from=delivery.original)
            else:
                if flag(data, "allow_experimental"):
                    validate_export(delivery.original, delivery.candidate, allow_experimental=True)
                else:
                    validate_export(delivery.original, delivery.candidate)
            content = interchange.export_edid(delivery.candidate, fmt)
            filename = f"edid-{'draft' if draft else 'modified'}.{fmt}"
        return Response(content, mimetype="application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename={filename}"})

    def start_trial(
        entries: list[dict[str, Any]],
        timeout: int,
        *,
        allow_experimental: bool = False,
        target_mode: ModeTarget | None = None,
    ) -> tuple[Response, int]:
        if type(timeout) is not int or not 1 <= timeout <= 120:
            raise ValueError("timeout_seconds must be an integer from 1 through 120")
        edits = reviews.device_edits(entries, allow_experimental=allow_experimental)
        via_polkit = privilege_or_polkit("write_trial" if len(edits) == 1 else "write_group_trial")
        trial = trials.start(
            owner(),
            edits,
            timeout,
            authorize=lambda: reviews.check_many(entries, consume=True),
            via_polkit=via_polkit,
            allow_experimental=allow_experimental,
            target_mode=target_mode,
        )
        signal_cache.invalidate_connectors(trial.connectors)
        try:
            return _trial_response(trial, wait=True)
        finally:
            signal_cache.invalidate_connectors(trial.connectors)

    @app.post("/api/write")
    def api_write() -> tuple[Response, int]:
        data = body(
            *DELIVERY,
            "connector",
            "confirm",
            optional=("timeout_seconds", "allow_experimental", "target_mode"),
        )
        confirmed(data)
        raw_target_mode = data.get("target_mode")
        target_mode = validate_mode_target(raw_target_mode) if raw_target_mode is not None else None
        return start_trial(
            [data],
            data.get("timeout_seconds", 15),
            allow_experimental=flag(data, "allow_experimental"),
            target_mode=target_mode,
        )

    @app.post("/api/write-group")
    def api_write_group() -> tuple[Response, int]:
        data = body("displays", "confirm", optional=("timeout_seconds", "allow_experimental"))
        confirmed(data)
        return start_trial(
            group_entries(data["displays"]),
            data.get("timeout_seconds", 30),
            allow_experimental=flag(data, "allow_experimental"),
        )

    @app.get("/api/trials")
    def api_trials() -> Response:
        return jsonify(trials=trials.recent(owner()))

    @app.post("/api/trial/recovery")
    def api_trial_recovery() -> Response:
        data = body("trial_id", "connector", "action", optional=("dry_run", "confirm", "review_sha256"))
        validate_connector(data["connector"])
        connector = str(data["connector"])
        if not isinstance(data["trial_id"], str) or data["action"] not in ("restore", "bypass"):
            raise ValueError("Specify the trial and choose restore or bypass")
        supplied = data.get("review_sha256")
        if flag(data, "dry_run"):
            if "confirm" in data or "review_sha256" in data:
                raise ValueError("Review recovery separately before confirming")
            return jsonify(trials.recover(owner(), data["trial_id"], connector, data["action"], reviews, supplied))
        confirmed(data)
        if not isinstance(supplied, str) or len(supplied) != 64:
            raise ValueError("Supply the recovery review_sha256 from the preview")
        try:
            return jsonify(trials.recover(owner(), data["trial_id"], connector, data["action"], reviews, supplied))
        finally:
            signal_cache.invalidate_connectors((connector,))

    @app.post("/api/trial")
    def api_trial() -> tuple[Response, int]:
        data = body("trial_id", "decision", optional=("shortcut",))
        allowed = ("keep", "undo", "status", "observe", "refresh_signal")
        if not isinstance(data["trial_id"], str) or data["decision"] not in allowed:
            raise ValueError(
                "Specify the trial_id and a decision of keep, undo, status, observe or refresh_signal"
            )
        user = owner()
        decision = str(data["decision"])
        if "shortcut" in data:
            if data["shortcut"] != "F8" or decision != "undo":
                raise ValueError("F8 can only undo a pending trial")
            trial = trials.undo_shortcut(user, data["trial_id"])
            signal_cache.invalidate_connectors(trial.connectors)
            return _trial_response(trial)
        trial = trials.lookup(user, data["trial_id"])
        if decision in ("keep", "undo"):
            try:
                return _trial_response(trial, decision)
            finally:
                signal_cache.invalidate_connectors(trial.connectors)
        return _trial_response(trial, decision)

    return app


def main() -> None:
    """Use the same bound, authenticated startup path as the command line."""
    from ..cli import main as launch

    raise SystemExit(launch(["gui"]))


if __name__ == "__main__":
    main()
