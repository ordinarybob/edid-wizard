/* Bind only controls that belong to the loaded document. Never derive writes from display text. */
(() => {
    "use strict";
    const api = window.EDIDWIZ ||= {};
    const field = id => document.getElementById("mod-" + id);
    const panels = document.getElementById("mod-panels");
    const list = (selector, root = panels) => Array.from(root.querySelectorAll(selector));
    const subforms = ["video", "audio", "resolution"];

    function toggle(header, collapsed) {
        header.classList.toggle("collapsed", collapsed);
        header.setAttribute("aria-expanded", String(!collapsed));
    }

    function collapse(value) {
        for (const header of list(".mod-section-header")) toggle(header, value);
    }

    function fail(input, text, owner = input) {
        const header = input.closest(".mod-section")?.querySelector(".mod-section-header");
        if (header) toggle(header, false);
        const panel = input.closest("details");
        if (panel) panel.open = true;
        owner.setAttribute("aria-invalid", "true");
        input.focus();
        if (owner !== input) throw new Error(text);
        const name = input.getAttribute("aria-label") || input.labels?.[0]?.textContent.trim() || input.id;
        throw new Error(`${name}: ${text}`);
    }

    function numeric(input, integer = true) {
        const value = input.tagName === "SELECT" ? Number(input.value) : input.valueAsNumber;
        if (!input.value || !Number.isFinite(value) || (integer && !Number.isSafeInteger(value))) {
            fail(input, integer ? "Enter a whole number." : "Enter a number.");
        }
        if (!input.validity.valid) fail(input, input.validationMessage);
        return value;
    }

    function get(input, kind) {
        if (input.type === "checkbox") return input.checked;
        if (input.type === "text") {
            if (!input.validity.valid) fail(input, input.validationMessage);
            if (!input.value && kind !== "optional") fail(input, "Enter a value.");
            return input.value;
        }
        return numeric(input, kind !== "float");
    }

    function fingerprint(input) {
        return input.type === "checkbox" ? input.checked : input.validity.badInput ? null : input.value;
    }

    function operation(type, params, extension) {
        return extension == null ? {type, params} : {type, params, extension};
    }

    api.createWorkspaceFields = function ({run, notify, edited, reviewAndApply, ui, catalog}) {
        const values = new Map();
        const sections = new Map();
        let selected = null;
        let activeForm = null;
        let submitting = false;
        let videoModes = [];
        const changed = input => values.has(input) && !input.disabled && values.get(input) !== fingerprint(input);

        function bind(input, value) {
            if (input.type === "checkbox") input.checked = !!value;
            else input.value = value ?? "";
            input.disabled = false;
            values.set(input, fingerprint(input));
        }

        function bindOperation(name, entries, extension = null, defaults = {}, transform = null) {
            const controls = entries.map(([id, key, value, kind]) => {
                const input = typeof id === "string" ? field(id) : id;
                bind(input, value);
                return {input, key, kind};
            });
            sections.set(controls, () => {
                const modified = controls.filter(c => changed(c.input));
                if (!modified.length) return null;
                const params = {...defaults};
                for (const {input, key, kind} of modified) {
                    const cleared = input.value === "" && !input.validity.badInput;
                    if (name === "set_hdmi_latency" && cleared) {
                        (params.unknown ??= []).push(key.replace(/_ms$/, ""));
                    } else if (kind === "gamma" && cleared) params.gamma_unspecified = true;
                    else params[key] = get(input, kind === "gamma" ? "float" : kind);
                }
                if (transform) transform(params);
                return operation(name, params, extension);
            });
        }

        const standardSizes = [];
        function standardTimings(base, issue) {
            const first = base.edid_revision < 3 ? "1:1" : "16:10";
            const rows = Array.from({length: 8}, (_, index) => {
                const row = base.standard_timings[index];
                const controls = ["hactive", "aspect", "refresh"].map(part => field(`std-timing-${index}-${part}`));
                const [width, aspect, rate] = controls;
                aspect.options[0].value = first;
                aspect.options[0].text = first;
                bind(width, row?.h_active);
                bind(aspect, row?.aspect_ratio ?? first);
                bind(rate, row?.refresh_rate);
                const mode = field("std-timing-" + index + "-mode");
                const height = field("std-timing-" + index + "-height");
                standardSizes[index] ??= api.editorFields.standardSize(mode,width,height,aspect,rate,true);
                standardSizes[index]();
                values.set(height, fingerprint(height));
                return [...controls, height];
            });
            if (issue) {
                const body = field("standard-timings-body");
                for (const input of list("input,select", body)) input.disabled = true;
                body.prepend(ui.node("p", issue.message, "workspace-warning mod-record-choice"));
                return;
            }
            sections.set(rows, () => {
                if (!rows.flat().some(changed)) return null;
                const timings = [];
                for (const [width, aspect, rate, height] of rows) {
                    if (!height.validity.valid) fail(height, height.validationMessage);
                    if (!width.value && !rate.value && !width.validity.badInput && !rate.validity.badInput) {
                        if (changed(aspect)) fail(width, "Specify width and refresh rate for this aspect ratio.");
                        continue;
                    }
                    timings.push([numeric(width), aspect.value, numeric(rate)]);
                }
                return operation("set_standard_timings", {timings});
            });
        }

        function bindDescriptor(base, tag, name, entries, defaults = {}) {
            const warning = api.baseDescriptorConflict(base, tag);
            if (!warning) return bindOperation(name, entries, null, defaults);
            // Show the parser's first value, but leave these controls disabled and out of the edit plan.
            for (const [id, , value] of entries) field(id).value = value ?? "";
            field(entries[0][0]).closest(".mod-field").before(
                ui.node("p", warning, "workspace-warning mod-record-choice"));
        }

        function baseFields(base, propertyText, timingIssues) {
            for (const section of ["base-identity", "established-timings", "standard-timings", "detailed-timings"]) {
                field(section).hidden = false;
            }
            bindOperation("set_manufacturer_id", [["manufacturer-id", "manufacturer_id", base.manufacturer_id]]);
            bindOperation("set_model_code", [["model-code", "model_code", base.model_code]]);
            bindOperation("set_serial_number", [["serial-number", "serial", base.serial_number]]);
            bindDescriptor(base, 0xfc, "set_monitor_name", [["monitor-name", "name", propertyText.name]],
                base.monitor_name == null ? {create: true} : {});
            const features = base.features;
            if (features) {
                const entries = [
                    ["screen-width", "screen_width_cm", features.screen_width_cm],
                    ["screen-height", "screen_height_cm", features.screen_height_cm],
                    ["gamma", "gamma", features.gamma, base.edid_revision < 3 ? "float" : "gamma"],
                ];
                if (base.edid_revision === 4 && features.video_input.is_digital) {
                    const code = (parseInt(base.raw.slice(40, 42), 16) >> 4) & 7;
                    field("digital-bit-depth").querySelector('[value="7"]').hidden = code !== 7;
                    entries.push(["digital-bit-depth", "digital_bit_depth", code]);
                }
                bindOperation("set_base_features", entries);
            }
            if (base.display_range_limits) {
                const range = base.display_range_limits;
                field("range-limits").hidden = false;
                const entries = ["min-v-rate", "max-v-rate", "min-h-rate", "max-h-rate"].map(id => {
                    field(id).max = base.edid_revision === 4 ? "510" : "255";
                    const key = id.replaceAll("-", "_") + (id.includes("-v-") ? "_hz" : "_khz");
                    return [id, key, range[key]];
                });
                const clock = field("max-pixel-clock");
                clock.min = clock.step = range.timing_support === 4 ? "0.25" : "10";
                entries.push(["max-pixel-clock", "max_pixel_clock_mhz", range.max_pixel_clock_mhz, "float"]);
                bindDescriptor(base, 0xfd, "set_display_range_limits", entries);
            }
            if (base.chromaticity) {
                field("chromaticity").hidden = false;
                const entries = [];
                for (const color of ["red", "green", "blue", "white"]) {
                    for (const axis of ["x", "y"]) {
                        const key = color + "_" + axis;
                        entries.push([`chrom-${color}-${axis}`, key, base.chromaticity[key], "float"]);
                    }
                }
                bindOperation("set_chromaticity", entries);
            }
            const existing = list("[data-timing]", field("est-timings-grid"));
            for (const input of existing) bind(input, base.established_timings.includes(input.dataset.timing));
            sections.set(existing, () => existing.some(changed) ? operation("set_established_timings", {
                timings: existing.filter(input => input.checked).map(input => input.dataset.timing),
            }) : null);
            standardTimings(base, timingIssues?.standard);
        }

        function singleRecord(cta, anchor, matches) {
            // Setters count every matching physical record, including malformed ones.
            if (cta.records.filter(matches).length < 2) return true;
            const group = field(anchor).closest(".mod-sub-section, .mod-section-body");
            const note = ui.node("p", "Multiple records match these settings. " +
                "Open Extensions and choose Edit on the intended record.", "workspace-warning mod-record-choice");
            group.querySelector(".mod-sub-title, .section-explainer").after(note);
            return false;
        }

        function updateDsc(toggle) {
            const wasEnabled = values.get(toggle);
            if (wasEnabled === false && selected.cta.hf_vsdb.dsc_max_chunk_code === 0) {
                // The same stored zero means 1 KiB with DSC on. Move the unchanged
                // value with the toggle without overwriting a manually edited size.
                const chunk = field("dsc-chunk-bytes");
                const baseline = toggle.checked ? "1" : "0";
                if (!changed(chunk)) chunk.value = baseline;
                values.set(chunk, baseline);
            }
            // Only an explicit switch off clears the transport fields. An existing
            // DSC-off record can still be edited as a separate offline draft.
            if (!wasEnabled) return;
            if (!toggle.checked && !selected.dscDraft) {
                selected.dscDraft = new Map();
                for (const id of ["dsc-max-slices", "dsc-chunk-bytes", "dsc-frl-rate"]) {
                    const input = field(id);
                    selected.dscDraft.set(input, input.value);
                    input.disabled = true;
                    input.value = values.get(input) === "" ? "" : "0";
                    input.removeAttribute("aria-invalid");
                }
            } else if (toggle.checked && selected.dscDraft) {
                for (const [input, value] of selected.dscDraft) {
                    input.disabled = false;
                    input.value = value;
                    if (!input.validity.valid) input.setAttribute("aria-invalid", "true");
                }
                delete selected.dscDraft;
            }
        }

        function hdmiFields(cta, index) {
            const forum = cta.hf_vsdb;
            if (forum?.version === 1) field("hf-vsdb").hidden = false;
            if (forum?.version === 1 && singleRecord(cta, "frl-rate", api.isForumRecord)) {
                bindOperation("set_max_frl_rate", [["frl-rate", "new_frl_rate", forum.max_frl_rate]], index);
                bindOperation("set_vrr_range", [
                    ["vrr-min", "min_hz", forum.vrr_min_hz], ["vrr-max", "max_hz", forum.vrr_max_hz],
                ], index, {min_hz: forum.vrr_min_hz, max_hz: forum.vrr_max_hz});
                bindOperation("set_max_tmds_character_rate",
                    [["hf-tmds-rate", "rate_mhz", forum.max_tmds_character_rate_mhz]], index);
                bindOperation("set_hdmi_forum_features", [
                    ["allm", "allm", forum.allm], ["fapa", "fapa", forum.fapa], ["dsc-1p2", "dsc_1p2", forum.dsc_1p2],
                ], index);
                bindOperation("set_dsc_max_slices", [["dsc-max-slices", "slices", forum.dsc_max_slices_code]], index);
                bindOperation("set_dsc_max_chunk_bytes", [["dsc-chunk-bytes", "chunk_kb", forum.dsc_max_chunk_kib]], index);
                bindOperation("set_dsc_frl_rate", [["dsc-frl-rate", "rate", forum.dsc_frl_rate]], index);
            }
            const hdmi = cta.hdmi_vsdb;
            if (!hdmi) return;
            field("hdmi-vsdb").hidden = false;
            if (!singleRecord(cta, "hdmi-address", r => r.tag === 3 && r.payload.startsWith("030c00"))) return;
            bindOperation("set_hdmi_physical_address", [["hdmi-address", "address", hdmi.source_physical_address]], index);
            bindOperation("set_hdmi_tmds_clock", [["hdmi-tmds-clock", "clock_mhz", hdmi.max_tmds_clock_mhz]], index);
            bindOperation("set_hdmi_deep_color", ["dc_30bit", "dc_36bit", "dc_48bit", "dc_y444"]
                .map(key => [key.replace("_", "-"), key, hdmi[key]]), index);
            bindOperation("set_hdmi_content_types", ["graphics", "photo", "cinema", "game"]
                .map(key => ["ct-" + key, key, hdmi["content_type_" + key]]), index);
            bindOperation("set_hdmi_latency", [
                ["lat-video", "video_ms", hdmi.video_latency_ms],
                ["lat-audio", "audio_ms", hdmi.audio_latency_ms],
                ["lat-i-video", "interlaced_video_ms", hdmi.interlaced_video_latency_ms],
                ["lat-i-audio", "interlaced_audio_ms", hdmi.interlaced_audio_latency_ms],
            ], index);
        }

        function capabilities(cta, index) {
            field("capabilities").hidden = false;
            const speakers = cta.speaker_allocation;
            if (speakers && singleRecord(cta, "speakers", r => r.tag === 4)) {
                bindOperation("set_speaker_allocation", ["fl_fr", "lfe", "fc", "bl_br", "bc", "flc_frc", "rlc_rrc"]
                    .map(key => ["spk-" + key.replaceAll("_", "-"), key, speakers[key]]), index);
            }
            const hdr = cta.hdr_static;
            if (hdr && singleRecord(cta, "hdr", r => r.tag === 7 && r.payload.startsWith("06"))) {
                bindOperation("set_hdr_static", [
                    ...["sdr", "hdr", "pq", "hlg"].map(key => ["hdr-" + key, "eotf_" + key, hdr["eotf_" + key]]),
                    ["hdr-metadata-type1", "metadata_type1", hdr.static_metadata_type1],
                    ["hdr-max-lum", "max_luminance_cd_m2", hdr.max_luminance_cd_m2, "float"],
                    ["hdr-max-avg-lum", "max_frame_avg_luminance_cd_m2", hdr.max_frame_avg_luminance_cd_m2, "float"],
                    ["hdr-min-lum", "min_luminance_cd_m2", hdr.min_luminance_cd_m2, "float"],
                ], index, {}, params => {
                    const low = params.min_luminance_cd_m2;
                    if (low == null) return;
                    const peak = params.max_luminance_cd_m2 ?? hdr.max_luminance_cd_m2;
                    if (!peak || low <= 0) {
                        fail(field("hdr-min-lum"), "Enter a positive minimum and specify peak luminance.");
                    }
                    // A new peak can round up by one CTA code (50 cd/m² maps to code 1).
                    // Reject only impossible values here. The server checks the exact encoded peak.
                    const upperPeak = params.max_luminance_cd_m2 == null ? peak : peak * 2 ** (1 / 32);
                    if (low > upperPeak / 100) {
                        fail(field("hdr-min-lum"), "Minimum luminance cannot exceed 1% of the encoded peak.");
                    }
                });
            }
            if (cta.colorimetry && singleRecord(cta, "colorimetry", r => r.tag === 7 && r.payload.startsWith("05"))) {
                bindOperation("set_colorimetry", ["bt2020_rgb", "bt2020_ycc", "dci_p3"]
                    .map(key => ["color-" + key.replace("_", "-"), key, cta.colorimetry[key]]), index);
            }
            const vc = cta.video_capability;
            if (vc && singleRecord(cta, "vc-ce", r => r.tag === 7 && r.payload.startsWith("00"))) {
                bindOperation("set_video_capability", [
                    ...["ce", "it", "pt"].map(key => ["vc-" + key, key + "_overunderscan", vc[key + "_overunderscan"]]),
                    ["vc-qs", "qs", vc.selectable_rgb_quantization], ["vc-qy", "qy", vc.selectable_ycc_quantization],
                ], index);
            }
            if (!speakers && !hdr && !cta.colorimetry && !vc) field("capabilities").hidden = true;
        }

        function removeButton(op, description) {
            const remove = ui.button("Remove", () => run(() => reviewAndApply([op])),
                "mod-btn mod-btn-small mod-btn-danger");
            remove.setAttribute("aria-label", "Remove " + description);
            return remove;
        }

        function media(cta, index) {
            field("video-modes").hidden = false;
            field("audio").hidden = false;
            for (const kind of ["audio", "video"]) {
                const {button} = subform(kind);
                const space = api.editorFields.ctaListSpace(selected.ctaExtension, null, kind);
                button.disabled = !space.available;
                button.title = button.disabled ? "No room in this CTA section for another " + kind + " entry." : "";
            }
            for (const mode of cta.video_data_block || []) {
                const row = ui.node("div", null, "workspace-list-row");
                const native = mode.native ? " · native" : "";
                const description = `VIC ${mode.vic} · ${mode.description || "unknown format"}${native}`;
                row.append(ui.node("span", description), removeButton(operation("remove_video_mode",
                    {vic: mode.vic, record_index: mode.record_index, index: mode.index}, index), description));
                field("video-list").append(row);
            }
            for (const item of cta.audio_data_block || []) {
                const row = ui.node("div", null, "workspace-list-row");
                const {description} = api.audioProfile(item);
                row.append(ui.node("span", description), removeButton(operation("remove_audio_format",
                    {record_index: item.record_index, index: item.index}, index), description));
                field("audio-list").append(row);
            }
        }

        function timing(item, index, target, extension) {
            const displayId = target === "displayid";
            const holder = displayId ? document.getElementById("displayid-timing-list") : field("dtd-list");
            const panel = ui.node("details", null, "workspace-timing");
            const name = target === "base" ? "Base" : target === "cta" ? "CTA" : "DisplayID";
            const height = item.frame_v_active || item.v_active;
            const unit = item.interlaced ? "i" : "p";
            const description = `${name} ${index + 1} · ${item.h_active}×${height}${unit} ${item.refresh_rate?.toFixed(3) ?? "?"} Hz`;
            panel.append(ui.node("summary", description));
            const fields = ui.node("div", null, "workspace-timing-grid");
            const controls = [];
            function add(key, label, min, max, step) {
                const input = ui.node("input");
                input.type = typeof item[key] === "boolean" ? "checkbox" : "number";
                input.id = `mod-${target}-${index}-${key}`;
                input.dataset.tooltipKey = key;
                let limit = key;
                if (displayId && input.type === "number") {
                    limit = key === "pixel_clock_khz" && item.timing_type === 1
                        ? "displayid_type_i_pixel_clock_khz" : "displayid_" + key;
                }
                input.dataset.limitKey = limit;
                if (step != null) input.step = step;
                if (min != null) input.min = min;
                if (max != null) input.max = max;
                const title = ui.node("label", label);
                title.htmlFor = input.id;
                title.append(input);
                fields.append(title);
                controls.push([input, key, item[key]]);
            }
            const clockStep = displayId && item.timing_type === 7 ? 1 : 10;
            add("pixel_clock_khz", "Clock (kHz)", clockStep, displayId ? 16777216 * clockStep : 655350, clockStep);
            for (const axis of ["h", "v"]) {
                const vertical = axis === "v";
                const prefix = vertical ? "V" : "H";
                add(axis + "_active", prefix + " active", 1, displayId ? 65536 : 4095);
                add(axis + (displayId ? "_blank" : "_blanking"), prefix + " blanking",
                    displayId ? 2 : 1, displayId ? 65536 : 4095);
                const dtdLimit = vertical ? 63 : 1023;
                add(axis + "_front_porch", prefix + " front porch", displayId ? 1 : 0, displayId ? 32768 : dtdLimit);
                add(axis + "_sync_width", prefix + " sync width", 1, displayId ? 65535 : dtdLimit);
                const polarity = axis + "_sync_positive";
                if (typeof item[polarity] === "boolean") add(polarity, prefix + " positive sync");
            }
            add("interlaced", "Interlaced");
            const defaults = displayId ? {index} : {index, target};
            bindOperation(displayId ? "set_displayid_timing" : "set_detailed_timing", controls, extension, defaults);
            const remove = operation(displayId ? "remove_displayid_timing" : "remove_detailed_timing", defaults, extension);
            panel.append(fields, removeButton(remove, description));
            holder.append(panel);
        }

        function displayIdFields(display, index) {
            const id = display.product_identity;
            if (id) {
                field("displayid-identity").hidden = false;
                const oui = display.version_major === 2;
                field("did-manufacturer").maxLength = oui ? 8 : 3;
                field("did-manufacturer").placeholder = oui ? "AA-BB-CC" : "ABC";
                field("did-model-year").min = oui ? 2015 : 2000;
                field("did-model-year").dataset.limitKey = oui ? "displayid_v2_model_year" : "did_model_year";
                field("did-model-string").pattern = oui ? "[ -~]*" : ".*";
                bindOperation("set_displayid_product_identity", [
                    ["did-manufacturer", "manufacturer", id.manufacturer],
                    ["did-product-code", "product_code", id.product_code],
                    ["did-serial", "serial_number", id.serial_number],
                    ["did-model-year", "model_year", id.model_year],
                    ["did-model-string", "model_string", id.model_string, "optional"],
                ], index);
            }
            if (display.timings.length) {
                field("displayid-timings").hidden = false;
                display.timings.forEach((row, n) => timing(row, n, "displayid", index));
            }
        }

        function defaults(form) {
            for (const element of list("input,select", form)) {
                element.disabled = false;
                element.removeAttribute("aria-invalid");
                if (element.type === "checkbox") element.checked = element.defaultChecked;
                else if (element.tagName === "SELECT") element.selectedIndex = 0;
                else element.value = element.defaultValue;
            }
        }

        function subform(kind) {
            const key = kind === "resolution" ? "res" : kind;
            return {key, button: field("add-" + kind + "-btn"), form: field("add-" + kind + "-form")};
        }

        const rates = field("add-audio-form").querySelector("[data-rate]").closest(".mod-checkbox-group");
        const depths = field("audio-bit-depths-group");
        const audioErrors = new Map([[rates, "Select a sample rate."], [depths, "Select an LPCM depth."]]);
        let lastAudioCodec;

        function clearAudioErrors(reset = false) {
            for (const [group, message] of audioErrors) {
                if (!group.hasAttribute("aria-invalid")) continue;
                if (!reset && !group.hidden && !group.querySelector(":enabled:checked")) continue;
                group.removeAttribute("aria-invalid");
                // A later display or service warning may already have replaced this message.
                if (document.getElementById("warning-text").textContent === message) notify("");
            }
        }

        function audioOptions() {
            const code = Number(field("audio-format").value);
            const ext = code === 15 ? Number(field("audio-format-ext").value) : null;
            const pcm = code === 1 || ext === 13;
            const channel = field("audio-channels");
            channel.disabled = [11, 12, 14].includes(ext);
            channel.max = ext === 13 ? "32" : "8";
            const flags = field("audio-flags");
            const codec = `${code}/${ext}`;
            if (codec !== lastAudioCodec) {
                flags.value = "";
                flags.removeAttribute("aria-invalid");
                lastAudioCodec = codec;
            }
            flags.max = ext ? "7" : "255";
            // Keep the user's checked rates for a switch back, but submit only this codec's rates.
            const mask = api.editorFields.audioRateMask(ext);
            list("[data-rate]", rates).forEach((input, bit) => {
                input.disabled = !(mask & (1 << bit));
                input.closest("label").hidden = input.disabled;
            });
            const visible = {
                "bit-depths": pcm,
                bitrate: code >= 2 && code <= 8,
                profile: code === 14,
                flags: !pcm && ext !== 15 && [9, 10, 11, 12, 13, 15].includes(code),
                level: ext === 11,
                fce: code === 15,
            };
            for (const [key, show] of Object.entries(visible)) {
                const group = field("audio-" + key + "-group");
                group.hidden = !show;
                for (const input of list("input,select", group)) input.disabled = !show;
            }
            clearAudioErrors();
        }

        function audioDraft() {
            const group = subform("audio").form;
            const code = numeric(field("audio-format"));
            const channel = field("audio-channels");
            const params = {
                ...selected.destination.read(),
                format_code: code,
                channels: channel.disabled ? null : numeric(channel),
                sample_rates_khz: list("[data-rate]:enabled:checked", group).map(input => Number(input.dataset.rate)),
            };
            if (!params.sample_rates_khz.length) fail(rates.querySelector("input:enabled"), audioErrors.get(rates), rates);
            if (!depths.hidden) {
                params.bit_depths = list("[data-bd]:checked", group).map(input => Number(input.dataset.bd));
                if (!params.bit_depths.length) fail(depths.querySelector("input"), audioErrors.get(depths), depths);
            }
            for (const [id, key] of Object.entries({
                "format-ext": "format_code_extension", bitrate: "max_bitrate_kbps",
                profile: "profile", flags: "format_flags", level: "level",
            })) {
                const input = field("audio-" + id);
                if (!input.disabled && (input.value || input.validity.badInput)) params[key] = numeric(input);
            }
            return operation("add_audio_format", params, selected.cta_index);
        }

        function nativeFlag() {
            const vic = Number(field("video-vic").value);
            const disabled = !vic || vic > 64;
            field("video-native").disabled = disabled;
            if (disabled) field("video-native").checked = false;
        }

        function filterVideo() {
            const text = field("video-search").value.toLowerCase().replaceAll("x", "×").trim();
            const select = field("video-vic");
            const previous = select.value;
            const options = videoModes.filter(row => row.name.toLowerCase().includes(text))
                .map(row => new Option(row.name, String(row.code)));
            if (!options.length) options.push(new Option("No matching video modes", ""));
            select.replaceChildren(...options);
            select.value = previous;
            nativeFlag();
        }

        function newTiming() {
            const target = field("res-target").value;
            return operation("add_resolution_preset", {
                width: numeric(field("res-width")), height: numeric(field("res-height")),
                refresh_hz: numeric(field("res-refresh"), false), method: field("res-method").value, target,
            }, target === "cta" ? selected.cta_index : null);
        }

        function draft() {
            if (activeForm === "audio") return audioDraft();
            if (activeForm === "resolution") return newTiming();
            return operation("add_video_mode", api.editorFields.videoParams({
                ...selected.destination.read(),
                vic: numeric(field("video-vic")), native: field("video-native").checked,
            }), selected.cta_index);
        }

        function closeForm() {
            if (!activeForm) return;
            const {button, form} = subform(activeForm);
            if (activeForm === "audio") clearAudioErrors(true);
            activeForm = null;
            defaults(form);
            form.hidden = true;
            button.setAttribute("aria-expanded", "false");
            button.focus();
            edited();
        }

        async function openForm(kind) {
            if (activeForm === kind) return closeForm();
            if (activeForm) throw new Error("Finish or cancel the open entry before adding another.");
            const {button, form} = subform(kind);
            if (kind !== "resolution") {
                const operation = kind === "video" ? "add_video_mode" : "add_audio_format";
                selected.destination = api.editorFields.listDestination({operation, ext:selected.ctaExtension});
                field(kind + "-destination").replaceChildren(selected.destination.el);
            }
            defaults(form);
            activeForm = kind;
            form.hidden = false;
            button.setAttribute("aria-expanded", "true");
            edited();
            if (kind === "audio") audioOptions();
            if (kind === "resolution") {
                const option = field("res-target").querySelector('[value="cta"]');
                option.disabled = !selected.cta;
                const base = field("res-target").querySelector('[value="base"]');
                base.disabled = !selected.free;
                field("res-target").value = base.disabled && selected.cta ? "cta" : "base";
            }
            form.querySelector("input:not([disabled]),select:not([disabled])")?.focus();
            if (kind === "video") {
                const reference = selected;
                videoModes.length = 0;
                field("video-vic").replaceChildren(new Option("Loading formats…", ""));
                const info = await catalog();
                if (reference !== selected || activeForm !== "video") return;
                videoModes = Object.values(info.cta_modes).map(item => ({
                    code: item.code,
                    name: `VIC ${item.code} · ${item.width}×${item.height}${item.interlaced ? "i" : "p"} · ${item.refresh_hz} Hz · ${item.aspect}`,
                }));
                videoModes.push(...api.editorFields.otherVideoModes());
                filterVideo();
            }
        }

        function populate(snapshot, collapsed) {
            clearAudioErrors(true);
            activeForm = null;
            selected = null;
            sections.clear();
            values.clear();
            for (const note of list(".mod-record-choice")) note.remove();
            for (const id of ["dtd-list", "video-list", "audio-list"]) field(id).replaceChildren();
            document.getElementById("displayid-timing-list").replaceChildren();
            for (const element of list("input,select")) {
                if (element.type === "checkbox") element.checked = false;
                else element.value = "";
                element.disabled = true;
                element.removeAttribute("aria-invalid");
            }
            for (const section of list(".mod-section")) section.hidden = true;
            for (const kind of subforms) {
                const {button, form} = subform(kind);
                form.hidden = true;
                button.setAttribute("aria-expanded", "false");
            }
            field("placeholder").hidden = !!snapshot;
            if (!snapshot) return;
            const parsed = snapshot.data.parsed;
            selected = {cta: parsed.cta, cta_index: parsed.cta_index, free: snapshot.data.document.free_descriptors};
            baseFields(parsed.base, snapshot.data.document.property_text, snapshot.data.document.timing_list_issues);
            parsed.base.detailed_timings.forEach((item, i) => timing(item, i, "base"));
            if (parsed.cta && parsed.cta_index != null) {
                const cta = parsed.cta;
                selected.ctaExtension = snapshot.data.document.extensions[parsed.cta_index - 1];
                hdmiFields(cta, parsed.cta_index);
                capabilities(cta, parsed.cta_index);
                media(cta, parsed.cta_index);
                cta.detailed_timings.forEach((item, i) => timing(item, i, "cta", parsed.cta_index));
            }
            if (parsed.displayid && parsed.displayid_index != null) displayIdFields(parsed.displayid, parsed.displayid_index);
            if (collapsed) collapse(true);
        }

        function hasPending() {
            return !!activeForm || Array.from(values.keys()).some(changed);
        }

        function collect() {
            const operations = [];
            if (!selected) throw new Error("Read a display or open a file first.");
            for (const read of sections.values()) {
                const step = read();
                if (step) operations.push(step);
            }
            if (activeForm) {
                if (!submitting) throw new Error("Finish or cancel the open entry before reviewing other edits.");
                operations.push(draft());
            }
            return operations;
        }

        function init() {
            for (const group of audioErrors.keys()) {
                group.setAttribute("role", "group");
                group.setAttribute("aria-label", group.querySelector(".mod-field-label").textContent.replace(/:$/, ""));
            }
            for (const header of list(".mod-section-header")) {
                header.addEventListener("click", () => toggle(header, header.getAttribute("aria-expanded") === "true"));
                header.addEventListener("keydown", event => {
                    if (event.key !== "Enter" && event.key !== " ") return;
                    event.preventDefault();
                    header.click();
                });
            }
            for (const event of ["input", "change"]) {
                panels.addEventListener(event, e => {
                    if (!selected || !e.target.matches("input,select")) return;
                    e.target.removeAttribute("aria-invalid");
                    if (!e.target.validity.valid) e.target.setAttribute("aria-invalid", "true");
                    if (e.target.matches("[data-rate], [data-bd]")) clearAudioErrors();
                    if (e.target === field("dsc-1p2")) updateDsc(e.target);
                    edited();
                });
            }
            for (const kind of subforms) {
                const {key, button} = subform(kind);
                button.addEventListener("click", () => run(() => openForm(kind)));
                field(key + "-add-cancel").addEventListener("click", closeForm);
                field(key + "-add-confirm").addEventListener("click", () => run(async () => {
                    if (activeForm !== kind || submitting) return;
                    submitting = true;
                    try { await reviewAndApply(); } finally { submitting = false; }
                }));
            }
            field("video-search").addEventListener("input", filterVideo);
            field("video-vic").addEventListener("change", nativeFlag);
            field("audio-format").addEventListener("change", audioOptions);
            field("audio-format-ext").addEventListener("change", audioOptions);
        }
        return {init, collapse, populate, collect, hasPending, hasOpenEntry: () => Boolean(activeForm)};
    };
})();
