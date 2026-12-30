"""Human-readable EDID field summaries in physical block order."""

from __future__ import annotations

import html
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import fields, is_dataclass, replace

from .diagnostics import observations
from .layout import EXTENSIONS, Record
from .modes import cta_avi_pr_codes, cta_timing_variants
from .parser import EdidData
from .parser._common import AUDIO_EXTENSION_NAMES, AUDIO_FORMAT_NAMES, SPEAKER_IDS, SPEAKERS
from .parser._cta_aux import HDR10_PREFIX, OUI_UWA, parse_hdr10_plus
from .parser.cta import (
    DSC_SLICES,
    FRL_GBPS,
    HF_FLAGS,
    OUI_DOLBY,
    _is_microsoft_display_vsdb,
    _parse_hdr_dynamic_metadata,
    _parse_hf_vsdb,
    resolve_vic,
)
from .parser.displayid import (
    _PRODUCT_TYPES,
    _VESA_OUI,
    _displayport,
    _identity,
    _opaque_metadata,
    _params,
    _tile,
    displayid_tag_issue,
    displayid_version_issue,
    validate_displayid_record,
)
from .parser.models import (
    ColorimetryData,
    CtaBlock,
    DetailedTiming,
    DisplayDescriptor,
    DisplayIdBlock,
    DisplayIdInterfaceFeatures,
    DisplayIdTiming,
    DisplayInfoBlock,
    DolbyAudio,
    DpvlBlock,
    Hdr10Plus,
    HdrStaticMetadata,
    LocalizedBlock,
    ShortAudioDescriptor,
    ShortVideoDescriptor,
    SpeakerLocation,
    VtbBlock,
)
from .signals import Inventory, inventory

__all__ = [
    "cta_record_summary",
    "cta_transmission_note",
    "displayid_adaptive_rates",
    "displayid_transfer_summaries",
    "format_all_fields",
    "format_audio_block",
    "format_base_block",
    "format_base_dtds",
    "format_base_features",
    "format_colorimetry",
    "format_cta_block",
    "format_cta_dtds",
    "format_displayid",
    "format_dtd_line",
    "format_frl_summary",
    "format_hdmi_vsdb",
    "format_hdr",
    "format_hf_vsdb",
    "format_mode_line",
    "format_model_code",
    "format_speaker_allocation",
    "format_video_modes",
    "format_warnings",
    "hex_dump",
]


_SCAN_CE_IT_LABELS: dict[int, str] = {
    0: "not supported",
    1: "always overscanned",
    2: "always underscanned",
    3: "both overscan and underscan",
}
_SCAN_PT_LABELS: dict[int, str] = {
    0: "no data",
    1: "always overscanned",
    2: "always underscanned",
    3: "both overscan and underscan",
}
_RANGE_TIMING_SUPPORT: dict[int, str] = {
    0: "default GTF",
    1: "range limits only",
    2: "secondary GTF",
    4: "CVT",
}
_DTD_STEREO_CODES: dict[int, str] = {
    0: "none",
    1: "none (interleaved bit set)",
    2: "field sequential right",
    3: "2-way interleaved right",
    4: "field sequential left",
    5: "2-way interleaved left",
    6: "4-way interleaved",
    7: "side-by-side interleaved",
}
_DID_STEREO_CODES: dict[int, str] = {
    0: "mono only",
    1: "stereo only",
    2: "mono and stereo",
    3: "reserved",
}
_DID_ASPECT_CODES: dict[int, str] = {
    0: "1:1",
    1: "5:4",
    2: "4:3",
    3: "15:9",
    4: "16:9",
    5: "16:10",
    6: "64:27",
    7: "256:135",
    8: "undefined",
}
_DID_TIMING_TYPES: dict[int, str] = {
    1: "Type I (detailed)",
    7: "Type VII (detailed)",
}
_HDMI_IMAGE_SIZE_CODES: dict[int, str] = {
    0: "no additional info",
    1: "correct aspect ratio (size approximate)",
    2: "correct size (nearest 1 cm)",
    3: "correct size (nearest 5 cm)",
}


def _format_enum(code: int, labels: Mapping[int, str], fallback: str = "reserved") -> str:
    return f"{labels.get(code, fallback)} ({code})"


def format_model_code(code: int) -> str:
    """Format an EDID model/product code as hex with decimal in parentheses."""
    return f"0x{code:04X} ({code})"


def format_frl_summary(code: int) -> str:
    """Format an HDMI Forum FRL selector code with aggregate rate and lane topology."""
    if code == 0:
        return "-"
    if 0 < code < len(FRL_GBPS):
        gbps = FRL_GBPS[code]
        lanes = 3 if code <= 2 else 4
        return f"{gbps} Gbit/s ({gbps // lanes}G{lanes}L)"
    return f"reserved ({code})"


def _mode(width: int, height: int, interlaced: bool, hz: float) -> str:
    if interlaced:
        return f"{width}x{height}i @ {hz:.2f} Hz field rate ({hz / 2:.2f} frames/s)"
    return f"{width}x{height} @ {hz:.2f} Hz"


def format_mode_line(width: int, height: int, interlaced: bool, refresh_hz: float) -> str:
    """Format a display mode line, distinguishing interlaced field and frame rates."""
    return _mode(width, height, interlaced, refresh_hz)


def format_dtd_line(dt: DetailedTiming) -> str:
    """Show full-frame dimensions and distinguish field and frame frequencies."""
    return _mode(dt.h_active, dt.frame_v_active, dt.interlaced, dt.refresh_rate)


_format_dtd = format_dtd_line


def _geometry(
    result: dict[str, str],
    label: str,
    timing: DetailedTiming | DisplayIdTiming,
) -> None:
    """Keep porch, sync and border edits visible even at identical refresh rates."""
    result[f"{label} Pixel Clock (kHz)"] = str(timing.pixel_clock_khz)
    if isinstance(timing, DetailedTiming):
        h_blank, v_blank = timing.h_blanking, timing.frame_v_blanking
        v_front, v_width = timing.frame_v_front_porch, timing.frame_v_sync_width
        result[f"{label} Image Size (mm)"] = f"{timing.h_image_size_mm}x{timing.v_image_size_mm}"
        result[f"{label} Borders"] = f"{timing.h_border} horizontal, {timing.v_border} vertical"
        sync = ["analog composite", "bipolar analog composite", "digital composite", "digital separate"]
        result[f"{label} Sync"] = sync[timing.sync_type] if 0 <= timing.sync_type < len(sync) else "unknown"
        result[f"{label} Stereo Code"] = _format_enum(timing.stereo_mode, _DTD_STEREO_CODES, "unknown")
        if timing.serrated is not None:
            result[f"{label} Serration"] = str(timing.serrated)
        if timing.sync_on_green is not None:
            result[f"{label} Sync on Green"] = str(timing.sync_on_green)
    else:
        h_blank, v_blank = timing.h_blank, timing.v_blank
        v_front, v_width = timing.v_front_porch, timing.v_sync_width
        result[f"{label} Type"] = _format_enum(timing.timing_type, _DID_TIMING_TYPES, "unknown")
        result[f"{label} Revision"] = str(timing.revision)
        if timing.timing_type == 7 and timing.revision >= 2:
            result[f"{label} YCbCr 4:2:0"] = str(timing.ycbcr420)
        else:
            result[f"{label} Preferred"] = str(timing.preferred)
        result[f"{label} Aspect Code"] = _format_enum(timing.aspect_code, _DID_ASPECT_CODES)
        result[f"{label} Stereo Code"] = _format_enum(timing.stereo, _DID_STEREO_CODES)
        if timing.timing_type == 7 and timing.revision >= 1:
            result[f"{label} DSC Passthrough"] = str(timing.dsc_passthrough)
    for axis, units, blank, front, width, positive in (
        ("Horizontal", "px", h_blank, timing.h_front_porch, timing.h_sync_width, timing.h_sync_positive),
        ("Vertical", "lines", v_blank, v_front, v_width, timing.v_sync_positive),
    ):
        result[f"{label} {axis} Blanking ({units})"] = str(blank)
        result[f"{label} {axis} Front Porch ({units})"] = str(front)
        result[f"{label} {axis} Sync Width ({units})"] = str(width)
        if positive is not None:
            result[f"{label} {axis} Sync Polarity"] = "positive" if positive else "negative"


