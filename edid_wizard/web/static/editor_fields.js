/* Native, typed controls for the shared operation catalog. */
(() => {
    "use strict";

    const shell = window.EDIDWIZ = window.EDIDWIZ || {};
    const node = (tag, attrs = {}, ...items) => {
        const el = document.createElement(tag);
        for (const [key, value] of Object.entries(attrs)) {
            if (value == null) continue;
            if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
            else if (key === "class") el.className = value;
            else if (key in el && !key.startsWith("aria")) el[key] = value;
            else el.setAttribute(key, value);
        }
        for (const item of items) if (item != null) el.append(item);
        return el;
    };
    const pictureAspects = Object.freeze(["1:1","5:4","4:3","15:9","16:9","16:10","64:27","256:135"]);
    const option = (value, label) => node("option", {value: String(value)}, label);
    const button = (text, click, cls = "ew-button") => node("button", {type: "button", class: cls, onclick: click}, text);
    const hint = text => node("p", {class: "ew-hint"}, text);
    const choices = (options, initial) => {
        const input = node("select");
        for (const [value, title] of options) input.append(option(value, title));
        if (initial != null) input.value = String(initial);
        return input;
    };
    const labelled = (label, input) => {
        input.setAttribute("aria-label",label.replace(/ \*$/, ""));
        return node("label", {class: "ew-field"}, node("span", {}, label), input);
    };
    function invalid(control, message) {
        control.setAttribute("aria-invalid", "true");
        control.focus();
        throw new Error(message);
    }
    // A sibling can resolve an incomplete tuple or choose the other plan source.
    function clearGroupError(event) {
        event.currentTarget.querySelector("[aria-invalid]")?.removeAttribute("aria-invalid");
    }
    function numeric(control, integer, label) {
        const raw = control.value.trim();
        const valid = integer ? /^-?\d+$/ : /^-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[-+]?\d+)?$/i;
        const number = Number(raw);
        if (!valid.test(raw) || !Number.isFinite(number) || (integer && !Number.isSafeInteger(number))) {
            invalid(control, label + (integer ? " needs a whole number." : " needs a finite number."));
        }
        return number;
    }

    const words = {
        hdmi: "HDMI", hdr: "HDR", dsc: "DSC", vrr: "VRR", frl: "FRL", allm: "ALLM", fapa: "FAPA",
        cta: "CTA", dtd: "DTD", displayid: "DisplayID", freesync: "FreeSync", vics: "VICs", vic: "VIC",
        iii: "III", ycbcr420: "YCbCr 4:2:0", ycbcr444: "YCbCr 4:4:4", ycbcr422: "YCbCr 4:2:2",
        y420: "YCbCr 4:2:0", tmds: "TMDS", dmt: "DMT", srgb: "sRGB", cvt: "CVT", dci: "DCI",
        gtf: "GTF", dm: "DM", qms: "QMS", fva: "FVA", eotf: "EOTF", pq: "PQ", hlg: "HLG",
        sdr: "SDR", h: "Horizontal", v: "Vertical", ddc: "DDC", rgb: "RGB", scdc: "SCDC",
        bt2020: "BT.2020", cycc: "cYCC", dpms: "DPMS", dvc: "DVC", dfp: "DFP", 
        ictcp: "ICtCp", bpc: "bpc", mhz: "(MHz)", khz: "(kHz)", hz: "(Hz)", um: "(µm)", us: "(µs)",
        mm: "(mm)", ms: "(ms)", cm: "(cm)", kbps: "(kb/s)", id: "ID", ycc: "YCC", mvrr: "MVRR",
    };
    function pretty(name) {
        const text = name.split("_").map(w => words[w] || w).join(" ");
        return text.charAt(0).toUpperCase() + text.slice(1);
    }
    const titles = {
        set_cta_type7: "Type VII detailed timing", set_cta_type8: "Type VIII timing codes",
        set_cta_type10: "Type X formula timing", set_video_formats: "Video formats and optimized timings",
        set_y420_video_modes: "4:2:0-only TV resolutions", set_y420_capability_map: "4:2:0 capability map",
        set_displayid_brightness: "SDR brightness range",
        set_displayid_codes: "DisplayID resolution codes", set_displayid_range: "DisplayID timing range",
        set_displayid_interface: "Interface capabilities", set_displayid_adaptive_sync: "Adaptive-Sync", 
        set_hdr10_plus: "HDR10+ metadata", set_dolby_audio: "Dolby audio capabilities",
        set_infoframes: "InfoFrame priorities", set_display_device: "VESA display device",
        set_display_transfer: "VESA transfer curve",
        set_hdr_static: "Static HDR metadata", set_hdr_dynamic: "Dynamic HDR metadata",
        set_hdmi_vics: "HDMI resolutions", set_video_mode: "TV resolution",
        set_established_timings: "Established resolutions", set_standard_timings: "Standard resolutions",
        set_established_timings_iii: "Established timings III", set_cvt_timings: "CVT codes",
        set_display_range_limits: "Frequency limits", set_base_features: "Display properties",
        set_displayid_parameters: "DisplayID parameters", set_video_preferences: "Video preference order",
        set_dsc_1p2: "Display stream compression 1.2", set_hdmi_3d: "HDMI 3D layouts",
        program_timing: "Detailed resolution", copy_resolutions: "Copy resolutions from a file",
        add_resolution_preset: "Detailed resolution preset", insert_cta_block: "Insert CTA extension",
        add_hdmi_forum: "Add HDMI Forum capabilities", set_hdmi_forum_features: "HDMI Forum features",
        set_displayid_product_identity: "DisplayID product", set_displayid_tiled_topology: "Tiled display layout",
        set_extension_override: "HDMI Forum extension count override", set_block_map: "Extension block map",
        set_dsc_max_chunk_bytes: "Maximum DSC chunk", set_allm: "Auto low-latency mode (ALLM)",
        set_cta_header: "Shared CTA header", set_speaker_allocation: "Speaker setup",
        add_localized_table: "Add localized text", set_localized_strings: "Edit localized text",
        remove_localized_table: "Remove localized text",
        set_display_color_management: "Display color management",
        set_display_text: "Display text descriptor", set_monitor_serial: "Serial text descriptor",
        set_vrr_goal: "Limit variable refresh", cap_refresh: "Limit refresh rate",
        limit_color_depth: "Limit input color depth",
    };
    const title = operation => titles[operation] || pretty(operation.replace(/^set_/, ""));
    const labels = {
        max_luminance_cd_m2: "Peak brightness (cd/m²)", max_frame_avg_luminance_cd_m2: "Frame average (cd/m²)",
        min_luminance_cd_m2: "Black level (cd/m²)", srgb_default: "Use sRGB by default",
        language: "Language (3 letters)", country: "Country (numeric code)", encoding: "Text encoding",
        element: "Value", format_code_extension: "Extended audio format", chunk_kb: "Chunk size (KiB)",
        sample_rates_khz: "Sample rates (kHz)", record_index: "Data block number", index: "List position",
        h_active: "Width (pixels)", v_active: "Active lines", bit_depths: "Sample sizes (bits)",
        h_sync_positive: "Positive H sync", v_sync_positive: "Positive V sync",
        v_front_porch: "Vertical front porch", h_front_porch: "Horizontal front porch",
        h_blank: "Horizontal blanking", v_blank: "Vertical blanking",
        min_vblank_us: "Requested vertical blanking (µs)", early_vsync: "Early vertical sync",
        eotf_pq: "PQ (SMPTE ST 2084)", eotf_hlg: "Hybrid Log-Gamma", eotf_hdr: "Traditional HDR",
        eotf_sdr: "Traditional SDR", metadata_type1: "Static metadata type 1",
        dci_p3: "P3 with D65 and DCI white points", ictcp: "ICtCp (requires PQ or HLG)",
        qs: "Selectable RGB range", qy: "Selectable YCbCr range",
        ce_overunderscan: "TV scan behavior", it_overunderscan: "PC scan behavior",
        pt_overunderscan: "Preferred scan behavior", timing_support: "Timing formula",
        native_dtds: "Native detailed timings", svd_indices: "TV resolution positions, starting at 0",
        create: "Create a new record", new_frl_rate: "Link rate", wire: "Full record including header (hex)",
        source: "Import source file", formula_data: "Seven formula bytes (hex)",
        allow_420: "Allow 4:2:0", include: "Include latency", include_interlaced: "Include interlaced latency",
        references: "Short video references, in order", reference: "Short video reference",
        additional_vsifs: "Additional vendor InfoFrames", infoframe_type: "InfoFrame type",
        oui: "IEEE OUI (decimal)", flags_hex: "Extra data (hex)", md0: "Gamut metadata profile 0",
        md1: "Reserved bit MD1", md2: "Reserved bit MD2", md3: "Reserved bit MD3",
        frame_length_960: "960-sample frames", frame_length_1024: "1,024-sample frames",
        explicit_mps: "Explicit MPEG Surround signaling", system_h: "22.2-channel System H",
        low_complexity: "Low Complexity profile", baseline: "Baseline profile",
        tpls_tprs: "Top surround pair (legacy)", mat_pcm_48_only: "MAT PCM limited to 48 kHz",
        interface_code: "Interface type", links: "Link count or analog subtype",
        color_eotf_flags: "Color and EOTF flags", color_combinations: "Color / EOTF codes",
        min_sdr_luminance: "Minimum SDR (cd/m²)", max_suggested_sdr_luminance: "Suggested maximum SDR (cd/m²)",
        max_boost_sdr_luminance: "Maximum SDR boost (cd/m²)",
        clear_luminance: "Clear all native luminance values", max_luminance: "Full-screen maximum (cd/m²)",
        peak_luminance: "10% window maximum (cd/m²)", min_luminance: "Native minimum (cd/m²)",
        minimum_420_khz: "4:2:0 threshold (kHz)", audio_flags: "Audio sample rate flags",
        aspect_code: "Aspect ratio", alternate_rate: "Also support the 1000/1001 rate", image_size_mm: "Image height (mm)",
        adaptive_vtotal: "Variable vertical total", increase_ms: "Increase time (ms)", decrease_ms: "Decrease time (ms)",
        points: "10-bit sample values", analog_level: "Analog input and sync level",
        max_bpc: "Bits per component", enabled: "Enabled", destination: "Destination position",
        fl_fr: "Front left / right", lfe: "Low frequency", fc: "Front center", bl_br: "Back left / right (bit 3)",
        bc: "Back center", flc_frc: "Front left / right of center", rlc_rrc: "Legacy back pair (bit 6)",
        flw_frw: "Front wide", tpfl_tpfr: "Top front pair", tpc: "Top center", tpfc: "Top front center",
        ls_rs: "Left / right surround (bit 11)", lfe2: "Second subwoofer", tpbc: "Top back center", sil_sir: "Side left / right",
        tpsil_tpsir: "Top side pair", tpbl_tpbr: "Top back pair", btfc: "Bottom front center",
        btfl_btfr: "Bottom front pair", h_image_size_mm: "Image width (mm)", v_image_size_mm: "Image height (mm)",
        digital_bit_depth: "Color depth", preferred_timing_native: "First timing is native",
        model_year: "Model year", native_color_depth: "Native panel depth", gamma_unspecified: "Omit gamma",
        all_modes: "All TV resolutions", rgb_444_depth: "RGB / 4:4:4 depth", video_optimized: "1000/1001 rate",
        dsc_1p2: "DSC 1.2a", speaker_mask: "Speaker bit mask", display_position: "Display position",
        dc_30bit: "30-bit deep color (10 bpc)",
        dc_36bit: "36-bit deep color (12 bpc)",
        dc_48bit: "48-bit deep color (16 bpc)",
        dc_y444: "Deep color for YCbCr 4:4:4",
        supports_ai: "Supports ACP/ISRC",
        dual_link_dvi: "Supports dual-link DVI",
        rr_capable: "SCDC read requests",
        color_content_bpc: "Content bit-depth indication",
        scramble_low_rates: "Scrambling at or below 340 Mcsc",
        osd_disparity: "3D OSD disparity",
        uhd_vic: "UHD VIC",
        dc_420_30bit: "4:2:0 deep color (10 bpc)",
        dc_420_36bit: "4:2:0 deep color (12 bpc)",
        dc_420_48bit: "4:2:0 deep color (16 bpc)",
        fapa: "FAPA start location",
        fapa_end_extended: "Extended FAPA end",
        negative_mvrr: "Negative M VRR",
        fva: "Fast Vactive (FVA)",
        allm: "Auto low-latency mode (ALLM)",
        dsc_native_420: "DSC native 4:2:0",
        dsc_all_bpp: "DSC all bpp",
        dsc_10bpc: "DSC 10 bpc",
        dsc_12bpc: "DSC 12 bpc",
        dsc_16bpc: "DSC 16 bpc",
        qms_tfr_min: "QMS TFR minimum",
        qms_tfr_max: "QMS TFR maximum",
        m_delta: "M delta",
        scdc_present: "SCDC present",
        clear_reserved_bits: "Clear reserved speaker bits 20–23 (CRU)",
        range_only: "Keep VRR feature flags when clearing the range (CRU)",
        keep_dsc_fields: "Keep DSC format and transport fields when disabling DSC (CRU)",
        cru_defaults: "Use CRU defaults", cru_packing: "Pack optional HDMI Forum fields for CRU",
        tv_byte: "TV resolution byte (0–255)", chunk_code: "DSC chunk code (1–63 or blank)",
        other_channels: "Channels (1–32)", other_extension: "Extension number (0–31)",
        other_flags: "Flags (0–255)", extension_flags: "Extension flags (0–7)",
        allow_assigned: "Use CRU encoding for this assigned extension",
        maximum_dm: "Room axis maxima (dm)", horizontal_total: "Horizontal total", vertical_total: "Vertical total",
        speaker_id: "Speaker ID", x_max: "X maximum", y_max: "Y maximum", z_max: "Z maximum",
        descriptor_size: "Descriptor size (bytes)", channels: "Maximum channels", native: "Native resolution",
        pixel_clock_khz: "Pixel clock (kHz)", vics: "Video codes", native_vics: "Native video codes",
        allow_unassigned: "Allow unassigned codes in offline draft",
        allow_repeats: "Allow repeated codes (CRU)",
        add_missing_tv: "Add missing TV resolutions", speaker_layout: "Add speaker allocation",
        wide: "Use two-byte standard timing codes",
        address: "Physical address (A.B.C.D)", dmt_codes: "DMT resolutions", timing_type: "Timing type",
    };
    const labelOf = key => labels[key] || pretty(key);
    const dscToggleHelp = "Turning off DSC 1.2 clears its format flags, DSC FRL rate, slice count and chunk size. "
        + "QMS and the main link rate stay unchanged unless edited separately. "
        + "For checked export with DSC on, both FRL rates and the slice count must be nonzero. "
        + "To edit support independently, choose Keep DSC fields. Retaining fields with DSC off may require an offline draft.";
    const dscRateHelp = "With DSC on, both FRL rates must be nonzero. DSC FRL cannot exceed the main link rate. "
        + "Turn off DSC 1.2 before choosing No FRL.";
    const explain = {
        set_displayid_interface: "Use comma-separated color depths in bits per component. Removing every value clears that list. New custom color spaces or transfer curves need a separate definition. Keep them in an offline draft.",
        set_displayid_range: "DisplayID 2.x uses absolute dynamic limits of 0–255 Hz and 0–1023 Hz. Use positive rates for 1.x.",
        set_displayid_adaptive_sync: "Enter a base minimum of 0–255 Hz and a maximum of 1–1024 Hz. " +
            "For a new or changed range, the maximum must match the nominal rate of a listed CVT-RB3 timing. " +
            "Transition times use 0.25 ms steps. Records with unknown trailing bytes can be edited " +
            "but cannot take new rows.",
        set_displayid_compact_timing: "Enter the active area, blanking, front porch and sync width. Type II uses 8-pixel horizontal units and a 10 kHz clock step.",
        set_displayid_formula: "CVT and CVT-RB use multiples of 8 pixels. Type III derives its height from the selected aspect ratio.",
        set_infoframes: "List InfoFrames in priority order. Only vendor-specific entries use an OUI. Extra data is optional.",
        set_display_transfer: "Supply 8, 16 or 32 increasing sample values ending with 1023.",
        set_display_device: "Native width and height are the exact 16-bit values stored by the display. Set both bit depths and the aspect ratio when adding a record.",
        set_hdr10_plus: "These are encoded luminance indices. Use the values specified by the display manufacturer.",
        set_dolby_vision: "For a new or replacement record, enter the complete payload starting with 46 D0 00. " +
            "Versions 0 and 2 use PQ codes. Version 1 stores luminance directly.",
        set_standard_timings: "Choose a size or enter a width and height. Width uses 8-pixel steps. Height must match a listed aspect ratio.",
        set_cvt_timings: "Enter an even number of active lines. Standard rates are 50, 60, 75 or 85 Hz. " +
            "Leave them blank for 60 Hz reduced blanking alone.",
        set_display_range_limits: "The range describes the display. Changing a limit does not remove a resolution.",
        set_vrr_range: window.TOOLTIPS.vrr_max.description + " " + window.TOOLTIPS.vrr_max.impact
            + " Choose Keep VRR feature flags to clear only the two numbers.",
        add_hdmi_support: "CRU defaults set a 340 MHz TMDS clock. Otherwise the clock is unspecified.",
        add_hdmi_forum: "CRU defaults set a 600 MHz TMDS character rate and enable SCDC. Otherwise both are unset.",
        set_vrr_goal: "Set both rates to 0 to disable variable refresh. " + window.TOOLTIPS.vrr_min.impact,
        set_dsc_max_chunk_bytes: "In Size (KiB) mode, enter 1 to 64 KiB. Zero resets an existing code " +
            "and leaves a missing field absent. In Chunk code (CRU) mode, a blank adds a missing byte " +
            "to a populated DSC group. Code 0 means 1 KiB with DSC enabled.",
        set_dsc_1p2: dscToggleHelp,
        set_hdmi_forum_features: dscToggleHelp,
        set_hdmi_latency: "Select Unknown latency to clear a time, or No to mark it unsupported. " +
            "Leave the corresponding time blank in either case. A time of 0 ms means no delay.",
        set_max_frl_rate: dscRateHelp,
        set_dsc_frl_rate: dscRateHelp,
        set_dsc_max_slices: "Each code sets the slice count and clock limit. With DSC on, choose a nonzero slice count "
            + "for checked export. Unspecified means zero.",
        set_y420_capability_map: "Positions count regular TV resolutions across all sections. An empty list with All enabled selects every position.",
        set_y420_video_modes: "Use decimal VICs 1–127 or 193–219. Mark native codes 1–64 in the separate list. "
            + "Codes 0, 128 and 220–255 require an offline draft.",
        set_hdmi_vics: "Choose up to seven resolutions or edit the full list of decimal codes. "
            + "Codes 1–4 need matching CTA modes. Repeats and codes 0 or 5–255 require an offline draft.",
        set_hdmi_tmds_clock: "Use 0–340 MHz in 5 MHz steps. For an offline draft, allow unassigned codes up to 1275 MHz.",
        set_max_tmds_character_rate: "Use 0 or 345–600 MHz in 5 MHz steps. For an offline draft, allow unassigned codes up to 1275 MHz.",
        set_video_preferences: "Use VICs or references 129–144 for DTDs, 145–160 for Type VII/X, 161–175 for format rates, or 254 for Type VIII.",
        set_native_video_resolution: "Select an existing video reference. Supply both physical dimensions to define a size.",
        set_video_formats: "Pick a resolution ID and its frame rates. Each row is encoded as a Video Format Descriptor.",
        add_audio_format: "For LPCM choose sample sizes. Compressed formats use bitrate, profile or format-specific flags.",
        set_hdmi_audio: "Leave the list empty for multistream audio. Legacy HDMI 3D rows use a shared speaker layout. Enter 9–12 channels for layout 1, 9–24 for layout 2 or 9–32 for layout 3.",
        set_hdr_static: "Enter desired content luminance in cd/m² or provide the raw codes. This metadata guides tone mapping. It does not measure the screen.",
        set_cta_header: "All physical CTA sections share this header. The native count includes base detailed timings.",
        edit_record: "A record includes its header. Editing raw data requires valid field lengths. Check every change before saving.",
        copy_resolutions: "Review the imported timing lists, ranges and extensions. Local product identity and HDMI address are retained.",
        set_cta_type8: "Enter decimal DMT IDs in order. For two-byte timing codes the editor looks up the corresponding VESA pair. Use the base slots or CTA video list first.",
        set_displayid_codes: "Choose a code family. Enter decimal IDs in order. DisplayID 1.x supports DMT and CTA bitmaps. DisplayID 2.x can store a DMT standard pair for each eligible ID.",
        set_display_color_management: "Use the display’s red, green and blue a3 and a2 coefficients. " +
            "Enter decimal values from −327.68 to 327.67. EDID stores each value in signed hundredths.",
        set_chromaticity: "Use CIE xy coordinates between 0 and 1. Review the stored 10-bit values.",
        remove_display_descriptor: "The base block has four slots, numbered 0 to 3. Remove timings through the resolutions list.",
        set_displayid_tiled_topology: "Describe one tile in a larger display. Row and column numbers start at 0.",
        set_cta_type10: "CVT-RB3 allows explicit blanking and early sync. CTA uses 460 µs for CVT-RB2.",
        set_displayid_parameters: "Use micrometres for display size. DisplayID 2.x uses color coordinates in steps of 1/4096. Enter all three native luminance values together or clear them together.",
        set_displayid_timing: "Enter full-frame counts. Detailed DisplayID timings use the clock precision of their section.",
        set_detailed_timing: "Raw EDID stores vertical counts per field for interlaced timings. The resolution calculator uses full frames.",
        set_speaker_allocation: "The 5.1 and 7.1 presets use CTA-861.7 labels. Bit 6 is an alias for the back pair. "
            + "Legacy presets match CRU. The corrected edid-decode CTA-861-J map reads their bits 3 and 6 as surrounds and backs. "
            + "Use Room configuration for extended positions.",
        set_room_configuration: "One LPCM 3D format must cover both the speaker mask and the active location count. Leave the count blank without locations. Measure axis maxima from the listener in decimetres, with X to the right, Y forward and Z up.",
        set_speaker_locations: "Use one active speaker per channel. Coordinates are fractions of the room maxima in steps of 1/64. Unnamed speakers require coordinates.",
    };
    const unassignedVics = [0, 128, ...Array.from({length:36}, (_, i) => 220 + i)];
    const otherVideoModes = () => unassignedVics.map(code => ({
        code, name: code + " · Other · unassigned code · offline draft only",
    }));
    const videoSlot = op => op === "add_video_mode" || op === "set_video_mode";
    const legacyHdmi = op => op.startsWith("set_hdmi_") && op !== "set_hdmi_forum_features";
    const canBeNative = vic => vic >= 1 && vic <= 64;
    function videoParams(params) {
        if (params.vic != null && !canBeNative(params.vic)) params.native = false;
        if (unassignedVics.includes(params.vic)) params.allow_unassigned = true;
        return params;
    }

    const optionsFrom = (list, includeIndex = false) => list.map((v, i) => [i, includeIndex ? i + " · " + v : v]);
    function enumFor(name, op, catalog, doc, ext, fixed, schema) {
        const video = () => Object.entries(catalog.cta_modes).map(([vic, t]) => [
            vic, vic + " · " + t.width + " × " + t.height + (t.interlaced ? "i " : "p ") +
            t.refresh_hz + " Hz · " + t.aspect,
        ]);
        if (name === "product_type") {
            const list = ext?.decoded?.version_major === 2 ?
                ["Test equipment","Generic display","Television","Desktop productivity","Desktop gaming","Presentation","VR headset","AR headset"] :
                ["Test equipment","Display panel","Standalone display","Television receiver","Repeater or translator","Direct drive monitor"];
            return list.map((t,i)=>[i+1,(i+1)+" · "+t]);
        }
        if (name === "interface_code") return optionsFrom(["Analog","LVDS","TMDS","RSDS","DVI-D","DVI-I analog",
            "DVI-I digital","HDMI-A","HDMI-B","MDDI","DisplayPort","Proprietary digital"]);
        if (name === "min_vblank_us") {
            const times = Array.from({length:8}, (_,i) => 460 + 35*i);
            if (op === "set_displayid_formula") times.push(...Array.from({length:8}, (_,i) => 300 + 20*i));
            return times.map(us => [us, us + (us < 460 ? " µs · requires interface support" : " µs")]);
        }
        if (name === "h_blank" && (op === "set_cta_type10" || op === "set_displayid_formula"))
            return Array.from({length:16}, (_,i) => [80 + 8*i, (80 + 8*i) + " pixels"]);
        if (name === "aspect_code" && op==="set_displayid_formula")
            return optionsFrom(pictureAspects);
        if (name === "method" && op==="set_displayid_formula")
            return ["cvt","cvt-rb","cvt-rb2","cvt-rb3"].slice(0,({3:2,9:3,10:4})[fixed.timing_type]).map(v=>[v,v.toUpperCase()]);
        if (name === "kind") return Object.entries(catalog.extensions);
        if (name === "family") return [["dmt","VESA DMT"],["cta","CTA VIC"],["hdmi","HDMI VIC"]];
        if (name === "max_bpc") return [6,8,10,12,14,16].map(n => [n,n+" bpc"]);
        if (name === "native_color_depth" && ext?.decoded?.version_major === 2)
            return [[0,"Unspecified"], ...[6,8,10,12,16].map(n => [n,n+" bpc"])];
        if (name === "method") return op === "set_cta_type10" ?
            ["cvt","cvt-rb","cvt-rb2","cvt-rb3"].map(x => [x, x.toUpperCase()]) : Object.entries(catalog.timing_methods);
        if (name === "digital_bit_depth") return optionsFrom(["Undefined","6 bpc","8 bpc","10 bpc","12 bpc","14 bpc","16 bpc"]);
        if (name === "analog_level") return optionsFrom(["0.700 / 0.300 V","0.714 / 0.286 V","1.000 / 0.400 V","0.700 / 0.000 V"]);
        if (name === "infoframe_type") return ["Vendor-specific","AVI","Source product description","Audio","MPEG","NTSC VBI","Dynamic range and mastering"].map((v,i)=>[i+1,v]);
        if (name === "channel" && op === "set_display_transfer") return optionsFrom(["White","Red","Green","Blue"]);
        if (name === "digital_interface") return optionsFrom(["Undefined","DVI","HDMI-A","HDMI-B","MDDI","DisplayPort"]);
        if (name === "color_type" && doc.base.features.video_input.is_digital && doc.base.edid_revision === 4)
            return optionsFrom(["RGB","RGB and 4:4:4","RGB and 4:2:2","RGB, 4:4:4 and 4:2:2"]);
        if (name === "color_type") return optionsFrom(["Monochrome","RGB","Other color","Undefined"]);
        if (name === "slices") return catalog.dsc_slices.map(([s, mhz], i) =>
            [i, i ? s + " slices at " + mhz + " MHz · code " + i : "Unspecified"]);
        if (name === "new_frl_rate" || (name === "rate" && op === "set_dsc_frl_rate"))
            return catalog.frl_gbps.map((v, i) => [i, i ? v + " Gbit/s · FRL " + i : "No FRL"]);
        if (name === "format_code") return (schema.choices || Object.keys(catalog.formats)).map(k => [k,k+" · "+catalog.formats[k]]);
        if (op === "set_hdmi_audio" && name === "max_streams")
            return [[1,"Single stream"],[2,"2 streams"],[3,"3 streams"],[4,"4 streams"]];
        if (name === "speaker_layout")
            return Object.keys(catalog.speaker_layouts).filter(key => key !== "stereo")
                .map(key => [key, key.replace("legacy-", "Legacy ")]);
        if (op === "set_hdmi_audio" && name === "layout")
            return [[1,"10.2 channels"],[2,"22.2 channels"],[3,"30.2 channels"]];
        if (op === "set_speaker_locations" && name === "speaker_id")
            return Object.entries(catalog.speaker_ids).map(([id, label]) => [id, id+" · "+label]);
        if (name === "format_code_extension") return Object.entries(catalog.audio_extensions).map(([k,v]) => [k,k+" · "+v]);
        if (name === "vic") {
            const modes = video();
            if (videoSlot(op)) modes.push(...otherVideoModes().map(item => [item.code, item.name]));
            return modes;
        }
        if (name === "timing_support") return [[0,"Default GTF"],[1,"Range limits only"],[2,"Secondary GTF"],[4,"CVT"]];
        if (name === "sync_type") return optionsFrom(["Analog composite","Bipolar analog","Digital composite","Digital separate"]);
        if (name.endsWith("_overunderscan")) return optionsFrom([
            name === "pt_overunderscan" ? "Use CE or IT scan behavior" : "Not supported",
            "Always overscan", "Always underscan", "Both supported",
        ]);
        if (name === "target" || name === "destination_target") return [["base","Base"],["cta","CTA"],["vtb","VTB"]];
        if (name === "timing_type") return [[1,"Type I"],[7,"Type VII"]];
        if (name === "preferred_rate") return [50,60,75,85].map(hz => [hz, hz+" Hz"]);
        if (name === "aspect_ratio" && op.includes("timings")) {
            if (op === "set_cvt_timings") {
                const aspects = ["4:3","16:9","16:10"];
                if (fixed?.target !== "vtb") aspects.push("15:9");
                return aspects.map(v => [v,v]);
            }
            const values = [doc.base.edid_revision < 3 ? "1:1" : "16:10","4:3","5:4","16:9"];
            return values.map(v => [v,v]);
        }
        if (name === "rid") return catalog.video_formats.map(t =>
            [t.rid, t.rid + " · " + t.width + " × " + t.height + " · " + t.aspect]);
        return null;
    }

    const numberLists = {
        sample_rates_khz: "32, 44.1, 48", rates: "60, 120", bit_depths: "16, 20, 24",
        vics: "16, 31, 97", native_vics: "16", codes: "1, 2, 3", references: "16, 129",
        luminance_codes: "128, 96, 12", svd_indices: "0, 1, 2",
    };
    function simpleList(input, name, type, label) {
        const raw = input.value.trim();
        if (!raw) return [];
        return raw.split(",").map(piece => {
            const item = piece.trim();
            if (!item || !/^-?(?:\d+(?:\.\d*)?|\.\d+)$/.test(item) ||
                (type === "int" && !/^-?\d+$/.test(item)) ||
                (type === "int" ? !Number.isSafeInteger(Number(item)) : !Number.isFinite(Number(item)))) {
                invalid(input, label + " needs comma-separated " + (type === "int" ? "whole numbers." : "numbers."));
            }
            return Number(item);
        });
    }
    function checkGroup(label, values, selected) {
        const group = node("fieldset", {class: "ew-checks"}, node("legend", {}, label));
        const controls = values.map(([value,text]) => {
            const input = node("input", {type: "checkbox", checked: selected.includes(value)});
            group.append(node("label", {}, input, text));
            return {input, value};
        });
        return {el: group, read: () => controls.filter(c => c.input.checked).map(c => c.value)};
    }
    // CRU 1.5.3 StandardResolutionClass. The EDID revision determines which
    // ratios can actually be encoded. Only width, aspect and Hz go on the wire.
    const standardPresets = [
        [640,"4:3"], [720,"5:4"], [800,"4:3"], [1024,"4:3"], [1152,"4:3"],
        [1280,"16:9"], [1280,"16:10"], [1280,"4:3"], [1280,"5:4"], [1440,"16:10"],
        [1600,"16:9"], [1600,"4:3"], [1680,"16:10"], [1792,"4:3"], [1800,"5:4"],
        [1856,"4:3"], [1920,"16:9"], [1920,"16:10"], [1920,"4:3"], [2048,"4:3"],
    ];
    function standardSize(mode, width, height, aspect, rate, allowEmpty = false) {
        const lines = (w, ratio) => {
            const [a,b] = ratio.split(":").map(Number);
            return Math.floor(w*b/a);
        };
        let ratios, original, custom, typed;
        const sync = () => {
            const w = Number(width.value);
            if (typed) {
                const h = /^\d+$/.test(height.value.trim()) ? Number(height.value) : NaN;
                aspect.value = ratios.find(r => w > 0 && lines(w,r) === h) || "";
            } else {
                height.value = w > 0 && aspect.value ? String(lines(w,aspect.value)) : "";
            }
            const ok = aspect.value && (height.value || (allowEmpty && !width.value));
            height.setCustomValidity(ok ? "" : "Height must match the width at " + ratios.join(", ") + ".");
            if (ok) height.removeAttribute("aria-invalid");
            const key = w + "/" + aspect.value;
            mode.value = (allowEmpty && !width.value && !height.value && !rate.value) ? "" :
                Array.from(mode.options).some(o => o.value === key) ? key : "other";
            if (mode.value === "other" && (width.value || height.value))
                custom = [width.value,height.value,aspect.value,typed];
        };
        width.addEventListener("input", () => {
            if (!width.value) {
                typed = false;
                if (!aspect.value) aspect.value = original;
            }
            sync();
        });
        aspect.addEventListener("input", () => { typed = false; sync(); });
        height.addEventListener("input", () => { typed = true; sync(); });
        mode.addEventListener("input", () => {
            typed = false;
            if (!mode.value) {
                width.value = rate.value = height.value = "";
                aspect.value = original;
            } else if (mode.value === "other") {
                [width.value,height.value,aspect.value,typed] = custom || ["","",ratios[0],false];
                if (!rate.value) rate.value = "60";
            } else {
                [width.value,aspect.value] = mode.value.split("/");
                if (!rate.value) rate.value = "60";
            }
            sync();
        });
        return () => {
            ratios = Array.from(aspect.options, o => o.value).filter(Boolean);
            original = aspect.value;
            custom = null;
            typed = false;
            mode.disabled = height.disabled = false;
            mode.replaceChildren();
            if (allowEmpty) mode.append(option("", "Unused"));
            for (const [w,r] of standardPresets) {
                if (ratios.includes(r)) mode.append(option(w+"/"+r, w+" × "+lines(w,r)+" ("+r+")"));
            }
            mode.append(option("other","Other"));
            sync();
        };
    }

    function standardSlots(base, target) {
        if (target === "base") return 8;
        const preferred = base.edid_revision >= 3 || (parseInt(base.raw.slice(48,50),16) & 2);
        const records = base.edid_revision < 2 ? 0 : base.descriptors.filter((d,i) =>
            d.tag === 0xfa || ((i || !preferred) && /^000000(?:00|10)0{28}$/.test(d.raw))).length;
        return (target === "combined" ? 8 : 0) + 6*records;
    }

    function hdmiAudioRow(fields, row) {
        const [format, , , flags] = fields;
        const sizes = [[1, "16 bits"], [2, "20 bits"], [4, "24 bits"]];
        const selected = row?.[0] === 1 ? sizes.filter(([bit]) => bit & row[3]).map(([bit]) => bit) : [];
        const depths = checkGroup("LPCM sample sizes", sizes, selected);
        flags.el.before(depths.el);
        if (row?.[0] !== 9) flags.control.value = "";
        const update = () => {
            depths.el.hidden = format.control.value !== "1";
            flags.el.hidden = format.control.value !== "9";
        };
        format.control.addEventListener("change", update);
        update();
        const readFlags = flags.read;
        flags.read = () => depths.el.hidden ? readFlags() : depths.read().reduce((mask, bit) => mask | bit, 0);
    }
    function generator(name, schema, ctx, initial) {
        const {catalog, operation, doc} = ctx;
        const cvtRates = operation === "set_cvt_timings" && name === "rates";
        const label = cvtRates ? "Standard rates (Hz)" :
            name === "cru_packing" && legacyHdmi(operation) ? "Pack optional HDMI fields for CRU" :
            operation === "set_cvt_timings" && name === "reduced_blanking" ? "60 Hz reduced blanking" :
            operation === "set_cta_type10" && name === "video_optimized" ? labels.alternate_rate :
            operation === "set_colorimetry" && name === "allow_unassigned" ?
                "Allow reserved metadata bits in offline draft" : labelOf(name);
        const required = Boolean(schema.required);
        const seeded = initial !== null && initial !== undefined;
        const kind = schema.type;
        if (operation === "set_hdmi_audio" && name === "sample_rates_khz")
            return checkGroup(label, catalog.sample_rates.map(rate => [rate, rate+" kHz"]), initial || []);
        if (name === "timings" && operation === "set_established_timings") {
            const modes = ctx.fixed?.cru_mask ? catalog.cru_established : catalog.established;
            return checkGroup(label, modes.map(t => [t, t.replace("@", " · ") + " Hz"]), initial || []);
        }
        if (name === "dmt_codes") {
            return checkGroup(label, catalog.established_iii.map(code => {
                const m = catalog.dmt_modes[code];
                const text = m.width + " × " + m.height + " · " + m.refresh_hz + " Hz" + (m.reduced_blanking ? " RB" : "");
                return [code, text];
            }), initial || []);
        }
        if (kind === "tuple") {
            const names = name === "polarity" ? ["h_sync_positive","v_sync_positive"] :
                (name === "maximum_dm" ? ["x_max","y_max","z_max"] : ["x","y","z"]);
            const fields = schema.items.map((item,i) => generator(names[i], {...item, required: false}, ctx, initial?.[i]));
            const el = node("fieldset", {class:"ew-triplet", oninput:clearGroupError},
                node("legend", {}, label), ...fields.map(x => x.el));
            return {el, read: () => {
                const list = fields.map(f => f.read());
                if (list.every(v => v === undefined)) return schema.nullable ? null : undefined;
                const missing = list.indexOf(undefined);
                if (missing !== -1) invalid(fields[missing].control, "Complete every value for " + label + ".");
                return list;
            }};
        }
        if (kind === "list" && (schema.item.type === "tuple" || schema.item.type === "object")) {
            const group = node("fieldset", {class: "ew-list"}, node("legend", {}, label));
            const wrap = node("div", {class: "ew-list-rows"});
            const fields = new Map();
            const rowBytes = ctx.ext?.tag === 16 && name === "timings" &&
                ({set_standard_timings:2, set_cvt_timings:3})[operation];
            const standard = operation === "set_standard_timings" && name === "timings";
            const slots = standard && !rowBytes ? standardSlots(doc.base, ctx.fixed?.target ?? "base") : null;
            const capacity = rowBytes || standard ? node("p", {class:"ew-hint", role:"status"}) : null;
            let changed = false;
            function add(row) {
                if (standard && row == null) row = [640,"4:3",60];
                const keys = schema.keys;
                const keyTypes = schema.item.type === "tuple" ? schema.item.items :
                    keys.map(key => schema.item.fields[key]);
                const readouts = keys.map((key,i) => {
                    const item = Array.isArray(row) ? row[i] : row?.[key];
                    const value = key === "preferred_rate" ? row?.unsupported_preference ?? item : item;
                    return generator(key, {...keyTypes[i], required:true}, ctx, value);
                });
                const line = node("div", {class:"ew-data-row"}, ...readouts.map(f => f.el));
                if (row?.unsupported_preference != null) {
                    line.append(node("p", {class:"ew-hint"}, "Original preference " + row.unsupported_preference +
                        " Hz is unsupported. This timing falls back to " + row.preferred_rate +
                        " Hz. Choose a supported preference if you change this row."));
                }
                if (standard) {
                    const [width, aspect, rate] = readouts;
                    const mode = node("select", {"data-field":"standard_mode"});
                    const height = node("input", {type:"text", inputMode:"numeric", "data-field":"standard_height"});
                    const picker = labelled("Resolution size",mode);
                    picker.classList.add("ew-wide");
                    line.prepend(picker);
                    width.el.after(labelled("Height (lines)",height));
                    const reset = standardSize(mode,width.control,height,aspect.control,rate.control);
                    reset();
                    const readAspect = aspect.read;
                    aspect.read = () => {
                        if (!height.validity.valid) invalid(height,height.validationMessage);
                        return readAspect();
                    };
                }
                if (operation === "set_hdmi_audio") hdmiAudioRow(readouts, row);
                const move = forward => {
                    const other = forward ? line.nextElementSibling : line.previousElementSibling;
                    if (!other) return;
                    if (forward) other.after(line); else other.before(line);
                    changed = true;
                    line.dispatchEvent(new Event("change", {bubbles:true}));
                    update();
                };
                const actions = node("div", {class:"ew-inline"},
                    button("↑", () => move(false)), button("↓", () => move(true)),
                    button("Remove", () => {
                        line.remove(); fields.delete(line); changed = true; update();
                        wrap.dispatchEvent(new Event("change", {bubbles:true}));
                    }));
                line.append(actions);
                fields.set(line, () => {
                    const values = readouts.map(c => c.read());
                    return schema.item.type === "tuple" ? values : Object.fromEntries(keys.map((k,i) => [k,values[i]]));
                });
                wrap.append(line);
            }
            function update() {
                if (slots !== null) {
                    const left = Math.max(0, slots - wrap.childElementCount);
                    more.disabled = !left;
                    capacity.textContent = left + (left === 1 ? " row" : " rows") + " available";
                } else if (rowBytes) {
                    // The other two VTB lists keep their space while this one changes.
                    const free = ctx.ext.free + ((initial?.length ?? 0) - wrap.childElementCount) * rowBytes;
                    const slots = Math.floor(free / rowBytes);
                    more.disabled = slots <= 0;
                    capacity.textContent = free + (free === 1 ? " byte" : " bytes") + " free · " +
                        slots + (slots === 1 ? " row" : " rows") + " available";
                }
                Array.from(wrap.children).forEach((row,i) => {
                    const buttons = row.querySelectorAll(".ew-inline button");
                    buttons[0].disabled = i === 0;
                    buttons[1].disabled = i === wrap.children.length - 1;
                    buttons[0].setAttribute("aria-label", "Move row " + (i+1) + " up");
                    buttons[1].setAttribute("aria-label", "Move row " + (i+1) + " down");
                    buttons[2].setAttribute("aria-label", "Remove row " + (i+1));
                });
            }
            for (const row of initial || []) add(row);
            const more = button("+ Add row", () => {
                add(null); changed = true; update();
                wrap.lastElementChild.querySelector("input,select").focus();
                wrap.dispatchEvent(new Event("change", {bubbles:true}));
            });
            group.append(wrap, more);
            if (capacity) group.append(capacity);
            update();
            return {el:group, read: () => !required && !changed && !wrap.children.length ?
                undefined : Array.from(wrap.children, r => fields.get(r)())};
        }
        let control;
        const reserved = operation === "set_colorimetry" && /^md[123]$/.test(name);
        const items = reserved ?
            (ctx.current?.[name] ? [[false, "Clear reserved bit"]] : [[true, "Set reserved bit"]]) :
            enumFor(name, operation, catalog, doc, ctx.ext, ctx.fixed, schema) ||
            (kind === "enum" && schema.choices.every(value => typeof value === "string")
                ? schema.choices.map(value => [value, value]) : null);
        const empty = required ? "Choose…" : "Leave unchanged";
        if (kind === "bool" || items) {
            const values = items || [[true, "Yes"], [false, "No"]];
            if (operation === "set_speaker_locations" && name === "speaker_id" && seeded &&
                !Object.hasOwn(catalog.speaker_ids, initial)) {
                values.push([initial, initial + " · Reserved (keep this row unchanged)"]);
            }
            control = choices([["", empty], ...values], seeded ? initial : "");
        } else if (["set_localized_strings","add_localized_table"].includes(operation) &&
                   ["manufacturer","model","serial"].includes(name)) {
            control = node("textarea", {rows:2, spellcheck:false, value:initial ?? "", dir:"auto"});
        } else if (kind === "hex") {
            control = node("textarea", {rows:2, spellcheck:false, placeholder:"Hexadecimal bytes", value:initial ?? ""});
        } else {
            const mode = kind === "float" ? "decimal" : kind === "int" && name !== "product_code" ? "numeric" : "text";
            control = node("input", {
                type:"text", inputMode:mode, autocomplete:"off", spellcheck:false,
                placeholder: cvtRates ? "50, 60, 75, 85" : numberLists[name] || (required ? "" : "Leave unchanged"),
                value: Array.isArray(initial) ? initial.join(", ") : initial ?? "",
            });
        }
        if (kind === "int" && schema.nullable && required) control.placeholder =
            name === "channels" ? "Blank for formats without channels" : "Optional";
        control.dataset.field = name;
        const el = labelled(label + (required && !schema.nullable && !cvtRates ? " *" : ""), control);
        if (kind === "hex" || kind === "list") el.classList.add("ew-wide");
        if (kind === "list") el.append(node("small", {}, "Separate values with commas."));
        if (name === "product_code") el.append(node("small", {},
            "Use decimal or prefix a hexadecimal ID with 0x. For CRU product ID 1234, enter 0x1234 or 4660."));
        const originalInput = control.value;
        const read = () => {
            const str = control.value;
            if (operation === "set_localized_strings") return str === originalInput ? undefined : str;
            if (str && (operation === "set_monitor_name" && name === "name" ||
                        operation === "set_monitor_serial" && name === "serial")) return str;
            if (!str.trim() && kind !== "list") {
                if (required && schema.nullable) return null;
                if (required && kind === "hex" && name === "flags_hex") return "";
                if (required) invalid(control, label + " is required.");
                return undefined;
            }
            if (name === "product_code" && /^0x[\da-f]{1,4}$/i.test(str.trim())) return Number(str.trim());
            if (kind === "bool") return str === "true";
            if (kind === "enum" && schema.choices.every(Number.isInteger)) return numeric(control,true,label);
            if (kind === "int" || kind === "float") return numeric(control,kind === "int",label);
            if (kind === "hex") {
                const raw = str.replace(/\s+/g,"");
                if (!/^(?:[\da-f]{2})+$/i.test(raw)) invalid(control, label + " needs pairs of hexadecimal digits.");
                return raw;
            }
            if (kind === "list") {
                if (!required && !str.trim() && !seeded) return undefined;
                return simpleList(control, name, schema.item.type, label);
            }
            return str;
        };
        return {el, read, control};
    }

    // Only the selected representation contributes to the operation. Codes are
    // translated into ordinary video and chunk edits so validation stays shared.
    function videoByteFields(ctx, parts, current) {
        const mode = choices([["vic","VIC and Native"],["byte","Decimal byte (CRU)"]], "vic");
        const original = current.vic == null ? "" : current.vic + (current.native ? 128 : 0);
        const raw = generator("tv_byte", {type:"int",required:true}, ctx, original);
        const notice = hint("Choose a defined VIC before normal export or device use.");
        const select = parts.vic.control;
        const nativeByte = value => value >= 129 && value <= 192;
        mode.dataset.field = "tv_input";
        parts.vic.el.before(labelled("TV resolution input", mode), raw.el);
        parts.native.el.after(notice);
        const update = () => {
            const byByte = mode.value === "byte";
            raw.el.hidden = !byByte;
            parts.vic.el.hidden = byByte;
            const vic = byByte ? (raw.control.value.trim() ? Number(raw.control.value) : null) :
                select.value === "" ? current.vic : Number(select.value);
            parts.native.el.hidden = byByte || (vic != null && !canBeNative(vic));
            if (!byByte && parts.native.el.hidden) parts.native.control.value = "";
            notice.hidden = !unassignedVics.includes(vic);
        };
        mode.addEventListener("change", update);
        raw.control.addEventListener("input", update);
        select.addEventListener("change", update);
        update();
        return () => {
            if (raw.el.hidden) return {};
            const value = raw.read();
            if (value < 0 || value > 255) invalid(raw.control, "Enter a TV byte from 0 to 255.");
            const native = nativeByte(value);
            return {vic:native ? value - 128 : value, native};
        };
    }

    function chunkCodeFields(ctx, parts, current) {
        const mode = choices([["kib","Size (KiB)"],["code","Chunk code (CRU)"]], "kib");
        const raw = generator("chunk_code", {type:"int"}, ctx, current.chunk_kb > 1 ? current.chunk_kb - 1 : "");
        raw.el.append(node("small", {}, "Code 1 means 2 KiB. Blank writes zero for a populated DSC group " +
            "(1 KiB with DSC on). CRU packing removes empty trailing groups."));
        mode.dataset.field = "chunk_input";
        parts.chunk_kb.el.before(labelled("DSC chunk input", mode), raw.el);
        const update = () => {
            raw.el.hidden = mode.value !== "code";
            parts.chunk_kb.el.hidden = !raw.el.hidden;
        };
        mode.addEventListener("change", update);
        update();
        return () => {
            if (raw.el.hidden) return {};
            const value = raw.read();
            if (value == null) return {chunk_kb:0,cru_packing:true};
            if (value < 1 || value > 63) invalid(raw.control, "Enter a DSC chunk code from 1 to 63 or leave it blank.");
            return {chunk_kb:value + 1,cru_packing:true};
        };
    }

    function hdmiVicRows(catalog, field, repeats) {
        // The existing decimal field owns the list and the reviewed operation.
        const input = field.control;
        input.placeholder = "1, 2, 3";
        const group = node("fieldset", {class:"ew-list"});
        field.el.before(group);
        const picker = choices(Object.entries(catalog.hdmi_vics).map(([code, vic]) => {
            const mode = catalog.cta_modes[vic];
            const size = mode.width + " × " + mode.height + (mode.interlaced ? "i " : "p ");
            return [code, "HDMI " + code + " · " + size + mode.refresh_hz + " Hz · CTA " + vic];
        }));
        const other = node("optgroup", {label:"Other codes · offline draft only"});
        for (let code = 0; code <= 255; code++) {
            if (!Object.hasOwn(catalog.hdmi_vics, code)) other.append(option(code, code + " · Offline draft only"));
        }
        picker.append(other);

        function update(values, focus) {
            input.value = values.join(", ");
            input.dispatchEvent(new Event("input", {bubbles:true}));
            group.querySelectorAll("select")[focus]?.focus();
        }
        function render() {
            const tokens = input.value.trim() ? input.value.split(",").map(s => s.trim()) : [];
            if (tokens.length > 7 || tokens.some(s => !/^\d+$/.test(s) || Number(s) > 255)) {
                group.replaceChildren(hint("Finish the list below using up to seven codes from 0 to 255."));
                return;
            }
            const values = tokens.map(Number);
            group.replaceChildren(node("legend", {}, "HDMI resolutions · " + values.length + " of 7"));
            function menu(index) {
                const add = index === values.length;
                const select = picker.cloneNode(true);
                if (add) select.prepend(option("", "+ Add HDMI resolution…"));
                select.setAttribute("aria-label", add ? "Add HDMI resolution" : "HDMI resolution " + (index + 1));
                select.value = add ? "" : String(values[index]);
                for (const code of values) {
                    if (repeats.value !== "true" && code !== values[index])
                        select.querySelector('option[value="' + code + '"]').disabled = true;
                }
                select.addEventListener("change", () => {
                    if (select.value === "") return;
                    values[index] = Number(select.value);
                    update(values, index);
                });
                return select;
            }
            values.forEach((code, i) => {
                const move = to => {
                    values[i] = values[to];
                    values[to] = code;
                    update(values, to);
                };
                const up = button("↑", () => move(i - 1), "ew-button ew-arrow");
                const down = button("↓", () => move(i + 1), "ew-button ew-arrow");
                const remove = button("Remove", () => {
                    values.splice(i, 1);
                    update(values, i);
                });
                up.disabled = i === 0;
                down.disabled = i === values.length - 1;
                const label = "HDMI resolution " + (i + 1);
                up.setAttribute("aria-label", "Move " + label + " up");
                down.setAttribute("aria-label", "Move " + label + " down");
                remove.setAttribute("aria-label", "Remove " + label);
                const actions = node("div", {class:"ew-inline"}, up, down, remove);
                group.append(node("div", {class:"ew-row"}, menu(i), actions));
            });
            const add = menu(values.length);
            add.disabled = values.length === 7;
            group.append(add);
        }
        input.addEventListener("input", render);
        repeats.addEventListener("change", render);
        render();
    }

    function timingCodes(ctx, parts) {
        const {catalog, fixed} = ctx;
        const codes = parts.codes.control;
        const picker = choices([], "");
        const field = labelled("Append DMT resolution", picker);
        const getFamily = () => parts.family?.control.value || fixed.family || "dmt";
        const refresh = () => {
            const dmt = getFamily() === "dmt";
            const bitmap = parts.bitmap?.control.value === "true" || fixed.bitmap;
            const wide = parts.wide;
            field.hidden = !dmt;
            if (wide) wide.el.hidden = !dmt || Boolean(bitmap);
            if (!dmt) return;
            const usePair = wide && !wide.el.hidden &&
                (wide.control.value ? wide.control.value === "true" : ctx.current?.wide);
            const used = new Set(codes.value.split(",").map(value => Number(value.trim())));
            picker.replaceChildren(option("", "Choose a resolution…"));
            for (const [id,t] of Object.entries(catalog.dmt_modes)) {
                const pair = catalog.dmt_standard_codes[id];
                if ((usePair && !pair) || (bitmap && Number(id)>80)) continue;
                const label = [id,t.width+" × "+t.height+(t.interlaced?"i":"p"),t.refresh_hz+" Hz",
                    t.reduced_blanking?"RB":"",usePair?pair.toUpperCase().match(/../g).join(" "):""];
                const item = option(id, label.filter(Boolean).join(" · "));
                item.disabled = used.has(Number(id));
                picker.append(item);
            }
        };
        picker.addEventListener("change", () => {
            if (!picker.value) return;
            codes.value = [codes.value.trim(),picker.value].filter(Boolean).join(", ");
            codes.dispatchEvent(new Event("input", {bubbles:true}));
        });
        parts.codes.el.before(field);
        codes.addEventListener("input",refresh);
        for (const part of [parts.family,parts.wide,parts.bitmap]) part?.control.addEventListener("change",refresh);
        refresh();
    }

    function speakerPresets(ctx, parts) {
        const controls = node("div", {class:"ew-inline ew-wide"});
        const change = positions => {
            for (const [name, part] of Object.entries(parts)) {
                if (name === "record_index" || (positions && name === "clear_reserved_bits")) continue;
                part.control.value = positions ? String(positions.includes(name)) : "";
            }
            controls.dispatchEvent(new Event("change", {bubbles:true}));
        };
        for (const [key, positions] of Object.entries(ctx.catalog.speaker_layouts)) {
            const text = key === "stereo" ? "Stereo" : key.replace("legacy-", "Legacy ");
            controls.append(button(text, () => change(positions)));
        }
        controls.append(button("Reset speaker choices", () => change(null)));
        parts.fl_fr.el.before(controls);
    }

    function audioName(catalog, code, extension) {
        return code === 15 ? catalog.audio_extensions[extension] : catalog.formats[code];
    }

    function otherAudioForm(ctx) {
        const {payload, offset, assigned} = ctx.otherAudio;
        const mode = choices([["bytes","Three decimal bytes"],["other","Other (0)"],["extension","Extension"]],
            assigned ? "extension" : "bytes");
        mode.dataset.field = "other_audio_input";
        const el = node("div", {class:"ew-fields", oninput:clearGroupError},
            hint("New or changed unsupported formats are for offline drafts only. Use the named controls for codec settings."),
            labelled("Audio input", mode));
        const parts = [0,1,2].map(i => {
            const start = offset + i * 2;
            const initial = start < payload.length ? parseInt(payload.slice(start,start+2),16) : undefined;
            const part = generator("byte_"+(i+1), {type:"int",required:true}, ctx, initial);
            el.append(part.el);
            return part;
        });
        // CRU AudioFormatClass uses the high bits of bytes 1 and 2 to carry
        // channel bits 3 and 4 for both Other (0) and Extension descriptors.
        const [first, second, third] = offset === payload.length ? [7, 127, 0] : parts.map(part => part.read());
        const extended = ((first >> 3) & 15) === 15;
        const number = (name, value) => generator(name, {type:"int",required:true}, ctx, value);
        const channels = number("other_channels", 1 + ((first & 7) | ((first & 128) >> 4) | ((second & 128) >> 3)));
        const extension = number("other_extension", extended ? third >> 3 : 0);
        const flags = number("other_flags", extended ? 0 : third);
        const extFlags = number("extension_flags", extended ? third & 7 : 0);
        const rates = ctx.catalog.sample_rates.map((rate, bit) => [1 << bit, rate + " kHz"]);
        const selected = rates.filter(([bit]) => bit & second).map(([bit]) => bit);
        const samples = checkGroup("Sample rates", rates, selected);
        const allow = generator("allow_assigned", {type:"bool"}, ctx);
        const warning = node("small");
        allow.el.append(warning);
        el.append(extension.el, allow.el, channels.el, samples.el, flags.el, extFlags.el);
        const update = () => {
            for (const part of parts) part.el.hidden = mode.value !== "bytes";
            channels.el.hidden = samples.el.hidden = mode.value === "bytes";
            extension.el.hidden = extFlags.el.hidden = mode.value !== "extension";
            flags.el.hidden = mode.value !== "other";
            const name = audioName(ctx.catalog, 15, Number(extension.control.value));
            allow.control.value = "";
            allow.el.hidden = mode.value !== "extension" || !name;
            warning.textContent = name ? name + " uses codec-specific fields. CRU's channel and flag bits can have " +
                "different meanings here. Check the decoded bytes and correct any errors before use." : "";
        };
        mode.addEventListener("change", update);
        extension.control.addEventListener("input", update);
        update();
        const bounded = (part, low, high) => {
            const value = part.read();
            if (value < low || value > high) invalid(part.control, "Enter a decimal value from "+low+" to "+high+".");
            return value;
        };
        const encode = () => {
            if (mode.value === "bytes") return parts.map(part => bounded(part, 0, 255));
            const ext = mode.value === "extension";
            const count = bounded(channels, 1, 32) - 1;
            const mask = samples.read().reduce((value, bit) => value | bit, 0);
            return [
                (ext ? 120 : 0) | (count & 7) | ((count & 8) << 4),
                mask | ((count & 16) << 3),
                ext ? (bounded(extension, 0, 31) << 3) | bounded(extFlags, 0, 7) : bounded(flags, 0, 255),
            ];
        };
        return {el, read:() => {
            const bytes = encode();
            const code = (bytes[0] >> 3) & 15;
            const name = audioName(ctx.catalog, code, bytes[2] >> 3);
            const target = mode.value === "extension" ? extension : parts[code === 15 ? 2 : 0];
            if (name && (mode.value !== "extension" || allow.el.hidden || !allow.read())) {
                invalid(target.control, "Use the audio format controls for "+name+"." +
                    (mode.value === "extension" ? " For raw fields, select CRU encoding explicitly." : ""));
            }
            const sad = bytes.map(value => value.toString(16).padStart(2,"0")).join("");
            const data = payload.slice(0,offset) + sad + payload.slice(offset+6);
            if (data.length > 62) throw new Error("This audio list is full.");
            return {...ctx.fixed, wire:(0x20 + data.length / 2).toString(16) + data};
        }};
    }

    // CRU 1.5.3 AudioFormatClass.cpp, Formats and constructor. DRA has no named preset.
    const cruExtensionRates = {4:31, 5:31, 6:31, 8:31, 10:31, 11:127, 12:86, 13:127, 14:127, 15:31};
    // Keep CRU's control order even when the catalog arrives with alphabetized keys.
    const cruAudioFeatures = {
        frame_length_960:true, frame_length_1024:true, system_h:false, explicit_mps:false,
        low_complexity:true, baseline:true,
    };
    function fillAudioDefaults(catalog, parts, options, mask) {
        const fill = (part, value) => {
            if (part.el.hidden || part.control.disabled) return;
            part.control.value = String(value);
            part.control.dispatchEvent(new Event("input", {bubbles:true}));
        };
        fill(parts.sample_rates_khz, catalog.sample_rates.filter((_, bit) => mask & (1 << bit)).join(", "));
        fill(parts.channels, 8);
        fill(parts.bit_depths, "16, 20, 24");
        fill(parts.max_bitrate_kbps, 640);
        fill(parts.profile, 0);
        fill(parts.level, 0);
        fill(parts.format_flags, 0);
        for (const [key, part] of options) {
            if (Object.hasOwn(cruAudioFeatures, key)) fill(part, cruAudioFeatures[key]);
        }
    }

    function audioControls(ctx, parts, el) {
        const current = ctx.current || {};
        const flags = node("fieldset", {class:"ew-fields"});
        let options, lastCode, lastExt;
        const rawFlags = parts.format_flags.control;
        const format = parts.format_code, extension = parts.format_code_extension;
        const featureOrder = Object.keys(cruAudioFeatures);
        el.append(format.el, extension.el);
        let defaults, note, rateMask;
        if (ctx.operation === "add_audio_format") {
            defaults = button("Use CRU defaults", () => fillAudioDefaults(ctx.catalog, parts, options, rateMask));
            note = node("small");
            el.append(node("div", {class:"ew-inline ew-wide"}, defaults, note));
        }
        const layout = parts.speaker_layout;
        const hasSpeakers = ctx.doc.extensions.some(ext => ext.records.some(row =>
            (ext.tag === 2 && row.tag === 4) || row.children.some(item => item.tag === 4)));
        layout.control.options[0].text = "Do not add a layout";
        layout.el.append(node("small", {}, "Adds four bytes. Legacy layouts match CRU. The 5.1 and 7.1 layouts use " +
            "CTA-861.7. Check the speaker positions on the receiver."));
        el.append(parts.channels.el, layout.el, parts.level.el, parts.sample_rates_khz.el, parts.bit_depths.el,
            parts.max_bitrate_kbps.el, parts.format_flags.el, parts.profile.el, flags);
        if (parts.position) el.append(parts.position.el);
        const update = () => {
            const code = Number(format.control.value || current.format_code);
            const ext = code === 15 ? Number(extension.control.value || current.format_code_extension) : null;
            const channels = Number(parts.channels.control.value || current.channels);
            const preset = channels === 6 ? "5.1" : channels === 8 ? "7.1" : null;
            layout.el.hidden = hasSpeakers || !preset || (code !== 1 && ext !== 13);
            for (const item of layout.control.options) {
                item.disabled = !!item.value && item.value !== preset && item.value !== "legacy-" + preset;
                item.hidden = item.disabled;
            }
            if (layout.el.hidden || layout.control.selectedOptions[0]?.disabled) layout.control.value = "";
            if (code === lastCode && ext === lastExt) return;
            if (defaults) {
                rateMask = code === 15 ? cruExtensionRates[ext] : code >= 1 && code <= 14 ? 127 : 0;
                defaults.disabled = !rateMask;
                note.textContent = ext === 7 ? "CRU has no DRA preset." :
                    !rateMask ? "Choose an audio format first." :
                    code === 1 || ext === 13 ? "Eight-channel LPCM requires a speaker allocation." :
                    "Check that your display or receiver supports these settings.";
            }
            // The same numeric bits can mean unrelated features in another codec.
            if (lastCode !== undefined) rawFlags.value = "";
            lastCode = code;
            lastExt = ext;
            rawFlags.placeholder = code === current.format_code && ext === current.format_code_extension &&
                current.format_flags != null ? "Current " + current.format_flags : "Default 0";
            const keys = Object.keys(ctx.catalog.audio_codec_flags[ext] || {});
            keys.sort((a, b) => featureOrder.indexOf(a) - featureOrder.indexOf(b));
            extension.el.hidden = code !== 15;
            parts.channels.el.hidden = [11,12,14].includes(ext);
            parts.level.el.hidden = ext !== 11;
            parts.profile.el.hidden = code !== 14;
            parts.max_bitrate_kbps.el.hidden = !(code >= 2 && code <= 8);
            parts.bit_depths.el.hidden = code !== 1 && ext !== 13;
            parts.format_flags.el.hidden = !(code >= 9 && code <= 13 || [7,12,14].includes(ext));
            flags.hidden = !keys.length;
            flags.replaceChildren(node("legend", {}, "Audio features"));
            options = keys.map(key => {
                const part = generator(key, {type:"bool"}, ctx);
                if (ext === current.format_code_extension) {
                    part.control.options[0].text = current.codec_flags[key] ? "Current Yes" : "Current No";
                }
                flags.append(part.el);
                return [key,part];
            });
        };
        format.control.addEventListener("change", update);
        extension.control.addEventListener("change", update);
        parts.channels.control.addEventListener("input", update);
        update();
        parts.codec_flags = {el:flags, read:() => {
            const values = options.map(([key,part]) => [key,part.read()]).filter(([,value]) => value !== undefined);
            return values.length ? Object.fromEntries(values) : undefined;
        }};
    }

    function brightnessForm(ctx) {
        const {operation, catalog, fixed = {}, initial = {}, current = {}} = ctx;
        const el = node("div", {class:"ew-fields"},
            hint("The minimum and suggested maximum apply to the full screen. Use positive values that fit exactly " +
                "in a 16-bit float, such as 0.125 or 300 cd/m²."),
            hint(fixed.create ? "Leave a limit blank to mark it as unspecified." :
                "Leave a field blank to keep its value. Select “Set to unspecified” to clear just that limit."));
        const names = ["min_sdr_luminance","max_suggested_sdr_luminance","max_boost_sdr_luminance"];
        const limits = names.map(name => {
            const part = generator(name, catalog.operations[operation].params[name], ctx, initial[name]);
            part.control.placeholder = current[name] == null ? "Unspecified" : "Current " + current[name];
            el.append(part.el);
            if (fixed.create) return {name,part};
            const clear = node("input", {type:"checkbox", "aria-label":"Set to unspecified · " + labelOf(name)});
            clear.dataset.field = "clear_" + name;
            clear.checked = initial[clear.dataset.field] === true;
            part.control.disabled = clear.checked;
            clear.addEventListener("change", () => { part.control.disabled = clear.checked; });
            el.append(node("label", {class:"ew-toggle"}, clear, "Set to unspecified"));
            return {name,part,clear};
        });
        return {el, read:() => {
            const params = {...fixed};
            for (const {name,part,clear} of limits) {
                if (clear?.checked) params["clear_" + name] = true;
                else if (part.control.value.trim()) params[name] = part.read();
            }
            return params;
        }};
    }

    function ctaListSpace(ext, collection, kind) {
        // CTA payloads stop at 31 bytes. A new list also needs its tag/length
        // byte and, for a 4:2:0-only list, the extended tag. Embedded records
        // draw from the free bytes of their containing DisplayID section.
        const rows = collection == null ? ext.records : ext.records[collection].children;
        const restricted = kind === "y420", audio = kind === "audio";
        const lists = rows.filter(r => restricted ? r.tag === 7 && r.payload.startsWith("0e") :
            r.tag === (audio ? 1 : 2));
        const free = ext.tag === 2 && ext.decoded?.revision !== 3 ? 0 : ext.free;
        const stride = audio ? 3 : 1;
        const newBytes = stride + (restricted ? 2 : 1);
        const create = free >= newBytes;
        const fits = row => free >= stride && row.payload.length / 2 + stride <= 31;
        // Automatic appends only to the last matching list or a new one.
        const automatic = create || (lists.length > 0 && fits(lists.at(-1)));
        return {fits, create, automatic, newBytes, available:create || lists.some(fits)};
    }

    function listDestination(ctx) {
        const {operation, fixed = {}, ext, collection} = ctx;
        const did = operation === "add_displayid_timing" ||
            (operation === "program_timing" && fixed.target === "displayid");
        const audio = operation === "add_audio_format";
        if (did && fixed.create && ext?.decoded?.version_major === 1) {
            const control = choices([["new","Revision 0"],["cru-type-i","Revision 1 (CRU 1.5.3)"]], "new");
            control.dataset.field = "list_target";
            return {el:labelled("Type I list revision", control), control,
                read:() => control.value === "cru-type-i" ? {cru_type_i:true} : {}};
        }
        if (!ext || fixed.y420_only || (!did && !audio && operation !== "add_video_mode") ||
            ["create","record_index","index","position","replace_index"].some(key => Object.hasOwn(fixed,key))) {
            return null;
        }
        const records = collection == null ? ext.records : ext.records[collection].children;
        const type7 = did && ext.decoded.version_major === 2;
        const tag = did ? (type7 ? 34 : 3) : (audio ? 1 : 2);
        const stride = did ? 20 : (audio ? 3 : 1);
        const space = did ? null : ctaListSpace(ext, collection, audio ? "audio" : "video");
        const control = choices([["","Automatic"],["new","New list"]], "");
        control.dataset.field = "list_target";
        if (did && !type7) control.append(option("cru-type-i", "New list (CRU Type I revision 1)"));
        for (const r of records) {
            if (r.tag !== tag || did && !(type7 ? [0,1,2,9,10] : [0,1]).includes(r.revision)) continue;
            const count = r.payload.length / (2 * stride);
            if (!Number.isInteger(count)) continue;
            const full = space && !space.fits(r);
            const name = "Record " + (r.index + 1) + " · " + count + (count === 1 ? " entry" : " entries");
            const item = option(r.index, name + (full ? " · full" : ""));
            item.disabled = full;
            control.append(item);
        }
        if (space) {
            control.options[1].disabled = !space.create;
            if (!space.automatic) {
                control.options[0].disabled = true;
                control.options[0].text = "Choose a list with space";
                control.selectedIndex = 0;
            }
        }
        return {el:labelled("Destination list", control), control, read:() => {
            if (control.selectedIndex < 0 || control.selectedOptions[0].disabled) {
                invalid(control,"Select a destination list.");
            }
            if (control.value === "new") return {create:true};
            if (control.value === "cru-type-i") return {create:true,cru_type_i:true};
            return control.value ? {record_index:Number(control.value)} : {};
        }};
    }

    function cruTileForm(ctx) {
        const base = ctx.doc.base;
        const modern = ctx.ext.decoded.version_major === 2;
        const first = base.detailed_timings[0] || shell.workspace.originalDocument()?.base.detailed_timings[0];
        const creating = ctx.fixed.create;
        // CRU uses the three PNP characters as bytes even in the 2.x vendor field.
        const pnp = base.manufacturer_id;
        const letters = /^[A-Z]{3}$/.test(pnp);
        const maker = !modern && letters ? pnp : Array.from(pnp,c=>c.charCodeAt(0).toString(16)).join("").toUpperCase();
        const t = creating ? {
            columns:1, rows:1, column:0, row:0, tile_width:first?.h_active ?? 1024,
            tile_height:first?.v_active ?? 768, manufacturer:maker,
            product_code:base.model_code, serial_number:base.serial_number,
            single_enclosure:true, single_tile_behavior:1, partial_tile_behavior:1,
            pixel_multiplier:0, top_bezel:0, bottom_bezel:0, left_bezel:0, right_bezel:0,
        } : ctx.current;
        const el = node("div",{class:"ew-fields"});
        const parts = {};
        const field = (name, label, input, read) => {
            el.append(labelled(label,input));
            input.dataset.field = name;
            parts[name] = () => read(input);
        };
        const integer = (name,label,value,low,high) => {
            const input = node("input",{type:"text",inputMode:"numeric",value:value ?? ""});
            field(name,label,input,control=>{
                if (name === "serial_number" && !control.value.trim()) return 0;
                const n = numeric(control,true,label);
                if (n < low || n > high) invalid(control,label+" must be "+low+"–"+high+".");
                return n;
            });
        };
        el.append(hint("A blank serial writes zero." + (modern ?
            " Enter a positive serial for checked export." : " DisplayID 1.x allows zero.")));
        if (creating && !first)
            el.append(hint("No detailed timing in the base EDID. Check CRU’s default size of 1024 × 768 before saving."));
        if (creating && !letters)
            el.append(hint("Invalid base manufacturer ID. The vendor field shows its three decoded bytes in hex."));
        field("manufacturer",modern ? "Vendor ID (6 hex digits)" : "Vendor ID (3 letters or 6 hex digits)",
            node("input",{type:"text",value:t.manufacturer.replaceAll("-","")}), input=>{
                const id = input.value.trim().toUpperCase();
                if (!/^[0-9A-F]{6}$/.test(id) && (modern || !/^[A-Z]{3}$/.test(id))) {
                    invalid(input,modern ? "Use six hexadecimal digits." : "Use three letters or six hexadecimal digits.");
                }
                return id;
            });
        const product = t.product_code.toString(16).toUpperCase().padStart(4,"0");
        field("product_code","Product ID (4 hex digits)",node("input",{type:"text",value:product}),input=>{
            if (!/^[0-9a-f]{4}$/i.test(input.value.trim())) invalid(input,"Use four hexadecimal digits.");
            return parseInt(input.value.trim(),16);
        });
        integer("serial_number","ID serial number",t.serial_number || "",1,4294967295);
        field("single_enclosure","Physical enclosures",
            choices([[true,"Single"],[false,"Multiple"]],t.single_enclosure),input=>input.value==="true");
        const atPosition = [[1,"Display at tile location"],[0,"Other"]];
        const single = t.single_tile_behavior, multiple = t.partial_tile_behavior;
        field("single_tile_behavior","Single-tile behavior",
            choices([atPosition[0],[2,"Scale to fit display"],[3,"Clone to other tiles"],atPosition[1]],single>3?0:single),
            input=>Number(input.value));
        field("partial_tile_behavior","Multiple-tile behavior",choices(atPosition,multiple>1?0:multiple),
            input=>Number(input.value));
        if (single>3 || multiple>1) el.append(hint("CRU resets unknown behavior codes to Other on save."));
        el.append(hint("Columns and rows start at 1. The upper-left tile is column 1, row 1."));
        integer("columns","Columns",t.columns,1,64);
        integer("rows","Rows",t.rows,1,64);
        integer("column","Tile column",t.column+1,1,64);
        integer("row","Tile row",t.row+1,1,64);
        integer("tile_width","Tile width (pixels)",t.tile_width,1,65536);
        integer("tile_height","Tile height (pixels)",t.tile_height,1,65536);
        el.append(hint("Bezel width in pixels equals the value times the multiplier divided by 10."+
            (modern ? " A single enclosure requires a pixel multiplier for checked export." :
                " Multiple enclosures require a pixel multiplier for checked export.")));
        integer("pixel_multiplier","Pixel multiplier",t.pixel_multiplier,0,255);
        for (const edge of ["top","bottom","left","right"]) {
            const key = edge+"_bezel";
            integer(key,labelOf(key),t[key],0,255);
        }
        return {el,read:()=>{
            const values = {...ctx.fixed,cru_layout:true};
            for (const [key,read] of Object.entries(parts)) values[key] = read();
            return values;
        }};
    }

    function tileForm(ctx) {
        const selected = ctx.fixed.reviewed_tile;
        const reserved = ctx.ext.records.some(r=>(!selected || r.index===ctx.fixed.record_index) &&
            (r.tag===0x28 || r.tag===0x12) && (parseInt(r.payload.slice(0,2),16)&0x20));
        // Native edits preserve legacy capability bits. DisplayID 2.x requires bit 5 clear.
        const repair = !ctx.fixed.create && (selected || !ctx.ext.decoded.tiled_topology ||
            (reserved && ctx.ext.decoded.version_major===2));
        const mode = choices([["native","DisplayID fields"],["cru","CRU 1.5.3 fields"]],repair?"cru":"native");
        mode.dataset.field = "tile_layout";
        mode.disabled = Boolean(selected);
        const el = node("div",{},labelled("Tile editor",mode));
        const confirm = ctx.confirmTileLoss && node("input",{type:"checkbox",id:"confirm-tile-loss"});
        const forms = {};
        const show = () => {
            const form = forms[mode.value] ??= mode.value === "cru" ?
                cruTileForm(ctx) : genericForm({...ctx,omit:[...(ctx.omit || []),"cru_layout"]});
            el.replaceChildren(el.firstElementChild);
            if (selected) el.append(hint(ctx.reviewNote));
            if (confirm) el.append(node("label",{class:"ew-inline"},confirm,"Replace the tile header and discard any trailing bytes"));
            if (reserved && mode.value==="cru") el.append(hint("Saving clears reserved tile capability bit 5."));
            el.append(form.el);
        };
        mode.addEventListener("change",show);
        show();
        return {el,read:()=>{
            if (confirm && !confirm.checked) invalid(confirm,"Confirm the tile bytes that will be replaced or discarded.");
            return forms[mode.value].read();
        }};
    }

    function deviceIdForm(base) {
        const id = node("input", {type:"text", autocomplete:"off", spellcheck:false,
            value:base.manufacturer_id+base.model_code.toString(16).toUpperCase().padStart(4,"0")});
        id.dataset.field = "cru_device_id";
        const allow = node("input",{type:"checkbox"});
        allow.dataset.field = "allow_nonletters";
        const confirm = node("label",{class:"ew-inline ew-wide"},allow,
            "Allow reserved manufacturer codes for this offline draft");
        const el = node("div",{class:"ew-fields"},labelled("Device ID",id),
            hint("Enter three manufacturer letters and four hexadecimal digits, such as DEL40A8. " +
                "The numeric serial stays unchanged."),confirm);
        const value = () => id.value.trim().replace(/[a-z]/g,c=>c.toUpperCase());
        const update = () => {
            allow.checked = false;
            confirm.hidden = !/^[@-_]{3}[0-9A-F]{4}$/.test(value()) || /^[A-Z]{3}/.test(value());
        };
        id.addEventListener("input",update);
        update();
        return {el, read:() => {
            const manufacturer_id = value();
            if (!/^[@-_]{3}[0-9A-F]{4}$/.test(manufacturer_id))
                invalid(id,"Enter three PNP characters followed by four hexadecimal digits.");
            const params = {manufacturer_id, cru_device_id:true};
            if (!/^[A-Z]{3}/.test(manufacturer_id)) {
                if (!allow.checked) invalid(allow,"Confirm reserved manufacturer codes for an offline draft.");
                params.allow_nonletters = true;
            }
            return params;
        }, reviewNote:params => "Device ID " + params.manufacturer_id + ". " +
            (params.allow_nonletters ? "Reserved manufacturer codes require an offline draft." :
                "A changed device ID prevents applying this file to the original display.")};
    }

    function genericForm(ctx) {
        if (ctx.cruDevice) return deviceIdForm(ctx.doc.base);
        if (ctx.otherAudio) return otherAudioForm(ctx);
        if (ctx.operation === "set_displayid_brightness") return brightnessForm(ctx);
        const {operation, doc, catalog, fixed = {}, initial = {}, current = {}} = ctx;
        const spec = catalog.operations[operation];
        const el = node("div", {class:"ew-fields"});
        const parts = {};
        if (explain[operation]) el.append(hint(explain[operation]));
        const destination = listDestination(ctx);
        if (destination) el.append(destination.el);
        const tile = operation === "set_displayid_tiled_topology";
        if (tile) {
            el.append(hint(ctx.ext?.decoded?.version_major === 2 ?
                "Use a manufacturer OUI such as 01-23-45. The serial number must be positive. " +
                "A single enclosure requires a pixel multiplier of 1–255, even with zero bezels." :
                "Enter three uppercase letters for the manufacturer. DisplayID 1.x allows a serial number of zero. " +
                "Multiple enclosures require a pixel multiplier of 1–255, even with zero bezels."));
            el.append(hint("Bezel width in pixels equals the value times the multiplier divided by 10."));
        }
        const replace = operation === "replace_extensions";
        const extensions = operation === "copy_extensions" || replace;
        if (operation === "copy_resolutions" || operation === "resolve_defaults" || extensions) {
            const accept = operation === "copy_resolutions" ? document.getElementById("file-input").accept :
                extensions ? ".inf,.dat" : ".bin,.dat,.txt,.csv,.inf,.hex,.edid,.exe";
            const file = node("input", {type:"file", accept});
            if (operation === "resolve_defaults" || extensions) {
                const field = labelled(extensions ? "Extension-only INF or DAT file" : "CRU override file", file);
                field.classList.add("ew-wide");
                el.append(hint(replace ?
                    "Replace every extension override. Use an indexed INF or DAT without a base block. " +
                    (ctx.modelProfile ? "Supply every block. A profile cannot fill gaps. " : "Gaps use the original display. ") +
                    "The last supplied block or HDMI count sets the length. " +
                    "This can remove trailing blocks and earlier extension edits. The working base stays in place." :
                    extensions ? "Choose a file with complete extension blocks and no base block. Each block must match the "
                    + "position, type and revision in the original. Check compatibility before using these settings." :
                    "Use a CRU override from this display. Missing or blank extension blocks come from "
                    + "the same positions in the loaded original. The override supplies the base and all other blocks."),field);
                return {el,read:()=>{
                    if (!file.files.length) invalid(file,extensions ? "Select an INF or DAT file." : "Select a CRU override file.");
                    return file.files[0];
                }};
            }
            const match = choices([[false,"Keep both when present"],[true,"Match fields in source file"]],false);
            match.dataset.field = "match_descriptors";
            const mask = node("input",{type:"checkbox",id:"copy-cru-mask"});
            const defaults = ctx.modelProfile ? null : node("input",{type:"checkbox",id:"copy-resolve-defaults"});
            let previous = match.value, restored = [], profileNote;
            mask.addEventListener("change", () => {
                if (mask.checked) previous = match.value;
                match.value = mask.checked ? "true" : previous;
                match.disabled = mask.checked;
            });
            el.append(labelled(labelOf("source"),file), labelled("Name and serial text",match),
                hint("Text always comes from this display. Matching omits a field if the source leaves it out."),
                node("label",{class:"ew-inline"},mask,"Match CRU 1.5.3"),
                hint("Match source fields, pack range, name and serial after timings, and keep CRU’s 11 established modes. This clears manufacturer timing bits."));
            if (defaults) el.append(
                node("label",{class:"ew-inline"},defaults,"Resolve original extensions first"),
                hint("For a partial override, open the matching original before copying. " +
                    "Use Open file to load a complete EDID with its own identity."));
            else el.append(hint("Open an independent original EDID to resolve default blocks."));
            return {el, get restored(){return restored;}, get profileNote(){return profileNote;}, read:async () => {
                if (!file.files.length) invalid(file,"Select an EDID file to import.");
                const params = {match_descriptors:match.value === "true"};
                if (mask.checked) params.cru_mask = true;
                restored = [];
                profileNote = null;
                if (defaults?.checked) {
                    const review = await shell.workspace.prepareDefaults(file.files[0]);
                    restored = review.data.restored_blocks;
                    return {source:review.data.edid_hex,restored_blocks:restored,...params};
                }
                const result = await shell.workspace.readDocumentFile(file.files[0]);
                profileNote = result.profileNote;
                return {source:result.edid_hex,...params};
            }};
        }
        let optional = false;
        for (const [name, specField] of Object.entries(spec.params)) {
            const tileRequired = tile && fixed.create && ["columns","rows","column","row","tile_width","tile_height",
                "manufacturer","product_code","serial_number"].includes(name);
            const field = tileRequired ? {...specField,required:true,nullable:false} :
                ctx.required?.includes(name) ? {...specField,required:true} : specField;
            if (Object.hasOwn(fixed,name) || name === "extension_index") continue;
            if (name === "allow_unassigned" && videoSlot(operation)) continue;
            if (name === "cru_packing" && operation === "set_dsc_max_chunk_bytes") continue;
            if (name === "y420_only" && operation.endsWith("_video_mode")) continue;
            if (name === "cru_type_i" || name === "allow_partial_base") continue;
            if (destination && (name === "create" || name === "record_index")) continue;
            if (name === "codec_flags" || name === "layout" && operation === "set_speaker_allocation") continue;
            if (operation === "set_colorimetry" && /^md[123]$/.test(name) && !current[name]) continue;
            if (operation === "set_colorimetry" && name === "allow_unassigned" &&
                current.md1 && current.md2 && current.md3) continue;
            if (name === "h_blanking" && spec.params.h_blank || name === "v_blanking" && spec.params.v_blank) continue;
            if (name === "manual" || name === "polarity" && operation === "add_resolution_preset") continue;
            if (operation === "set_manufacturer_id" && name !== "manufacturer_id") continue;
            if (operation === "set_established_timings" && name === "cru_mask") continue;
            if (ctx.omit?.includes(name)) continue;
            if (operation === "set_base_features" && !doc.base.features?.video_input?.is_digital &&
                ["digital_interface","digital_bit_depth","dfp_compatible"].includes(name)) continue;
            if (operation === "set_base_features" && doc.base.features?.video_input?.is_digital &&
                ["analog_level","blank_to_black_setup","separate_sync","composite_sync","sync_on_green","serration"].includes(name)) continue;
            if (name === "create" && ctx.hideCreate) continue;
            if (name === "record_index" && ctx.hideRecord) continue;
            if (["digital_interface","digital_bit_depth","preferred_timing_native","continuous_frequency","model_year"]
                .includes(name) && doc.base.edid_revision < 4 && operation === "set_base_features") continue;
            if (name === "dfp_compatible" && (doc.base.edid_version !== 1 || doc.base.edid_revision !== 3)) continue;
            if (name === "default_gtf" && doc.base.edid_revision >= 4) continue;
            if (name === "gamma_unspecified" && operation === "set_base_features" && doc.base.edid_revision < 3) continue;
            if (name === "clear_luminance" && ctx.ext?.decoded?.version_major === 1) continue;
            if (operation === "set_hdmi_latency" && name === "unknown") continue;
            if (!field.required) optional = true;
            const start = initial[name] ?? (field.required ? current[name] : undefined);
            const part = generator(name, field, ctx, start);
            if (name === "cru_packing") part.el.append(node("small", {}, legacyHdmi(operation) ?
                "Recover space from empty trailing HDMI fields. Latency pairs and unknown bytes stay intact." :
                "Complete the DSC group so CRU reads it. A missing chunk becomes 1 KiB with DSC on. " +
                "Empty trailing groups are removed."));
            if (operation === "set_hdmi_latency" && name.endsWith("_supported"))
                part.control.append(option("unknown", "Unknown latency"));
            const value = current[name] ?? field.default;
            if (!field.required && start == null && value != null && typeof value !== "object") {
                const label = current[name] == null ? "Default " : "Current ";
                const readable = typeof value === "boolean" ? (value ? "Yes" : "No") : String(value);
                const selected = Array.from(part.control?.options || []).find(o => o.value === String(value));
                const status = label + (selected?.text || readable);
                if (part.control?.tagName === "SELECT") part.control.options[0].text = status;
                else if (part.control) part.control.placeholder = status;
            }
            el.append(part.el);
            parts[name] = part;
        }
        if (operation === "set_hdmi_vics") {
            hdmiVicRows(catalog, parts.vics, parts.allow_repeats.control);
            parts.add_missing_tv.el.append(node("small", {}, "Append the matching TV codes in HDMI list order. " +
                "Existing TV modes stay in place. Check support on the display before use."));
        } else if (parts.allow_repeats) parts.allow_repeats.el.append(node("small", {},
            "New repeats within one list require an offline draft. A VIC cannot be in both an ordinary " +
            "and a 4:2:0-only list."));
        if (operation === "set_hdmi_tmds_clock" || operation === "set_max_tmds_character_rate") {
            const clock = parts.clock_mhz || parts.rate_mhz;
            const preset = parts.clock_mhz ? 340 : 600;
            const fill = value => {
                clock.control.value = String(value);
                clock.control.dispatchEvent(new Event("input", {bubbles:true}));
            };
            clock.el.after(node("div", {class:"ew-inline"},
                button("CRU default ("+preset+" MHz)", () => fill(preset)),
                button("Clear maximum", () => fill(0))));
        }
        if (operation === "set_dolby_vision") {
            const payload = parts.payload.control;
            const flags = [parts.global_dimming, parts.yuv422_12bit].map(({control}) => {
                const option = control.options[0];
                return {option, original:option.text};
            });
            const targets = [parts.target_min_pq, parts.target_max_pq].map(({el,control}) =>
                ({el, control, original:control.placeholder}));
            const update = () => {
                // A complete replacement determines the layout, even when the original was version 1.
                const hex = payload.value.replace(/\s+/g,"");
                const bytes = hex.length / 2;
                const version = parseInt(hex.slice(6,8),16) >> 5;
                const pq = hex ? /^46d000(?:[\da-f]{2})+$/i.test(hex) &&
                    (version === 0 && bytes === 20 || version === 2 && bytes >= 10 && bytes <= 30) :
                    current.version === 0 || current.version === 2;
                const source = hex ? "Use payload value" : "";
                for (const {option,original} of flags) option.text = source || original;
                for (const {el,control,original} of targets) {
                    control.placeholder = source || original;
                    el.hidden = control.disabled = !pq;
                    if (!pq) {
                        control.value = "";
                        control.removeAttribute("aria-invalid");
                    }
                }
            };
            payload.addEventListener("input", update);
            update();
        }
        const readCode = videoSlot(operation) ? videoByteFields(ctx, parts, current) :
            operation === "set_dsc_max_chunk_bytes" ? chunkCodeFields(ctx, parts, current) : null;
        const nativeX = operation === "set_displayid_formula" && fixed.timing_type === 10;
        if (nativeX || operation === "set_cta_type10") {
            const select = parts.method.control;
            const interval = parts.min_vblank_us;
            if (!current.method) select.options[0].text = "Default CVT-RB3";
            const update = () => {
                const method = select.value || current.method || "cvt-rb3";
                const rb2 = method === "cvt-rb2", rb3 = method === "cvt-rb3";
                parts.h_blank.el.hidden = parts.early_vsync.el.hidden = !rb3;
                (parts.alternate_rate || parts.video_optimized).el.hidden = !rb2;
                interval.el.hidden = !(rb3 || nativeX && rb2);
                const menu = interval.control;
                for (const item of menu.options) {
                    if (item.value) item.disabled = item.hidden = rb2 && !["300","460"].includes(item.value);
                }
                if (menu.selectedOptions[0]?.disabled) menu.value = "";
                menu.options[0].text = method === current.method && current.min_vblank_us != null ?
                    "Current " + current.min_vblank_us + " µs" : "Default 460 µs";
            };
            select.addEventListener("change", update);
            update();
        }
        if (["set_cta_type8","set_displayid_codes"].includes(operation)) timingCodes(ctx,parts);
        if (operation === "set_speaker_allocation") speakerPresets(ctx, parts);
        if (operation === "set_video_capability" && fixed.record_index == null) {
            parts.ce_overunderscan.el.before(button("Use CRU video capability defaults", () => {
                for (const name of ["ce_overunderscan","it_overunderscan","pt_overunderscan"])
                    parts[name].control.value = "0";
                parts.qs.control.value = parts.qy.control.value = "true";
                el.dispatchEvent(new Event("change", {bubbles:true}));
            }));
        }
        let clearHdr;
        if (operation === "set_hdr_static" && current.canClearLuminance) {
            clearHdr = node("input", {type:"checkbox"});
            parts.max_luminance_cd_m2.el.before(node("label", {class:"ew-toggle"},
                clearHdr, "Clear optional luminance fields"));
            clearHdr.addEventListener("change", () => {
                for (const name of ["max_luminance_cd_m2","max_frame_avg_luminance_cd_m2",
                    "min_luminance_cd_m2","luminance_codes"]) parts[name].el.hidden = clearHdr.checked;
            });
        }
        if (operation === "set_colorimetry" && parts.allow_unassigned) {
            const allow = parts.allow_unassigned;
            const absent = ["md1","md2","md3"].filter(name => !current[name]);
            if (fixed.record_index == null) {
                parts.xvycc601.el.before(button("Use CRU colorimetry defaults", () => {
                    allow.control.value = "";
                    allow.control.dispatchEvent(new Event("change"));
                    for (const [name, part] of Object.entries(parts)) {
                        if (name === "record_index" || name === "allow_unassigned") continue;
                        part.control.value = String(["xvycc601","xvycc709","md0"].includes(name));
                    }
                    el.dispatchEvent(new Event("change", {bubbles:true}));
                }));
            }
            allow.control.addEventListener("change", () => {
                const fields = [];
                for (const name of absent) {
                    parts[name]?.el.remove();
                    delete parts[name];
                    if (allow.control.value !== "true") continue;
                    parts[name] = generator(name, spec.params[name], ctx);
                    fields.push(parts[name].el);
                }
                allow.el.after(...fields);
            });
        }
        if (operation === "set_hdmi_audio") {
            const update = () => {
                parts.non_mixed.el.hidden = Number(parts.max_streams.control.value) < 2;
                const empty = !parts.descriptors.el.querySelector(".ew-data-row");
                parts.speaker_mask.el.hidden = parts.layout.el.hidden = empty;
            };
            el.addEventListener("change", update);
            update();
        }
        if (operation === "add_audio_format" || operation === "set_audio_format") audioControls(ctx, parts, el);
        const slot = parts.position || parts.index;
        if (destination && slot) {
            slot.el.append(node("small", {}, "Leave blank to append. Positions start at zero " +
                "in the chosen list or across lists for Automatic."));
            destination.control.addEventListener("change", () => {
                slot.control.value = "";
                slot.el.hidden = ["new","cru-type-i"].includes(destination.control.value);
            });
        }
        if (operation === "set_localized_strings") el.append(hint("Clear a field to remove its text."));
        else if (operation === "add_localized_table") el.append(hint(
            "Use a language code such as ENG or FRA. Leave language and country blank for a neutral entry."));
        else if (optional) el.append(hint("Only filled fields are sent. An asterisk marks a required value."));
        return {el, read:() => {
            const params = {...fixed, ...destination?.read(), ...readCode?.()};
            for (const [name,part] of Object.entries(parts)) {
                if (part.el.hidden) {
                    if (name === "channels" && operation === "add_audio_format") params.channels = null;
                    continue;
                }
                if (operation === "set_hdmi_latency" && name.endsWith("_supported") && part.control.value === "unknown") {
                    (params.unknown ??= []).push(name.replace(/_supported$/, ""));
                    continue;
                }
                const value = part.read();
                if (value !== undefined) params[name] = value;
            }
            if (operation === "set_standard_timings" && !params.timings?.length) delete params.allow_partial_base;
            if (clearHdr?.checked) params.luminance_codes = [];
            return videoSlot(operation) ? videoParams(params) : params;
        }};
    }

    function cruPolarity(timing) {
        // DetailedResolutionClass::Read takes DTD byte 17 bits 1 and 2 as polarity
        // even for analog or composite sync. Write always emits digital separate sync.
        if (timing?.sync_type == null || timing.sync_type === 3) return timing;
        return {...timing, h_sync_positive:timing.h_sync_positive ?? !timing.sync_on_green,
            v_sync_positive:timing.serrated};
    }

    const marginMethods = ["gtf","cvt","cvt-rb"];
    const directFormula = method => marginMethods.includes(method) || method === "cvt-rb2";
    function countsBorders(base, target) {
        return target === "base" && base.edid_version === 1 && base.edid_revision === 4;
    }
    function hasSeparateBorders(t) {
        return t.timing_type == null && (t.h_total > t.h_active + t.h_blanking ||
            t.frame_v_total > t.frame_v_active + t.frame_v_blanking);
    }
    function supportsMargins(base, target, method) {
        return countsBorders(base, target) && marginMethods.includes(method);
    }

    function timingForm(ctx) {
        const {fixed, catalog, timing: destination, copiedTiming, ext} = ctx;
        // Copy the signal. The selected slot determines clock precision and metadata.
        const cru = ctx.pasteFlags === "cru";
        const t = cru ? cruPolarity(copiedTiming) : copiedTiming ?? destination;
        const did = fixed.target === "displayid";
        const replace = fixed.replace_index != null;
        const type7 = did && (replace ? destination.timing_type === 7 : ext?.decoded?.version_major === 2);
        const sameType = (t?.timing_type ?? 0) === (did ? type7 ? 7 : 1 : 0);
        // The dialog can copy an unsaved calculation with no source slot. Its
        // totals identify the border convention even after loading another EDID.
        if (ctx.pasteFlags === true && (t.h_border || t.v_border) &&
                hasSeparateBorders(t) !== countsBorders(ctx.doc.base, fixed.target))
            throw new Error("Pasting these borders here would change the totals and refresh rate. " +
                "Choose Paste as CRU 1.5.3 to review the conversion.");
        if (cru && t.interlaced && !sameType) {
            const height = t.frame_v_active ?? t.v_active;
            const sync = t.frame_v_sync_width ?? t.v_sync_width;
            const blank = t.frame_v_blanking ?? t.v_blank;
            if (height % 2 || sync % 2 || blank % 2 !== 1)
                throw new Error("CRU requires even active lines and sync width and odd vertical blanking to change interlaced formats.");
            if (!did && t.v_front_porch < 2)
                throw new Error("This interlaced front porch would be zero lines per field in an EDID descriptor.");
        }
        const manual = ["manual", "manual-vtotal"];
        const method = choices(Object.entries(catalog.timing_methods), t ? "manual" : "cvt-rb2");
        method.dataset.field="method";
        const scan = choices([["p","Progressive"],["i","Interlaced"]], t?.interlaced ? "i" : "p");
        scan.dataset.field="scan";
        // Paste keeps the receiving dialog's rate source and reinitializes
        // its frequencies at the destination's clock precision.
        const editRate = (t?.timing_type === 7) === type7 ? t?.edit_refresh_hz : t?.other_step_refresh_hz;
        const rateSource = choices([
            ["refresh_hz","Vertical rate (Hz)"], ["pixel_clock_khz","Pixel clock (kHz)"],
            ["h_rate_khz","Horizontal rate (kHz)"],
        ], ctx.rateDriver ?? (t && editRate == null ? "pixel_clock_khz" : "refresh_hz"));
        const input = (name, label, value, integer = true) => {
            const control = node("input", {type:"text", inputMode:integer ? "numeric" : "decimal",
                value:value ?? "", autocomplete:"off", spellcheck:false});
            control.dataset.field = name;
            return {control, el:labelled(label,control), read:() => numeric(control,integer,label)};
        };
        const w = input("width","Width (pixels)",t?.h_active);
        const h = input("height","Height (lines)",t?.frame_v_active ?? t?.v_active);
        // CRU DetailedResolutionClass::Paste rounds a copied clock up to the destination tick.
        const clock = copiedTiming && !type7 ? Math.ceil(t.pixel_clock_khz / 10) * 10 : t?.pixel_clock_khz;
        const rates = {
            refresh_hz: input("refresh_hz","Vertical rate (Hz)",
                editRate ?? (t ? rateInput(t.refresh_rate) : ""),false),
            pixel_clock_khz: input("pixel_clock_khz",labelOf("pixel_clock_khz"),clock),
            h_rate_khz: input("h_rate_khz","Horizontal rate (kHz)",
                t ? Math.floor(clock * 1000 / (t.h_active + (t.h_blanking ?? t.h_blank))) / 1000 : "",false),
        };
        const ratesLabel = labelled("Calculate from", rateSource);
        const clockMode = choices([["keep","Keep entered pixel clock"],["adjust","Trim clock to target refresh"]]);
        clockMode.dataset.field = "adjust_pixel_clock";
        const clockModeLabel = labelled("After calculating vertical total", clockMode);
        const reduced = node("input", {type:"checkbox"});
        const optimized = node("label",{class:"ew-toggle"}, reduced, "Use 1000/1001 video rate");
        const margins = node("input", {type:"checkbox"});
        margins.dataset.field = "margins";
        const marginLabel = node("label",{class:"ew-toggle"}, margins, "Calculate 1.8% borders on each side");
        const convertDestination = cru && replace && destination.sync_type != null && destination.sync_type !== 3;
        const initialSync = convertDestination ? cruPolarity(destination) : t?.cru_start ? t : null;
        const polarityDefault = t?.cru_start ? "Use starting sync polarity" :
            convertDestination ? "Use original CRU sync bits" :
            replace && destination.h_sync_positive != null && destination.v_sync_positive != null
                ? "Keep existing sync polarity" : "Default (+H / −V)";
        const exactSync = choices([["",polarityDefault],["++","+H / +V"],["+-","+H / −V"],["-+","−H / +V"],["--","−H / −V"]],"");
        const exactLabel = labelled("Sync polarity",exactSync);
        // DisplayID stores full frames. CRU rounds an odd interlaced front
        // porch down to whole lines per field only when pasting into a DTD.
        // Never make a zero porch or silently fix a different parity error.
        const alignFront = !did && copiedTiming?.interlaced && t.timing_type != null &&
            t.v_active % 2 === 0 && t.v_sync_width % 2 === 0 && t.v_blank % 2 === 1 &&
            t.v_front_porch > 1 && t.v_front_porch % 2 === 1;
        const axes = ["h","v"].map((axis,i) => {
            const count = i ? h : w;
            const pre = t?.[axis+"_front_porch"];
            let front = i ? t?.frame_v_front_porch ?? pre : pre;
            if (i && alignFront) front -= 1;
            const length = t?.[axis+"_sync_width"];
            const sync = i ? t?.frame_v_sync_width ?? length : length;
            const rawBlank = t?.[axis+"_blanking"] ?? t?.[axis+"_blank"];
            const blank = i ? t?.frame_v_blanking ?? rawBlank : rawBlank;
            const f = input(axis+"_front_porch","Front porch",front);
            const s = input(axis+"_sync_width","Sync width",sync);
            const polarity = t?.[axis+"_sync_positive"];
            const sign = choices([["","Choose…"],["+","Positive"],["-","Negative"]],
                polarity == null ? "" : polarity ? "+" : "-");
            sign.dataset.field=axis+"_sync_positive";
            const unit = choices([["total","Total"],["blanking","Blanking"],["back_porch","Back porch"]],
                ctx.constraints?.units[i] ?? "back_porch");
            unit.dataset.field=axis+"_constraint";
            const amount = input(axis+"_"+unit.value, unit.selectedOptions[0].text,
                t ? blank + axisOffset(unit.value, Number(count.control.value), front, sync) : null);
            const labelUnit = () => {
                amount.el.querySelector("span").textContent = unit.selectedOptions[0].text;
                amount.control.setAttribute("aria-label",unit.selectedOptions[0].text);
                amount.control.dataset.field = axis+"_"+unit.value;
            };
            const unitLabel = labelled("Specify",unit);
            const el = node("fieldset",{class:"ew-axis"},
                node("legend",{},i ? "Vertical · lines" : "Horizontal · pixels"),
                f.el,s.el,labelled("Sync polarity",sign),unitLabel,amount.el);
            return {el, axis, front:f.control, sync:s.control, sign, style:unit, size:amount.control, labelUnit,
                update:solve => {
                    amount.el.hidden = unitLabel.hidden = Boolean(i && solve);
                },
                read:(params,solve) => {
                    params[axis+"_front_porch"] = f.read();
                    params[axis+"_sync_width"] = s.read();
                    if (!sign.value) invalid(sign,"Choose the " + (i ? "vertical" : "horizontal") + " sync polarity.");
                    params[axis+"_sync_positive"] = sign.value === "+";
                    if (!(i && solve)) params[axis+"_"+unit.value] = amount.read();
                },
            };
        });
        const linked = node("input",{type:"checkbox",checked:ctx.constraints?.linked ?? false});
        linked.dataset.field = "link_constraints";
        const linkLabel = node("label",{class:"ew-toggle"},linked,"Link axis constraints");
        timingUnits(axes,w.control,h.control,linked,method);
        const fieldLines = node("input",{type:"checkbox"});
        fieldLines.dataset.field = "field_lines";
        const fieldLabel = node("label",{class:"ew-toggle"},fieldLines,"Lines per field");
        const geometry = node("div",{class:"ew-axes"},...axes.map(x=>x.el));
        const fields = node("div",{class:"ew-fields"},labelled("Calculation",method),labelled("Scan",scan),
            w.el,h.el,fieldLabel,ratesLabel,...Object.values(rates).map(v => v.el),clockModeLabel,exactLabel,optimized,marginLabel,linkLabel,geometry);
        const list = did ? listDestination(ctx) : null;
        if (list) fields.prepend(list.el);
        const extras = {};
        const revision = destination?.revision & 7;
        const identifiers = did ? ["preferred","ycbcr420"] : cru ? [] : ["h_image_size_mm","v_image_size_mm"];
        for (const name of identifiers) {
            if (did && name === "ycbcr420" && (!type7 || replace && revision<2)) continue;
            if (did && name === "preferred" && replace && revision>=2) continue;
            const copyPreference = ctx.pasteFlags && name === "preferred" &&
                (copiedTiming.timing_type == null ? cru : (copiedTiming.revision & 7) < 2);
            const part = generator(name, catalog.operations.program_timing.params[name],ctx,
                copyPreference ? Boolean(copiedTiming.preferred) : destination?.[name]);
            if (did && !replace) part.control.options[0].text = "Default · No";
            if (!did && !replace) part.control.placeholder = "From this display";
            fields.append(part.el);
            extras[name] = part;
        }
        if (copiedTiming) {
            fields.prepend(hint(cru ?
                (t.cru_start ? "CRU 1.5.3 starts with borders and stereo cleared. " :
                    "CRU 1.5.3 paste. Stereo transfers between matching timing types. Mono clears stereo. ") +
                (did ? "Picture aspect becomes 1:1. Preference is separate from the destination’s 4:2:0 flag." :
                    "Image size in mm becomes one quarter of the active pixels and lines per field, rounded down.") :
                ctx.pasteFlags ?
                "A dialog paste uses the copied signal and compatible borders, stereo, picture aspect and preference. Check the destination’s image size and color flags." :
                replace ?
                "Review the copied timing and sync polarity. The selected slot keeps its display settings and references." :
                "This creates a new timing from the copied geometry. Check sync and image size. Source flags, borders, stereo and optional bytes are not copied."));
            if (t.cru_start) fields.prepend(hint(
                "CRU starting timing · " + (t.startLabel ?? "Base EDID") +
                ". Review the calculated signal. This is not evidence of display support."));
            if (convertDestination || t !== copiedTiming) fields.prepend(hint(
                "CRU converts composite sync to digital separate sync. Check both polarities before applying. " +
                "Use Edit raw fields to keep composite sync."));
            if (alignFront) fields.prepend(hint(
                "Paste rounded the vertical front porch from "+t.v_front_porch+" to "+(t.v_front_porch-1)+
                " lines per frame to fit whole lines per field. The vertical total stays the same."));
            if (clock !== t.pixel_clock_khz) fields.prepend(hint(
                "The copied "+t.pixel_clock_khz+" kHz clock rounds up to "+clock+" kHz in this format’s 10 kHz steps."));
        }
        const info = hint("");
        const update = () => {
            const solve = method.value === "manual-vtotal";
            const direct = method.value === "manual" || method.value === "gtf";
            const source = direct ? rateSource.value : "refresh_hz";
            if (did && !replace) {
                const index = fixed.record_index ?? list?.read().record_index;
                const flags = index == null ? null : ext.records[index].revision & 7;
                if (extras.preferred) extras.preferred.el.hidden = flags != null && flags >= 2;
                if (extras.ycbcr420) extras.ycbcr420.el.hidden = flags != null && flags < 2;
            }
            ratesLabel.hidden = !direct;
            clockModeLabel.hidden = !solve;
            geometry.hidden = linkLabel.hidden = !manual.includes(method.value);
            fieldLabel.hidden = did || scan.value !== "i" || geometry.hidden;
            const title = fieldLines.checked ? "Field height (lines)" : "Height (lines)";
            h.el.querySelector("span").textContent = title;
            h.control.setAttribute("aria-label",title);
            axes[1].el.querySelector("legend").textContent = fieldLines.checked ? "Vertical · lines per field" : "Vertical · lines";
            optimized.hidden = method.value !== "cvt-rb2";
            marginLabel.hidden = !supportsMargins(ctx.doc.base, fixed.target, method.value);
            exactLabel.hidden = !["exact","exact-reduced"].includes(method.value);
            axes.forEach(part => part.update(solve));
            for (const [key, column] of Object.entries(rates))
                column.el.hidden = key !== source && !(solve && key === "pixel_clock_khz");
            info.textContent = (fieldLines.checked ?
                "Enter lines per field and the field rate. Review shows full frames including one extra blanking line. " :
                scan.value === "i" ? "Enter full-frame vertical counts and the field rate. " : "") +
                (!fieldLabel.hidden && !fieldLines.checked ?
                    "Use even vertical front porch and sync counts, and an odd vertical total. " : "") +
                (solve ? "The pixel clock and vertical rate determine the vertical total. " : "") +
                "Clock steps are " + (type7 ? "1" : "10") +
                " kHz. Review the encoded timing before accepting.";
        };
        const lineUnits = timingLineUnits(fieldLines,h.control,axes[1],method,update);
        if (ctx.constraints?.fieldLines && !did && scan.value === "i" && !lineUnits.set(true))
            throw new Error("This timing cannot be expressed as whole lines per field.");
        list?.control.addEventListener("change",update);
        update();
        const probe = timingProbe();
        fields.append(info,probe.el);
        const scanNotice = node("p", {class:"ew-wide workspace-warning", role:"status", hidden:true});
        h.el.after(scanNotice);
        const transition = timingTransition({
            method, driver:rateSource, clockMode, width:w.control, height:h.control, scan, axes, update,
            scanNotice, lineUnits, probe, target:() => fixed.target,
            rates:Object.fromEntries(Object.entries(rates).map(([key, field])=>[key, field.control])),
            initial:copiedTiming ? {
                ...t, pixel_clock_khz:clock, edit_refresh_hz:editRate,
                v_front_porch:alignFront ? t.v_front_porch - 1 : t.v_front_porch,
            } : t,
            dependencies:[reduced, exactSync, margins],
        });
        const lockTiming = flag => { method.disabled = rateSource.disabled = scan.disabled = probe.trigger.disabled = flag; };
        const timingConstraints = () => ({linked:linked.checked, fieldLines:fieldLines.checked, units:axes.map(a => a.style.value)});
        return {el:fields, transition, probe, lockTiming, rateSource, timingConstraints, read:() => {
            const params = {...fixed,...list?.read(),method:method.value,
                width:w.read(),height:h.read(),interlaced:scan.value==="i"};
            const solve = method.value === "manual-vtotal";
            const source = transition.rateSource();
            if (source === "refresh_hz") params.refresh_hz = rates.refresh_hz.read();
            else if (method.value === "gtf") params[source] = rates[source].read();
            if (manual.includes(method.value)) {
                params.manual = {};
                axes.forEach(axis => axis.read(params.manual,solve));
                lineUnits.collect(params);
                if (source !== "refresh_hz") params.manual[source] = rates[source].read();
                if (solve) {
                    params.manual.pixel_clock_khz = rates.pixel_clock_khz.read();
                    params.manual.adjust_pixel_clock = clockMode.value === "adjust";
                }
            }
            if (!exactLabel.hidden && exactSync.value) params.polarity = [...exactSync.value].map(v=>v==="+");
            else if (!exactLabel.hidden && initialSync)
                params.polarity = [initialSync.h_sync_positive, initialSync.v_sync_positive];
            if (!optimized.hidden && reduced.checked) params.video_optimized = true;
            if (ctx.pasteFlags) {
                // Both DisplayID families share the stereo encoding. Base EDID
                // codes 0 and 1 denote mono. Other codes cannot cross formats.
                const fromDid = t.timing_type != null;
                const sourceStereo = t.stereo_mode ?? t.stereo;
                const name = did ? "stereo" : "stereo_mode";
                const mono = fromDid ? sourceStereo === 0 : sourceStereo < 2;
                if (cru) {
                    // DetailedResolutionClass::Paste and its descriptor writer.
                    if (mono) params[name] = 0;
                    else if (sameType) params[name] = sourceStereo;
                    if (did) params.aspect_code = 0;
                    else params.cru_image_size = true;
                } else {
                    if (fromDid && did && params.width === t.h_active && params.height === t.v_active)
                        params.aspect_code = t.aspect_code;
                    if (fromDid === did) params[name] = sourceStereo;
                    else if (mono) params[name] = 0;
                }
                // Pasted borders belong to the copied signal. A new VESA formula sets its own.
                if (!did && !directFormula(params.method)) {
                    params.h_border = t.h_border ?? 0;
                    params.v_border = t.v_border ?? 0;
                }
            }
            for (const [name,part] of Object.entries(extras)) {
                if (part.el.hidden) continue;
                const value = part.read();
                if (value !== undefined) params[name] = value;
            }
            transition.applyBorders(params, !marginLabel.hidden && margins.checked);
            return params;
        }};
    }

    // Rate inputs round up to the next clock tick. Rounding the displayed rate
    // up as well can add a tick or shorten a calculated vertical total.
    const rateInput = value => Math.floor(value * 1e8) / 1e8;
    function axisOffset(unit, active, front, sync) {
        return unit === "total" ? active : unit === "back_porch" ? -front - sync : 0;
    }

    // CRU stores two fields per frame with one implicit extra blanking line.
    // Only the displayed units change. Reviews and saved plans use frame counts.
    function timingLineUnits(toggle, height, vertical, method, update) {
        const controls = [height, vertical.front, vertical.sync, vertical.size];
        let active = false;
        const expand = (value, control) => 2 * value + (control === vertical.size ? 1 : 0);
        function set(enabled, mode = method.value, fromFrames = false) {
            if (fromFrames) active = toggle.checked = false;
            if (enabled === active) return true;
            const changes = [];
            for (const el of controls) {
                if (el === vertical.size && mode === "manual-vtotal") {
                    changes.push([el, ""]);
                    continue;
                }
                const text = el.value.trim();
                if (!text && !el.validity.badInput) continue;
                const n = /^\d+$/.test(text) ? Number(text) : NaN;
                const lines = enabled ? (n - (el === vertical.size ? 1 : 0)) / 2 : expand(n, el);
                if (!Number.isSafeInteger(n) || !Number.isSafeInteger(lines) || lines < 0) {
                    toggle.checked = active;
                    el.setCustomValidity(enabled ?
                        "Use even height, front porch and sync width, and odd back porch, blanking or total." :
                        "Enter a whole, nonnegative line count.");
                    el.reportValidity();
                    el.setCustomValidity("");
                    return false;
                }
                changes.push([el, lines]);
            }
            for (const [el, value] of changes) el.value = value;
            active = toggle.checked = enabled;
            return true;
        }
        toggle.addEventListener("change", () => { set(toggle.checked); update(); });
        return {
            set,
            frameValue(el) {
                return active && controls.includes(el) && el.value.trim() ? String(expand(Number(el.value), el)) : el.value;
            },
            refill(mode, allowed) { set(active && allowed, mode, true); },
            collect(params) {
                if (!active) return;
                const m = params.manual;
                if (!params.interlaced || params.target === "displayid" || !m)
                    throw new Error("Field counts require an interlaced EDID descriptor.");
                const frame = (value, el) => {
                    const lines = expand(value, el);
                    if (value < 0 || !Number.isSafeInteger(lines)) invalid(el, "Enter a whole, nonnegative line count.");
                    return lines;
                };
                params.height = frame(params.height, height);
                m.v_front_porch = frame(m.v_front_porch, vertical.front);
                m.v_sync_width = frame(m.v_sync_width, vertical.sync);
                const key = "v_" + vertical.style.value;
                if (key in m) m[key] = frame(m[key], vertical.size);
            },
        };
    }

    // CRU shares one back porch / blanking / total choice across both axes.
    // Convert both amounts before changing either so a partial edit cannot lose geometry.
    function timingUnits(axes, width, height, linked, method) {
        const previous = new Map(axes.map(a => [a, a.style.value]));
        const read = el => /^\d+$/.test(el.value.trim()) ? Number(el.value) : NaN;
        function convert(source) {
            const next = source.style.value;
            const changes = [];
            for (const a of linked.checked ? axes : [source]) {
                const unit = previous.get(a);
                if (unit === next) continue;
                const {size, front, sync} = a;
                const vertical = a.axis === "v";
                let value = "";
                // QFT solves the vertical total and refills it on return to Manual.
                if (!(vertical && method.value === "manual-vtotal") && (size.value.trim() || size.validity.badInput)) {
                    const offset = key => axisOffset(key, read(vertical ? height : width), read(front), read(sync));
                    value = read(size) - offset(unit) + offset(next);
                    if (!Number.isSafeInteger(value) || value < 0) {
                        source.style.value = previous.get(source);
                        size.setCustomValidity("Complete the dimensions and porches before changing this unit.");
                        size.reportValidity();
                        size.setCustomValidity("");
                        return false;
                    }
                }
                changes.push([a, value]);
            }
            for (const [a, value] of changes) {
                a.size.value = String(value);
                a.style.value = next;
                previous.set(a, next);
                a.labelUnit();
            }
            return true;
        }
        for (const a of axes) a.style.addEventListener("change", () => convert(a));
        linked.addEventListener("change", () => {
            if (linked.checked && !convert(axes[0])) linked.checked = false;
        });
    }

    function encodedTiming(candidate, index, params) {
        const ext = index && candidate.extensions.find(item=>item.index===index);
        const row = params.create && ext?.tag === 112 ? ext.records.length - 1 : params.record_index;
        const section = index ? ext?.decoded : candidate.base;
        const all = section?.timings ?? section?.detailed_timings;
        const list = row == null ? all : all?.filter(t=>t.record_index === row);
        return list?.[params.replace_index ?? params.index ?? params.position ?? list.length-1];
    }

    // Show the same signal before and after packing. CRU's actual frequencies
    // truncate to three decimals. The pixel clock remains exact in kHz.
    function timingReadout(t, method) {
        const axis = (active, front, sync, blank) => [active,front,sync,blank-front-sync,blank,active+blank];
        const h = axis(t.h_active,t.h_front_porch,t.h_sync_width,t.h_blanking ?? t.h_blank);
        const v = axis(t.frame_v_active ?? t.v_active,t.frame_v_front_porch ?? t.v_front_porch,
            t.frame_v_sync_width ?? t.v_sync_width,t.frame_v_blanking ?? t.v_blanking ?? t.v_blank);
        const fields = t.interlaced && t.timing_type == null &&
            v[0] % 2 === 0 && v[1] % 2 === 0 && v[2] % 2 === 0 && v[4] % 2 === 1;
        const clock = t.pixel_clock_khz;
        const rate = (scale, total) => total > 0 ? (Math.floor(clock * scale / total) / 1000).toFixed(3) : "—";
        const separate = hasSeparateBorders(t);
        const pixels = h[5]*v[5];
        const vertical = (factor, label) => {
            const cru = rate(1e6*factor,pixels);
            const display = cru + " Hz" + label;
            if (pixels <= 0) return display;
            const actual = Number((clock*1000*factor/pixels).toFixed(5));
            return actual === Number(cru) ? display : display + " (CRU) · " + actual + " Hz" + label + " calculated";
        };
        const scan = t.interlaced ? "i · " + vertical(2," field rate") + " · " + vertical(1," frame rate") :
            "p · " + vertical(1,"");
        const header = ["Parameter","Horizontal (pixels)","Vertical (lines per frame)"];
        if (fields) header.push("Lines per field");
        const rows = ["Active","Front porch","Sync width","Back porch","Blanking","Total"].map((label,i) =>
            node("tr",{},node("th",{scope:"row"},label),node("td",{},h[i]),node("td",{},v[i]),
                fields ? node("td",{},Math.floor(v[i]/2)) : null));
        const polarity = (name, sign) => sign == null ? "" : " · " + (sign ? "+" : "−") + name;
        return node("div",{class:"ew-signal"},
            node("strong",{},h[0]+" × "+v[0]+scan),
            t.interlaced && method === "cvt-rb2" ? hint(
                "Interlaced CVT-RB2 uses the legacy calculation for compatibility only. " +
                "CVT 2.0 and 2.1 require progressive scan for RB2.") : null,
            separate ? hint("EDID 1.4 includes borders of " + t.h_border + " pixels per side and " +
                t.v_border + " lines per edge" + (t.interlaced ? " per field" : "") + ". Wire totals are " +
                t.h_total + " × " + t.frame_v_total + " at " + Number(t.refresh_rate.toFixed(5)) +
                " Hz. The CRU and Linux counts below exclude these borders.") : null,
            node("p",{},clock+" kHz pixel clock ("+(clock/1000).toFixed(3)+" MHz) · "+
                rate(1000,h[5])+" kHz horizontal"),
            node("p",{},h[5]+" × "+v[5]+" total"+polarity("H",t.h_sync_positive)+polarity("V",t.v_sync_positive)),
            node("table",{"aria-label":"Timing geometry"},
                node("thead",{},node("tr",{},...header.map(label=>node("th",{scope:"col"},label)))),
                node("tbody",{},...rows)),
            fields ? hint("A frame includes two fields and one extra blanking line.") : null);
    }

    function timingProbe() {
        const trigger = node("button",{type:"button",class:"ew-button"},"Calculate timing");
        const output = node("div",{hidden:true,role:"region","aria-label":"Calculated timing","aria-live":"polite"});
        const el = node("div",{class:"ew-wide ew-calculation"},trigger,output);
        let revision = 0;
        function clear() {
            revision++;
            output.hidden = true;
            output.replaceChildren();
        }
        return {el,trigger,clear,async calculate(operation, check, baseline) {
            clear();
            const ticket = revision;
            const timing = await calculateTiming(operation, baseline);
            return () => {
                check();
                if (revision !== ticket || !el.isConnected) throw new Error("The timing changed. Calculate it again.");
                output.replaceChildren(timingReadout(timing, operation.params.method),
                    hint("Calculation only. Review changes checks whether the timing fits the chosen slot."));
                output.hidden = false;
                el.scrollIntoView({block:"nearest"});
            };
        }};
    }

    // Keep intermediate calculations independent of source slot capacity. Only
    // Review changes packs the destination and produces a commit-ready review.
    async function calculateTiming(operation, baseline) {
        const {timing} = await shell.workspace.request("/api/timing-preview", {
            method:"POST", body:JSON.stringify({edid_hex:baseline, operation}),
        });
        if (!Number.isSafeInteger(timing?.pixel_clock_khz) || !Number.isFinite(timing.refresh_rate))
            throw new Error("The timing calculation returned an incomplete signal.");
        return timing;
    }

    // CRU DetailedResolutionClass::UpdateInterlaced treats odd or very wide
    // progressive DTDs as field-sized. DisplayID always uses frame dimensions.
    function interlacedHeight(target, width, height) {
        if (!["base", "cta", "vtb"].includes(target) || !Number.isSafeInteger(height) || height <= 0) return height;
        const wide = width >= 2 * height && height !== 480 && height !== 576;
        return height % 2 || wide ? 2 * height : height;
    }

    function scanParameters(p, t, interlaced, nextHeight, paired) {
        const manual = p.manual;
        const geometry = paired ?? t;
        const height = geometry.frame_v_active ?? geometry.v_active;
        let front = geometry.frame_v_front_porch ?? geometry.v_front_porch;
        let sync = geometry.frame_v_sync_width ?? geometry.v_sync_width;
        let back = (geometry.frame_v_blanking ?? geometry.v_blank) - front - sync;
        if (paired) {
            // A frequency change leaves the opposite scan's porches intact, even in QFT.
            nextHeight = height;
        } else if (height === 1080 && front === 4 && sync === (interlaced ? 5 : 10) && back === (interlaced ? 36 : 31)) {
            // This exact 1080-line porch pattern takes precedence over the width rule.
            nextHeight = height;
            sync = interlaced ? 10 : 5;
            back = interlaced ? 31 : 36;
        } else if (interlaced) {
            front *= 2;
            sync *= 2;
            back = back * 2 + 1;
        } else {
            if (front % 2 || sync % 2 || back % 2 !== 1)
                throw new Error("These full-frame porches and sync cannot be halved without losing lines.");
            front /= 2;
            sync /= 2;
            back = (back - 1) / 2;
        }
        p.interlaced = interlaced;
        p.height = nextHeight;
        if (!manual) return;
        manual.v_front_porch = front;
        manual.v_sync_width = sync;
        if ("v_total" in manual) manual.v_total = nextHeight + front + sync + back;
        if ("v_blanking" in manual) manual.v_blanking = front + sync + back;
        if ("v_back_porch" in manual) manual.v_back_porch = back;
    }

    // Read the previous calculation before switching its inputs. The caller
    // checks that the form and document still match before accepting a result.
    function timingTransition({method, driver, clockMode, width, height, scan, scanNotice, target, rates, axes, lineUnits, probe, update,
                               initial = null, dependencies = []}) {
        const readScan = () => scan.type === "checkbox" ? scan.checked : scan.value === "i";
        const setScan = value => {
            if (scan.type === "checkbox") scan.checked = value;
            else scan.value = value ? "i" : "p";
        };
        let mode = method.value, source = driver.value, current = initial, carried = null;
        let started = Boolean(initial), interlaced = readScan(), alternate = null;
        const rb2 = method.querySelector('option[value="cvt-rb2"]');
        const progressiveLabel = rb2 ? rb2.text : "";
        const labelScan = () => {
            if (rb2) rb2.text = interlaced ? "CVT-RB2 (interlaced compatibility only)" : progressiveLabel;
        };
        labelScan();
        // A geometry edit rebuilds the progressive timing from the full interlaced height.
        let doubledFrom = null;
        // CRU uses one frequency choice across manual and QFT. A horizontal
        // source keeps the clock in QFT until a different choice is made.
        const syncClockMode = () => {
            clockMode.value = source === "refresh_hz" ? "adjust" : "keep";
        };
        syncClockMode();
        clockMode.addEventListener("change", () => {
            driver.value = source = clockMode.value === "adjust" ? "refresh_hz" : "pixel_clock_khz";
        });
        const frequencies = Object.values(rates);
        const dimensions = [width, height, ...axes.flatMap(a => [a.front, a.sync, a.size])];
        const controls = [...dimensions, clockMode, ...frequencies, ...dependencies];
        // CRU updates the opposite scan's geometry and frequency separately.
        // Keep the exact clock only for a round trip with no signal edits.
        const pairedGeometry = () => alternate && {height:alternate.height, signal:alternate.signal};
        for (const control of controls) control.addEventListener("input", () => {
            current = null;
            if (frequencies.includes(control) || control === clockMode) alternate = pairedGeometry();
            else if (dimensions.includes(control) && interlaced === readScan() &&
                     alternate?.activeRate === rates.refresh_hz.value) {
                alternate = {rate:alternate.rate, activeRate:alternate.activeRate};
            } else alternate = null;
            if (control === height || interlaced !== readScan()) doubledFrom = null;
            if (control === height || control === width) {
                scanNotice.hidden = true;
                scanNotice.textContent = "";
            }
            if (interlaced !== readScan()) {
                interlaced = readScan();
                labelScan();
            }
        });
        const vertical = axes[1];
        const swapped = [vertical.front, vertical.sync, vertical.size, ...frequencies];
        const offset = unit => axisOffset(unit, Number(height.value), vertical.front.value, vertical.sync.value);
        const capture = () => ({current, signal:current, height:lineUnits.frameValue(height), rate:rates.refresh_hz.value,
            unit:vertical.style.value, values:swapped.map(lineUnits.frameValue)});

        const transition = event => {
            if (event.target === probe.trigger) return probe.calculate;
            const switching = event.target === scan;
            if (!switching && event.target !== method && event.target !== driver) return;
            let next = method.value;
            const selected = driver.value, requested = readScan();
            if (next === mode && selected === source && requested === interlaced) return;
            const lines = Number(lineUnits.frameValue(height));
            const nextHeight = alternate?.height ? Number(alternate.height) :
                switching && requested ? interlacedHeight(target(), Number(width.value), lines) : lines;
            if (switching && requested && nextHeight % 2 === 1) {
                setScan(interlaced);
                throw new Error("Interlaced scanning requires an even full-frame height.");
            }
            let rbMethodSwitched = false;
            let rbSwitchLabel = "";
            if (switching && requested && (next === "cvt-rb2" || next === "cvt-rb3")) {
                const fallback = method.querySelector('option[value="automatic-hdtv"]') ? "automatic-hdtv" : "cvt";
                rbSwitchLabel = fallback === "automatic-hdtv" ? "Automatic HDTV" : "CVT";
                next = fallback;
                method.value = fallback;
                rbMethodSwitched = true;
            }
            const direct = mode === "manual", solve = mode === "manual-vtotal";
            const toManual = next === "manual" || next === "manual-vtotal";
            // A wide 1080-line preset also needs its current porches to identify the exception.
            const check1080 = requested && lines === 1080 && nextHeight !== lines;
            // A refresh-only preset hides the GTF driver. Recompute that input from
            // the visible timing on return instead of reusing an old clock or line rate.
            const changeGtfRate = mode === "gtf" && source !== selected ||
                (mode === "gtf" || next === "gtf") && source !== "refresh_hz" && next !== mode;
            const restoreMargins = carried?.request.margins && target() === "base" && marginMethods.includes(next);
            const needsSignal = restoreMargins ? !current : switching ? direct || solve || check1080 :
                direct ? !current && (toManual || source !== "refresh_hz") : toManual || changeGtfRate;
            const previous = switching && capture();
            const nextRate = rate => alternate?.rate ? Number(alternate.rate) :
                requested && rate < 45 ? rate * 2 : rate;
            const finish = (filled = false) => {
                if (filled) lineUnits.refill(next, requested && toManual);
                if (switching) {
                    previous.activeRate = rates.refresh_hz.value;
                    const result = Number(height.value);
                    const retained = !requested && doubledFrom !== null && result === 2 * doubledFrom;
                    const notices = [];
                    if (retained) {
                        notices.push("Progressive scan keeps the doubled full-frame height of " + result +
                            " lines. Set Height to " + doubledFrom + " to restore the previous line count.");
                    } else if (result !== lines) {
                        notices.push("The scan change sets the full-frame height from " + previous.height + " to " +
                            height.value + " lines. Check the resolution before applying.");
                    }
                    if (rbMethodSwitched) {
                        notices.push("Switched calculation from CVT-RB2/RB3 to " + rbSwitchLabel +
                            " because CVT-RB2/RB3 only supports progressive scan.");
                    }
                    scanNotice.hidden = !notices.length;
                    scanNotice.textContent = notices.join(" ");
                    doubledFrom = requested && lines > 0 && result === 2 * lines ? lines : null;
                }
                alternate = switching ? previous : next === mode ? pairedGeometry() : null;
                setScan(interlaced = requested);
                if (switching) labelScan();
                if (restoreMargins && current) {
                    // Return to the requested VESA rates, or the wire rates after a manual edit.
                    const original = current === carried.signal ? carried.request : {};
                    rates.refresh_hz.value = original.refresh_hz ?? rateInput(current.refresh_rate);
                    const total = current.h_total ?? current.h_active + current.h_blanking;
                    rates.h_rate_khz.value = original.h_rate_khz ?? rateInput(current.pixel_clock_khz / total);
                    current = null;
                }
                if (!toManual) carried = null;
                method.value = mode = next;
                driver.value = source = selected;
                syncClockMode();
                update();
            };
            if (switching && alternate?.values) {
                height.value = alternate.height;
                swapped.forEach((el,i)=>{ el.value = alternate.values[i]; });
                if (vertical.size.value && alternate.unit !== vertical.style.value) {
                    const blank = Number(vertical.size.value) - offset(alternate.unit);
                    vertical.size.value = blank + offset(vertical.style.value);
                }
                current = alternate.current;
                return finish(true);
            }
            // Incomplete new rows have no signal to convert yet.
            const required = [width, height, rates[direct || mode === "gtf" ? source : "refresh_hz"]];
            if (solve) required.push(rates.pixel_clock_khz);
            if (direct || solve) for (const a of axes) {
                required.push(a.front, a.sync, a.sign);
                if (!solve || a.axis === "h") required.push(a.size);
            }
            if (!needsSignal || (!started && required.some(el=>!el.value && !el.validity.badInput))) {
                if ((!requested || !toManual) && !lineUnits.set(false, mode)) {
                    setScan(interlaced);
                    method.value = mode;
                    driver.value = source;
                    return;
                }
                if (!restoreMargins && (!direct || next !== "manual")) current = null;
                if (switching && !check1080 && nextHeight !== lines && Number.isSafeInteger(nextHeight))
                    height.value = nextHeight;
                const rate = Number(rates.refresh_hz.value);
                if (switching && !direct && rate > 0) rates.refresh_hz.value = nextRate(rate);
                return finish();
            }
            // Collect the old mode first. Missing placement or invalid inputs must
            // leave that mode selected, without revealing stale manual values.
            setScan(interlaced);
            method.value = mode;
            driver.value = source;
            return async (operation, check, baseline) => {
                if (switching) {
                    const before = current || await calculateTiming(operation, baseline);
                    check();
                    if (direct && current && source !== "pixel_clock_khz") {
                        delete operation.params.manual.pixel_clock_khz;
                        if (source === "refresh_hz") operation.params.refresh_hz = Number(rates.refresh_hz.value);
                        else operation.params.manual.h_rate_khz = Number(rates.h_rate_khz.value);
                    }
                    previous.signal = before;
                    if (operation.params.refresh_hz != null)
                        operation.params.refresh_hz = nextRate(operation.params.refresh_hz);
                    scanParameters(operation.params, before, requested, nextHeight, alternate?.signal);
                    if (rbMethodSwitched) operation.params.method = next;
                }
                const t = await calculateTiming(operation, baseline);
                return () => {
                    const ht = t.h_active + (t.h_blanking ?? t.h_blank);
                    const vt = t.frame_v_active == null ? t.v_active + t.v_blank : t.frame_v_active + t.frame_v_blanking;
                    const p = operation.params;
                    const vesa = directFormula(mode);
                    // Keep zeros too. A replacement or a paste could otherwise restore
                    // the previous borders when switching to Manual or QFT.
                    if (toManual && vesa && p.target !== "displayid")
                        carried = {signal:t, request:p, borders:{h_border:t.h_border, v_border:t.v_border}};
                    width.value = t.h_active;
                    height.value = t.frame_v_active ?? t.v_active;
                    rates.pixel_clock_khz.value = switching && solve ? p.manual.pixel_clock_khz : t.pixel_clock_khz;
                    // CRU retains a requested rate and truncates derived rates to three decimals.
                    // Direct VESA formulas can intentionally encode a different video rate.
                    const holdTarget = switching || next === "manual-vtotal" || (source === "refresh_hz" && !vesa);
                    const actual = Math.floor(t.pixel_clock_khz * (t.interlaced ? 2e6 : 1e6) / (ht * vt)) / 1000;
                    // Manual and QFT solve with the stored active and blank counts. A wire
                    // target here would count EDID 1.4 borders a second time when packing.
                    const separate = toManual && hasSeparateBorders(t);
                    rates.refresh_hz.value = separate && vesa ? t.edit_refresh_hz ?? actual :
                        holdTarget && p.refresh_hz != null ? p.refresh_hz : vesa ? rateInput(t.refresh_rate) : actual;
                    const lineTotal = toManual ? ht : t.h_total ?? ht;
                    const lineRate = Math.floor(t.pixel_clock_khz * 1000 / lineTotal) / 1000;
                    rates.h_rate_khz.value = separate && p.margins ? lineRate :
                        p.manual?.h_rate_khz ?? p.h_rate_khz ?? lineRate;
                    for (const {axis,front,sync,sign,size,style} of axes) {
                        const v = axis === "v";
                        const count = Number((v ? height : width).value);
                        const blank = v ? t.frame_v_blanking ?? t.v_blank : t.h_blanking ?? t.h_blank;
                        front.value = v ? t.frame_v_front_porch ?? t.v_front_porch : t.h_front_porch;
                        sync.value = v ? t.frame_v_sync_width ?? t.v_sync_width : t.h_sync_width;
                        sign.value = t[axis+"_sync_positive"] ? "+" : "-";
                        size.value = blank + axisOffset(style.value, count, front.value, sync.value);
                    }
                    current = t;
                    started = true;
                    finish(true);
                };
            };
        };
        // A millihertz can span multiple ticks. Opening a signal or selecting
        // a different driver alone keeps the exact tick until an input changes.
        transition.rateSource = () => method.value === "manual" ? (current ? "pixel_clock_khz" : source) :
            method.value === "gtf" ? source : "refresh_hz";
        transition.applyBorders = (params, calculate) => {
            if (calculate) params.margins = true;
            else if (carried && params.target === carried.request.target &&
                     params.extension_index === carried.request.extension_index && params.method.startsWith("manual"))
                Object.assign(params, carried.borders);
        };
        return transition;
    }

    function planForm() {
        const upload = node("input", {type:"file",accept:".json,application/json"});
        const code = node("textarea", {class:"ew-plan",rows:9,spellcheck:false,
            placeholder:'[{"type":"cap_refresh","params":{"max_hz":100}}]'});
        const el = node("div", {class:"ew-fields", oninput:clearGroupError},
            hint("Load a CLI edit plan or paste a JSON array. Operations run in order on the browser copy. Review the combined changes before accepting."),
            labelled("Plan file",upload), labelled("JSON operations",code));
        for (const field of el.querySelectorAll("label")) field.classList.add("ew-wide");
        return {el,read:()=>{
            if (upload.files.length && code.value.trim()) invalid(code,"Choose one source. Clear either the file or the pasted text.");
            if (!upload.files.length && !code.value.trim()) invalid(code,"Choose a plan or enter JSON operations.");
            const plan = upload.files[0] || new Blob([code.value],{type:"application/json"});
            if (plan.size > 1048576) invalid(upload.files.length ? upload : code, "Use a plan no larger than 1 MiB.");
            return plan;
        }};
    }

    shell.editorFields = Object.freeze({node,button,choices,option,hint,labelled,title,pretty,labelOf,pictureAspects,
        audioRateMask: extension => cruExtensionRates[extension] ?? 127,
        otherVideoModes, videoParams, standardSize,
        timingUnits, timingLineUnits, timingTransition, timingProbe, timingReadout, calculateTiming, encodedTiming,
        supportsMargins,
        listDestination, ctaListSpace,
        form:ctx=>ctx.plan ? planForm() : ctx.operation === "program_timing" ? timingForm(ctx) :
            ctx.operation === "set_displayid_tiled_topology" ? tileForm(ctx) : genericForm(ctx)});
})();
