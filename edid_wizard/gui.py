"""
EDID Wizard GUI module — tkinter-based graphical interface.

Architecture: data-formatting logic is in pure helper functions (testable
without a display server or tkinter installed). The EdidWizardApp class
handles display only; tkinter is imported lazily inside launch_gui().
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import TYPE_CHECKING

from edid_wizard import backup, modifier, parser, system
from edid_wizard.parser import EdidData
from edid_wizard.parser.cta import resolve_vic
from edid_wizard.parser.models import DetailedTiming

if TYPE_CHECKING:
    import tkinter as tk


# ---------------------------------------------------------------------------
# Pure helper functions (no tkinter dependency, fully testable)
# ---------------------------------------------------------------------------

def format_base_block(edid: EdidData) -> dict[str, str]:
    """Return a dict of human-readable base-block field labels to values."""
    b = edid.base
    return {
        "Manufacturer ID": b.manufacturer_id,
        "Model Code": f"0x{b.model_code:04X} ({b.model_code})",
        "Serial Number": str(b.serial_number),
        "EDID Version": f"{b.edid_version}.{b.edid_revision}",
        "Extension Count": str(b.extension_count),
        "Checksum": f"0x{b.checksum:02X}",
    }


def format_cta_block(edid: EdidData) -> dict[str, str]:
    """Return a dict of CTA-block fields. Empty dict if no CTA block."""
    if edid.cta is None:
        return {}
    return {
        "CTA Revision": str(edid.cta.revision),
    }


def format_hf_vsdb(edid: EdidData) -> dict[str, str]:
    """Return a dict of HF-VSDB fields. Empty dict if not present."""
    if edid.cta is None or edid.cta.hf_vsdb is None:
        return {}
    hf = edid.cta.hf_vsdb
    return {
        "Max FRL Rate": str(hf.max_frl_rate),
        "VRR Min (Hz)": str(hf.vrr_min_hz),
        "VRR Max (Hz)": str(hf.vrr_max_hz),
        "VRR Enabled": str(hf.vrr_enabled),
        "DSC 1.2": str(hf.dsc_1p2),
        "Max TMDS Char Rate (MHz)": str(hf.max_tmds_character_rate_mhz),
        "SCDC Present": str(hf.scdc_present),
    }


def format_hdmi_vsdb(edid: EdidData) -> dict[str, str]:
    """Return a dict of HDMI VSDB fields. Empty dict if not present."""
    if edid.cta is None or edid.cta.hdmi_vsdb is None:
        return {}
    return {
        "HDMI Max TMDS Clock (MHz)": str(edid.cta.hdmi_vsdb.max_tmds_clock_mhz),
    }


def _format_dtd(dt: DetailedTiming) -> str:
    """Format a DetailedTiming as a resolution string."""
    total_h = dt.h_active + dt.h_blanking
    total_v = dt.v_active + dt.v_blanking
    refresh = dt.pixel_clock_khz * 1000 / (total_h * total_v) if total_h and total_v else 0
    suffix = "i" if dt.interlaced else ""
    return f"{dt.h_active}x{dt.v_active}{suffix} @ {refresh:.2f} Hz"


# Audio format code names (CTA-861 Table 34)
_AUDIO_FORMAT_NAMES: dict[int, str] = {
    1: "LPCM", 2: "AC-3", 3: "MPEG-1", 4: "MP3", 5: "MPEG2", 6: "AAC LC",
    7: "DTS", 8: "ATRAC", 9: "One Bit Audio", 10: "Enhanced AC-3", 11: "DTS-HD",
    12: "MAT (TrueHD)", 13: "DST", 14: "WMA Pro", 15: "Extension",
}


def format_base_features(edid: EdidData) -> dict[str, str]:
    """Return base block feature fields. Empty dict if not available."""
    f = edid.base.features
    if f is None:
        return {}
    result: dict[str, str] = {}
    vi = f.video_input
    if vi.is_digital:
        depth = f"{vi.bit_depth}-bit" if vi.bit_depth else "unspecified depth"
        iface = vi.interface or "unspecified"
        result["Video Input"] = f"digital, {depth}, {iface}"
    else:
        result["Video Input"] = "analog"
    result["Screen Size"] = f"{f.screen_width_cm}x{f.screen_height_cm} cm"
    result["Gamma"] = f"{f.gamma:.1f}" if f.gamma is not None else "(in extension)"
    result["Manufacture Date"] = f"week {f.manufacture_week}, year {f.manufacture_year}"
    dpms_flags = [("standby", f.dpms_standby), ("suspend", f.dpms_suspend), ("active-off", f.dpms_active_off)]
    dpms = [s for s, v in dpms_flags if v]
    if dpms:
        result["DPMS"] = ", ".join(dpms)
    result["Color Type"] = f.color_type
    return result


def format_base_dtds(edid: EdidData) -> dict[str, str]:
    """Return base block detailed timings."""
    result: dict[str, str] = {}
    for i, dt in enumerate(edid.base.detailed_timings, 1):
        result[f"DTD {i}"] = _format_dtd(dt)
    return result


def format_video_modes(edid: EdidData) -> dict[str, str]:
    """Return CTA video modes with VIC resolution lookup."""
    if edid.cta is None:
        return {}
    result: dict[str, str] = {}
    for svd in edid.cta.video_data_block:
        res = resolve_vic(svd.vic)
        if res is not None:
            suffix = "i" if res.interlaced else ""
            desc = f"{res.width}x{res.height}{suffix}@{res.refresh_hz:g} Hz"
        else:
            desc = "unknown"
        if svd.native:
            desc += " (native)"
        result[f"VIC {svd.vic}"] = desc
    return result


def format_audio_block(edid: EdidData) -> dict[str, str]:
    """Return CTA audio descriptors."""
    if edid.cta is None:
        return {}
    result: dict[str, str] = {}
    for i, sad in enumerate(edid.cta.audio_data_block, 1):
        name = _AUDIO_FORMAT_NAMES.get(sad.format_code, f"code {sad.format_code}")
        rates = ", ".join(str(r) for r in sad.sample_rates_khz)
        result[f"Audio {i}"] = f"{name}: {sad.max_channels}ch, {rates} kHz"
    return result


def format_speaker_allocation(edid: EdidData) -> dict[str, str]:
    """Return speaker allocation channels."""
    if edid.cta is None or edid.cta.speaker_allocation is None:
        return {}
    sa = edid.cta.speaker_allocation
    channels = [
        s for s, v in [
            ("FL/FR", sa.fl_fr), ("LFE", sa.lfe), ("FC", sa.fc),
            ("BL/BR", sa.bl_br), ("BC", sa.bc), ("FLC/FRC", sa.flc_frc),
            ("RLC/RRC", sa.rlc_rrc),
        ] if v
    ]
    return {"Speakers": ", ".join(channels)} if channels else {}


def format_hdr(edid: EdidData) -> dict[str, str]:
    """Return HDR static and dynamic metadata fields."""
    if edid.cta is None:
        return {}
    result: dict[str, str] = {}
    hs = edid.cta.hdr_static
    if hs is not None:
        eotf_flags = [("SDR", hs.eotf_sdr), ("HDR", hs.eotf_hdr), ("PQ", hs.eotf_pq), ("HLG", hs.eotf_hlg)]
        eotfs = [s for s, v in eotf_flags if v]
        result["HDR Static EOTF"] = ", ".join(eotfs) if eotfs else "none"
        if hs.max_luminance is not None:
            result["Max Luminance"] = str(hs.max_luminance)
        if hs.max_frame_avg_luminance is not None:
            result["Max Frame Avg Luminance"] = str(hs.max_frame_avg_luminance)
        if hs.min_luminance is not None:
            result["Min Luminance"] = str(hs.min_luminance)
    hd = edid.cta.hdr_dynamic
    if hd is not None:
        result["HDR Dynamic Types"] = ", ".join(str(t) for t in hd.supported_types)
    return result


def format_colorimetry(edid: EdidData) -> dict[str, str]:
    """Return colorimetry capabilities."""
    if edid.cta is None or edid.cta.colorimetry is None:
        return {}
    c = edid.cta.colorimetry
    caps = [s for s, v in [("BT.2020 RGB", c.bt2020_rgb), ("BT.2020 YCC", c.bt2020_ycc), ("DCI-P3", c.dci_p3)] if v]
    return {"Colorimetry": ", ".join(caps)} if caps else {}


def format_cta_dtds(edid: EdidData) -> dict[str, str]:
    """Return CTA detailed timings."""
    if edid.cta is None:
        return {}
    result: dict[str, str] = {}
    for i, dt in enumerate(edid.cta.detailed_timings, 1):
        result[f"CTA DTD {i}"] = _format_dtd(dt)
    return result


def format_displayid(edid: EdidData) -> dict[str, str]:
    """Return DisplayID extension fields."""
    if edid.displayid is None:
        return {}
    did = edid.displayid
    result: dict[str, str] = {"DisplayID Version": f"{did.version_major}.{did.version_minor}"}
    pi = did.product_identity
    if pi is not None:
        result["DID Manufacturer"] = pi.manufacturer
        result["DID Product Code"] = str(pi.product_code)
        result["DID Model"] = pi.model_string
    dp = did.display_params
    if dp is not None:
        h_mm = dp.h_image_size_um / 1000
        v_mm = dp.v_image_size_um / 1000
        result["DID Image Size"] = f"{h_mm:.1f} x {v_mm:.1f} mm"
        result["DID Pixels"] = f"{dp.h_pixel_count}x{dp.v_pixel_count}"
        if dp.gamma is not None:
            result["DID Gamma"] = f"{dp.gamma:.1f}"
        result["DID Color Depth"] = f"{dp.color_depth} bit"
    for i, t in enumerate(did.timings, 1):
        total_h = t.h_active + t.h_blank
        total_v = t.v_active + t.v_blank
        refresh = t.pixel_clock_khz * 1000 / (total_h * total_v) if total_h and total_v else 0
        result[f"DID Timing {i}"] = f"{t.h_active}x{t.v_active} @ {refresh:.2f} Hz"
    return result


def format_warnings(edid: EdidData) -> list[str]:
    """Return all parse warnings from the EDID."""
    return list(edid.parse_warnings)


def format_all_fields(edid: EdidData) -> list[tuple[str, str]]:
    """Return a flat list of (label, value) pairs for display, with section headers."""
    rows: list[tuple[str, str]] = []

    # Base block
    rows.append(("\u2014 Base Block \u2014", ""))
    rows.extend(format_base_block(edid).items())
    rows.extend(format_base_features(edid).items())

    if edid.base.detailed_timings:
        rows.append(("\u2014 Base Timings \u2014", ""))
        rows.extend(format_base_dtds(edid).items())

    # CTA-861
    if edid.cta is not None:
        rows.append(("\u2014 CTA-861 \u2014", ""))
        rows.extend(format_cta_block(edid).items())
        rows.extend(format_hf_vsdb(edid).items())
        rows.extend(format_hdmi_vsdb(edid).items())

        if edid.cta.video_data_block:
            rows.append(("\u2014 Video Modes \u2014", ""))
            rows.extend(format_video_modes(edid).items())

        if edid.cta.audio_data_block:
            rows.append(("\u2014 Audio \u2014", ""))
            rows.extend(format_audio_block(edid).items())

        speaker = format_speaker_allocation(edid)
        hdr = format_hdr(edid)
        colorimetry = format_colorimetry(edid)
        if speaker or hdr or colorimetry:
            rows.append(("\u2014 Capabilities \u2014", ""))
            rows.extend(speaker.items())
            rows.extend(hdr.items())
            rows.extend(colorimetry.items())

        if edid.cta.detailed_timings:
            rows.append(("\u2014 CTA Timings \u2014", ""))
            rows.extend(format_cta_dtds(edid).items())

    # DisplayID
    displayid_fields = format_displayid(edid)
    if displayid_fields:
        rows.append(("\u2014 DisplayID \u2014", ""))
        rows.extend(displayid_fields.items())

    return rows


def compute_diff(original: EdidData, modified: EdidData) -> list[tuple[str, str, str]]:
    """
    Compare two EdidData and return a list of (field, old_value, new_value)
    for fields that changed.
    """
    orig_fields = dict(format_all_fields(original))
    mod_fields = dict(format_all_fields(modified))
    changes: list[tuple[str, str, str]] = []
    all_keys = list(orig_fields.keys()) + [
        k for k in mod_fields if k not in orig_fields
    ]
    seen: set[str] = set()
    for key in all_keys:
        if key in seen:
            continue
        seen.add(key)
        old_val = orig_fields.get(key, "(absent)")
        new_val = mod_fields.get(key, "(absent)")
        if old_val != new_val:
            changes.append((key, old_val, new_val))
    return changes


def validate_modification_params(
    frl_rate: int,
    vrr_min: int,
    vrr_max: int,
    tmds_rate: int,
) -> list[str]:
    """
    Validate modification parameters and return a list of error messages.
    Empty list means all parameters are valid.
    """
    errors: list[str] = []
    if not (0 <= frl_rate <= 6):
        errors.append(f"FRL rate must be 0-6, got {frl_rate}")
    if not (0 <= vrr_min <= 63):
        errors.append(f"VRR min must be 0-63, got {vrr_min}")
    if not (0 <= vrr_max <= 1023):
        errors.append(f"VRR max must be 0-1023, got {vrr_max}")
    if vrr_min != 0 and vrr_max != 0 and vrr_min > vrr_max:
        errors.append(f"VRR min ({vrr_min}) must not exceed max ({vrr_max})")
    if tmds_rate % 5 != 0:
        errors.append(f"TMDS rate must be a multiple of 5, got {tmds_rate}")
    if not (0 <= tmds_rate <= 1275):
        errors.append(f"TMDS rate must be 0-1275, got {tmds_rate}")
    return errors


# ---------------------------------------------------------------------------
# GUI Application (tkinter imported lazily)
# ---------------------------------------------------------------------------

class EdidWizardApp:
    """Main tkinter application for EDID Wizard."""

    def __init__(self, root: tk.Tk) -> None:
        import tkinter as _tk
        from tkinter import ttk as _ttk

        self._tk = _tk
        self._ttk = _ttk
        self.root = root
        self.root.title("EDID Wizard")
        self.root.geometry("1000x650")

        self.current_edid: EdidData | None = None
        self.modified_edid: EdidData | None = None
        self.selected_connector: str | None = None

        self._build_ui()

    def _build_ui(self) -> None:
        tk = self._tk
        ttk = self._ttk

        # Main paned window: left | center | right
        main_pane = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        main_pane.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # --- Left panel: connector list ---
        left_frame = ttk.LabelFrame(main_pane, text="Connectors", padding=5)
        main_pane.add(left_frame, weight=1)

        self.connector_listbox = tk.Listbox(left_frame, exportselection=False)
        self.connector_listbox.pack(fill=tk.BOTH, expand=True)
        self.connector_listbox.bind("<<ListboxSelect>>", self._on_connector_select)

        refresh_btn = ttk.Button(left_frame, text="Refresh", command=self._refresh_connectors)
        refresh_btn.pack(fill=tk.X, pady=(5, 0))

        # --- Center panel: EDID data display ---
        center_frame = ttk.LabelFrame(main_pane, text="EDID Data", padding=5)
        main_pane.add(center_frame, weight=3)

        self.fields_tree = ttk.Treeview(
            center_frame, columns=("value",), show="tree headings", height=15
        )
        self.fields_tree.heading("#0", text="Field")
        self.fields_tree.heading("value", text="Value")
        self.fields_tree.column("#0", width=200)
        self.fields_tree.column("value", width=250)
        self.fields_tree.pack(fill=tk.BOTH, expand=True)

        # Warnings text area
        warnings_label = ttk.Label(center_frame, text="Warnings:")
        warnings_label.pack(anchor=tk.W, pady=(5, 0))
        self.warnings_text = tk.Text(center_frame, height=4, state=tk.DISABLED, wrap=tk.WORD)
        self.warnings_text.pack(fill=tk.X)

        # --- Right panel: modification controls (scrollable) ---
        right_outer = ttk.LabelFrame(main_pane, text="Modify", padding=5)
        main_pane.add(right_outer, weight=2)

        right_canvas = tk.Canvas(right_outer, highlightthickness=0, width=250)
        right_scrollbar = ttk.Scrollbar(right_outer, orient=tk.VERTICAL, command=right_canvas.yview)
        right_frame = ttk.Frame(right_canvas)

        right_frame.bind(
            "<Configure>",
            lambda e: right_canvas.configure(scrollregion=right_canvas.bbox("all")),
        )
        right_canvas.create_window((0, 0), window=right_frame, anchor=tk.NW)
        right_canvas.configure(yscrollcommand=right_scrollbar.set)

        right_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        right_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Mousewheel scrolling
        def _on_mousewheel(event: tk.Event) -> None:  # type: ignore[type-arg]
            right_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        def _on_mousewheel_linux(event: tk.Event) -> None:  # type: ignore[type-arg]
            if event.num == 4:
                right_canvas.yview_scroll(-3, "units")
            elif event.num == 5:
                right_canvas.yview_scroll(3, "units")

        right_canvas.bind_all("<MouseWheel>", _on_mousewheel)
        right_canvas.bind_all("<Button-4>", _on_mousewheel_linux)
        right_canvas.bind_all("<Button-5>", _on_mousewheel_linux)

        # ---- Base Block section ----
        ttk.Label(right_frame, text="--- Base Block ---", font=("", 9, "bold")).pack(
            anchor=tk.W, pady=(5, 2)
        )

        # Manufacturer ID
        ttk.Label(right_frame, text="Manufacturer ID (3 chars):").pack(anchor=tk.W)
        self.mfr_id_var = tk.StringVar(value="")
        mfr_entry = ttk.Entry(right_frame, textvariable=self.mfr_id_var, width=6)
        mfr_entry.pack(anchor=tk.W, pady=(0, 5))

        # Model Code
        ttk.Label(right_frame, text="Model Code (0-65535):").pack(anchor=tk.W)
        self.model_code_var = tk.IntVar(value=0)
        ttk.Spinbox(right_frame, from_=0, to=65535, textvariable=self.model_code_var, width=10).pack(
            anchor=tk.W, pady=(0, 5)
        )

        # Serial Number
        ttk.Label(right_frame, text="Serial Number (0-4294967295):").pack(anchor=tk.W)
        self.serial_var = tk.IntVar(value=0)
        ttk.Spinbox(right_frame, from_=0, to=4294967295, textvariable=self.serial_var, width=14).pack(
            anchor=tk.W, pady=(0, 5)
        )

        # Monitor Name
        ttk.Label(right_frame, text="Monitor Name (1-13 chars):").pack(anchor=tk.W)
        self.monitor_name_var = tk.StringVar(value="")
        name_entry = ttk.Entry(right_frame, textvariable=self.monitor_name_var, width=16)
        name_entry.pack(anchor=tk.W, pady=(0, 5))

        # ---- HF-VSDB section ----
        ttk.Label(right_frame, text="--- HF-VSDB ---", font=("", 9, "bold")).pack(
            anchor=tk.W, pady=(10, 2)
        )

        # FRL Rate
        ttk.Label(right_frame, text="Max FRL Rate (0-6):").pack(anchor=tk.W)
        self.frl_var = tk.IntVar(value=0)
        self.frl_spin = ttk.Spinbox(right_frame, from_=0, to=6, textvariable=self.frl_var, width=10)
        self.frl_spin.pack(anchor=tk.W, pady=(0, 5))

        # VRR Min
        ttk.Label(right_frame, text="VRR Min Hz (0-63):").pack(anchor=tk.W)
        self.vrr_min_var = tk.IntVar(value=0)
        self.vrr_min_spin = ttk.Spinbox(right_frame, from_=0, to=63, textvariable=self.vrr_min_var, width=10)
        self.vrr_min_spin.pack(anchor=tk.W, pady=(0, 5))

        # VRR Max
        ttk.Label(right_frame, text="VRR Max Hz (0-1023):").pack(anchor=tk.W)
        self.vrr_max_var = tk.IntVar(value=0)
        self.vrr_max_spin = ttk.Spinbox(right_frame, from_=0, to=1023, textvariable=self.vrr_max_var, width=10)
        self.vrr_max_spin.pack(anchor=tk.W, pady=(0, 5))

        # DSC toggle
        self.dsc_var = tk.BooleanVar(value=False)
        self.dsc_check = ttk.Checkbutton(right_frame, text="DSC 1.2 Enabled", variable=self.dsc_var)
        self.dsc_check.pack(anchor=tk.W, pady=(0, 5))

        # TMDS Rate
        ttk.Label(right_frame, text="TMDS Rate MHz (multiple of 5):").pack(anchor=tk.W)
        self.tmds_var = tk.IntVar(value=0)
        self.tmds_spin = ttk.Spinbox(
            right_frame, from_=0, to=1275, increment=5, textvariable=self.tmds_var, width=10
        )
        self.tmds_spin.pack(anchor=tk.W, pady=(0, 5))

        # ALLM
        self.allm_var = tk.BooleanVar(value=False)
        self.allm_check = ttk.Checkbutton(right_frame, text="ALLM Enabled", variable=self.allm_var)
        self.allm_check.pack(anchor=tk.W, pady=(0, 5))

        # ---- CTA Capabilities section ----
        ttk.Label(right_frame, text="--- CTA Capabilities ---", font=("", 9, "bold")).pack(
            anchor=tk.W, pady=(10, 2)
        )

        # HDR EOTF checkboxes
        ttk.Label(right_frame, text="HDR EOTF:").pack(anchor=tk.W)
        self.eotf_sdr_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="SDR", variable=self.eotf_sdr_var).pack(anchor=tk.W)
        self.eotf_hdr_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="HDR", variable=self.eotf_hdr_var).pack(anchor=tk.W)
        self.eotf_pq_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="PQ", variable=self.eotf_pq_var).pack(anchor=tk.W)
        self.eotf_hlg_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="HLG", variable=self.eotf_hlg_var).pack(anchor=tk.W, pady=(0, 5))

        # Colorimetry checkboxes
        ttk.Label(right_frame, text="Colorimetry:").pack(anchor=tk.W)
        self.bt2020_rgb_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="BT.2020 RGB", variable=self.bt2020_rgb_var).pack(anchor=tk.W)
        self.bt2020_ycc_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="BT.2020 YCC", variable=self.bt2020_ycc_var).pack(anchor=tk.W)
        self.dci_p3_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="DCI-P3", variable=self.dci_p3_var).pack(anchor=tk.W, pady=(0, 5))

        # Speaker Allocation checkboxes
        ttk.Label(right_frame, text="Speaker Allocation:").pack(anchor=tk.W)
        self.spk_fl_fr_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="FL/FR", variable=self.spk_fl_fr_var).pack(anchor=tk.W)
        self.spk_lfe_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="LFE", variable=self.spk_lfe_var).pack(anchor=tk.W)
        self.spk_fc_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="FC", variable=self.spk_fc_var).pack(anchor=tk.W)
        self.spk_bl_br_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="BL/BR", variable=self.spk_bl_br_var).pack(anchor=tk.W)
        self.spk_bc_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="BC", variable=self.spk_bc_var).pack(anchor=tk.W)
        self.spk_flc_frc_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="FLC/FRC", variable=self.spk_flc_frc_var).pack(anchor=tk.W)
        self.spk_rlc_rrc_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right_frame, text="RLC/RRC", variable=self.spk_rlc_rrc_var).pack(
            anchor=tk.W, pady=(0, 5)
        )

        # --- Bottom: action buttons ---
        bottom_frame = ttk.Frame(self.root, padding=5)
        bottom_frame.pack(fill=tk.X)

        ttk.Button(bottom_frame, text="Read EDID", command=self._read_edid).pack(side=tk.LEFT, padx=2)
        ttk.Button(bottom_frame, text="Modify", command=self._apply_modifications).pack(side=tk.LEFT, padx=2)
        ttk.Button(bottom_frame, text="Preview", command=self._preview_changes).pack(side=tk.LEFT, padx=2)
        ttk.Button(bottom_frame, text="Write EDID", command=self._write_edid).pack(side=tk.LEFT, padx=2)

        ttk.Separator(bottom_frame, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=5)

        ttk.Button(bottom_frame, text="Load File", command=self._load_file).pack(side=tk.LEFT, padx=2)
        ttk.Button(bottom_frame, text="Save File", command=self._save_file).pack(side=tk.LEFT, padx=2)

        ttk.Separator(bottom_frame, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=5)

        ttk.Button(bottom_frame, text="Backup", command=self._create_backup).pack(side=tk.LEFT, padx=2)
        ttk.Button(bottom_frame, text="Restore", command=self._restore_backup).pack(side=tk.LEFT, padx=2)

        ttk.Separator(bottom_frame, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=5)

        ttk.Button(bottom_frame, text="Hex", command=self._show_hex_viewer).pack(side=tk.LEFT, padx=2)

    # --- Connector operations ---

    def _refresh_connectors(self) -> None:
        tk = self._tk
        from tkinter import messagebox
        self.connector_listbox.delete(0, tk.END)
        try:
            connectors = system.list_drm_connectors()
        except Exception as e:
            messagebox.showerror("Error", f"Failed to list connectors: {e}")
            return
        for c in connectors:
            self.connector_listbox.insert(tk.END, c)

    def _on_connector_select(self, _event: object) -> None:
        sel = self.connector_listbox.curselection()
        if sel:
            self.selected_connector = self.connector_listbox.get(sel[0])

    # --- Read / display ---

    def _read_edid(self) -> None:
        from tkinter import messagebox
        if not self.selected_connector:
            messagebox.showwarning("No Connector", "Select a connector first.")
            return
        try:
            raw = system.read_edid_from_drm(self.selected_connector)
            self.current_edid = parser.parse_edid(raw)
            self.modified_edid = None
            self._populate_controls_from_edid(self.current_edid)
            self._display_edid(self.current_edid)
        except Exception as e:
            messagebox.showerror("Read Error", str(e))

    def _display_edid(self, edid: EdidData) -> None:
        tk = self._tk
        self.fields_tree.delete(*self.fields_tree.get_children())
        for label, val in format_all_fields(edid):
            self.fields_tree.insert("", tk.END, text=label, values=(val,))

        warnings = format_warnings(edid)
        self.warnings_text.config(state=tk.NORMAL)
        self.warnings_text.delete("1.0", tk.END)
        if warnings:
            self.warnings_text.insert(tk.END, "\n".join(warnings))
        else:
            self.warnings_text.insert(tk.END, "(none)")
        self.warnings_text.config(state=tk.DISABLED)

    def _populate_controls_from_edid(self, edid: EdidData) -> None:
        # Base block fields
        self.mfr_id_var.set(edid.base.manufacturer_id)
        self.model_code_var.set(edid.base.model_code)
        self.serial_var.set(edid.base.serial_number)
        self.monitor_name_var.set(edid.base.monitor_name or "")

        # HF-VSDB fields
        if edid.cta and edid.cta.hf_vsdb:
            hf = edid.cta.hf_vsdb
            self.frl_var.set(hf.max_frl_rate)
            self.vrr_min_var.set(hf.vrr_min_hz)
            self.vrr_max_var.set(hf.vrr_max_hz)
            self.dsc_var.set(hf.dsc_1p2)
            self.tmds_var.set(hf.max_tmds_character_rate_mhz)
            self.allm_var.set(hf.allm)

        # HDR Static
        if edid.cta and edid.cta.hdr_static:
            hs = edid.cta.hdr_static
            self.eotf_sdr_var.set(hs.eotf_sdr)
            self.eotf_hdr_var.set(hs.eotf_hdr)
            self.eotf_pq_var.set(hs.eotf_pq)
            self.eotf_hlg_var.set(hs.eotf_hlg)

        # Colorimetry
        if edid.cta and edid.cta.colorimetry:
            c = edid.cta.colorimetry
            self.bt2020_rgb_var.set(c.bt2020_rgb)
            self.bt2020_ycc_var.set(c.bt2020_ycc)
            self.dci_p3_var.set(c.dci_p3)

        # Speaker Allocation
        if edid.cta and edid.cta.speaker_allocation:
            sa = edid.cta.speaker_allocation
            self.spk_fl_fr_var.set(sa.fl_fr)
            self.spk_lfe_var.set(sa.lfe)
            self.spk_fc_var.set(sa.fc)
            self.spk_bl_br_var.set(sa.bl_br)
            self.spk_bc_var.set(sa.bc)
            self.spk_flc_frc_var.set(sa.flc_frc)
            self.spk_rlc_rrc_var.set(sa.rlc_rrc)

    # --- Modify ---

    def _apply_modifications(self) -> None:
        from tkinter import messagebox
        if self.current_edid is None:
            messagebox.showwarning("No EDID", "Read or load an EDID first.")
            return

        frl = self.frl_var.get()
        vrr_min = self.vrr_min_var.get()
        vrr_max = self.vrr_max_var.get()
        dsc = self.dsc_var.get()
        tmds = self.tmds_var.get()

        errors = validate_modification_params(frl, vrr_min, vrr_max, tmds)
        if errors:
            messagebox.showerror("Validation Error", "\n".join(errors))
            return

        # Validate FRL rate against display capabilities
        frl_warnings = modifier.validate_frl_rate(self.current_edid, frl)
        if frl_warnings:
            proceed = messagebox.askyesno(
                "FRL Warnings",
                "\n".join(frl_warnings) + "\n\nProceed anyway?",
            )
            if not proceed:
                return

        try:
            edid = self.current_edid

            # Base block modifiers
            mfr_id = self.mfr_id_var.get().strip().upper()
            if mfr_id:
                with contextlib.suppress(Exception):
                    edid = modifier.set_manufacturer_id(edid, mfr_id)

            with contextlib.suppress(Exception):
                edid = modifier.set_model_code(edid, self.model_code_var.get())

            with contextlib.suppress(Exception):
                edid = modifier.set_serial_number(edid, self.serial_var.get())

            monitor_name = self.monitor_name_var.get().strip()
            if monitor_name:
                with contextlib.suppress(Exception):
                    edid = modifier.set_monitor_name(edid, monitor_name)

            # HF-VSDB modifiers
            edid = modifier.set_max_frl_rate(edid, frl)
            edid = modifier.set_vrr_range(edid, vrr_min, vrr_max)
            edid = modifier.set_dsc_1p2(edid, dsc)
            edid = modifier.set_max_tmds_character_rate(edid, tmds)

            # CTA modifiers (only if relevant blocks exist)
            if edid.cta is not None and edid.cta.hf_vsdb is not None:
                with contextlib.suppress(Exception):
                    edid = modifier.set_allm(edid, self.allm_var.get())

            if edid.cta is not None and edid.cta.hdr_static is not None:
                with contextlib.suppress(Exception):
                    edid = modifier.set_hdr_static(
                        edid,
                        eotf_sdr=self.eotf_sdr_var.get(),
                        eotf_hdr=self.eotf_hdr_var.get(),
                        eotf_pq=self.eotf_pq_var.get(),
                        eotf_hlg=self.eotf_hlg_var.get(),
                    )

            if edid.cta is not None and edid.cta.colorimetry is not None:
                with contextlib.suppress(Exception):
                    edid = modifier.set_colorimetry(
                        edid,
                        bt2020_rgb=self.bt2020_rgb_var.get(),
                        bt2020_ycc=self.bt2020_ycc_var.get(),
                        dci_p3=self.dci_p3_var.get(),
                    )

            if edid.cta is not None and edid.cta.speaker_allocation is not None:
                with contextlib.suppress(Exception):
                    edid = modifier.set_speaker_allocation(
                        edid,
                        fl_fr=self.spk_fl_fr_var.get(),
                        lfe=self.spk_lfe_var.get(),
                        fc=self.spk_fc_var.get(),
                        bl_br=self.spk_bl_br_var.get(),
                        bc=self.spk_bc_var.get(),
                        flc_frc=self.spk_flc_frc_var.get(),
                        rlc_rrc=self.spk_rlc_rrc_var.get(),
                    )

            self.modified_edid = edid
            self._display_edid(edid)
            messagebox.showinfo("Modified", "EDID modified successfully. Use Preview to see changes.")
        except Exception as e:
            messagebox.showerror("Modification Error", str(e))

    # --- Preview ---

    def _preview_changes(self) -> None:
        tk = self._tk
        ttk = self._ttk
        from tkinter import messagebox
        if self.current_edid is None or self.modified_edid is None:
            messagebox.showwarning("No Changes", "Modify the EDID first to preview changes.")
            return

        changes = compute_diff(self.current_edid, self.modified_edid)
        if not changes:
            messagebox.showinfo("Preview", "No differences found.")
            return

        preview_win = tk.Toplevel(self.root)
        preview_win.title("EDID Changes Preview")
        preview_win.geometry("600x400")

        tree = ttk.Treeview(
            preview_win, columns=("old", "new"), show="headings", height=20
        )
        tree.heading("old", text="Original")
        tree.heading("new", text="Modified")
        tree.configure(show="tree headings")
        tree.heading("#0", text="Field")
        tree.column("#0", width=180)
        tree.column("old", width=180)
        tree.column("new", width=180)
        tree.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        for field, old_val, new_val in changes:
            tree.insert("", tk.END, text=field, values=(old_val, new_val))

    # --- Write ---

    def _write_edid(self) -> None:
        from tkinter import messagebox
        if not self.selected_connector:
            messagebox.showwarning("No Connector", "Select a connector first.")
            return

        edid_to_write = self.modified_edid or self.current_edid
        if edid_to_write is None:
            messagebox.showwarning("No EDID", "Read or load an EDID first.")
            return

        # Show validation warnings before write
        if edid_to_write.cta and edid_to_write.cta.hf_vsdb:
            frl_warnings = modifier.validate_frl_rate(
                edid_to_write, edid_to_write.cta.hf_vsdb.max_frl_rate
            )
            if frl_warnings:
                proceed = messagebox.askyesno(
                    "Validation Warnings",
                    "\n".join(frl_warnings) + "\n\nProceed with write?",
                )
                if not proceed:
                    return

        # Offer backup before write
        do_backup = messagebox.askyesno(
            "Backup",
            "Create a backup of the current EDID before writing?",
        )
        backup_dir: str | None = None
        if do_backup:
            backup_dir = str(Path("~/.edid-wizard/backups/").expanduser())

        # Confirmation dialog (Write Safety invariant)
        confirmed = messagebox.askyesno(
            "Confirm Write",
            f"Write EDID to connector {self.selected_connector}?\n\n"
            "This will modify the display's EDID override.\n"
            "Proceed?",
        )
        if not confirmed:
            return

        try:
            data = modifier.serialize(edid_to_write)
            system.write_edid_to_drm(
                self.selected_connector,
                data,
                confirm=True,
                backup_dir=backup_dir,
            )
            messagebox.showinfo("Success", "EDID written successfully.")
        except Exception as e:
            messagebox.showerror("Write Error", str(e))

    # --- File operations ---

    def _load_file(self) -> None:
        from tkinter import filedialog, messagebox
        path = filedialog.askopenfilename(
            title="Load EDID File",
            filetypes=[("EDID Binary", "*.bin"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            self.current_edid = parser.load_edid_file(path)
            self.modified_edid = None
            self._populate_controls_from_edid(self.current_edid)
            self._display_edid(self.current_edid)
        except Exception as e:
            messagebox.showerror("Load Error", str(e))

    def _save_file(self) -> None:
        from tkinter import filedialog, messagebox
        edid = self.modified_edid or self.current_edid
        if edid is None:
            messagebox.showwarning("No EDID", "No EDID data to save.")
            return
        path = filedialog.asksaveasfilename(
            title="Save EDID File",
            defaultextension=".bin",
            filetypes=[("EDID Binary", "*.bin"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            data = modifier.serialize(edid)
            Path(path).write_bytes(data)
            messagebox.showinfo("Saved", f"EDID saved to {path}")
        except Exception as e:
            messagebox.showerror("Save Error", str(e))

    # --- Backup/Restore ---

    def _create_backup(self) -> None:
        from tkinter import messagebox
        edid = self.current_edid
        if edid is None:
            messagebox.showwarning("No EDID", "No EDID data to back up.")
            return
        connector = self.selected_connector or "unknown"
        try:
            path = backup.create_backup(edid.raw, connector)
            messagebox.showinfo("Backup Created", f"Backup saved to:\n{path}")
        except Exception as e:
            messagebox.showerror("Backup Error", str(e))

    def _restore_backup(self) -> None:
        tk = self._tk
        ttk = self._ttk
        from tkinter import messagebox
        backups = backup.list_backups()
        if not backups:
            messagebox.showinfo("No Backups", "No backup files found.")
            return

        restore_win = tk.Toplevel(self.root)
        restore_win.title("Restore Backup")
        restore_win.geometry("500x300")

        listbox = tk.Listbox(restore_win, exportselection=False)
        listbox.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        for connector_name, path in backups:
            listbox.insert(tk.END, f"{connector_name} - {path.name}")

        def do_restore() -> None:
            sel = listbox.curselection()
            if not sel:
                return
            _, bpath = backups[sel[0]]
            try:
                data = backup.restore_backup(str(bpath))
                self.current_edid = parser.parse_edid(data)
                self.modified_edid = None
                self._populate_controls_from_edid(self.current_edid)
                self._display_edid(self.current_edid)
                restore_win.destroy()
                messagebox.showinfo("Restored", f"Backup restored from {bpath.name}")
            except Exception as e:
                messagebox.showerror("Restore Error", str(e))

        ttk.Button(restore_win, text="Restore Selected", command=do_restore).pack(pady=5)

    # --- Hex viewer ---

    def _show_hex_viewer(self) -> None:
        tk = self._tk
        from tkinter import messagebox

        edid = self.modified_edid or self.current_edid
        if edid is None:
            messagebox.showwarning("No EDID", "Read or load an EDID first.")
            return

        hex_win = tk.Toplevel(self.root)
        hex_win.title("EDID Hex Dump")
        hex_win.geometry("720x500")

        text = tk.Text(hex_win, font=("Courier", 10), state=tk.NORMAL, wrap=tk.NONE)
        scrollbar_y = tk.Scrollbar(hex_win, orient=tk.VERTICAL, command=text.yview)
        scrollbar_x = tk.Scrollbar(hex_win, orient=tk.HORIZONTAL, command=text.xview)
        text.configure(yscrollcommand=scrollbar_y.set, xscrollcommand=scrollbar_x.set)

        scrollbar_y.pack(side=tk.RIGHT, fill=tk.Y)
        scrollbar_x.pack(side=tk.BOTTOM, fill=tk.X)
        text.pack(fill=tk.BOTH, expand=True)

        raw = edid.raw
        for offset in range(0, len(raw), 16):
            chunk = raw[offset:offset + 16]
            hex_part = " ".join(f"{b:02X}" for b in chunk)
            ascii_part = "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in chunk)
            line = f"{offset:04X}  {hex_part:<48s}  |{ascii_part}|\n"
            text.insert(tk.END, line)

        text.config(state=tk.DISABLED)


# ---------------------------------------------------------------------------
# Pure helper function: hex dump (testable without tkinter)
# ---------------------------------------------------------------------------

def format_hex_dump(data: bytes) -> str:
    """Return a hex dump string of *data* with 16 bytes per line and ASCII sidebar."""
    lines: list[str] = []
    for offset in range(0, len(data), 16):
        chunk = data[offset:offset + 16]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        ascii_part = "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in chunk)
        lines.append(f"{offset:04X}  {hex_part:<48s}  |{ascii_part}|")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def launch_gui() -> None:
    """Launch the EDID Wizard graphical interface."""
    import tkinter as tk
    root = tk.Tk()
    EdidWizardApp(root)
    root.mainloop()