def _timings(timings: Sequence[DetailedTiming], prefix: str) -> dict[str, str]:
    result = {}
    for i, timing in enumerate(timings, 1):
        key = f"{prefix} {i}"
        result[key] = format_dtd_line(timing)
        _geometry(result, key, timing)
    return result


def _detail(value: object) -> str:
    """Compact less common records. Preserve the distinction between zero and unknown."""
    if isinstance(value, bytes):
        return value.hex(" ").upper()
    if isinstance(value, float):
        return f"{value:.9g}"
    if isinstance(value, (tuple, list)):
        return ", ".join(_detail(v) for v in value)
    if not isinstance(value, type) and is_dataclass(value):
        return ", ".join(
            f"{f.name.replace('_', ' ')} {_detail(getattr(value, f.name))}"
            for f in fields(value)
            if f.name not in {"raw", "raw_payload", "record_index", "index", "offset", "issues"}
            and getattr(value, f.name) is not None
        )
    return str(value)


def _additional(entries: dict[str, str], label: str, values: Sequence[object]) -> None:
    for i, item in enumerate(values, 1):
        entries[f"{label} {i}"] = _detail(item)


def format_base_block(edid: EdidData) -> dict[str, str]:
    b = edid.base
    result = {
        "Manufacturer ID": b.manufacturer_id,
        "Model Code": format_model_code(b.model_code),
        "Serial Number": str(b.serial_number),
        "EDID Version": f"{b.edid_version}.{b.edid_revision}",
        "Extension Count": str(b.extension_count),
        "Checksum": f"0x{b.checksum:02X}",
    }
    if edid.effective_extension_count != b.extension_count:
        result["Effective Extension Count"] = str(edid.effective_extension_count)
    product = edid.product_information
    if product and product.identifier:
        result["CTA Manufacturer ID"] = product.identifier
        if product.version is not None:
            result["CTA Product Information Version"] = str(product.version)
    if edid.display_name is not None:
        result["Monitor Name"] = edid.display_name
    if product and product.name:
        result["Name Source"] = "CTA product information"
        if b.monitor_name is not None:
            result["Base Monitor Name"] = b.monitor_name
    if b.monitor_serial is not None:
        result["Monitor Serial"] = b.monitor_serial
    for index, descriptor in enumerate(b.descriptors, 1):
        if isinstance(descriptor, DisplayDescriptor):
            if descriptor.text is not None and (
                descriptor.tag == 0xFE
                or sum(isinstance(d, DisplayDescriptor) and d.tag == descriptor.tag for d in b.descriptors) > 1
            ):
                result[f"Descriptor {index} Text (0x{descriptor.tag:02X})"] = descriptor.text
            elif descriptor.tag not in (0x10, 0xFA, 0xFC, 0xFD, 0xFE, 0xFF, 0xF7, 0xF8):
                result[f"Descriptor {index} (0x{descriptor.tag:02X})"] = _detail(descriptor.raw[5:])
            if descriptor.dcm_coefficients is not None:
                result[f"Display Color Management (slot {index})"] = " · ".join(
                    f"{color} a3 {a3 / 100:.2f}, a2 {a2 / 100:.2f}"
                    for color, (a3, a2) in zip(("Red", "Green", "Blue"), descriptor.dcm_coefficients, strict=True)
                )
    if b.chromaticity is not None:
        for component in fields(b.chromaticity):
            name = component.name.replace("_", " ").title()
            result[f"Chromaticity {name}"] = _detail(getattr(b.chromaticity, component.name))
    rl = b.display_range_limits
    if rl is not None:
        result.update(
            {
                "Range Limits Min V (Hz)": str(rl.min_v_rate_hz),
                "Range Limits Max V (Hz)": str(rl.max_v_rate_hz),
                "Range Limits Min H (kHz)": str(rl.min_h_rate_khz),
                "Range Limits Max H (kHz)": str(rl.max_h_rate_khz),
                "Range Limits Max Pixel Clock (MHz)": _detail(rl.max_pixel_clock_mhz),
                "Range Timing Support": _format_enum(rl.timing_support, _RANGE_TIMING_SUPPORT),
                "Range Formula Bytes": _detail(rl.formula_data),
            }
        )
    _additional(result, "Established Timing", b.established_timings)
    _additional(result, "Established Timing III DMT", b.established_timings_iii)
    _additional(result, "Standard Timing", b.standard_timings)
    _additional(result, "Additional Standard Timing", b.additional_standard_timings)
    _additional(result, "CVT Timing", b.cvt_timings)
    return result


def format_cta_block(edid: EdidData) -> dict[str, str]:
    if edid.cta is None:
        return {}
    cta = edid.cta
    result = {"CTA Revision": str(cta.revision)}
    if cta.revision >= 2:
        result.update(
            {
                "Underscan": str(cta.underscan),
                "Basic Audio": str(cta.basic_audio),
                "YCbCr 4:4:4": str(cta.ycbcr444),
                "YCbCr 4:2:2": str(cta.ycbcr422),
                "Native DTD Count": str(cta.native_dtds),
            }
        )
    vc = cta.video_capability
    if vc:
        result.update(
            {
                "Video Capability CE Scan": _format_enum(vc.ce_overunderscan, _SCAN_CE_IT_LABELS, "unknown"),
                "Video Capability IT Scan": _format_enum(vc.it_overunderscan, _SCAN_CE_IT_LABELS, "unknown"),
                "Video Capability PT Scan": _format_enum(vc.pt_overunderscan, _SCAN_PT_LABELS, "unknown"),
                "Video Capability Selectable RGB Quantization (QS)": str(vc.selectable_rgb_quantization),
                "Video Capability Selectable YCC Quantization (QY)": str(vc.selectable_ycc_quantization),
            }
        )
    return result


def format_hf_vsdb(edid: EdidData) -> dict[str, str]:
    if edid.cta is None or edid.cta.hf_vsdb is None:
        return {}
    hf = edid.cta.hf_vsdb
    result = {
        "HDMI Forum Record": "SCDB" if hf.is_scdb else "HF-VSDB",
        "HDMI Forum Version": str(hf.version),
        "Max FRL Rate": str(hf.max_frl_rate),
        "VRR Enabled": str(hf.vrr_enabled),
        "Max TMDS Char Rate (MHz)": str(hf.max_tmds_character_rate_mhz),
        "DSC FRL Rate": str(hf.dsc_frl_rate),
    }
    labels = {
        "scdc_present": "SCDC Present",
        "rr_capable": "SCDC Read Request",
        "allm": "ALLM",
        "fapa": "FAPA Start Location",
        "qms": "QMS",
        "fva": "FVA",
        "dsc_1p2": "DSC 1.2",
        "dc_420_30bit": "4:2:0 Deep Color 30-bit",
        "dc_420_36bit": "4:2:0 Deep Color 36-bit",
        "dc_420_48bit": "4:2:0 Deep Color 48-bit",
    }
    for key in HF_FLAGS:
        result[labels.get(key, key.replace("_", " ").upper())] = str(getattr(hf, key))
    for key, code in (("Max FRL", hf.max_frl_rate), ("DSC FRL", hf.dsc_frl_rate)):
        result[f"{key} (Gbit/s)"] = str(FRL_GBPS[code]) if 0 <= code < len(FRL_GBPS) else "reserved"
    if hf.vrr_min_present or hf.vrr_min_hz:
        result["VRR Min (Hz)"] = str(hf.vrr_min_hz)
    if hf.vrr_max_present or hf.vrr_max_hz or hf.vrr_enabled:
        result["VRR Max (Hz)"] = "mode-dependent" if hf.vrr_enabled and not hf.vrr_max_hz else str(hf.vrr_max_hz)
    if hf.dsc_max_slices_code is not None:
        result["DSC Slice Selector"] = str(hf.dsc_max_slices_code)
        supported = hf.dsc_max_slices_code < len(DSC_SLICES)
        result["DSC Max Slices"] = str(hf.dsc_max_slices) if supported else "unsupported"
        result["DSC Clock Per Slice (MHz)"] = str(hf.dsc_clock_per_slice_mhz) if supported else "unsupported"
    if hf.dsc_max_chunk_code is not None:
        result["DSC Chunk Code"] = str(hf.dsc_max_chunk_code)
        result["DSC Max Chunk (KiB)"] = str(hf.dsc_max_chunk_kib)
        result["DSC Max Chunk (bytes)"] = str(hf.dsc_max_chunk_bytes)
    return result


