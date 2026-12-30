/* Destination, position and manual units are explicit. The backend calculates the timing. */
(() => {
    "use strict";

    const PRESETS = [
        [1920, 1080, 60],
        [1920, 1080, 120],
        [2560, 1440, 120],
        [2560, 1440, 144],
        [3440, 1440, 144],
        [3840, 2160, 60],
        [3840, 2160, 120],
        [3840, 2160, 144],
        [5120, 1440, 240],
        [7680, 4320, 30],
    ];

    function exceedsDtdLimits(w, h, rate) {
        if (w > 4095 || h > 4095) return true;
        // Conservative CVT-RB2 lower bound: +80 H pixels, >= 460 us V blanking.
        const vblank = Math.max(15, Math.ceil((460 * h * rate) / Math.max(1, 1e6 - 460 * rate)));
        return ((w + 80) * (h + vblank) * rate) / 1000 > 655350;
    }

    const METHOD_GROUPS = [
        ["Recommended", [
            ["cvt-rb2", "VESA CVT-RB2 — modern LCD/OLED default"],
            ["cvt-rb3", "VESA CVT-RB3 — DisplayID Adaptive-Sync"],
            ["automatic-hdtv", "Automatic HDTV — standard TV/HDMI timings"],
            ["manual", "Manual — enter blanking and sync"],
        ]],
        ["Automatic & Native (CRU)", [
            ["automatic-pc"],
            ["automatic-crt"],
            ["native-pc"],
            ["native-hdtv"],
        ]],
        ["Standard & Legacy Formulas", [
            ["cvt"],
            ["cvt-rb"],
            ["gtf"],
            ["cvt-standard"],
            ["cvt-rb-standard"],
            ["cvt-rb2-standard"],
            ["gtf-standard"],
        ]],
        ["Exact & Vertical Total (QFT)", [
            ["exact"],
            ["exact-reduced"],
            ["exact-crt"],
            ["manual-vtotal"],
        ]],
    ];

    function populateMethodSelect(selectEl, catalogMethods) {
        selectEl.replaceChildren();
        const seen = new Set();
        for (const [groupLabel, entries] of METHOD_GROUPS) {
            const optgroup = document.createElement("optgroup");
            optgroup.label = groupLabel;
            for (const [key, customLabel] of entries) {
                if (!Object.hasOwn(catalogMethods, key)) continue;
                optgroup.append(new Option(customLabel || catalogMethods[key], key));
                seen.add(key);
            }
            if (optgroup.children.length) selectEl.append(optgroup);
        }
        const extraKeys = Object.keys(catalogMethods).filter(key => !seen.has(key));
        if (extraKeys.length) {
            const other = document.createElement("optgroup");
            other.label = "Other";
            for (const key of extraKeys) other.append(new Option(catalogMethods[key], key));
            selectEl.append(other);
        }
        selectEl.value = "cvt-rb2";
    }

    function fitsText(k) {
        return "fits " + k + (k === 1 ? " new timing" : " new timings");
    }

    function destinations(document) {
        const slots = document.free_descriptors;
        const results = [{
            name: "Base EDID",
            target: "base",
            timings: document.base.detailed_timings,
            fits: slots,
            room: slots + (slots === 1 ? " free slot" : " free slots") + " · " + fitsText(slots),
        }];
        for (const ext of document.extensions) {
            const target = {2: "cta", 16: "vtb", 112: "displayid"}[ext.tag];
            if (!target || ext.error || ext.version_issue || !ext.decoded) continue;
            const displayid = target === "displayid";
            const name = ext.name + " · block " + ext.index;
            const timings = displayid ? ext.decoded.timings : ext.decoded.detailed_timings;
            const stride = displayid ? 20 : 18;
            const fits = ext.free != null ? Math.floor(ext.free / stride) : null;
            const room = fits == null
                ? "Capacity checked on review"
                : ext.free + " free bytes · " + fitsText(fits);
            results.push({
                name,
                target,
                extension_index: ext.index,
                timings,
                fits,
                room,
                version: ext.decoded.version_major,
            });
        }
        return results;
    }

    window.registerWizard({
        id: "custom-resolution",
        title: "Add or replace a resolution",
        reviewTitle: "the detailed timing",
        description: "Add or replace a timing using a formula or manual values.",
        catalog: true,
        checkEligibility() {
            return "";
        },
        build({root, doc, catalog, ui}) {
            const {add, group, button, numeric, read, select, check, visible, invalid} = ui;
            if (!catalog?.timing_methods?.["cvt-rb2"]) throw new Error("Timing methods are unavailable.");

            const sections = destinations(doc);
            const timingLabel = t => t.h_active + " × " + (t.frame_v_active ?? t.v_active) + (t.interlaced ? "i" : "p")
                + " · " + Number(t.refresh_rate.toFixed(5)) + " Hz";
            const selectedSection = () => section.value === "auto" ? null : sections[section.value];

            // 1. Active image (top section)
            const settings = group(root, "Active image",
                "Dimensions use full frames by default. For interlaced video, refresh means fields per second.");
            const dimensions = add(settings, "div", null, "wiz-grid");
            const width = numeric(dimensions, "width", "Width (pixels)", {min: 1, tip: "dtd_h_active"});
            const height = numeric(dimensions, "height", "Height (lines)", {min: 1, tip: "dtd_v_active"});
            const hz = numeric(dimensions, "refresh", "Refresh (Hz)", {
                exclusiveMin: 0,
                decimal: true,
                tip: "refresh_hz",
                limit: "refresh_hz",
            });
            const interlaced = check(settings, "interlaced", "Interlaced scanning", false, {tip: "interlaced"});
            const fieldLines = check(settings, "field-lines", "Lines per field");
            const scanNotice = add(settings, "p", null, "wiz-warning");
            scanNotice.setAttribute("role", "status");
            scanNotice.hidden = true;

            const presets = add(settings, "div", null, "wiz-chips");
            const presetButtons = [];
            for (const [w, h, rate] of PRESETS) {
                const displayIdOnly = exceedsDtdLimits(w, h, rate);
                const btn = button(presets, w + "×" + h + " · " + rate + " Hz", () => {
                    if (!lineUnits.set(false)) return;
                    width.value = String(w);
                    height.value = String(h);
                    hz.value = String(rate);
                    interlaced.checked = false;
                    width.dispatchEvent(new Event("input", {bubbles: true}));
                    showMethod();
                    ui.requestLivePreview?.();
                    width.focus();
                });
                presetButtons.push({btn, displayIdOnly});
            }
            const dtdPresetNote = add(settings, "div", null, "wiz-warning wiz-stack");
            add(dtdPresetNote, "p", "Higher-bandwidth presets exceed EDID DTD limits (4,095 px or 655.35 MHz). "
                + "Switch Timing location to Automatic or a DisplayID block to use them.");
            const dtdPresetActions = add(dtdPresetNote, "div", null, "wiz-chips");
            button(dtdPresetActions, "Switch to Automatic placement", () => {
                section.value = "auto";
                section.dispatchEvent(new Event("change", {bubbles: true}));
                ui.requestLivePreview?.();
            });
            if (ui.jumpToExpert) {
                button(dtdPresetActions, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
            }
            dtdPresetNote.hidden = true;

            // 2. Timing method
            const formula = group(root, "Timing method", "The review shows the actual encoded clock and refresh rate.");
            const method = select(formula, "method", "Calculation", [], {tip: "method"});
            populateMethodSelect(method, catalog.timing_methods);
            const optimized = check(formula, "video-optimized",
                "Scale clock for fractional video rates (1000/1001 — e.g., 23.976, 59.94, 119.88 Hz)");
            const defaultPolarity = "Keep existing polarity or use + / −";
            const polarity = select(formula, "polarity", "Sync polarity (horizontal / vertical)", [
                ["", defaultPolarity], ["++", "+ / +"], ["+-", "+ / −"], ["-+", "− / +"], ["--", "− / −"],
            ]);
            const manual = add(formula, "div", null, "wiz-stack");
            const wireHint = add(manual, "p", null, "wiz-help");
            const driver = select(manual, "rate-source", "Calculate from", [
                ["refresh_hz", "Refresh (Hz)"], ["pixel_clock_khz", "Pixel clock (kHz)"],
                ["h_rate_khz", "Horizontal frequency (kHz)"],
            ]);
            const pixel = numeric(manual, "pixel-clock", "Pixel clock (kHz)", {min: 1, tip: "pixel_clock_khz"});
            const clockStepHint = add(manual, "p", null, "wiz-help");
            const horizontal = numeric(manual, "h-rate", "Horizontal frequency (kHz)", {
                exclusiveMin: 0,
                decimal: true,
            });
            const clockMode = select(manual, "clock-mode", "After calculating vertical total", [
                ["keep", "Keep entered pixel clock"], ["adjust", "Trim clock to target refresh"],
            ]);
            const note = add(manual, "p", "Enter a refresh frequency and pixel clock. The vertical total is calculated.",
                "wiz-help");
            const linked = check(manual, "link-constraints", "Link axis constraints");
            const axes = [];
            for (const [axis, label, units] of [["h", "Horizontal", "pixels"], ["v", "Vertical", "lines"]]) {
                const box = group(manual, label + " · " + units);
                const row = add(box, "div", null, "wiz-grid");
                const front = numeric(row, axis + "-front", "Front porch", {min: 0, tip: axis + "_front_porch"});
                const sync = numeric(row, axis + "-sync", "Sync width", {min: 1, tip: axis + "_sync_width"});
                const sign = select(row, axis + "-sign", "Sync polarity", [
                    ["", "Choose sign"], ["+", "Positive"], ["-", "Negative"],
                ], {tip: axis + "_sync_polarity"});
                const sizing = add(box, "div", null, "wiz-grid");
                const style = select(sizing, axis + "-shape", "Specify", [
                    ["total", "Total"], ["blanking", "Blanking"], ["back_porch", "Back porch"],
                ], {value: "back_porch"});
                const size = numeric(sizing, axis + "-size", "Back porch (" + units + ")", {min: 0});
                const labelUnit = () => {
                    size.labels[0].textContent = style.selectedOptions[0].textContent + " (" + units + ")";
                };
                axes.push({axis, front, sync, sign, sizing, size, style, labelUnit});
            }

            // 3. Advanced: timing location & options
            const advanced = add(root, "details", null, "wiz-advanced");
            const advSummary = add(advanced, "summary", "Advanced: timing location & options (Automatic placement)");
            const advBody = add(advanced, "div", null, "wiz-stack");
            const target = group(advBody, "Timing location",
                "Leave on Automatic to place the timing in the first compatible block, or choose a specific block and slot.");
            const section = select(target, "timing-list", "Timing list", [
                ["auto", "Automatic (first block with space; adds DisplayID if needed)"],
                ...sections.map((s, i) => [i, s.name + " · " + s.room]),
            ], {value: "auto", tip: "target"});
            const action = select(target, "timing-action", "Placement", []);
            const fullWarning = add(target, "div", null, "wiz-warning wiz-stack");
            add(fullWarning, "p", "This block is full (0 free slots). Replace an existing slot below or switch to Automatic.");
            const fullActions = add(fullWarning, "div", null, "wiz-chips");
            button(fullActions, "Switch to Automatic", () => {
                section.value = "auto";
                section.dispatchEvent(new Event("change", {bubbles: true}));
                ui.requestLivePreview?.();
            });
            fullWarning.hidden = true;
            const detail = add(target, "p", null, "wiz-help");
            const tri = [["", "Keep existing value or use the format default"], ["yes", "Yes"], ["no", "No"]];
            const preferred = select(target, "preferred", "DisplayID preferred timing", tri);
            const y420 = select(target, "timing-y420", "DisplayID YCbCr 4:2:0", tri);
            const margins = check(target, "margins", "Calculate 1.8% borders on each side");
            const conversion = check(target, "convert-sync",
                "Convert composite sync to digital separate sync and derive image size as active/4 mm (CRU 1.5.3)",
                false,
                {note: "To keep composite sync or edit raw descriptor fields directly, use Expert → Resolutions."});
            const image = add(target, "div", null, "wiz-grid");
            const imageWidth = numeric(image, "image-width", "Image width (mm)", {
                min: 0, max: 4095, optional: true, tip: "h_image_size_mm", placeholder: "Keep or derive",
            });
            const imageHeight = numeric(image, "image-height", "Image height (mm)", {
                min: 0, max: 4095, optional: true, tip: "v_image_size_mm", placeholder: "Keep or derive",
            });

            function updatePresetAvailability() {
                const selected = selectedSection();
                const dtdOnlyDest = Boolean(selected && selected.target !== "displayid");
                for (const {btn, displayIdOnly} of presetButtons) {
                    const blocked = dtdOnlyDest && displayIdOnly;
                    btn.disabled = blocked;
                    btn.title = blocked
                        ? "Exceeds EDID DTD limits — switch Timing location to Automatic or a DisplayID block."
                        : "";
                }
                dtdPresetNote.hidden = !dtdOnlyDest || presets.hidden;
            }

            function updateAdvancedSummary() {
                const selected = selectedSection();
                if (!selected) {
                    advSummary.textContent = "Advanced: timing location & options (Automatic placement)";
                    return;
                }
                let posText = "";
                if (action.value === "append") posText = " · append";
                else if (action.value.startsWith("replace-")) {
                    posText = " · replace slot " + (Number(action.value.split("-")[1]) + 1);
                } else if (action.value.startsWith("before-")) {
                    posText = " · insert before slot " + (Number(action.value.split("-")[1]) + 1);
                }
                advSummary.textContent = "Advanced: timing location & options (" + selected.name + posText + ")";
            }

            function placement() {
                const isAuto = section.value === "auto";
                const selected = selectedSection();
                const timing = selected?.timings.find((_, i) => action.value === "replace-" + i);
                const displayid = selected?.target === "displayid";
                const full = Boolean(selected && selected.fits != null && selected.fits <= 0);
                visible(action, !isAuto && Boolean(selected));
                fullWarning.hidden = !full;
                visible(preferred, displayid && (!timing || timing.revision < 2));
                visible(y420, displayid && selected.version === 2 && (!timing || timing.revision >= 2));
                const composite = timing?.sync_type != null && timing.sync_type !== 3;
                conversion.checked = false;
                visible(conversion, composite);
                image.hidden = isAuto || !selected || displayid || composite;
                polarity.options[0].text = composite ? "Use original CRU sync bits" : defaultPolarity;
                if (isAuto) {
                    detail.textContent = "Automatically chooses the first compatible block with space, or adds a DisplayID 2.0 extension if required.";
                } else if (!selected) {
                    detail.textContent = "";
                } else if (timing) {
                    detail.textContent = "Replacing " + timingLabel(timing);
                } else {
                    detail.textContent = selected.room + ". Space and timing limits will be verified during review.";
                }
                updateAdvancedSummary();
                updatePresetAvailability();
            }

            function choose() {
                action.replaceChildren();
                const selected = selectedSection();
                if (selected) {
                    const full = selected.fits != null && selected.fits <= 0;
                    if (full) {
                        action.add(new Option(
                            selected.timings.length ? "Choose a slot to replace" : "No free slots in this block",
                            "",
                        ));
                    }
                    const appendOpt = new Option("Append to the list", "append");
                    appendOpt.disabled = full;
                    action.add(appendOpt);
                    selected.timings.forEach((timing, index) => {
                        const name = (index + 1) + " · " + timingLabel(timing);
                        action.add(new Option("Replace " + name, "replace-" + index));
                        const insertOpt = new Option("Insert before " + name, "before-" + index);
                        insertOpt.disabled = full;
                        action.add(insertOpt);
                    });
                    action.value = full ? "" : "append";
                }
                preferred.value = y420.value = "";
                placement();
            }

            action.addEventListener("change", placement);
            choose();

            window.EDIDWIZ.editorFields.timingUnits(axes, width, height, linked, method);
            const lineUnits = window.EDIDWIZ.editorFields.timingLineUnits(fieldLines, height, axes[1], method, showMethod);

            function showMethod() {
                const m = method.value;
                const solve = m === "manual-vtotal";
                const useManual = solve || m === "manual";
                manual.hidden = !useManual && m !== "gtf";
                for (const axis of axes) axis.size.closest("fieldset").hidden = !useManual;
                visible(linked, useManual);
                const destination = selectedSection();
                const displayid = destination?.target === "displayid";
                const perField = Boolean(destination && !displayid && interlaced.checked);
                const frontMin = displayid ? "1" : "0";
                for (const axis of axes) axis.front.min = frontMin;
                visible(fieldLines, perField && useManual);
                height.labels[0].textContent = fieldLines.checked ? "Field height (lines)" : "Height (lines)";
                axes[1].size.closest("fieldset").querySelector("legend").textContent =
                    fieldLines.checked ? "Vertical · lines per field" : "Vertical · lines";
                wireHint.hidden = !perField || !useManual;
                wireHint.textContent = fieldLines.checked
                    ? "Lines per field is checked: enter lines per field. Review shows full frames including one extra blanking line."
                    : "Use even vertical front porch and sync counts and an odd vertical total for interlaced EDID timings, "
                        + "or check Lines per field above to enter per-field counts.";
                if (displayid) {
                    clockStepHint.textContent = destination.version === 2
                        ? "Clock step: 1 kHz for DisplayID 2.x Type VII timings."
                        : "Clock step: 10 kHz for DisplayID 1.x Type I timings.";
                } else if (section.value === "auto") {
                    clockStepHint.textContent = "Clock step: 10 kHz for EDID/CTA detailed timings, or 1 kHz if placed in DisplayID 2.x Type VII.";
                } else {
                    clockStepHint.textContent = "Clock step: 10 kHz for EDID/CTA/VTB detailed timings.";
                }
                clockStepHint.hidden = manual.hidden;
                // An interlaced EDID descriptor stores half the entered frame height.
                if (destination) width.dataset.limitKey = displayid ? "displayid_h_active" : "dtd_h_active";
                else delete width.dataset.limitKey;
                if (destination && (!perField || fieldLines.checked)) {
                    height.dataset.limitKey = displayid ? "displayid_v_active" : "dtd_v_active";
                } else {
                    delete height.dataset.limitKey;
                }
                visible(driver, !solve);
                visible(pixel, solve || driver.value === "pixel_clock_khz");
                visible(horizontal, !solve && driver.value === "h_rate_khz");
                visible(clockMode, solve);
                visible(hz, (m !== "manual" && m !== "gtf") || driver.value === "refresh_hz");
                visible(margins, window.EDIDWIZ.editorFields.supportsMargins(doc.base, destination?.target, m));
                presets.hidden = hz.disabled;
                visible(optimized, m === "cvt-rb2");
                visible(polarity, m === "exact" || m === "exact-reduced");
                note.hidden = !solve;
                axes[1].sizing.hidden = solve;
                updatePresetAvailability();
            }

            const probe = window.EDIDWIZ.editorFields.timingProbe();
            root.append(probe.el);

            const baseTransition = window.EDIDWIZ.editorFields.timingTransition({
                method, driver, clockMode, width, height, scan: interlaced, axes, update: showMethod,
                scanNotice, lineUnits, probe, target: () => selectedSection()?.target ?? "auto",
                // A destination may change clock precision. Placement within it cannot.
                dependencies: [section, optimized, polarity, margins],
                rates: {refresh_hz: hz, h_rate_khz: horizontal, pixel_clock_khz: pixel},
            });

            const transition = event => baseTransition(event);
            transition.rateSource = baseTransition.rateSource;
            transition.applyBorders = baseTransition.applyBorders;

            let previousSection = section.value;
            section.addEventListener("change", () => {
                const destination = selectedSection();
                if ((!destination || destination.target === "displayid") && !lineUnits.set(false)) {
                    section.value = previousSection;
                    return;
                }
                previousSection = section.value;
                choose();
                showMethod();
            });
            showMethod();

            return {
                transition,
                probe,
                collect(opts = {}) {
                    const isPreview = Boolean(opts?.preview);
                    const isAuto = section.value === "auto";
                    const selected = selectedSection();
                    if (!isAuto && !selected) {
                        advanced.open = true;
                        invalid(section, "Select a destination for this timing.");
                    }
                    if (!isAuto && !isPreview && !action.value) {
                        advanced.open = true;
                        invalid(action, "Select append, insert or replace.");
                    }
                    if (!isPreview && !conversion.disabled && !conversion.checked) {
                        advanced.open = true;
                        invalid(conversion,
                            "Confirm the composite-sync conversion, or use Expert → Resolutions to edit raw fields while keeping composite sync.");
                    }
                    const params = {
                        target: isAuto ? "auto" : selected.target,
                        method: method.value,
                        width: read(width),
                        height: read(height),
                        interlaced: interlaced.checked,
                    };
                    if (!isAuto && selected.extension_index !== undefined) {
                        params.extension_index = selected.extension_index;
                    }
                    if (!isAuto && action.value && action.value !== "append") {
                        const [kind, index] = action.value.split("-");
                        params[kind === "replace" ? "replace_index" : "position"] = Number(index);
                    }
                    const source = transition.rateSource();
                    if (source === "refresh_hz") {
                        params.refresh_hz = read(hz);
                        if (!(params.refresh_hz > 0)) invalid(hz, "Enter a positive refresh rate.");
                    }
                    if (!optimized.disabled) params.video_optimized = optimized.checked;
                    if (!polarity.disabled && polarity.value) params.polarity = [...polarity.value].map(s => s === "+");
                    if (!preferred.disabled && preferred.value === "yes" && !y420.disabled && y420.value === "yes") {
                        invalid(y420, "A DisplayID timing cannot set both Preferred and YCbCr 4:2:0. Set one to No or keep the format default.");
                    }
                    if (!preferred.disabled && preferred.value) params.preferred = preferred.value === "yes";
                    if (!y420.disabled && y420.value) params.ycbcr420 = y420.value === "yes";
                    if (!conversion.disabled && (conversion.checked || isPreview)) params.cru_image_size = true;
                    if (!image.hidden) {
                        const w = read(imageWidth), h = read(imageHeight);
                        if (w !== undefined) params.h_image_size_mm = w;
                        if (h !== undefined) params.v_image_size_mm = h;
                    }
                    if (method.value === "gtf" && source !== "refresh_hz") {
                        const val = read(source === "h_rate_khz" ? horizontal : pixel);
                        if (source === "h_rate_khz" && !(val > 0)) {
                            invalid(horizontal, "Enter a positive horizontal frequency.");
                        }
                        params[source] = val;
                    }
                    transition.applyBorders(params, !margins.disabled && margins.checked);
                    if (method.value === "manual" || method.value === "manual-vtotal") {
                        const values = {};
                        if (source === "pixel_clock_khz" || method.value === "manual-vtotal") {
                            values.pixel_clock_khz = read(pixel);
                        }
                        if (!clockMode.disabled) values.adjust_pixel_clock = clockMode.value === "adjust";
                        if (source === "h_rate_khz") {
                            const hRate = read(horizontal);
                            if (!(hRate > 0)) invalid(horizontal, "Enter a positive horizontal frequency.");
                            values.h_rate_khz = hRate;
                        }
                        for (const {axis, front, sync, sign, sizing, size, style} of axes) {
                            values[axis + "_front_porch"] = read(front);
                            values[axis + "_sync_width"] = read(sync);
                            if (!sign.value) {
                                invalid(sign, axis === "h"
                                    ? "Choose horizontal sync polarity."
                                    : "Choose vertical sync polarity.");
                            }
                            values[axis + "_sync_positive"] = sign.value === "+";
                            if (!sizing.hidden) values[axis + "_" + style.value] = read(size);
                        }
                        params.manual = values;
                        lineUnits.collect(params);
                    }
                    return [{type: "program_timing", params}];
                },
                summarize(parent, result, steps) {
                    const p = steps[0].params;
                    const afterDests = destinations(result);
                    let location = null;
                    let index = -1;
                    let addedDisplayId = false;

                    if (p.target === "auto") {
                        const destKey = s => s.target + ":" + (s.extension_index ?? "");
                        const beforeMap = new Map(sections.map(s => [destKey(s), s]));
                        for (const after of afterDests) {
                            const before = beforeMap.get(destKey(after));
                            if (!before && after.target === "displayid" && after.timings.length >= 1) {
                                location = after;
                                index = after.timings.length - 1;
                                addedDisplayId = true;
                                break;
                            }
                            if (before && after.timings.length === before.timings.length + 1) {
                                location = after;
                                index = after.timings.length - 1;
                                break;
                            }
                        }
                        if (!location) {
                            const beforeDidCount = sections.filter(s => s.target === "displayid").length;
                            const afterDids = afterDests.filter(s => s.target === "displayid");
                            if (afterDids.length > beforeDidCount && afterDids[afterDids.length - 1].timings.length) {
                                location = afterDids[afterDids.length - 1];
                                index = location.timings.length - 1;
                                addedDisplayId = true;
                            }
                        }
                        if (!location) {
                            throw new Error("The automatically placed timing could not be located in the review.");
                        }
                    } else {
                        location = afterDests.find(s => s.target === p.target && s.extension_index === p.extension_index);
                        if (!location) throw new Error("The selected timing list is unavailable in the review.");
                        index = p.replace_index ?? p.position ?? (location.timings.length - 1);
                    }

                    const t = location.timings[index];
                    if (!t) throw new Error("The timing could not be verified in the selected slot.");
                    const methodOpt = method.querySelector('option[value="' + p.method + '"]');
                    const methodLabel = methodOpt ? methodOpt.text : (catalog.timing_methods[p.method] || p.method);
                    add(parent, "strong", location.name + " · slot " + (index + 1) + " · " + methodLabel);
                    if (addedDisplayId) {
                        add(parent, "p",
                            "A new DisplayID 2.0 extension block was added automatically to hold this timing.",
                            "wiz-help");
                    }
                    parent.append(window.EDIDWIZ.editorFields.timingReadout(t, p.method));
                    if (p.cru_image_size) {
                        add(parent, "p",
                            "CRU converts composite sync to digital separate sync. Image size "
                            + t.h_image_size_mm + " × " + t.v_image_size_mm + " mm.",
                            "wiz-warning");
                    }
                },
            };
        },
    });
})();
