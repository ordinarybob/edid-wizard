/* HDR values are always decoded and quantized by the CTA editor. */
(() => {
    "use strict";

    const MAX_HDR_LUM = 50 * 2 ** (255 / 32);
    const MAX_HDR_LUM_ATTR = String(Number(MAX_HDR_LUM.toFixed(2)));
    const encodeMaxLum = cd => Math.max(1, Math.min(255, Math.round(32 * Math.log2(cd / 50))));
    const decodeMaxLum = code => 50 * 2 ** (code / 32);
    const encodeMinLum = (cd, ref) => Math.max(1, Math.min(255, Math.round(255 * Math.sqrt(cd * 100 / ref))));
    const decodeMinLum = (code, ref) => ref * ((code / 255) ** 2) / 100;
    const formatNits = val => Number(val.toPrecision(5));

    function hasEditableCta(doc) {
        for (const ext of doc?.extensions || []) {
            if (ext.error || !ext.decoded) continue;
            if (ext.tag === 2 && ext.decoded.revision === 3) return true;
            if (ext.tag === 0x70 && (ext.records || []).some(r => r.tag === 0x81)) return true;
        }
        return false;
    }

    function scanOtherHdrBlocks(ctaSections) {
        const items = [];
        for (const section of ctaSections) {
            for (const row of section.rows) {
                const d = row.decoded;
                const payload = typeof row.payload === "string" ? row.payload.toLowerCase() : "";
                if (d?.profile !== undefined && d?.version !== undefined) {
                    items.push(section.label + " · Dolby Vision v" + d.version
                        + (d.profile ? "" : " (unverified layout)"));
                } else if ((row.tag === 7 && payload.startsWith("018b8490"))
                    || d?.hdr10_plus || d?.application_version !== undefined) {
                    const ver = d?.application_version != null ? " v" + d.application_version : "";
                    items.push(section.label + " · HDR10+" + ver);
                } else if (row.tag === 7 && payload.startsWith("07")) {
                    const types = d?.supported_types?.length ? " (types: " + d.supported_types.join(", ") + ")" : "";
                    items.push(section.label + " · Dynamic HDR metadata" + types);
                } else if (d?.bt2020_rgb || d?.bt2020_ycc || d?.bt2020_cycc) {
                    const spaces = [];
                    if (d.bt2020_rgb) spaces.push("BT.2020 RGB");
                    if (d.bt2020_ycc) spaces.push("BT.2020 YCbCr");
                    if (d.bt2020_cycc) spaces.push("BT.2020 cYCC");
                    if (d.dci_p3) spaces.push("DCI-P3");
                    if (d.ictcp) spaces.push("ICtCp");
                    items.push(section.label + " · Colorimetry (" + spaces.join(", ") + ")");
                }
            }
        }
        return items;
    }

    window.registerWizard({
        id: "fix-hdr",
        title: "Edit static HDR metadata",
        reviewTitle: "HDR metadata",
        description: "Change HDR10/HLG flags and static brightness.",
        checkEligibility(doc) {
            return hasEditableCta(doc) ? "" : "Requires an editable CTA-861 extension.";
        },
        build({root, doc, ui}) {
            const {add, button, check, ctaGroups, group, invalid, list, numeric, read, select} = ui;
            const choices = [];
            const available = ctaGroups(doc);
            for (const section of available) {
                section.rows.forEach((row, index) => {
                    if (row.decoded?.static_metadata_type1 !== undefined) {
                        choices.push({...section, record_index: index, hdr: row.decoded, row});
                    }
                });
            }
            if (!choices.length) choices.push(...available.map(section => ({...section, hdr: null, row: null})));
            if (!choices.length) {
                add(root, "p", "This document has no editable CTA-861 extension. "
                    + "Add one in Expert → Extensions → Add extension first.", "wiz-warning");
                if (ui.jumpToExpert) {
                    const row = add(root, "div", null, "wiz-chips");
                    button(row, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
                }
                return null;
            }

            const locations = choices.map((item, i) => [
                i, item.label + (item.hdr ? " · record " + (item.record_index + 1) : " · new HDR record"),
            ]);
            const destination = select(root, "hdr-target", "HDR destination", locations);
            const panel = add(root, "div", null, "wiz-stack");

            const otherItems = scanOtherHdrBlocks(available);
            const otherBox = group(root, "Other HDR & wide-gamut blocks");
            list(otherBox, otherItems.length ? otherItems : ["None detected"]);
            if (ui.jumpToExpert) {
                const otherRow = add(otherBox, "div", null, "wiz-chips");
                button(otherRow, "Edit in Expert → Extensions", () => ui.jumpToExpert("extensions"));
            }

            const channels = [
                ["max_luminance", "Peak luminance", "hdr_max_lum"],
                ["max_frame_avg_luminance", "Frame-average peak", "hdr_max_avg_lum"],
                ["min_luminance", "Minimum luminance", "hdr_min_lum"],
            ];
            const flags = [
                ["eotf_sdr", "Traditional SDR"], ["eotf_hdr", "Traditional HDR"],
                ["eotf_pq", "PQ (SMPTE ST 2084)"], ["eotf_hlg", "Hybrid Log-Gamma"],
                ["metadata_type1", "Static metadata type 1"],
            ];
            const describeClean = hdr => channels.map(([key, name]) => {
                const value = hdr[key + "_cd_m2"];
                const reading = value == null ? "Unspecified" : formatNits(value) + " cd/m²";
                return name + " · " + reading;
            });
            const describeCodes = hdr => channels
                .filter(([key]) => hdr[key] != null)
                .map(([key, name]) => name + ": code " + hdr[key]);
            const originalFlag = (hdr, key) => !!hdr?.[key === "metadata_type1" ? "static_metadata_type1" : key];
            const panes = new Map();

            function buildPane(item) {
                const {hdr, row} = item;
                const isExtended = Boolean(row && typeof row.payload === "string" && (row.payload.length / 2) > 6);
                const hasStoredLum = Boolean(
                    hdr?.max_luminance != null || hdr?.max_frame_avg_luminance != null || hdr?.min_luminance != null,
                );
                const currentPayloadLen = !hdr ? 0
                    : row && typeof row.payload === "string" ? row.payload.length / 2
                    : hdr.min_luminance != null ? 6
                    : hdr.max_frame_avg_luminance != null ? 5
                    : hdr.max_luminance != null ? 4 : 3;

                const pane = add(panel, "div", null, "wiz-stack");
                const original = group(pane, "Current record");
                if (hdr) {
                    list(original, describeClean(hdr));
                    const storedCodes = describeCodes(hdr);
                    if (storedCodes.length) {
                        const codeDetails = add(original, "details");
                        add(codeDetails, "summary", "Stored CTA luminance codes");
                        add(codeDetails, "p", storedCodes.join(" · "), "wiz-help");
                    }
                } else {
                    add(original, "p", "No static HDR record is present. Adding one cannot establish hardware support.",
                        "wiz-warning-text");
                }
                const create = hdr ? null : check(original, "create-hdr", "Create a static HDR record here");
                if (item.free != null) {
                    add(original, "p", item.free + " free bytes in this block. Adding a missing luminance code needs "
                        + "one byte. No other records will be removed automatically.", "wiz-help");
                }
                const spaceWarning = add(original, "p", null, "wiz-warning");
                spaceWarning.hidden = true;

                const transfer = group(pane, "Transfer functions", "Presets change the checkboxes below. "
                    + "Select only features the display supports.");
                const presets = add(transfer, "div", null, "wiz-chips");
                const options = add(transfer, "div", null, "wiz-grid");
                const toggles = flags.map(([key, title]) =>
                    check(options, "hdr-" + key, title, originalFlag(hdr, key), {tip: key}));
                const sdrLumWarning = add(transfer, "p",
                    "Luminance codes remain set until you remove them below.", "wiz-warning");
                sdrLumWarning.hidden = true;

                for (const [label, isSdrOnly, pq, hlg] of [
                    ["SDR only", true, false, false],
                    ["HDR10", false, true, false],
                    ["HLG", false, false, true],
                    ["HDR10 + HLG", false, true, true],
                ]) {
                    button(presets, label, () => {
                        if (isSdrOnly) {
                            toggles[0].checked = true;
                            toggles[1].checked = false;
                            toggles[2].checked = false;
                            toggles[3].checked = false;
                            toggles[4].checked = false;
                        } else {
                            // Preserve existing Traditional SDR and Traditional HDR flags.
                            toggles[2].checked = pq;
                            toggles[3].checked = hlg;
                            toggles[4].checked = pq || hlg;
                        }
                        toggles[2].dispatchEvent(new Event("change", {bubbles: true}));
                        updateSdrWarning();
                        ui.requestLivePreview?.();
                    });
                }

                const box = group(pane, "Luminance",
                    "Set the desired content levels for this display mode. Review the encoded values. "
                    + "Screen brightness can vary with the size of the bright area.");
                const physical = add(box, "div", null, "wiz-stack");
                add(physical, "p", "Leave a field blank to keep the original code. Changing peak luminance can also "
                    + "change the brightness represented by the minimum code.", "wiz-help");
                const fields = add(physical, "div", null, "wiz-grid");
                const inputs = channels.map(([key, label, tip], index) => {
                    const existing = hdr?.[key + "_cd_m2"];
                    const opts = {
                        optional: true,
                        decimal: true,
                        tip,
                        limit: "hdr_" + key + "_cd_m2",
                        placeholder: existing != null ? formatNits(existing) + " nits" : "Unchanged",
                    };
                    if (index === 2) {
                        opts.exclusiveMin = 0;
                    } else {
                        opts.min = 50;
                        opts.max = MAX_HDR_LUM_ATTR;
                    }
                    return numeric(fields, "hdr-" + key, label + " (cd/m² / nits)", opts);
                });
                const examples = add(physical, "div", null, "wiz-chips");
                add(examples, "span", "Peak presets", "wiz-help");
                for (const nits of [400, 600, 700, 1000, 1400, 2000, 4000]) {
                    button(examples, nits + " nits", () => {
                        inputs[0].value = String(nits);
                        inputs[0].dispatchEvent(new Event("input", {bubbles: true}));
                        ui.requestLivePreview?.();
                        inputs[0].focus();
                    });
                }

                const quantPreview = add(box, "div", null, "wiz-stack");
                quantPreview.hidden = true;

                const rawDetails = add(box, "details", null, "wiz-advanced");
                add(rawDetails, "summary", "Advanced: raw CTA luminance codes");
                const rawBody = add(rawDetails, "div", null, "wiz-stack");
                const mode = select(rawBody, "hdr-units", "Brightness entry", [
                    ["physical", "Edit in cd/m² (nits)"],
                    ["codes", "Replace raw codes"],
                    ["clear", "Remove brightness codes"],
                ]);
                if (isExtended) {
                    for (const opt of mode.options) {
                        if (opt.value === "codes" || opt.value === "clear") opt.disabled = true;
                    }
                    add(rawBody, "p",
                        "This extended static HDR block (>6 bytes) preserves extra fields; edit brightness in cd/m² instead.",
                        "wiz-help");
                }
                const raw = add(rawBody, "div", null, "wiz-stack");
                add(raw, "p", "CTA-861 stores peak and frame-average brightness on a logarithmic 0–255 scale "
                    + "(50 × 2^(code/32) cd/m²) and minimum luminance relative to peak. "
                    + "Code 0 means unspecified. Leave trailing codes blank to remove them.", "wiz-help");
                const rawFields = add(raw, "div", null, "wiz-grid");
                const codes = channels.map(([key, label], index) => numeric(rawFields, "code-" + key, label + " code",
                    {min: 0, max: 255, optional: index !== 0, value: hdr?.[key]}));

                function updateSdrWarning() {
                    const anyHdrFlag = toggles.slice(1).some(t => t.checked);
                    sdrLumWarning.hidden = !(hasStoredLum && !anyHdrFlag && mode.value !== "clear");
                }

                function updateSpaceWarning() {
                    if (item.free == null) {
                        spaceWarning.hidden = true;
                        return;
                    }
                    let neededBytes = 0;
                    if (!hdr) {
                        let extra = 0;
                        if (mode.value === "physical") {
                            extra = inputs[2].value.trim() ? 3
                                : inputs[1].value.trim() ? 2
                                : inputs[0].value.trim() ? 1 : 0;
                        } else if (mode.value === "codes") {
                            extra = codes.filter(c => c.value.trim() !== "").length;
                        }
                        neededBytes = 4 + extra;
                    } else if (mode.value === "physical") {
                        let targetLen = currentPayloadLen;
                        if (inputs[2].value.trim()) targetLen = Math.max(targetLen, 6);
                        else if (inputs[1].value.trim()) targetLen = Math.max(targetLen, 5);
                        else if (inputs[0].value.trim()) targetLen = Math.max(targetLen, 4);
                        neededBytes = Math.max(0, targetLen - currentPayloadLen);
                    } else if (mode.value === "codes") {
                        const enteredCount = codes.filter(c => c.value.trim() !== "").length;
                        neededBytes = Math.max(0, (3 + enteredCount) - currentPayloadLen);
                    }
                    if (item.free < neededBytes) {
                        spaceWarning.textContent = "Not enough free space in this block (" + item.free
                            + " free bytes available, need " + neededBytes
                            + " bytes for these settings). Free space in Expert → Extensions or omit optional luminance fields.";
                        spaceWarning.hidden = false;
                    } else {
                        spaceWarning.hidden = true;
                    }
                }

                function parseNum(input) {
                    const text = input.value.trim();
                    if (!text) return null;
                    const n = Number(text);
                    return Number.isFinite(n) ? n : NaN;
                }

                function updateQuantPreview() {
                    quantPreview.replaceChildren();
                    const lines = [];
                    if (mode.value === "physical") {
                        const pVal = parseNum(inputs[0]);
                        const aVal = parseNum(inputs[1]);
                        const mVal = parseNum(inputs[2]);
                        let refCode = hdr?.max_luminance || 0;
                        if (pVal !== null) {
                            if (!Number.isFinite(pVal) || pVal < 50 || pVal > MAX_HDR_LUM) {
                                lines.push({
                                    text: "Peak luminance must be between 50 and " + MAX_HDR_LUM_ATTR + " cd/m².",
                                    warn: true,
                                });
                            } else {
                                const code = encodeMaxLum(pVal);
                                const decoded = decodeMaxLum(code);
                                refCode = code;
                                if (hdr?.max_luminance === code) {
                                    lines.push({
                                        text: "Peak luminance: Quantizes to the same CTA code (code " + code
                                            + ", ~" + formatNits(decoded) + " cd/m²) — no byte change.",
                                        warn: true,
                                    });
                                } else {
                                    lines.push({
                                        text: "Peak luminance: encodes to CTA code " + code
                                            + " (" + formatNits(decoded) + " cd/m²).",
                                        warn: false,
                                    });
                                }
                            }
                        }
                        if (aVal !== null) {
                            if (!Number.isFinite(aVal) || aVal < 50 || aVal > MAX_HDR_LUM) {
                                lines.push({
                                    text: "Frame-average peak must be between 50 and " + MAX_HDR_LUM_ATTR + " cd/m².",
                                    warn: true,
                                });
                            } else {
                                const code = encodeMaxLum(aVal);
                                const decoded = decodeMaxLum(code);
                                if (hdr?.max_frame_avg_luminance === code) {
                                    lines.push({
                                        text: "Frame-average peak: Quantizes to the same CTA code (code " + code
                                            + ", ~" + formatNits(decoded) + " cd/m²) — no byte change.",
                                        warn: true,
                                    });
                                } else {
                                    lines.push({
                                        text: "Frame-average peak: encodes to CTA code " + code
                                            + " (" + formatNits(decoded) + " cd/m²).",
                                        warn: false,
                                    });
                                }
                            }
                        }
                        if (mVal !== null) {
                            if (!Number.isFinite(mVal) || mVal <= 0) {
                                lines.push({
                                    text: "Minimum luminance must be a positive number.",
                                    warn: true,
                                });
                            } else if (!refCode) {
                                lines.push({
                                    text: "Minimum luminance requires a Peak luminance value. Enter Peak luminance above first.",
                                    warn: true,
                                });
                            } else {
                                const ref = decodeMaxLum(refCode);
                                if (mVal > ref / 100) {
                                    lines.push({
                                        text: "Minimum luminance cannot exceed 1% of the encoded peak ("
                                            + Number((ref / 100).toPrecision(4)) + " cd/m²).",
                                        warn: true,
                                    });
                                } else {
                                    const code = encodeMinLum(mVal, ref);
                                    const decoded = decodeMinLum(code, ref);
                                    if (hdr?.min_luminance === code) {
                                        lines.push({
                                            text: "Minimum luminance: Quantizes to the same CTA code (code " + code
                                                + ", ~" + formatNits(decoded) + " cd/m²) — no byte change.",
                                            warn: true,
                                        });
                                    } else {
                                        lines.push({
                                            text: "Minimum luminance: encodes to CTA code " + code
                                                + " (" + formatNits(decoded) + " cd/m²).",
                                            warn: false,
                                        });
                                    }
                                }
                            }
                        }
                    } else if (mode.value === "codes") {
                        const c0 = parseNum(codes[0]);
                        const c1 = parseNum(codes[1]);
                        const c2 = parseNum(codes[2]);
                        const validCode = v => Number.isInteger(v) && v >= 0 && v <= 255;
                        const refPeak = validCode(c0) && c0 > 0 ? decodeMaxLum(c0) : null;
                        if (c0 !== null && validCode(c0)) {
                            lines.push({
                                text: c0 === 0
                                    ? "Peak code 0: unspecified."
                                    : "Peak code " + c0 + " → " + formatNits(decodeMaxLum(c0)) + " cd/m².",
                                warn: false,
                            });
                        }
                        if (c1 !== null && validCode(c1)) {
                            lines.push({
                                text: c1 === 0
                                    ? "Frame-average code 0: unspecified."
                                    : "Frame-average code " + c1 + " → " + formatNits(decodeMaxLum(c1)) + " cd/m².",
                                warn: false,
                            });
                        }
                        if (c2 !== null && validCode(c2)) {
                            lines.push({
                                text: c2 === 0
                                    ? "Minimum code 0: unspecified."
                                    : refPeak != null
                                        ? "Minimum code " + c2 + " → " + formatNits(decodeMinLum(c2, refPeak)) + " cd/m²."
                                        : "Minimum code " + c2 + " (needs a nonzero peak code to decode cd/m²).",
                                warn: false,
                            });
                        }
                    }
                    for (const entry of lines) {
                        add(quantPreview, "p", entry.text, entry.warn ? "wiz-warning" : "wiz-help");
                    }
                    quantPreview.hidden = !lines.length;
                }

                function showUnits() {
                    physical.hidden = mode.value !== "physical";
                    raw.hidden = mode.value !== "codes";
                    if (mode.value !== "physical") rawDetails.open = true;
                    updateSdrWarning();
                    updateSpaceWarning();
                    updateQuantPreview();
                }

                mode.addEventListener("change", showUnits);
                for (const input of inputs) {
                    input.addEventListener("input", () => {
                        updateQuantPreview();
                        updateSpaceWarning();
                    });
                }
                for (const codeInput of codes) {
                    codeInput.addEventListener("input", () => {
                        updateQuantPreview();
                        updateSpaceWarning();
                    });
                }
                for (const toggle of toggles) {
                    toggle.addEventListener("change", updateSdrWarning);
                }
                showUnits();

                function collect() {
                    if (create && !create.checked) {
                        invalid(create, 'Check "Create a static HDR record here" to add a new static HDR block.');
                    }
                    if (create && !toggles.slice(1).some(t => t.checked)) {
                        invalid(toggles[2], "Select at least one HDR transfer or metadata feature "
                            + "(PQ, HLG, Traditional HDR, or Static metadata type 1 — or choose an HDR preset above).");
                    }
                    const params = {};
                    flags.forEach(([key], i) => {
                        if (toggles[i].checked !== originalFlag(hdr, key)) params[key] = toggles[i].checked;
                    });
                    let hadQuantizedSame = false;
                    if (mode.value === "physical") {
                        const entered = inputs.map(read);
                        if (entered[0] !== undefined && (entered[0] < 50 || entered[0] > MAX_HDR_LUM)) {
                            invalid(inputs[0], "Peak luminance must be between 50 and " + MAX_HDR_LUM_ATTR + " cd/m².");
                        }
                        if (entered[1] !== undefined && (entered[1] < 50 || entered[1] > MAX_HDR_LUM)) {
                            invalid(inputs[1], "Frame-average peak must be between 50 and " + MAX_HDR_LUM_ATTR + " cd/m².");
                        }
                        if (entered[2] !== undefined) {
                            if (!(entered[2] > 0)) {
                                invalid(inputs[2], "Use a positive luminance or leave this field blank.");
                            }
                            const refCode = entered[0] !== undefined
                                ? encodeMaxLum(entered[0])
                                : (hdr?.max_luminance || 0);
                            if (!refCode) {
                                invalid(inputs[2], "Minimum luminance requires a Peak luminance value. Enter Peak luminance above first.");
                            }
                            const ref = decodeMaxLum(refCode);
                            if (entered[2] > ref / 100) {
                                invalid(inputs[2], "Minimum luminance cannot exceed 1% of the encoded peak ("
                                    + Number((ref / 100).toPrecision(4)) + " cd/m²).");
                            }
                        }
                        if (entered[0] !== undefined) {
                            const code = encodeMaxLum(entered[0]);
                            if (code === hdr?.max_luminance) hadQuantizedSame = true;
                            else params.max_luminance_cd_m2 = entered[0];
                        }
                        if (entered[1] !== undefined) {
                            const code = encodeMaxLum(entered[1]);
                            if (code === hdr?.max_frame_avg_luminance) hadQuantizedSame = true;
                            else params.max_frame_avg_luminance_cd_m2 = entered[1];
                        }
                        if (entered[2] !== undefined) {
                            const ref = decodeMaxLum(entered[0] !== undefined
                                ? encodeMaxLum(entered[0])
                                : hdr.max_luminance);
                            const code = encodeMinLum(entered[2], ref);
                            if (code === hdr?.min_luminance) hadQuantizedSame = true;
                            else params.min_luminance_cd_m2 = entered[2];
                        }
                    } else if (mode.value === "codes") {
                        if (isExtended) {
                            rawDetails.open = true;
                            invalid(mode, "This extended static HDR block (>6 bytes) preserves extra fields; edit brightness in cd/m² instead.");
                        }
                        const values = codes.map(read);
                        if (values[1] === undefined && values[2] !== undefined) {
                            rawDetails.open = true;
                            invalid(codes[1], "Enter 0 for an unspecified frame average before the minimum code.");
                        }
                        params.luminance_codes = values.filter(value => value !== undefined);
                    } else {
                        if (isExtended) {
                            rawDetails.open = true;
                            invalid(mode, "This extended static HDR block (>6 bytes) preserves extra fields; edit brightness in cd/m² instead.");
                        }
                        params.luminance_codes = [];
                    }
                    if (!Object.keys(params).length) {
                        throw new Error(hadQuantizedSame
                            ? "The entered values encode to the exact same CTA codes already stored."
                            : "No HDR fields have changed.");
                    }
                    const step = {type: "set_hdr_static", extension: item.extension, params};
                    if (item.collection !== undefined) step.collection = item.collection;
                    if (item.record_index !== undefined) params.record_index = item.record_index;
                    return [step];
                }

                return {pane, collect};
            }

            function choose() {
                const item = choices[destination.selectedIndex];
                if (!panes.has(item)) panes.set(item, buildPane(item));
                panel.replaceChildren(panes.get(item).pane);
            }

            destination.addEventListener("change", () => {
                choose();
                ui.requestLivePreview?.();
            });
            choose();

            return {
                collect() {
                    return panes.get(choices[destination.selectedIndex]).collect();
                },
                summarize(parent, result, steps) {
                    const step = steps?.[0];
                    const item = (step && choices.find(c =>
                        c.extension === step.extension
                        && c.collection === step.collection
                        && c.record_index === step.params?.record_index))
                        || choices[destination.selectedIndex];
                    const target = ctaGroups(result).find(g =>
                        g.extension === item.extension && g.collection === item.collection);
                    const hdr = target?.rows[item.record_index ?? item.rows.length]?.decoded;
                    if (hdr?.static_metadata_type1 === undefined) throw new Error("Cannot verify the selected HDR record.");
                    add(parent, "strong", item.label + " · encoded HDR settings");
                    const features = flags.filter(([key]) => originalFlag(hdr, key)).map(([, title]) => title);
                    add(parent, "p", features.join(", ") || "All static HDR features cleared.");
                    list(parent, describeClean(hdr));
                    const rawCodes = describeCodes(hdr);
                    if (rawCodes.length) {
                        const details = add(parent, "details");
                        add(details, "summary", "Encoded CTA luminance codes");
                        add(details, "p", rawCodes.join(" · "), "wiz-help");
                    }
                },
            };
        },
    });
})();