def format_hdmi_vsdb(edid: EdidData) -> dict[str, str]:
    if edid.cta is None or edid.cta.hdmi_vsdb is None:
        return {}
    hv = edid.cta.hdmi_vsdb
    result = {
        "HDMI Source Physical Address": hv.source_physical_address,
        "HDMI Max TMDS Clock (MHz)": str(hv.max_tmds_clock_mhz),
        "HDMI Deep Color 30-bit": str(hv.dc_30bit),
        "HDMI Deep Color 36-bit": str(hv.dc_36bit),
        "HDMI Deep Color 48-bit": str(hv.dc_48bit),
        "HDMI Deep Color Y444": str(hv.dc_y444),
        "HDMI Content Type Graphics": str(hv.content_type_graphics),
        "HDMI Content Type Photo": str(hv.content_type_photo),
        "HDMI Content Type Cinema": str(hv.content_type_cinema),
        "HDMI Content Type Game": str(hv.content_type_game),
        "HDMI Supports AI": str(hv.supports_ai),
        "Dual-link DVI": str(hv.dual_link_dvi),
        "HDMI Video Present": str(hv.video_present),
    }
    for kind, present in (
        ("video", hv.latency_present),
        ("audio", hv.latency_present),
        ("interlaced_video", hv.interlaced_latency_present),
        ("interlaced_audio", hv.interlaced_latency_present),
    ):
        duration = getattr(hv, kind + "_latency_ms")
        supported = getattr(hv, kind + "_supported")
        if present or duration is not None:
            label = kind.replace("_", " ").title()
            value = "unsupported" if supported is False else "unspecified" if duration is None else str(duration)
            result[f"HDMI {label} Latency (ms)"] = value
    if hv.video_present:
        result["HDMI Image Size Code"] = _format_enum(hv.image_size_code, _HDMI_IMAGE_SIZE_CODES, "unknown")
        result["HDMI VICs"] = _detail(hv.hdmi_vics)
        result["HDMI 3D Present"] = str(hv.three_d_present)
        if hv.three_d_present:
            result["HDMI 3D Structure Bitmap"] = f"0x{hv.three_d_structures_all:04X}"
            if hv.three_d_mask is not None:
                result["HDMI 3D SVD Mask"] = f"0x{hv.three_d_mask:04X}"
    return result


def format_base_features(edid: EdidData) -> dict[str, str]:
    f = edid.base.features
    if f is None:
        return {}
    result: dict[str, str] = {}
    vi = f.video_input
    if vi.is_digital:
        version = edid.base.edid_version, edid.base.edid_revision
        if version == (1, 4):
            depth = f"{vi.bit_depth}-bit" if vi.bit_depth else "unspecified depth"
            result["Video Input"] = f"digital, {depth}, {vi.interface or 'unspecified'}"
        elif version == (1, 3):
            result["Video Input"] = "digital, DFP compatible" if vi.dfp_compatible else "digital"
        else:
            result["Video Input"] = f"digital (input byte 0x{edid.base.raw[20]:02X})"
    else:
        result["Video Input"] = "analog"
        if vi.analog_level is not None:
            result["Analog Input"] = _detail(vi)
    if f.aspect_ratio is not None:
        result["Screen Aspect Ratio"] = f"{f.aspect_ratio:.6g}:1"
    elif f.screen_width_cm and f.screen_height_cm:
        result["Screen Size"] = f"{f.screen_width_cm}x{f.screen_height_cm} cm"
    else:
        result["Screen Size"] = "unspecified"
    if f.gamma is None:
        result["Gamma"] = ("extension data required" if (edid.base.edid_version, edid.base.edid_revision) == (1, 4)
                           else "unspecified")
    else:
        result["Gamma"] = str(round(f.gamma, 2))
    if f.model_year is not None:
        result["Model Year"] = str(f.model_year)
    elif f.manufacture_year is not None:
        week = f"week {f.manufacture_week}" if f.manufacture_week else "week unspecified"
        result["Manufacture Date"] = f"{week}, year {f.manufacture_year}"
    dpms = [
        k
        for k, flag in (("standby", f.dpms_standby), ("suspend", f.dpms_suspend), ("active-off", f.dpms_active_off))
        if flag
    ]
    if dpms:
        result["DPMS"] = ", ".join(dpms)
    result["Color Type"] = f.color_type
    result["sRGB Default"] = str(f.srgb_default)
    result["Preferred Timing Present"] = str(f.preferred_timing_present)
    if edid.base.edid_revision == 4:
        result["Preferred Timing Native"] = str(f.preferred_timing_native)
        result["Continuous Frequency"] = str(f.continuous_frequency)
    else:
        result["Default GTF"] = str(f.default_gtf)
    return result


def format_base_dtds(edid: EdidData) -> dict[str, str]:
    return _timings(edid.base.detailed_timings, "DTD")


def cta_transmission_note(vic: int) -> str:
    """Describe the permitted variants at the table clock without selecting an AVI setting."""
    variants = cta_timing_variants(vic)
    notes = []
    if len(variants) > 1:
        rates = ", ".join(f"{v.v_total} lines at {v.actual_refresh_hz:.3f} Hz" for v in variants)
        notes.append(f"{variants[0].pixel_clock_khz / 1000:g} MHz gives {rates}")
        notes.append(f"The display must accept all listed line counts at {variants[0].aspect}")
    codes = cta_avi_pr_codes(vic)
    if len(codes) > 1:
        values = f"{codes[0]}–{codes[-1]}" if len(codes) > 3 else ", ".join(map(str, codes))
        notes.append(f"AVI must specify a pixel repetition code ({values})")
        # CTA-861-I Table 1 note q covers only a subset of Table 16's variable-repeat formats.
        if 10 <= vic <= 15 or 25 <= vic <= 28:
            notes.append("The display must support AVI InfoFrames and every listed repetition code")
    elif codes == (1,):
        notes.append("Each pixel sent twice")
    return " · ".join(notes)


def _video_modes(modes: Sequence[ShortVideoDescriptor], prefix: str = "") -> dict[str, str]:
    result: dict[str, str] = {}
    repeated = Counter(svd.vic for svd in modes)
    for position, svd in enumerate(modes, 1):
        resolution = resolve_vic(svd.vic)
        desc = "unknown"
        if resolution:
            desc = _mode(resolution.width, resolution.height, resolution.interlaced, resolution.refresh_hz)
            if note := cta_transmission_note(svd.vic):
                desc += f" · {note}"
        if svd.native:
            desc += " (native)"
        if svd.y420_capable:
            desc += " (4:2:0 capable)"
        key = f"{prefix}VIC {svd.vic}"
        if repeated[svd.vic] > 1:
            key += f" (SVD {position})"
        result[key] = desc
    return result


def format_video_modes(edid: EdidData) -> dict[str, str]:
    if edid.cta is None:
        return {}
    return {**_video_modes(edid.cta.video_data_block), **_video_modes(edid.cta.y420_video_data_block, "4:2:0 only ")}


def _audio_codec_name(sad: ShortAudioDescriptor) -> str | None:
    ext = sad.format_code_extension
    return AUDIO_EXTENSION_NAMES.get(ext) if ext is not None else AUDIO_FORMAT_NAMES.get(sad.format_code)


def format_audio_block(edid: EdidData, *, name_separator: str = ", ") -> dict[str, str]:
    if edid.cta is None:
        return {}
    result = {}
    for i, sad in enumerate(edid.cta.audio_data_block, 1):
        name = _audio_codec_name(sad)
        ext = sad.format_code_extension
        if name is None:
            kind = f"format {sad.format_code}" if ext is None else f"extension {ext}"
            result[f"Audio {i}"] = f"Other ({kind}){name_separator}hex {sad.raw.hex(' ')}"
            continue
        if ext is not None:
            name = f"{name} (extension {ext})"
        rates = ", ".join(f"{r:g}" for r in sad.sample_rates_khz)
        parts = []
        if sad.max_channels is not None:
            parts.append(f"{sad.max_channels}ch")
        if rates:
            parts.append(f"{rates} kHz")
        if sad.bit_depths:
            parts.append(f"{_detail(sad.bit_depths)} bit")
        if sad.max_bitrate_kbps is not None:
            parts.append(f"{sad.max_bitrate_kbps} kbit/s")
        if sad.profile is not None:
            parts.append(f"profile {sad.profile}")
        if sad.level is not None:
            parts.append(f"level {sad.level}")
        if sad.format_flags is not None:
            parts.append(f"flags 0x{sad.format_flags:02X}")
        result[f"Audio {i}"] = name + name_separator + ", ".join(parts) if parts else name
    return result


