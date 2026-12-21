/* Destination, position and manual units are explicit. The backend calculates the timing. */
window.registerWizard({
    id: "custom-resolution",
    title: "Set a custom resolution",
    reviewTitle: "the detailed timing",
    description: "Add or replace a specific timing using a formula, a reference mode or manual values.",
    catalog: true,
    build({root, doc, catalog, ui}) {
        const {add, group, button, numeric, read, select, check, visible, invalid} = ui;
        if (!catalog?.timing_methods?.["cvt-rb2"]) throw new Error("Timing methods are unavailable.");
        function destinations(document) {
            const slots = document.free_descriptors;
            const results = [{name: "Base EDID", target: "base", timings: document.base.detailed_timings,
                room: slots + " free descriptor slots"}];
            for (const ext of document.extensions) {
                const target = {2: "cta", 16: "vtb", 112: "displayid"}[ext.tag];
                if (!target || ext.error || ext.version_issue || !ext.decoded) continue;
                const displayid = target === "displayid";
                const name = ext.name + " · block " + ext.index;
                const timings = displayid ? ext.decoded.timings : ext.decoded.detailed_timings;
                const room = ext.free == null ? "Capacity checked on review" : ext.free + " free bytes";
                results.push({name, target, extension_index: ext.index, timings, room, version: ext.decoded.version_major});
            }
            return results;
        }
        const sections = destinations(doc);
        const timingLabel = t => t.h_active + " × " + (t.frame_v_active ?? t.v_active) + (t.interlaced ? "i" : "p")
            + " · " + Number(t.refresh_rate.toFixed(5)) + " Hz";
        const target = group(root, "Timing location",
            "Choose a physical list and slot. Replacement keeps the position even when a list is full.");
        const section = select(target, "timing-list", "Timing list", [
            ["", "Choose a destination"], ...sections.map((s, i) => [i, s.name + " · " + s.room]),
        ]);
        const action = select(target, "timing-action", "Placement", []);
        const detail = add(target, "p", null, "wiz-help");
        const tri = [["", "Keep existing value or use the format default"], ["yes", "Yes"], ["no", "No"]];
        const preferred = select(target, "preferred", "DisplayID preferred timing", tri);
        const y420 = select(target, "timing-y420", "DisplayID YCbCr 4:2:0", tri);
        const conversion = check(target, "convert-sync",
            "Convert composite sync to digital separate sync and use CRU 1.5.3 image size");
        const image = add(target, "div", null, "wiz-grid");
        const imageWidth = numeric(image, "image-width", "Image width (mm)", {
            min: 0, max: 4095, optional: true, tip: "h_image_size_mm", placeholder: "Keep or derive",
        });
        const imageHeight = numeric(image, "image-height", "Image height (mm)", {
            min: 0, max: 4095, optional: true, tip: "v_image_size_mm", placeholder: "Keep or derive",
        });

        function placement() {
            const selected = sections[section.value];
            const timing = selected?.timings.find((_, i) => action.value === "replace-" + i);
            const displayid = selected?.target === "displayid";
            visible(action, !!selected);
            visible(preferred, displayid && (!timing || timing.revision < 2));
            visible(y420, displayid && selected.version === 2 && (!timing || timing.revision >= 2));
            const composite = timing?.sync_type != null && timing.sync_type !== 3;
            conversion.checked = false;
            visible(conversion, composite);
            image.hidden = !selected || displayid || composite;
            polarity.options[0].text = composite ? "Use original CRU sync bits" : defaultPolarity;
            detail.textContent = !selected ? "" : timing ? "Replacing " + timingLabel(timing)
                : selected.room + ". Space and timing limits will be verified during review.";
        }
        function choose() {
            action.replaceChildren();
            const selected = sections[section.value];
            if (selected) {
                action.add(new Option("Choose a position", ""));
                action.add(new Option("Append to the list", "append"));
                selected.timings.forEach((timing, index) => {
                    const name = (index + 1) + " · " + timingLabel(timing);
                    action.add(new Option("Replace " + name, "replace-" + index));
                    action.add(new Option("Insert before " + name, "before-" + index));
                });
            }
            preferred.value = y420.value = "";
            placement();
        }
        action.addEventListener("change", placement);

        const settings = group(root, "Active image",
            "Dimensions use full frames by default. For interlaced video, refresh means fields per second.");
        const dimensions = add(settings, "div", null, "wiz-grid");
        const width = numeric(dimensions, "width", "Width (pixels)", {min: 1, tip: "h_active"});
        const height = numeric(dimensions, "height", "Height (lines)", {min: 1, tip: "v_active"});
        const hz = numeric(dimensions, "refresh", "Refresh (Hz)", {min: 0, decimal: true,
            tip: "refresh_hz", limit: "refresh_hz"});
        const interlaced = check(settings, "interlaced", "Interlaced scanning", false, {tip: "interlaced"});
        const fieldLines = check(settings, "field-lines", "Lines per field");
        const presets = add(settings, "div", null, "wiz-chips");
        for (const [w, h, rate] of [
            [1920, 1080, 60], [2560, 1440, 144], [3840, 2160, 60],
            [3840, 2160, 120], [5120, 1440, 240], [7680, 4320, 30],
        ]) {
            button(presets, w + "×" + h + " · " + rate + " Hz", () => {
                if (!lineUnits.set(false)) return;
                width.value = String(w);
                height.value = String(h);
                hz.value = String(rate);
                interlaced.checked = false;
                width.dispatchEvent(new Event("input"));
                showMethod();
                width.focus();
            });
        }

        const formula = group(root, "Timing method", "The review shows the actual encoded clock and refresh rate.");
        const method = select(formula, "method", "Calculation", Object.entries(catalog.timing_methods), {value: "cvt-rb2"});
        const optimized = check(formula, "video-optimized", "Scale the clock for fractional video rates (1000/1001)");
        const margins = check(formula, "margins", "Calculate 1.8% borders on each side");
        const defaultPolarity = "Keep existing polarity or use + / −";
        const polarity = select(formula, "polarity", "Sync polarity (horizontal / vertical)", [
            ["", defaultPolarity], ["++", "+ / +"], ["+-", "+ / −"], ["-+", "− / +"], ["--", "− / −"],
        ]);
        choose();
        const manual = add(formula, "div", null, "wiz-stack");
        const wireHint = add(manual, "p", null, "wiz-help");
        const driver = select(manual, "rate-source", "Calculate from", [
            ["refresh_hz", "Refresh (Hz)"], ["pixel_clock_khz", "Pixel clock (kHz)"],
            ["h_rate_khz", "Horizontal frequency (kHz)"],
        ]);
        const pixel = numeric(manual, "pixel-clock", "Pixel clock (kHz)", {min: 1, tip: "pixel_clock_khz"});
        const horizontal = numeric(manual, "h-rate", "Horizontal frequency (kHz)", {min: 0, decimal: true});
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
            const front = numeric(row, axis + "-front", "Front porch", {min: 1, tip: axis + "_front_porch"});
            const sync = numeric(row, axis + "-sync", "Sync width", {min: 1, tip: axis + "_sync_width"});
            const sign = select(row, axis + "-sign", "Sync polarity", [
                ["", "Choose sign"], ["+", "Positive"], ["-", "Negative"],
            ], {tip: axis + "_sync_positive"});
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
        window.EDIDWIZ.editorFields.timingUnits(axes, width, height, linked, method);
        const lineUnits = window.EDIDWIZ.editorFields.timingLineUnits(fieldLines, height, axes[1], method, showMethod);
        function showMethod() {
            const m = method.value;
            const solve = m === "manual-vtotal";
            const useManual = solve || m === "manual";
            manual.hidden = !useManual && m !== "gtf";
            for (const axis of axes) axis.size.closest("fieldset").hidden = !useManual;
            visible(linked, useManual);
            const destination = sections[section.value];
            const displayid = destination?.target === "displayid";
            const perField = destination && !displayid && interlaced.checked;
            visible(fieldLines, perField && useManual);
            height.labels[0].textContent = fieldLines.checked ? "Field height (lines)" : "Height (lines)";
            axes[1].size.closest("fieldset").querySelector("legend").textContent =
                fieldLines.checked ? "Vertical · lines per field" : "Vertical · lines";
            wireHint.hidden = !perField || !useManual;
            wireHint.textContent = fieldLines.checked ?
                "Enter lines per field. Review shows full frames including one extra blanking line." :
                "Use even vertical front porch and sync counts, and an odd vertical total for interlaced EDID timings.";
            // An interlaced EDID descriptor stores half the entered frame height.
            if (destination) width.dataset.limitKey = displayid ? "displayid_h_active" : "dtd_h_active";
            else delete width.dataset.limitKey;
            if (destination && (!perField || fieldLines.checked))
                height.dataset.limitKey = displayid ? "displayid_v_active" : "dtd_v_active";
            else delete height.dataset.limitKey;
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
        }
        const scanNotice = add(settings, "p", null, "wiz-warning");
        scanNotice.setAttribute("role", "status");
        scanNotice.hidden = true;
        const probe = window.EDIDWIZ.editorFields.timingProbe();
        root.append(probe.el);
        const transition = window.EDIDWIZ.editorFields.timingTransition({
            method, driver, clockMode, width, height, scan:interlaced, axes, update:showMethod,
            scanNotice, lineUnits, probe, target:() => sections[section.value]?.target,
            // A destination may change clock precision. Placement within it cannot.
            dependencies:[section, optimized, polarity, margins],
            rates:{refresh_hz:hz, h_rate_khz:horizontal, pixel_clock_khz:pixel},
        });
        let previousSection = section.value;
        section.addEventListener("change", () => {
            const destination = sections[section.value];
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
            transition, probe,
            collect() {
                const selected = sections[section.value];
                if (!selected) invalid(section, "Select a destination for this timing.");
                if (!action.value) invalid(action, "Select append, insert or replace.");
                if (!conversion.disabled && !conversion.checked)
                    invalid(conversion, "Confirm the conversion or use Edit raw fields in Expert to keep composite sync.");
                const params = {
                    target: selected.target, method: method.value, width: read(width), height: read(height),
                    interlaced: interlaced.checked,
                };
                if (selected.extension_index !== undefined) params.extension_index = selected.extension_index;
                if (action.value !== "append") {
                    const [kind, index] = action.value.split("-");
                    params[kind === "replace" ? "replace_index" : "position"] = Number(index);
                }
                const source = transition.rateSource();
                if (source === "refresh_hz") {
                    params.refresh_hz = read(hz);
                    if (!params.refresh_hz) invalid(hz, "Enter a positive refresh rate.");
                }
                if (!optimized.disabled) params.video_optimized = optimized.checked;
                if (!polarity.disabled && polarity.value) params.polarity = [...polarity.value].map(s => s === "+");
                if (!preferred.disabled && preferred.value) params.preferred = preferred.value === "yes";
                if (!y420.disabled && y420.value) params.ycbcr420 = y420.value === "yes";
                if (!conversion.disabled) params.cru_image_size = true;
                if (!image.hidden) {
                    const w = read(imageWidth), h = read(imageHeight);
                    if (w !== undefined) params.h_image_size_mm = w;
                    if (h !== undefined) params.v_image_size_mm = h;
                }
                if (method.value === "gtf" && source !== "refresh_hz")
                    params[source] = read(source === "h_rate_khz" ? horizontal : pixel);
                transition.applyBorders(params, !margins.disabled && margins.checked);
                if (method.value === "manual" || method.value === "manual-vtotal") {
                    const values = {};
                    if (source === "pixel_clock_khz" || method.value === "manual-vtotal") values.pixel_clock_khz = read(pixel);
                    if (!clockMode.disabled) values.adjust_pixel_clock = clockMode.value === "adjust";
                    if (source === "h_rate_khz") values.h_rate_khz = read(horizontal);
                    for (const {axis, front, sync, sign, sizing, size, style} of axes) {
                        values[axis + "_front_porch"] = read(front);
                        values[axis + "_sync_width"] = read(sync);
                        if (!sign.value) invalid(sign, "Choose both sync polarities.");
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
                const location = destinations(result).find(s => s.target === p.target && s.extension_index === p.extension_index);
                if (!location) throw new Error("The selected timing list is unavailable in the review.");
                const index = p.replace_index ?? p.position ?? (location.timings.length - 1);
                const t = location.timings[index];
                if (!t) throw new Error("The timing could not be verified in the selected slot.");
                add(parent, "strong", location.name + " · slot " + (index + 1) + " · " + method.selectedOptions[0].text);
                parent.append(window.EDIDWIZ.editorFields.timingReadout(t, p.method));
                if (p.cru_image_size) add(parent, "p",
                    "CRU converts composite sync to digital separate sync. Image size " +
                    t.h_image_size_mm + " × " + t.v_image_size_mm + " mm.", "wiz-warning");
            },
        };
    },
});
