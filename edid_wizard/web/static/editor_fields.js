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
        dsc_1p2: "DSC 1.2", speaker_mask: "Speaker bit mask", display_position: "Display position",
        maximum_dm: "Room axis maxima (dm)", horizontal_total: "Horizontal total", vertical_total: "Vertical total",
        speaker_id: "Speaker ID", x_max: "X maximum", y_max: "Y maximum", z_max: "Z maximum",
        descriptor_size: "Descriptor size (bytes)", channels: "Maximum channels", native: "Native resolution",
        pixel_clock_khz: "Pixel clock (kHz)", vics: "Video codes", native_vics: "Native video codes",
        allow_unassigned: "Allow unassigned codes in offline draft",
        wide: "Use two-byte standard timing codes",
        address: "Physical address (A.B.C.D)", dmt_codes: "DMT resolutions", timing_type: "Timing type",
    };
    const labelOf = key => labels[key] || pretty(key);
    const explain = {
        set_displayid_interface: "Use comma-separated color depths in bits per component. Removing every value clears that list.",
        set_displayid_range: "DisplayID 2.x uses absolute dynamic limits of 0–255 Hz and 0–1023 Hz. Use positive rates for 1.x.",
        set_displayid_adaptive_sync: "Enter a base minimum of 0–255 Hz and a maximum of 1–1024 Hz. A new maximum needs a matching CVT-RB3 timing. Transition times use 0.25 ms steps.",
        set_displayid_compact_timing: "Enter the active area, blanking, front porch and sync width. Type II uses 8-pixel horizontal units and a 10 kHz clock step.",
        set_displayid_formula: "CVT and CVT-RB use multiples of 8 pixels. Type III derives its height from the selected aspect ratio.",
        set_infoframes: "List InfoFrames in priority order. Only vendor-specific entries use an OUI. Extra data is optional.",
        set_display_transfer: "Supply 8, 16 or 32 increasing sample values ending with 1023.",
        set_display_device: "Native width and height are the exact 16-bit values stored by the display. Set both bit depths and the aspect ratio when adding a record.",
        set_hdr10_plus: "These are encoded luminance indices. Use the values specified by the display manufacturer.",
        set_standard_timings: "Rows are stored in order. Width must be divisible by 8. The base block has eight slots.",
        set_cvt_timings: "Enter an even number of active lines. Standard rates are 50, 60, 75 or 85 Hz. " +
            "Leave them blank for 60 Hz reduced blanking alone.",
        set_display_range_limits: "The range describes the display. Changing a limit does not remove a resolution.",
        set_vrr_range: "A maximum of 0 follows the active video mode. A minimum and maximum of 0 disable VRR.",
        set_dsc_max_chunk_bytes: "Enter 1 to 64 KiB. Zero resets an existing code to 1 KiB with DSC enabled and leaves a missing field absent.",
        set_dsc_max_slices: "Slice count and clock limit are encoded together. The labels use Linux DRM units.",
        set_y420_capability_map: "Positions count regular TV resolutions across all sections. An empty list with All enabled selects every position.",
        set_y420_video_modes: "Use decimal VICs 1–127 or 193–219. Mark native codes 1–64 in the separate list. "
            + "Codes 0, 128 and 220–255 require an offline draft.",
        set_hdmi_vics: "Enter up to seven different decimal codes. Codes 1–4 need matching CTA modes. "
            + "Codes 0 and 5–255 require an offline draft.",
        set_video_preferences: "Use VICs or references 129–144 for DTDs, 145–160 for Type VII/X, 161–175 for format rates, or 254 for Type VIII.",
        set_native_video_resolution: "Select an existing video reference. Supply both physical dimensions to define a size.",
        set_video_formats: "Pick a resolution ID and its frame rates. Each row is encoded as a Video Format Descriptor.",
        add_audio_format: "For LPCM choose sample sizes. Compressed formats use bitrate, profile or format-specific flags.",
        set_hdmi_audio: "Leave the list empty for multistream audio. Legacy HDMI 3D rows use 9–32 channels and a shared speaker layout.",
        set_hdr_static: "Enter luminance in cd/m² or provide the raw codes. Review the encoded values before accepting.",
        set_cta_header: "All physical CTA sections share this header. The native count includes base detailed timings.",
        edit_record: "A record includes its header. Editing raw data requires valid field lengths. Check every change before saving.",
        copy_resolutions: "Review the imported timing lists, ranges and extensions. Local product identity and HDMI address are retained.",
        set_cta_type8: "Enter decimal DMT IDs in order. For two-byte timing codes the editor looks up the corresponding VESA pair. Use the base slots or CTA video list first.",
        set_displayid_codes: "Choose a code family. Enter decimal IDs in order. DisplayID 1.x supports DMT and CTA bitmaps. DisplayID 2.x can store a DMT standard pair for each eligible ID.",
        set_chromaticity: "Use CIE xy coordinates between 0 and 1. Review the stored 10-bit values.",
        remove_display_descriptor: "The base block has four slots, numbered 0 to 3. Remove timings through the resolutions list.",
        set_displayid_tiled_topology: "Describe one tile in a larger display. Row and column numbers start at 0.",
        set_cta_type10: "CVT-RB3 allows explicit blanking and early sync. CTA uses 460 µs for CVT-RB2.",
        set_displayid_parameters: "Use micrometres for display size. DisplayID 2.x uses color coordinates in steps of 1/4096. Enter all three native luminance values together or clear them together.",
        set_displayid_timing: "Enter full-frame counts. Detailed DisplayID timings use the clock precision of their section.",
        set_detailed_timing: "Raw EDID stores vertical counts per field for interlaced timings. The resolution calculator uses full frames.",
        set_speaker_allocation: "The 5.1 and 7.1 presets use CTA-861.7 labels. Bit 6 is an alias for the back pair. "
            + "Legacy presets match the corrected edid-decode CTA-861-J map, with surrounds on bit 3 and backs on bit 6. "
            + "Use Room configuration for extended positions.",
        set_room_configuration: "One LPCM 3D format must cover both the speaker mask and the active location count. Leave the count blank without locations. Measure axis maxima from the listener in decimetres, with X to the right, Y forward and Z up.",
        set_speaker_locations: "Use one active speaker per channel. Coordinates are fractions of the room maxima in steps of 1/64. Unnamed speakers require coordinates.",
    };
    const unassignedVics = [0, 128, ...Array.from({length:36}, (_, i) => 220 + i)];
    const otherVideoModes = () => unassignedVics.map(code => ({
        code, name: code + " · Other · unassigned code · offline draft only",
    }));
    const videoSlot = op => op === "add_video_mode" || op === "set_video_mode";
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
            return checkGroup(label, catalog.established.map(t => [t, t.replace("@", " · ") + " Hz"]), initial || []);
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
            let changed = false;
            function add(row) {
                const keys = schema.keys;
                const keyTypes = schema.item.type === "tuple" ? schema.item.items :
                    keys.map(key => schema.item.fields[key]);
                const readouts = keys.map((key,i) => {
                    const item = Array.isArray(row) ? row[i] : row?.[key];
                    return generator(key, {...keyTypes[i], required:true}, ctx, item);
                });
                const line = node("div", {class:"ew-data-row"}, ...readouts.map(f => f.el));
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
                update();
            }
            function update() {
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
                add(null); changed = true;
                wrap.lastElementChild.querySelector("input,select").focus();
                wrap.dispatchEvent(new Event("change", {bubbles:true}));
            });
            group.append(wrap, more);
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
            control = choices([["", empty], ...values], seeded ? initial : "");
        } else if (["set_localized_strings","add_localized_table"].includes(operation) &&
                   ["manufacturer","model","serial"].includes(name)) {
            control = node("textarea", {rows:2, spellcheck:false, value:initial ?? "", dir:"auto"});
        } else if (kind === "hex") {
            control = node("textarea", {rows:2, spellcheck:false, placeholder:"Hexadecimal bytes", value:initial ?? ""});
        } else {
            const mode = kind === "float" ? "decimal" : kind === "int" ? "numeric" : "text";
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
        const originalInput = control.value;
        const read = () => {
            const str = control.value;
            if (operation === "set_localized_strings") return str === originalInput ? undefined : str;
            if (!str.trim() && kind !== "list") {
                if (required && schema.nullable) return null;
                if (required && kind === "hex" && name === "flags_hex") return "";
                if (required) invalid(control, label + " is required.");
                return undefined;
            }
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
                if (name !== "record_index") part.control.value = positions ? String(positions.includes(name)) : "";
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
        const {payload, offset} = ctx.otherAudio;
        const el = node("div", {class:"ew-fields", oninput:clearGroupError},
            hint("Enter three decimal bytes from 0 to 255. New or changed unsupported formats are for offline drafts only."));
        const parts = [0,1,2].map(i => {
            const start = offset + i * 2;
            const initial = start < payload.length ? parseInt(payload.slice(start,start+2),16) : undefined;
            const part = generator("byte_"+(i+1), {type:"int",required:true}, ctx, initial);
            el.append(part.el);
            return part;
        });
        return {el, read:() => {
            const bytes = parts.map(part => {
                const value = part.read();
                if (value < 0 || value > 255) invalid(part.control,"Enter a decimal byte from 0 to 255.");
                return value;
            });
            const code = (bytes[0] >> 3) & 15;
            const name = audioName(ctx.catalog, code, bytes[2] >> 3);
            if (name) invalid(parts[code === 15 ? 2 : 0].control,"Use the audio format controls for "+name+".");
            const sad = bytes.map(value => value.toString(16).padStart(2,"0")).join("");
            const data = payload.slice(0,offset) + sad + payload.slice(offset+6);
            if (data.length > 62) throw new Error("This audio list is full.");
            return {...ctx.fixed, wire:(0x20 + data.length / 2).toString(16) + data};
        }};
    }

    function audioControls(ctx, parts, el) {
        const current = ctx.current || {};
        const flags = node("fieldset", {class:"ew-fields"});
        let options, lastCode, lastExt;
        const rawFlags = parts.format_flags.control;
        const format = parts.format_code, extension = parts.format_code_extension;
        format.el.after(extension.el);
        const update = () => {
            const code = Number(format.control.value || current.format_code);
            const ext = code === 15 ? Number(extension.control.value || current.format_code_extension) : null;
            if (code === lastCode && ext === lastExt) return;
            // The same numeric bits can mean unrelated features in another codec.
            if (lastCode !== undefined) rawFlags.value = "";
            lastCode = code;
            lastExt = ext;
            rawFlags.placeholder = code === current.format_code && ext === current.format_code_extension &&
                current.format_flags != null ? "Current " + current.format_flags : "Default 0";
            const keys = Object.keys(ctx.catalog.audio_codec_flags[ext] || {});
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
        el.append(flags);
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

    function listDestination(ctx) {
        const {operation, fixed = {}, ext, collection} = ctx;
        const did = operation === "add_displayid_timing" ||
            (operation === "program_timing" && fixed.target === "displayid");
        const audio = operation === "add_audio_format";
        if (!ext || fixed.y420_only || (!did && !audio && operation !== "add_video_mode") ||
            ["create","record_index","index","position","replace_index"].some(key => Object.hasOwn(fixed,key))) {
            return null;
        }
        const records = collection == null ? ext.records : ext.records[collection].children;
        const type7 = did && ext.decoded.version_major === 2;
        const tag = did ? (type7 ? 34 : 3) : (audio ? 1 : 2);
        const stride = did ? 20 : (audio ? 3 : 1);
        const control = choices([["","Automatic"],["new","New list"]], "");
        control.dataset.field = "list_target";
        for (const r of records) {
            if (r.tag !== tag || did && !(type7 ? [0,1,2,9,10] : [0,1]).includes(r.revision)) continue;
            const count = r.payload.length / (2 * stride);
            if (!Number.isInteger(count)) continue;
            const full = !did && (count + 1) * stride > 31;
            const name = "Record " + (r.index + 1) + " · " + count + (count === 1 ? " entry" : " entries");
            const item = option(r.index, name + (full ? " · full" : ""));
            item.disabled = full;
            control.append(item);
        }
        return {el:labelled("Destination list", control), control, read:() => {
            if (control.selectedIndex < 0 || control.selectedOptions[0].disabled) {
                invalid(control,"Select a destination list.");
            }
            if (control.value === "new") return {create:true};
            return control.value ? {record_index:Number(control.value)} : {};
        }};
    }

    function genericForm(ctx) {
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
                "Use a manufacturer OUI such as 01-23-45. A single enclosure requires a pixel multiplier of 1–255, even with zero bezels." :
                "Enter three uppercase letters for the manufacturer."));
            el.append(hint("The serial number must be positive. Each bezel width in pixels equals its value times the pixel multiplier divided by 10."));
        }
        const extensions = operation === "copy_extensions";
        if (operation === "copy_resolutions" || operation === "resolve_defaults" || extensions) {
            const file = node("input", {type:"file", accept:extensions ? ".inf,.dat" : ".bin,.dat,.txt,.csv,.inf,.hex,.edid,.exe"});
            if (operation === "resolve_defaults" || extensions) {
                const field = labelled(extensions ? "Extension-only INF or DAT file" : "CRU override file", file);
                field.classList.add("ew-wide");
                el.append(hint(extensions ?
                    "Choose a file with complete extension blocks and no base block. Each block must match the "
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
            el.append(labelled(labelOf("source"),file), labelled("Name and serial text",match),
                hint("Text always comes from this display. Matching omits a field if the source leaves it out."));
            return {el, read:async () => {
                const data = new FormData();
                if (!file.files.length) invalid(file,"Select an EDID file to import.");
                data.set("file",file.files[0]);
                const matchDescriptors = match.value === "true";
                const result = await shell.workspace.request("/api/import", {method:"POST",body:data});
                return {source:result.edid_hex, match_descriptors:matchDescriptors};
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
            if (name === "y420_only" && operation.endsWith("_video_mode")) continue;
            if (destination && (name === "create" || name === "record_index")) continue;
            if (name === "codec_flags" || name === "layout" && operation === "set_speaker_allocation") continue;
            if (operation === "set_colorimetry" && /^md[123]$/.test(name) && !current[name]) continue;
            if (operation === "set_colorimetry" && name === "allow_unassigned" &&
                current.md1 && current.md2 && current.md3) continue;
            if (name === "h_blanking" && spec.params.h_blank || name === "v_blanking" && spec.params.v_blank) continue;
            if (name === "manual" || name === "polarity" && operation === "add_resolution_preset") continue;
            if (ctx.omit?.includes(name)) continue;
            if (operation === "set_base_features" && !doc.base.features?.video_input?.is_digital &&
                ["digital_interface","digital_bit_depth","dfp_compatible"].includes(name)) continue;
            if (operation === "set_base_features" && doc.base.features?.video_input?.is_digital &&
                ["analog_level","blank_to_black_setup","separate_sync","composite_sync","sync_on_green","serration"].includes(name)) continue;
            if (name === "create" && ctx.hideCreate) continue;
            if (name === "record_index" && ctx.hideRecord) continue;
            if (["digital_interface","digital_bit_depth","preferred_timing_native","continuous_frequency","model_year"]
                .includes(name) && doc.base.edid_revision < 4 && operation === "set_base_features") continue;
            if (["dfp_compatible","default_gtf"].includes(name) && doc.base.edid_revision >= 4) continue;
            if (name === "gamma_unspecified" && operation === "set_base_features" && doc.base.edid_revision < 3) continue;
            if (name === "clear_luminance" && ctx.ext?.decoded?.version_major === 1) continue;
            if (!field.required) optional = true;
            const start = initial[name] ?? (field.required ? current[name] : undefined);
            const part = generator(name, field, ctx, start);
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
        if (operation === "set_hdmi_vics") parts.vics.control.placeholder = "1, 2, 3";
        if (videoSlot(operation)) {
            const select = parts.vic.control;
            const notice = hint("Choose a defined VIC before normal export or device use.");
            el.append(notice);
            const update = () => {
                const vic = select.value === "" ? current.vic : Number(select.value);
                parts.native.el.hidden = vic != null && !canBeNative(vic);
                if (parts.native.el.hidden) parts.native.control.value = "";
                notice.hidden = !unassignedVics.includes(vic);
            };
            select.addEventListener("change", update);
            update();
        }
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
        if (operation === "set_colorimetry" && parts.allow_unassigned) {
            const allow = parts.allow_unassigned;
            const absent = ["md1","md2","md3"].filter(name => !current[name]);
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
                slot.el.hidden = destination.control.value === "new";
            });
        }
        if (operation === "set_localized_strings") el.append(hint("Clear a field to remove its text."));
        else if (operation === "add_localized_table") el.append(hint(
            "Use a language code such as ENG or FRA. Leave language and country blank for a neutral entry."));
        else if (optional) el.append(hint("Only filled fields are sent. An asterisk marks a required value."));
        return {el, read:() => {
            const params = {...fixed, ...destination?.read()};
            for (const [name,part] of Object.entries(parts)) {
                if (part.el.hidden) {
                    if (name === "channels" && operation === "add_audio_format") params.channels = null;
                    continue;
                }
                const value = part.read();
                if (value !== undefined) params[name] = value;
            }
            return videoSlot(operation) ? videoParams(params) : params;
        }};
    }

    function timingForm(ctx) {
        const {fixed, catalog, timing: destination, copiedTiming, ext} = ctx;
        // Copy the signal. The selected slot determines clock precision and metadata.
        const t = copiedTiming ?? destination;
        const did = fixed.target === "displayid";
        const replace = fixed.replace_index != null;
        const type7 = did && (replace ? destination.timing_type === 7 : ext?.decoded?.version_major === 2);
        const manual = ["manual", "manual-vtotal"];
        const method = choices(Object.entries(catalog.timing_methods), t ? "manual" : "automatic-pc");
        method.dataset.field="method";
        const scan = choices([["p","Progressive"],["i","Interlaced"]], t?.interlaced ? "i" : "p");
        scan.dataset.field="scan";
        const rateSource = choices([
            ["refresh_hz","Vertical rate (Hz)"], ["pixel_clock_khz","Pixel clock (kHz)"],
            ["h_rate_khz","Horizontal rate (kHz)"],
        ], t ? "pixel_clock_khz" : "refresh_hz");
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
            refresh_hz: input("refresh_hz","Vertical rate (Hz)",t ? rateInput(t.refresh_rate) : "",false),
            pixel_clock_khz: input("pixel_clock_khz",labelOf("pixel_clock_khz"),clock),
            h_rate_khz: input("h_rate_khz","Horizontal rate (kHz)",
                t ? rateInput(t.pixel_clock_khz/(t.h_active+(t.h_blanking ?? t.h_blank))) : "",false),
        };
        const ratesLabel = labelled("Calculate from", rateSource);
        const clockMode = choices([["keep","Keep entered pixel clock"],["adjust","Trim clock to target refresh"]]);
        clockMode.dataset.field = "adjust_pixel_clock";
        const clockModeLabel = labelled("After calculating vertical total", clockMode);
        const reduced = node("input", {type:"checkbox"});
        const optimized = node("label",{class:"ew-toggle"}, reduced, "Use 1000/1001 video rate");
        const polarityDefault = replace && destination.h_sync_positive != null && destination.v_sync_positive != null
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
            const unit = choices([["total","Total"],["blanking","Blanking"],["back_porch","Back porch"]],"total");
            unit.dataset.field=axis+"_constraint";
            const amount = input(axis+"_total","Total",t ? Number(count.control.value)+blank : null);
            timingUnit(unit, amount.control, count.control, f.control, s.control, () => {
                amount.el.querySelector("span").textContent = unit.selectedOptions[0].text;
                amount.control.setAttribute("aria-label",unit.selectedOptions[0].text);
                amount.control.dataset.field = axis+"_"+unit.value;
            });
            const unitLabel = labelled("Specify",unit);
            const el = node("fieldset",{class:"ew-axis"},
                node("legend",{},i ? "Vertical · lines" : "Horizontal · pixels"),
                f.el,s.el,labelled("Sync polarity",sign),unitLabel,amount.el);
            return {el, axis, front:f.control, sync:s.control, sign, style:unit, size:amount.control, update:solve => {
                amount.el.hidden = unitLabel.hidden = Boolean(i && solve);
            }, read:(params,solve) => {
                params[axis+"_front_porch"] = f.read();
                params[axis+"_sync_width"] = s.read();
                if (!sign.value) invalid(sign,"Choose the " + (i ? "vertical" : "horizontal") + " sync polarity.");
                params[axis+"_sync_positive"] = sign.value === "+";
                if (!(i && solve)) params[axis+"_"+unit.value] = amount.read();
            }};
        });
        const geometry = node("div",{class:"ew-axes"},...axes.map(x=>x.el));
        const fields = node("div",{class:"ew-fields"},labelled("Calculation",method),labelled("Scan",scan),
            w.el,h.el,ratesLabel,...Object.values(rates).map(v => v.el),clockModeLabel,exactLabel,optimized,geometry);
        const list = did ? listDestination(ctx) : null;
        if (list) fields.prepend(list.el);
        const extras = {};
        const revision = destination?.revision & 7;
        const identifiers = did ? ["preferred","ycbcr420"] : ["h_image_size_mm","v_image_size_mm"];
        for (const name of identifiers) {
            if (did && name === "ycbcr420" && (!type7 || replace && revision<2)) continue;
            if (did && name === "preferred" && replace && revision>=2) continue;
            const copyPreference = ctx.pasteFlags && name === "preferred" &&
                copiedTiming.timing_type != null && (copiedTiming.revision & 7) < 2;
            const part = generator(name, catalog.operations.program_timing.params[name],ctx,
                copyPreference ? copiedTiming.preferred : destination?.[name]);
            if (did && !replace) part.control.options[0].text = "Default · No";
            if (!did && !replace) part.control.placeholder = "From this display";
            fields.append(part.el);
            extras[name] = part;
        }
        if (copiedTiming) {
            fields.prepend(hint(ctx.pasteFlags ?
                "A dialog paste uses the copied signal and compatible borders, stereo, picture aspect and preference. Check the destination’s image size and color flags." :
                replace ?
                "Review the copied timing and sync polarity. The selected slot keeps its display settings and references." :
                "This creates a new timing from the copied geometry. Check sync and image size. Source flags, borders, stereo and optional bytes are not copied."));
            if (alignFront) fields.prepend(hint(
                "Paste rounded the vertical front porch from "+t.v_front_porch+" to "+(t.v_front_porch-1)+
                " lines per frame to fit whole lines per field. The vertical total stays the same."));
            if (clock !== t.pixel_clock_khz) fields.prepend(hint(
                "The copied "+t.pixel_clock_khz+" kHz clock rounds up to "+clock+" kHz in this format’s 10 kHz steps."));
        }
        const info = hint("");
        const update = () => {
            const solve = method.value === "manual-vtotal";
            const direct = method.value === "manual";
            const source = direct ? rateSource.value : "refresh_hz";
            if (did && !replace) {
                const index = fixed.record_index ?? list?.read().record_index;
                const flags = index == null ? null : ext.records[index].revision & 7;
                if (extras.preferred) extras.preferred.el.hidden = flags != null && flags >= 2;
                if (extras.ycbcr420) extras.ycbcr420.el.hidden = flags != null && flags < 2;
            }
            ratesLabel.hidden = !direct;
            clockModeLabel.hidden = !solve;
            geometry.hidden = !manual.includes(method.value);
            optimized.hidden = method.value !== "cvt-rb2";
            exactLabel.hidden = !["exact","exact-reduced"].includes(method.value);
            axes.forEach(part => part.update(solve));
            for (const [key, column] of Object.entries(rates))
                column.el.hidden = key !== source && !(solve && key === "pixel_clock_khz");
            info.textContent = (scan.value === "i" ? "Enter full-frame vertical counts and the field rate. " : "") +
                (scan.value === "i" && !did && manual.includes(method.value) ?
                    "Use even vertical front porch and sync counts, and an odd vertical total. " : "") +
                (solve ? "The pixel clock and vertical rate determine the vertical total. " : "") +
                (direct && t && !copiedTiming && source === "pixel_clock_khz" ?
                    "Changing scan keeps the vertical rate until you edit the clock or choose a rate source. " : "") +
                "Clock steps are " + (type7 ? "1" : "10") +
                " kHz. Review the encoded timing before accepting.";
        };
        list?.control.addEventListener("change",update);
        update();
        fields.append(info);
        const transition = timingTransition({
            method, driver:rateSource, width:w.control, height:h.control, scan, axes, update,
            rates:Object.fromEntries(Object.entries(rates).map(([key, field])=>[key, field.control])),
            initial:copiedTiming ? null : t,
            dependencies:[clockMode, reduced, exactSync, list?.control].filter(Boolean),
        });
        const lockTiming = flag => { method.disabled = rateSource.disabled = scan.disabled = flag; };
        return {el:fields, transition, lockTiming, read:() => {
            const params = {...fixed,...list?.read(),method:method.value,
                width:w.read(),height:h.read(),interlaced:scan.value==="i"};
            const solve = method.value === "manual-vtotal";
            const source = method.value === "manual" ? rateSource.value : "refresh_hz";
            if (source === "refresh_hz") params.refresh_hz = rates.refresh_hz.read();
            if (manual.includes(method.value)) {
                params.manual = {};
                axes.forEach(axis => axis.read(params.manual,solve));
                if (source !== "refresh_hz") params.manual[source] = rates[source].read();
                if (solve) params.manual.pixel_clock_khz = rates.pixel_clock_khz.read();
                if (solve && clockMode.value === "adjust") params.manual.adjust_pixel_clock = true;
            }
            if (!exactLabel.hidden && exactSync.value) params.polarity = [...exactSync.value].map(v=>v==="+");
            if (!optimized.hidden && reduced.checked) params.video_optimized = true;
            if (ctx.pasteFlags) {
                // Both DisplayID families share the stereo encoding. Base EDID
                // codes 0 and 1 denote mono. Other codes cannot cross formats.
                const fromDid = t.timing_type != null;
                const sourceStereo = t.stereo_mode ?? t.stereo;
                const name = did ? "stereo" : "stereo_mode";
                if (fromDid && did && params.width === t.h_active && params.height === t.v_active)
                    params.aspect_code = t.aspect_code;
                if (fromDid === did) params[name] = sourceStereo;
                else if (fromDid ? sourceStereo === 0 : sourceStereo < 2) params[name] = 0;
                if (!did) {
                    params.h_border = t.h_border ?? 0;
                    params.v_border = t.v_border ?? 0;
                }
            }
            for (const [name,part] of Object.entries(extras)) {
                if (part.el.hidden) continue;
                const value = part.read();
                if (value !== undefined) params[name] = value;
            }
            return params;
        }};
    }

    // Rate inputs round up to the next clock tick. Rounding the displayed rate
    // up as well can add a tick or shorten a calculated vertical total.
    const rateInput = value => Math.floor(value * 1e8) / 1e8;
    function timingUnit(style, size, count, front, sync, label) {
        let previous = style.value;
        style.addEventListener("change", () => {
            if (size.value.trim() || size.validity.badInput) {
                const read = el => /^\d+$/.test(el.value.trim()) ? Number(el.value) : NaN;
                const offsets = {total:read(count), blanking:0, back_porch:-read(front)-read(sync)};
                const value = read(size) - offsets[previous] + offsets[style.value];
                if (!Number.isSafeInteger(value) || value < 0) {
                    style.value = previous;
                    size.setCustomValidity("Complete the dimensions and porches before changing this unit.");
                    size.reportValidity();
                    size.setCustomValidity("");
                    return;
                }
                size.value = String(value);
            }
            previous = style.value;
            label();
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

    async function calculateTiming(operation) {
        const {data} = await shell.workspace.prepare([operation]);
        const index = operation.extension ?? operation.params.extension_index;
        const t = encodedTiming(data.document, index, operation.params);
        if (!t || !data.review.can_draft)
            throw new Error(data.review.draft_errors?.join(" ") || "Correct the timing before changing inputs.");
        return t;
    }

    // CRU DetailedResolutionClass::UpdateInterlaced and UpdateInterlacedRate.
    // This form already uses full-frame heights, including for ultrawide DTDs.
    function scanParameters(p, t, interlaced, keepRate) {
        const manual = p.manual;
        const height = t.frame_v_active ?? t.v_active;
        let front = t.frame_v_front_porch ?? t.v_front_porch;
        let sync = t.frame_v_sync_width ?? t.v_sync_width;
        let back = (t.frame_v_blanking ?? t.v_blank) - front - sync;
        if (height === 1080 && front === 4 && sync === (interlaced ? 5 : 10) && back === (interlaced ? 36 : 31)) {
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
        manual.v_front_porch = front;
        manual.v_sync_width = sync;
        if ("v_total" in manual) manual.v_total = height + front + sync + back;
        if ("v_blanking" in manual) manual.v_blanking = front + sync + back;
        if ("v_back_porch" in manual) manual.v_back_porch = back;
        // A newly opened CRU timing holds its vertical frequency. Explicitly
        // chosen horizontal or pixel-clock inputs keep driving the signal.
        if (keepRate && p.method === "manual" && "pixel_clock_khz" in manual) {
            p.refresh_hz = rateInput(t.refresh_rate);
            delete manual.pixel_clock_khz;
        }
        if (interlaced && p.refresh_hz < 45) p.refresh_hz *= 2;
    }

    // Read the previous calculation before switching its inputs. The caller
    // checks that the form and document still match before accepting a result.
    function timingTransition({method, driver, width, height, scan, rates, axes, update,
                               ready = () => true, initial = null, dependencies = []}) {
        const readScan = () => scan.type === "checkbox" ? scan.checked : scan.value === "i";
        const setScan = value => {
            if (scan.type === "checkbox") scan.checked = value;
            else scan.value = value ? "i" : "p";
        };
        let mode = method.value, source = driver.value, current = initial;
        let started = Boolean(initial), keepRate = Boolean(initial), interlaced = readScan(), alternate = null;
        const controls = [width, height, ...Object.values(rates), ...dependencies];
        for (const {front,sync,sign,size} of axes) controls.push(front, sync, sign, size);
        for (const control of controls) control.addEventListener("input", () => {
            current = alternate = null;
            interlaced = readScan();
            if (control === rates.pixel_clock_khz) keepRate = false;
        });
        const vertical = axes[1];
        vertical.style.addEventListener("change", () => { alternate = null; });
        const swapped = [vertical.front, vertical.sync, vertical.size, ...Object.values(rates)];
        const capture = () => ({current, values:swapped.map(el=>el.value)});

        return event => {
            const switching = event.target === scan;
            if (!switching && event.target !== method && event.target !== driver) return;
            const next = method.value, selected = driver.value, requested = readScan();
            if (next === mode && selected === source && requested === interlaced) return;
            if (switching && requested && Number(height.value) % 2 === 1) {
                setScan(interlaced);
                throw new Error("Interlaced scanning requires an even full-frame height.");
            }
            const direct = mode === "manual", solve = mode === "manual-vtotal";
            const toManual = next === "manual" || next === "manual-vtotal";
            const needsSignal = switching ? direct || solve :
                direct ? !current && (toManual || source !== "refresh_hz") : toManual;
            const previous = switching && capture();
            const finish = () => {
                if (event.target === driver) keepRate = false;
                alternate = previous;
                setScan(interlaced = requested);
                method.value = mode = next;
                driver.value = source = selected;
                update();
            };
            if (switching && alternate) {
                swapped.forEach((el,i)=>{ el.value = alternate.values[i]; });
                current = alternate.current;
                return finish();
            }
            // Incomplete new rows have no signal to convert yet.
            const required = [width, height, rates[direct ? source : "refresh_hz"]];
            if (solve) required.push(rates.pixel_clock_khz);
            if (direct || solve) for (const a of axes) {
                required.push(a.front, a.sync, a.sign);
                if (!solve || a.axis === "h") required.push(a.size);
            }
            if (!needsSignal || !ready() || (!started && required.some(el=>!el.value && !el.validity.badInput))) {
                if (!direct || next !== "manual") current = null;
                const rate = Number(rates.refresh_hz.value);
                if (switching && requested && !direct && rate > 0 && rate < 45) rates.refresh_hz.value = rate * 2;
                return finish();
            }
            setScan(interlaced);
            method.value = mode;
            driver.value = source;
            return async (operation, check) => {
                if (switching) {
                    const before = current || await calculateTiming(operation);
                    check();
                    scanParameters(operation.params, before, requested, keepRate);
                }
                const t = await calculateTiming(operation);
                return () => {
                    const ht = t.h_active + (t.h_blanking ?? t.h_blank);
                    width.value = t.h_active;
                    height.value = t.frame_v_active ?? t.v_active;
                    rates.pixel_clock_khz.value = t.pixel_clock_khz;
                    rates.h_rate_khz.value = rateInput(t.pixel_clock_khz / ht);
                    rates.refresh_hz.value = rateInput(t.refresh_rate);
                    if (switching) {
                        const p = operation.params;
                        if (solve || source === "refresh_hz") rates.refresh_hz.value = p.refresh_hz;
                        if (solve) rates.pixel_clock_khz.value = p.manual.pixel_clock_khz;
                        if (direct && source === "h_rate_khz") rates.h_rate_khz.value = p.manual.h_rate_khz;
                    }
                    for (const {axis,front,sync,sign,size,style} of axes) {
                        const v = axis === "v";
                        const count = Number((v ? height : width).value);
                        const blank = v ? t.frame_v_blanking ?? t.v_blank : t.h_blanking ?? t.h_blank;
                        front.value = v ? t.frame_v_front_porch ?? t.v_front_porch : t.h_front_porch;
                        sync.value = v ? t.frame_v_sync_width ?? t.v_sync_width : t.h_sync_width;
                        sign.value = t[axis+"_sync_positive"] ? "+" : "-";
                        const offsets = {total:count, blanking:0, back_porch:-front.value-sync.value};
                        size.value = blank + offsets[style.value];
                    }
                    current = t;
                    started = true;
                    finish();
                };
            };
        };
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

    shell.editorFields = Object.freeze({node,button,choices,option,hint,labelled,title,pretty,labelOf,pictureAspects,audioName,
        otherVideoModes, videoParams,
        timingUnit, timingTransition, encodedTiming,
        listDestination,
        form:ctx=>ctx.plan ? planForm() : ctx.operation === "program_timing" ? timingForm(ctx) : genericForm(ctx)});
})();