def format_speaker_allocation(edid: EdidData) -> dict[str, str]:
    if edid.cta is None or edid.cta.speaker_allocation is None:
        return {}
    allocation = edid.cta.speaker_allocation
    names = [key.replace("_", "/").upper() for key in SPEAKERS if getattr(allocation, key)]
    summary = ", ".join(names)
    mask = int.from_bytes(allocation.raw_payload, "little")
    if allocation.bl_br or allocation.rlc_rrc or allocation.ls_rs:
        summary += (
            " (CTA-861.7 uses bit 3 for BL/BR, bit 6 as its legacy alias and bit 11 for LS/RS. "
            "The corrected edid-decode CTA-861-J map reads bit 3 as LS/RS and bit 6 as BL/BR.)"
        )
    if mask in (0x0807, 0x080F):
        summary += (
            " Linux ASoC reads only byte 0, so this Annex V mask can leave surround/rear channels missing; "
            "prefer linux-5.1 (0x0F) or linux-7.1 (0x4F) for Linux HDMI audio."
        )
    return {"Speakers": f"{summary or 'No named positions'} (mask 0x{mask:06X})"}


def _static_hdr(hs: HdrStaticMetadata | None) -> dict[str, str]:
    result: dict[str, str] = {}
    if hs:
        eotfs = [
            key
            for key, flag in (("Traditional SDR", hs.eotf_sdr), ("Traditional HDR", hs.eotf_hdr),
                              ("PQ", hs.eotf_pq), ("HLG", hs.eotf_hlg))
            if flag
        ]
        result["HDR Static EOTF"] = ", ".join(eotfs) or "none"
        result["HDR Static Metadata Type 1"] = str(hs.static_metadata_type1)
        for label, code, luminance in (
            ("Max Luminance", hs.max_luminance, hs.max_luminance_cd_m2),
            ("Max Frame Avg Luminance", hs.max_frame_avg_luminance, hs.max_frame_avg_luminance_cd_m2),
            ("Min Luminance", hs.min_luminance, hs.min_luminance_cd_m2),
        ):
            if code is not None:
                result[f"{label} Code"] = str(code)
                result[f"{label} (cd/m²)"] = _detail(luminance) if luminance is not None else "unspecified"
    return result


_MICROSOFT_USE = {
    0x01: "Test equipment", 0x02: "Generic display", 0x03: "Television",
    0x04: "Desktop productivity", 0x05: "Desktop gaming", 0x06: "Presentation",
    0x07: "Virtual reality", 0x08: "Augmented reality", 0x10: "Video wall",
    0x11: "Medical imaging", 0x12: "Dedicated gaming", 0x13: "Dedicated video monitor", 0x14: "Accessory display",
}


def _forum_driver_note(payload: bytes) -> str | None:
    """Only describe the published driver differences for the known SCDS layout."""
    if len(payload) < 7 or payload[3] != 1:
        return None
    forum = _parse_hf_vsdb(payload)
    notes = []
    if forum.dsc_1p2:
        if forum.dsc_max_slices_code == 7:
            notes.append(
                "DSC slice code 7 · CRU 1.5.3 and Linux DRM 7.4-rc3 read 16 slices at 400 MHz each. "
                "NVIDIA 620.85.02 reads 12 at 600 MHz each."
            )
        elif forum.dsc_max_slices_code == 8:
            notes.append(
                "DSC slice code 8 · NVIDIA 620.85.02 reads 12 slices at 900 MHz each. "
                "Linux DRM 7.4-rc3 reports no recognized limit."
            )
    for field, rate in (("FRL", forum.max_frl_rate), ("DSC FRL", forum.dsc_frl_rate if forum.dsc_1p2 else 0)):
        if 7 <= rate <= 9:
            notes.append(
                f"{field} code {rate} · Linux DRM 7.4-rc3 reads {FRL_GBPS[rate]} Gbit/s. "
                "NVIDIA 620.85.02 limits this field to 48 Gbit/s."
            )
    return " ".join(notes) or None


def _hdr_vivid_summary(payload: bytes) -> str:
    # Table 14 counts the CTA header as byte 0. This slice starts at byte 1.
    # Some TVs send a 14-byte payload. Only read the common prefix in that case.
    size = len(payload)
    if size not in (14, 27):
        return f"HDR Vivid · Unrecognized length ({size} payload bytes) · Kept raw"
    start, version = payload[4], payload[5] >> 4
    details = ["HDR Vivid", f"Start code {start}", f"Version {version}"]
    if size == 14:
        details.append("Short record · Common fields only")
    if start != 1 or version != 1:
        return " · ".join([*details, "Unrecognized profile · Kept raw"])
    high = int.from_bytes(payload[6:10], "little")
    low = int.from_bytes(payload[10:12], "little")
    flags = payload[12]
    monitor, receiver = bool(flags & 0x80), bool(flags & 0x40)
    details.extend([f"Monitor adaptation {monitor}", f"Receiver adaptation {receiver}"])
    if monitor or high or low:
        details.append(f"Declared D65 minimum {low / 10000:.4f}, maximum {high / 10000:.4f} cd/m²")
    if (high or low) and not monitor:
        details.append("Luminance set without monitor adaptation")
    if monitor and low > high:
        details.append("Minimum above maximum")
    if size == 27 and (payload[5] & 15 or flags & 63 or any(payload[13:])):
        details.append("Nonzero reserved data")
    return " · ".join(details)


def _vision_v1_note(payload: bytes) -> str | None:
    raw = payload[3:]  # Skip the Dolby OUI in the vendor payload.
    # The edid-decode and Amlogic readers disagree only for specific bits.
    if len(raw) not in (7, 10) or raw[0] >> 5 != 1:
        return None
    if len(raw) == 10:
        if raw[3]:
            return f"Dolby Vision v1 · Amlogic skips the latency byte (0x{raw[3]:02X}) in this layout"
        return None
    fields = []
    if raw[3] & 2:
        fields.append(f"latency selector {raw[3] & 3}")
    if raw[6] & 4:
        fields.append("red y coordinate")
    if fields:
        return "Dolby Vision v1 · Readers differ on the " + " and ".join(fields)
    return None


def cta_record_summary(tag: int, payload: bytes) -> str | None:
    """Describe an individual record without changing its bytes or activation policy."""
    if (tag == 3 and payload[:3] == b"\xd8\x5d\xc4") or (tag == 7 and payload[:3] == b"\x79\x00\x00"):
        return _forum_driver_note(payload)
    if tag == 7:
        if payload.startswith(b"\x01" + OUI_UWA):
            return _hdr_vivid_summary(payload)
        if payload.startswith(b"\x01" + OUI_DOLBY):
            return _vision_v1_note(payload[1:])
        if payload.startswith(HDR10_PREFIX) and len(payload) >= 5:
            metadata = parse_hdr10_plus(payload[4:])
            return (f"HDR10+ · Control byte 0x{payload[4]:02X} · Application version {metadata.application_version}"
                    f" · Full-frame index {metadata.full_frame_peak_luminance_index}"
                    f" · Peak index {metadata.peak_luminance_index}")
    if tag == 3 and _is_microsoft_display_vsdb(payload):
        # The final 16 bytes identify this particular device. Leave them in the raw record.
        version, flags = payload[3:5]
        use = flags & 0x1F
        details = [f"Microsoft v{version}", f"{_MICROSOFT_USE.get(use, 'Unknown use')} (0x{use:02X})"]
        if version == 3:
            details.append("Desktop" if flags & 0x40 else "Outside desktop")
            details.append(
                "Allows other compositors on Windows" if flags & 0x20 else "Requests Windows compositor only"
            )
        elif flags & 0x60:
            details.append("Unexpected usage flags for this version")
        if flags & 0x80:
            details.append("Reserved bit set")
        return " · ".join(details)
    if tag != 7 or payload[:1] != b"\x07":
        return None
    try:
        entries = _parse_hdr_dynamic_metadata(payload[1:]).entries
    except ValueError:
        return None
    modes = []
    for code, options in entries:
        if code != 2 or len(options) != 1 or options[0] & 0x80:
            continue
        version = options[0] & 0x0F
        if not version:
            modes.append("SL-HDR version 0 (legacy, ignore mode bits)")
            continue
        parts = [f"SL-HDR{part}" for part in (1, 2, 3) if options[0] & (8 << part)]
        modes.append(f"SL-HDR version {version} · " + (", ".join(parts) or "No modes indicated"))
    return " / ".join(modes) or None


def format_hdr(edid: EdidData) -> dict[str, str]:
    if edid.cta is None:
        return {}
    result = _static_hdr(edid.cta.hdr_static)
    dynamic = edid.cta.hdr_dynamic
    if dynamic:
        result["HDR Dynamic Types"] = _detail(dynamic.supported_types)
        _additional(result, "HDR Dynamic Record", dynamic.entries)
    return result


def format_colorimetry(edid: EdidData) -> dict[str, str]:
    if edid.cta is None or edid.cta.colorimetry is None:
        return {}
    return _colorimetry(edid.cta.colorimetry)


def _colorimetry(c: ColorimetryData) -> dict[str, str]:
    caps = [
        name
        for name, flag in (
            ("BT.2020 RGB", c.bt2020_rgb),
            ("BT.2020 YCC", c.bt2020_ycc),
            ("P3D65 and P3DCI (SMPTE ST 2113)", c.dci_p3),
            ("xvYCC601", c.xvycc601),
            ("xvYCC709", c.xvycc709),
            ("sYCC601", c.sycc601),
            ("opYCC601", c.opycc601),
            ("opRGB", c.oprgb),
            ("BT.2020 cYCC", c.bt2020_cycc),
            ("ICtCp", c.ictcp),
            ("sRGB", c.srgb),
            ("Default RGB", c.default_rgb),
        )
        if flag
    ]
    if c.metadata_profiles & 1:
        caps.append("gamut metadata (MD0)")
    if c.metadata_profiles & 14:
        caps.append(f"reserved metadata bits 0x{c.metadata_profiles & 14:X}")
    return {"Colorimetry": ", ".join(caps)} if caps else {}


def format_cta_dtds(edid: EdidData) -> dict[str, str]:
    return _timings(edid.cta.detailed_timings, "CTA DTD") if edid.cta else {}


def _displayid_timings(result: dict[str, str], timings: Sequence[DisplayIdTiming], prefix: str) -> None:
    for index, timing in enumerate(timings, 1):
        key = f"{prefix} Timing {index}"
        valid = (timing.h_active + timing.h_blank) and (timing.v_active + timing.v_blank)
        result[key] = _mode(timing.h_active, timing.v_active, timing.interlaced, timing.refresh_rate if valid else 0)
        _geometry(result, key, timing)


def _interface_formats(interface: DisplayIdInterfaceFeatures) -> str:
    """DisplayID 2.1a Table 4-30. The P3 input here specifically denotes DCI-P3."""
    base = ("sRGB", "BT.601", "BT.709 / BT.1886", "Adobe RGB", "DCI-P3", "BT.2020", "BT.2020 / PQ")
    spaces = ("Interface default", "sRGB", "BT.601", "BT.709", "Adobe RGB", "DCI-P3", "BT.2020", "Custom")
    curves = ("Interface default", "sRGB", "BT.601", "BT.1886", "Adobe RGB", "DCI-P3", "BT.2020",
              "Native gamma", "PQ", "HLG", "Custom")
    formats = [name for bit, name in enumerate(base) if (interface.color_eotf_flags or 0) & (1 << bit)]
    for code in interface.color_combinations:
        space, curve = divmod(code, 16)
        if space < len(spaces) and curve < len(curves):
            formats.append(f"{spaces[space]} / {curves[curve]}")
        else:
            formats.append(f"Reserved 0x{code:02X}")
    return ", ".join(formats)


def _displayid_number(value: float) -> str:
    """The editor requires exact 12-bit fractions and binary16 levels, including subnormals."""
    return repr(value).removesuffix(".0")


def displayid_adaptive_rates(edid: EdidData, modes: Inventory | None = None) -> dict[tuple[int, int], str]:
    """Describe the timing-dependent DisplayID limits without changing the encoded range."""
    from .validation import displayid_adaptive_ranges

    # DisplayID 2.1a §4.9 allows one 2Bh block, at most 19 six-byte descriptors.
    # Keep repeated blocks inspectable without pairing every range with every timing.
    sections = [ext.decoded for ext in edid.extensions if isinstance(ext.decoded, DisplayIdBlock)]
    if not edid.extensions and edid.displayid is not None:
        sections.append(edid.displayid)
    if sum(record.tag == 0x2B for section in sections for record in section.data_blocks) != 1:
        return {}
    bounds = [(band.min_hz, band.max_hz) for section in sections for band in section.adaptive_sync]
    if not bounds:
        return {}
    limits = displayid_adaptive_ranges(inventory(edid) if modes is None else modes, bounds)
    result = {}
    for key, matches in limits.items():
        if not matches:
            continue
        maximum = key[1]
        # Put the preferred base rate first, retaining deterministic order within each group.
        matches.sort(key=lambda row: row[2] != maximum)
        parts = [f"descriptor upper {matches[0][6]:.3f} Hz"]
        shown = matches[:6]
        for width, height, nominal, clock, total, lower, _ in shown:
            minimum = "min not calculated" if lower is None else f"min {lower:.3f} Hz"
            cap = f", base cap {nominal} Hz" if nominal < maximum else ""
            parts.append(f"RB3 {width}×{height} @ {nominal} Hz ({clock} kHz, {total} px/line), {minimum}{cap}")
        if omitted := len(matches) - len(shown):
            parts.append(f"{omitted} more RB3 timing{'s' if omitted != 1 else ''}")
        result[key] = " · ".join(parts)
    return result


def displayid_transfer_summaries(block: DisplayIdBlock) -> dict[int, str]:
    """Include undecoded transfer records in physical order, keeping their original bytes visible."""
    decoded = {item.record_index: item for item in block.eotfs}
    summaries = {}
    for index, row in enumerate(block.data_blocks):
        if row.tag != 0x0E:
            continue
        transfer = decoded.get(index)
        if transfer is None:
            description = f"Undecoded header 0x{row.revision:02X} · No supported transfer data"
        elif not transfer.has_transfer_data:
            description = f"Transfer ID {transfer.transfer_id} · No supported transfer data"
        else:
            kind = "Parametric" if row.payload[0] & 0x20 else "Sampled"
            count = transfer.eotf_count
            description = f"Transfer ID {transfer.transfer_id} · {kind} · {count} curve{'s' if count != 1 else ''}"
        summaries[index] = f"{description} · Payload {_detail(row.payload) or 'empty'}"
    return summaries


def format_displayid(
    edid: EdidData, *, calculated_rates: Mapping[tuple[int, int], str] | None = None,
    index_eotfs: bool = False,
) -> dict[str, str]:
    did = edid.displayid
    if did is None:
        return {}
    result = {
        "DisplayID Version": f"{did.version_major}.{did.version_minor}",
        "DID Product Type": str(did.product_type),
        "DID Extension Count": str(did.extension_count),
    }
    products = _PRODUCT_TYPES.get(did.version_major, ())
    if products:
        if not did.product_type and did.version_major == 1:
            name = "Extension section"
        elif not did.product_type:
            continuation = any(
                e.tag == 0x70 and e.index < (edid.displayid_index or 0) and e.raw[1] >> 4 == did.version_major
                for e in edid.extensions
            )
            name = "Same as first section" if continuation else "Unspecified"
        elif did.product_type <= len(products):
            name = products[did.product_type - 1]
        else:
            name = "Reserved"
        result["DID Primary Use Case" if did.version_major == 2 else "DID Product Type Name"] = name
    identity = did.product_identity
    if identity is not None:
        result["DID Manufacturer"] = identity.manufacturer
        result["DID Product Code"] = str(identity.product_code)
        model = identity.model_string
        result["DID Model"] = model if model.isprintable() else repr(model)
        result["DID Serial Number"] = str(identity.serial_number)
        if identity.is_model_year:
            result["DID Model Year"] = str(identity.model_year)
        else:
            week = f"week {identity.week}" if identity.week else "week unspecified"
            year = f"year {identity.model_year}" if identity.model_year is not None else "year unspecified"
            result["DID Manufacture Date"] = f"{week}, {year}"
    dp = did.display_params
    if dp is not None:
        h_mm, v_mm = dp.h_image_size_um / 1000, dp.v_image_size_um / 1000
        result["DID Image Size"] = f"{h_mm:.1f} x {v_mm:.1f} mm"
        result["DID Pixels"] = f"{dp.h_pixel_count}x{dp.v_pixel_count}"
        if dp.gamma is not None:
            result["DID Gamma"] = str(round(dp.gamma, 2))
        if dp.color_depth is not None:
            result["DID Color Depth"] = f"{dp.color_depth} bit"
        if dp.native_color_depth is not None:
            result["DID Native Color Depth"] = f"{dp.native_color_depth} bit"
        if dp.aspect_ratio is not None:
            result["DID Declared Aspect Ratio"] = f"{dp.aspect_ratio:.6g}:1"
        result["DID Feature Bits"] = f"0x{dp.feature_bits:02X}"
        if dp.chromaticity:
            result["DID Color Coordinates"] = "CIE 1976 u′, v′" if dp.feature_bits & 64 else "CIE 1931 x, y"
            result["DID Chromaticity"] = ", ".join(map(_displayid_number, dp.chromaticity))
        for key, value in (
            ("Max Luminance (cd/m²)", dp.max_luminance),
            ("Peak Luminance (cd/m²)", dp.peak_luminance),
            ("Min Luminance (cd/m²)", dp.min_luminance),
            ("Technology", dp.technology),
            ("Dark Theme", dp.dark_theme),
        ):
            if value is not None:
                result[f"DID {key}"] = _displayid_number(value) if isinstance(value, float) else _detail(value)
    for brightness in did.brightness_ranges:
        for label, luminance in (
            ("Full Coverage · Minimum SDR", brightness.min_sdr_luminance),
            ("Full Coverage · Maximum Suggested SDR", brightness.max_suggested_sdr_luminance),
            ("Maximum Boost SDR", brightness.max_boost_sdr_luminance),
        ):
            key = f"DID Record {brightness.record_index} · {label} Luminance (cd/m²)"
            result[key] = _displayid_number(luminance) if luminance is not None else "unspecified"
    for label, record in (
        ("Interface", did.interface_features),
        ("Tile Topology", did.tiled_topology),
    ):
        if record:
            result[f"DID {label}"] = _detail(record)
    transfers = displayid_transfer_summaries(did)
    for index, summary in transfers.items():
        label = "DID Transfer Curves"
        if index_eotfs or len(transfers) > 1:
            label += f" · Record {index}"
        result[label] = summary
    for number, interface in enumerate(did.interfaces[1:], 2):
        result[f"DID Interface {number}"] = _detail(interface)
    for number, interface in enumerate(did.interfaces, 1):
        if formats := _interface_formats(interface):
            result[f"DID Color and EOTF {number}"] = formats
    _displayid_timings(result, did.timings, "DID")
    _additional(result, "DID Enumerated Timing", did.enumerated_timings)
    _additional(result, "DID Timing Range", did.timing_ranges)
    _additional(result, "DID DisplayPort", did.displayport)
    if did.adaptive_sync:
        if calculated_rates is None:
            calculated_rates = displayid_adaptive_rates(edid)
        for number, band in enumerate(did.adaptive_sync, 1):
            label = f"DID Adaptive Sync {number}"
            result[label] = _detail(band)
            if rates := calculated_rates.get((band.min_hz, band.max_hz)):
                result[f"{label} calculated rates"] = rates
    _additional(result, "DID Timing Code List", did.code_lists)
    _additional(result, "DID Nested CTA Record", did.nested_cta_records)
    for number, child in enumerate(did.nested_cta_records, 1):
        if cta_summary := cta_record_summary(child.tag, child.payload):
            result[f"DID CTA Record {number} Summary"] = cta_summary
        if isinstance(child.decoded, HdrStaticMetadata):
            fields = _static_hdr(child.decoded)
        elif isinstance(child.decoded, ColorimetryData):
            fields = _colorimetry(child.decoded)
        else:
            continue
        result.update({f"DID CTA Record {number} {key}": value for key, value in fields.items()})
    decoded_indices: set[int] = {
        *(item.record_index for item in did.brightness_ranges),
        *(item.record_index for item in did.interfaces),
        *(item.record_index for item in did.eotfs),
        *(item.record_index for item in did.timing_ranges),
        *(item.record_index for item in did.adaptive_sync),
        *(item.record_index for item in did.code_lists),
        *(item.record_index for item in did.timings),
        *(item.record_index for item in did.enumerated_timings),
    }
    nested_ok: set[int] = set()
    nested_err: set[int] = set()
    for child in did.nested_cta_records:
        if child.error:
            nested_err.add(child.record_index)
        else:
            nested_ok.add(child.record_index)
    decoded_indices.update(nested_ok - nested_err)
    seen_identity = False
    seen_params = False
    seen_tile = False
    if len(did.raw) > 1 and not displayid_version_issue(did.raw[1]):
        version = did.raw[1]
        for index, row in enumerate(did.data_blocks):
            if (
                index in decoded_indices
                or displayid_tag_issue(version, row.tag)
                or _opaque_metadata(row.tag, row.revision)
            ):
                continue
            raw_record = Record(row.offset, row.tag, row.payload, row.revision)
            try:
                validate_displayid_record(raw_record)
                if (
                    did.product_identity is not None
                    and not seen_identity
                    and row.tag in (0x00, 0x20)
                    and _identity(row.payload, row.tag == 0x20) == did.product_identity
                ):
                    seen_identity = True
                    decoded_indices.add(index)
                elif (
                    did.display_params is not None
                    and not seen_params
                    and row.tag in (0x01, 0x21)
                    and _params(row.payload, row.tag == 0x21, row.revision) == did.display_params
                ):
                    seen_params = True
                    decoded_indices.add(index)
                elif (
                    did.tiled_topology is not None
                    and not seen_tile
                    and row.tag in (0x12, 0x28)
                    and _tile(row.payload, row.tag == 0x28) == did.tiled_topology
                ):
                    seen_tile = True
                    decoded_indices.add(index)
                elif (
                    did.displayport
                    and row.tag == 0x7E
                    and row.revision == 0
                    and row.payload.startswith(_VESA_OUI)
                    and _displayport(row.payload) in did.displayport
                ):
                    decoded_indices.add(index)
            except ValueError:
                continue
    for index, row in enumerate(did.data_blocks):
        if index in decoded_indices:
            continue
        size = len(row.payload)
        result[f"DID Record {index}"] = (
            f"tag 0x{row.tag:02X}, revision 0x{row.revision:02X}, {size} byte{'s' if size != 1 else ''}"
        )
    return result


def format_warnings(edid: EdidData) -> list[str]:
    """Include parser diagnostics, unresolved modes and cross-record observations."""
    return observations(edid)


def _format_speaker_location(location: SpeakerLocation) -> str:
    name = SPEAKER_IDS.get(location.speaker_id)
    speaker = f"speaker ID {location.speaker_id} ({name})" if name else f"speaker ID {location.speaker_id} (reserved)"
    state = "active" if location.active else "inactive"
    text = f"channel {location.channel}, {speaker}, {state}"
    if location.position is not None:
        text += f", position {_detail(location.position)}"
    return text


def _cta_details(cta: CtaBlock) -> dict[str, str]:
    result = {}
    if cta.amd_vsdb is not None:
        amd = cta.amd_vsdb
        result.update(
            {
                "AMD FreeSync Version": str(amd.version),
                "AMD FreeSync Supported": str(amd.freesync_supported),
                "AMD FreeSync Min (Hz)": str(amd.min_refresh_rate_hz),
                "AMD FreeSync Max (Hz)": str(amd.max_refresh_rate_hz),
                "AMD FreeSync Capabilities": f"0x{amd.feature_caps:02X}",
                "AMD FreeSync VCP Code": f"0x{amd.freesync_vcp_code:02X}",
            }
        )
        if amd.version >= 3:
            result["AMD Legacy Max (Hz)"] = str(amd.legacy_max_refresh_rate_hz)
        if amd.luminance_codes:
            result["AMD Luminance Codes"] = _detail(amd.luminance_codes)
    if cta.dolby_vision_vsdb is not None:
        dv = cta.dolby_vision_vsdb
        result["Dolby Vision Version"] = str(dv.version)
        if dv.profile:
            if note := _vision_v1_note(dv.raw_payload):
                result["Dolby Vision Reader Note"] = note
            profile = dv.profile
            for item in fields(profile):
                key = item.name
                value = getattr(profile, key)
                if value is None or key == "version":
                    continue
                label = key.replace("_", " ").title().replace("Pq", "PQ").replace("Dm ", "DM ")
                if key.endswith("_nits"):
                    label = label.removesuffix(" Nits") + " (cd/m²)"
                result[f"Dolby Vision {label}"] = _detail(value)
        else:
            result["Dolby Vision Unrecognized Payload"] = _detail(dv.raw_payload)
    if cta.y420_capability_map:
        capability = cta.y420_capability_map
        result["4:2:0 SVD Indices"] = "all" if capability.all_modes else _detail(capability.svd_indices)
    for key, record in (
        ("Native Video Resolution", cta.native_video_resolution),
        ("HDMI Audio", cta.hdmi_audio),
        ("Room Configuration", cta.room_configuration),
    ):
        if record is not None:
            result[key] = _detail(record)
    _additional(result, "Video Preference", cta.video_preferences)
    for index, location in enumerate(cta.speaker_locations, 1):
        result[f"Speaker Location {index}"] = _format_speaker_location(location)
    _additional(result, "HDMI 3D Structure", cta.cta_3d_structures)
    _displayid_timings(result, cta.displayid_timings, "CTA DisplayID")
    _additional(result, "CTA Enumerated Timing", cta.displayid_enumerated_timings)

    # Single-record convenience attributes refer to a first occurrence. Include
    # every occurrence whenever the same kind appears more than once.
    counts = Counter(type(row.decoded) for row in cta.records if row.decoded is not None)
    for index, row in enumerate(cta.records):
        key = f"CTA Record {index} (tag {row.tag}, offset {row.offset})"
        if not row.error and (summary := cta_record_summary(row.tag, row.payload)):
            result[f"{key} Summary"] = summary
        if row.error:
            result[key] = f"{row.error} · {_detail(row.payload)}"
        elif isinstance(row.decoded, (Hdr10Plus, DolbyAudio)):
            info = row.decoded
            if isinstance(info, Hdr10Plus):
                name = "HDR10+"
                detail = (f"Application version {info.application_version}, "
                          f"full-frame peak index {info.full_frame_peak_luminance_index}, "
                          f"peak index {info.peak_luminance_index}")
            else:
                name = "Dolby Audio"
                zones = [label for label, active in (("center", info.center_zone), ("surround", info.surround_zone),
                                                      ("height", info.height_zone)) if active]
                detail = f"Version {info.version}, speaker zones {', '.join(zones) or 'none'}"
                if info.headphone_only:
                    detail += ", headphones only"
                if info.mat_pcm_48_only:
                    detail += ", MAT PCM 48 kHz only"
            result[f"{name} (CTA record {index})"] = detail + (f", extra {_detail(info.extra)}" if info.extra else "")
        elif row.decoded is None or (row.tag == 7 and row.payload[:1] == b"\x21"):
            result[key] = _detail(row.payload)
        elif row.tag == 6 or (not isinstance(row.decoded, list) and counts[type(row.decoded)] > 1):
            result[key] = _detail(row.decoded)
    return result


def _displayinfo_fields(info: DisplayInfoBlock) -> dict[str, str]:
    """Report panel and scaler properties separately from host video timings."""
    def depth(values: tuple[int | None, ...]) -> str:
        return "/".join(str(v) if v else "–" for v in values)

    def pitch(value: float | None) -> str:
        return f"{value:.2f} mm" if value else "unspecified or zero"

    result = {"DI-EXT Version": str(info.version), "DI-EXT Interface": info.interface}
    if info.interface_code:
        if info.interface_version:
            result["DI-EXT Interface Version"] = info.interface_version
        result["DI-EXT Data Format"] = info.data_format
        result["DI-EXT Data Enable"] = {None: "Unused", True: "Active high", False: "Active low"}[info.data_enable_high]
        result["DI-EXT Shift Clock"] = info.shift_clock
        result["DI-EXT Digital Features"] = ", ".join(name for name, enabled in (
            ("HDCP", info.hdcp), ("Double clocking", info.double_clocking), ("Packetized video", info.packetized_video),
        ) if enabled) or "None"
        if info.min_clock_mhz and info.max_clock_mhz:
            result["DI-EXT Pixel Clock per Link"] = f"{info.min_clock_mhz}–{info.max_clock_mhz} MHz"
        result["DI-EXT Crossover"] = f"{info.crossover_mhz} MHz" if info.crossover_mhz else "None"
    result["DI-EXT Subpixels"] = f"{info.subpixel_layout}, {info.subpixel_configuration}, {info.subpixel_shape}"
    result["DI-EXT Pitch (H × V)"] = f"{pitch(info.horizontal_pitch_mm)} × {pitch(info.vertical_pitch_mm)}"
    result["DI-EXT Display"] = f"{info.physical_implementation}, {info.view_direction} view"
    result["DI-EXT Features"] = ", ".join(name for name, enabled in (
        ("Fixed pixels", info.fixed_pixel_format), ("Transparent background", info.transparent_background),
        ("DDC/CI", info.ddc_ci), ("Legacy VGA/DOS", info.legacy_modes), ("Scaler", info.scaler),
        ("Image centering", info.image_centering), ("Conditional updates", info.conditional_update),
        ("Interlaced input", info.interlaced), ("Frame lock", info.frame_lock), ("Dithering", info.dithering),
    ) if enabled) or "None"
    result["DI-EXT Stereo"] = info.stereo_video
    result["DI-EXT Scaler Conversion"] = info.conversion
    if info.vertical_conversion_hz:
        result["DI-EXT Scaler Vertical Output"] = f"{info.vertical_conversion_hz:.2f} Hz"
    if info.horizontal_conversion_khz:
        result["DI-EXT Scaler Horizontal Output"] = f"{info.horizontal_conversion_khz:.2f} kHz"
    result["DI-EXT Orientation"] = info.orientation_type
    if info.orientation:
        result["DI-EXT Orientation"] += f", {info.orientation}"
        result["DI-EXT Scan"] = f"{info.zero_pixel} origin, {info.scan_direction}"
        result["DI-EXT Standalone Projector"] = "Yes" if info.standalone_projector else "No"
    result["DI-EXT Default Color"] = info.default_color
    result["DI-EXT Preferred Color"] = info.preferred_color
    result["DI-EXT Color Capabilities"] = ", ".join(info.supported_colors) or "Unspecified"
    result["DI-EXT B/G/R Bits"] = depth(info.bgr_depths)
    result["DI-EXT Cb/Y/Cr or Pb/Y/Pr Bits"] = depth(info.component_depths)
    result["DI-EXT Aspect Conversion"] = ", ".join(info.aspect_modes) or "None"
    for curve in info.curves:
        result[f"DI-EXT {curve.channel} Luminance"] = f"{_detail(curve.samples)} (last point implicit)"
    if info.parse_warnings:
        result["DI-EXT Issues"] = " | ".join(info.parse_warnings)
        result["DI-EXT Payload"] = _detail(info.raw[1:127])
    return result


def dpvl_fields(d: DpvlBlock) -> dict[str, tuple[str, int, int]]:
    """Readable DPVL values and their inclusive byte spans for reports and inspection."""
    def flags(bits: int, names: tuple[str, ...]) -> str:
        return ", ".join(name for bit, name in enumerate(names) if bits & 1 << bit) or "None"

    vf, vs, vb, hf, hs, hb = d.porches
    # Table 5-10. A clear mode bit means integer-only. Zero width disables scaling.
    if d.max_input_width is None or d.max_output_width is None:
        scaling = "Scaling unavailable"
    else:
        shrink = "Variable" if d.scaling_flags & 1 else "Integer-only"
        expand = "variable" if d.scaling_flags & 2 else "integer-only"
        scaling = f"{shrink} shrinkage, {expand} expansion"
    if d.scaling_flags & 0x10:
        scaling += ", alpha blending"
    if d.packet_mask is None:
        packets = f"Unresolved byte order · {d.raw[23:27].hex(' ').upper()}"
    else:
        packets = flags(d.packet_mask, ("Genlock", "Scaled video", "Gamma table", "Buffer control",
                                        "Bit BLT", "Area fill", "Pattern fill", "Transparency map"))
        if d.packet_mask:
            packets += " · byte 1Ah as in Appendix F"
    fields = {
        "DPVL extension and protocol": ("1.0", 0, 2),
        "Conformance level": (("0 · Basic", "1 · Multiple-basic", "2 · Extended")[d.level], 3, 3),
        "Native panel": (f"{d.native_width} × {d.native_height}", 4, 7),
        "Native minimum": (f"{d.min_refresh_hz} Hz" if d.min_refresh_hz else "Unspecified", 9, 9),
        "Native maximum": (f"{d.max_refresh_hz} Hz" if d.max_refresh_hz else "Unspecified", 8, 8),
        "Packet rate limit": (f"{d.transmission_rate} million 24-bit words/s", 10, 11),
        "Minimum vertical front, sync, back": (f"{vf}, {vs}, {vb} lines", 12, 13),
        "Minimum horizontal front, sync, back": (f"{hf}, {hs}, {hb} pixels", 13, 14),
        "Frame buffer controls": (flags(d.control_mask, ("Offline", "All buffers", "Mono to both eyes",
                                                        "Sequential stereo", "Simultaneous stereo")), 15, 15),
        "Frame buffer slice": (f"{d.buffer_width} × {d.buffer_height}", 16, 19),
        "Transport formats": (flags(d.color_formats, ("RGB 5/4", "RGB sequential", "RGB single/dual link")), 21, 21),
        "Frame buffer RGB bits": (" / ".join(map(str, d.rgb_bits)), 20, 21),
        "Monochrome bits": (str(d.mono_bits), 22, 22),
        "Optional extended packets": (packets, 23, 26),
        "Scaling options": (scaling, 27, 27),
        "Maximum expansion": (f"{d.max_expansion}×", 28, 28),
        "Maximum shrinkage": (f"{d.max_shrinkage}×", 29, 29),
        "Maximum scaling input width": (str(d.max_input_width or "Unavailable"), 30, 31),
        "Maximum scaling output width": (str(d.max_output_width or "Unavailable"), 32, 33),
        "Transparency map bits": (str(d.transparency_bits), 34, 34),
        "Gamma table RGB bits": (" / ".join(map(str, d.gamma_bits)), 35, 36),
        "Power options": (flags(d.misc_flags, ("Active-off image storage", "Link shutdown")), 37, 37),
    }
    groups = (
        ("Basic and video", ("pixel", "line")), ("Basic", ("packet",)), ("Video", ("packet",)),
        ("Scaled video setup", ("packet",)),
        *((name, ("pixel", "line", "packet"))
          for name in ("Scaled video", "Transparency map", "Area fill", "Pattern fill", "Bit BLT")),
        ("Gamma table", ("pixel", "packet")),
    )
    labels = (f"{group} {kind} delay" for group, kinds in groups for kind in kinds)
    for i, (label, ps) in enumerate(zip(labels, d.delays_ps, strict=True), 0x26):
        fields[label] = (f"{ps} ps" if ps is not None else "Over 1.6 s · USB polling recommended", i, i)
    return fields


def _localized_fields(block: LocalizedBlock) -> dict[str, str]:
    fields = {"LS-EXT Version": f"{block.version}.{block.revision}", "Unicode Version": block.unicode_version}
    for index, table in enumerate(block.tables):
        label = f"LS-EXT Table {index}"
        locale = f"{table.language or 'any'}/{table.country:03d}" if table.language or table.country else "neutral"
        fields[label] = f"{locale} · {table.encoding} · {table.size} bytes"
        for name, value in (("Manufacturer", table.manufacturer), ("Model", table.model), ("Serial", table.serial)):
            if value:
                # Escape control sequences in untrusted display text on terminals.
                fields[f"{label} {name}"] = value if value.isprintable() else repr(value)
    return fields


def format_all_fields(
    edid: EdidData, *, calculated_rates: Mapping[tuple[int, int], str] | None = None,
    indexed_eotfs: set[int] | None = None,
) -> list[tuple[str, str]]:
    """Summarize every physical extension, including rejected and unknown sections."""
    rows: list[tuple[str, str]] = []

    def section(title: str, content: dict[str, str], prefix: str = "") -> None:
        if content:
            rows.append((f"— {title} —", ""))
            rows.extend((prefix + key, value) for key, value in content.items())

    section("Base Block", {**format_base_block(edid), **format_base_features(edid)})
    section("Base Timings", format_base_dtds(edid))

    def cta_sections(selected: EdidData, title: str, prefix: str) -> None:
        assert selected.cta is not None
        section(
            title,
            {
                **format_cta_block(selected),
                **format_hf_vsdb(selected),
                **format_hdmi_vsdb(selected),
            },
            prefix,
        )
        section(f"{title} · Video Modes", format_video_modes(selected), prefix)
        section(f"{title} · Audio", format_audio_block(selected), prefix)
        section(
            f"{title} · Capabilities",
            {
                **format_speaker_allocation(selected),
                **format_hdr(selected),
                **format_colorimetry(selected),
                **_cta_details(selected.cta),
            },
            prefix,
        )
        section(f"{title} · CTA Timings", format_cta_dtds(selected), prefix)

    if calculated_rates is None:
        calculated_rates = displayid_adaptive_rates(edid)
    counts = Counter(ext.tag for ext in edid.extensions)
    for ext in edid.extensions:
        family = EXTENSIONS.get(ext.tag, f"Unknown tag 0x{ext.tag:02X}")
        title = f"Extension {ext.index} · {family}"
        prefix = f"Extension {ext.index} · " if counts[ext.tag] > 1 else ""
        if ext.error:
            errors = {f"Extension {ext.index} Error": ext.error}
            if ext.tag == 0x40:
                errors[f"Extension {ext.index} Payload"] = _detail(ext.raw[1:127])
            section(title, errors)
        elif isinstance(ext.decoded, CtaBlock):
            cta_sections(replace(edid, cta=ext.decoded, cta_index=ext.index), title, prefix)
        elif isinstance(ext.decoded, DisplayIdBlock):
            selected = replace(edid, displayid=ext.decoded, displayid_index=ext.index)
            section(title, format_displayid(
                selected, calculated_rates=calculated_rates,
                index_eotfs=indexed_eotfs is not None and ext.index in indexed_eotfs,
            ), prefix)
        elif isinstance(ext.decoded, DisplayInfoBlock):
            section(title, _displayinfo_fields(ext.decoded), prefix)
        elif isinstance(ext.decoded, DpvlBlock):
            section(title, {k: value for k, (value, _, _) in dpvl_fields(ext.decoded).items()}, prefix)
        elif isinstance(ext.decoded, VtbBlock):
            vtb = ext.decoded
            result = _timings(vtb.detailed_timings, "VTB DTD")
            _additional(result, "VTB CVT", vtb.cvt_timings)
            _additional(result, "VTB Standard Timing", vtb.standard_timings)
            section(title, result or {"VTB Timings": "none"}, prefix)
        elif isinstance(ext.decoded, LocalizedBlock):
            section(title, _localized_fields(ext.decoded), prefix)
        elif ext.tag == 0xF0:
            tags = [f"{ext.index + n} = 0x{tag:02X}" for n, tag in enumerate(ext.raw[1:127], 1) if tag]
            section(title, {"Block Map": ", ".join(tags) or "empty"}, prefix)
        else:
            section(title, {f"Extension {ext.index} Payload": _detail(ext.raw[1:127])})

    if not edid.extensions:
        if edid.cta is not None:
            cta_sections(edid, "CTA-861", "")
        section("DisplayID", format_displayid(edid, calculated_rates=calculated_rates))
    return rows


def hex_dump(data: bytes) -> list[dict[str, str]]:
    """Build a hex dump as a list of ``{offset, hex, ascii}`` dicts.

    The ``ascii`` column is HTML-escaped because the web frontend renders
    it via ``innerHTML``; a crafted EDID whose printable bytes decode to
    HTML metacharacters (``<``, ``>``, ``&``, ``"``, ``'``) would
    otherwise be able to inject script tags. We escape each printable
    byte with :func:`html.escape` (quote=True) so the JSON payload
    contains entity references rather than raw metacharacters.

    This helper is also useful from CLI tooling that wants a structured
    hex dump independent of any HTTP framework.
    """
    lines: list[dict[str, str]] = []
    for offset in range(0, len(data), 16):
        chunk = data[offset : offset + 16]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(html.escape(chr(b), quote=True) if 0x20 <= b <= 0x7E else "." for b in chunk)
        lines.append({"offset": f"{offset:04X}", "hex": hex_part, "ascii": ascii_part})
    return lines
