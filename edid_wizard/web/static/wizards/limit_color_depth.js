/* The setting limits advertised input formats, independently of panel color depth. */
(() => {
    "use strict";

    const DEPTH_LABELS = {
        6: "6 bpc — basic 6-bit panels",
        8: "8 bpc — standard SDR",
        10: "10 bpc — standard HDR10",
        12: "12 bpc — deep color / Dolby Vision",
        14: "14 bpc",
        16: "16 bpc",
    };

    window.registerWizard({
        id: "limit-color-depth",
        title: "Limit color depth",
        reviewTitle: "the input depth limit",
        description: "Restrict advertised 10, 12, or 16-bit input formats.",
        checkEligibility(doc) {
            return doc?.base?.features?.video_input?.is_digital ? "" : "Requires a digital display input.";
        },
        build({root, doc, ui}) {
            const {group, add, button, ctaGroups, select, check, list, invalid} = ui;
            const input = doc.base.features?.video_input;
            if (!input?.is_digital) {
                add(root, "p", "Input depth limits require a digital display input. "
                    + "Check Video input in Expert → Base → Video input.", "wiz-warning");
                if (ui.jumpToExpert) {
                    const row = add(root, "div", null, "wiz-chips");
                    button(row, "Open Expert → Base", () => ui.jumpToExpert("base"));
                }
                return null;
            }

            const records = data => ctaGroups(data).flatMap(g => g.rows.map(r => r.decoded).filter(Boolean));
            const base422 = data => data.base.edid_revision === 4 && data.base.features.color_type.includes("4:2:2");
            const cta422 = ext => ext.tag === 2 && ext.decoded?.ycbcr422;
            const isDolbyVision = block => block.profile !== undefined && block.version !== undefined;

            function describe(data) {
                const report = [];
                const depth = data.base.features.video_input.bit_depth;
                if (depth) report.push("Base digital input · " + depth + " bpc");
                if (base422(data)) report.push("Base YCbCr 4:2:2 · no separate depth limit");
                for (const block of records(data)) {
                    if (block.interface_bit_depth) {
                        report.push("VESA display device input · " + block.interface_bit_depth + " bpc");
                    }
                    for (const [key, name, suffix] of [
                        ["dc_", "HDMI Deep Color", "bit"], ["dc_420_", "HDMI 4:2:0", "bit"],
                        ["dsc_", "Display Stream Compression", "bpc"],
                    ]) {
                        const values = [10, 12, 16].filter(n => block[key + (suffix === "bit" ? n * 3 : n) + suffix]);
                        if (values.length) {
                            const extra = key === "dc_" && block.dc_y444 ? " (including YCbCr 4:4:4)" : "";
                            report.push(name + " · " + values.join(", ") + " bpc" + extra);
                        } else if (key === "dc_" && block.dc_y444) {
                            report.push("HDMI Deep Color · YCbCr 4:4:4 flag");
                        }
                    }
                    if (isDolbyVision(block)) {
                        if (block.profile) {
                            const parts = [];
                            if (block.profile.low_latency) parts.push("Low-Latency");
                            if (block.profile.rgb_444_depth) parts.push("RGB 4:4:4 " + block.profile.rgb_444_depth + " bpc");
                            parts.push("12-bit input");
                            const issueSuffix = block.issues?.length ? " — " + block.issues.join("; ") : "";
                            report.push("Dolby Vision v" + block.version + " (" + parts.join(", ") + ")" + issueSuffix);
                        } else {
                            const detail = block.issues?.length ? block.issues.join("; ") : "unverified layout";
                            report.push("Dolby Vision v" + block.version + " (unverified — " + detail + ")");
                        }
                    }
                }
                for (const ext of data.extensions) {
                    const block = ext.decoded;
                    if (!block) continue;
                    if (cta422(ext)) {
                        report.push("CTA block " + ext.index + " YCbCr 4:2:2 · up to 12 bpc");
                    }
                    if (ext.tag === 0x40) {
                        const label = "DI-EXT " + ext.index;
                        report.push(label + " · " + block.data_format + " (preserved)");
                        for (const [name, values] of [
                            ["B/G/R", block.bgr_depths], ["Cb/Y/Cr or Pb/Y/Pr", block.component_depths],
                        ]) {
                            if (values.some(n => n !== null)) {
                                const bits = values.map(n => n ?? "unspecified").join("/");
                                report.push(label + " " + name + " · " + bits + " bpc");
                            }
                        }
                    }
                    const p = block.display_params;
                    if (p?.color_depth) report.push("DisplayID input · " + p.color_depth + " bpc");
                    const ifaceList = block.interfaces?.length
                        ? block.interfaces
                        : (block.interface_features ? [block.interface_features] : []);
                    for (let idx = 0; idx < ifaceList.length; idx++) {
                        const f = ifaceList[idx];
                        const prefix = ifaceList.length > 1
                            ? "DisplayID interface " + (idx + 1) + " "
                            : "DisplayID ";
                        for (const [name, values] of [
                            ["RGB", f.rgb], ["YCbCr 4:4:4", f.ycbcr444],
                            ["YCbCr 4:2:2", f.ycbcr422], ["YCbCr 4:2:0", f.ycbcr420],
                        ]) {
                            if (values?.length) report.push(prefix + name + " · " + values.join(", ") + " bpc");
                        }
                    }
                }
                return report;
            }

            function highestDepth(data) {
                let max = data.base.features?.video_input?.bit_depth || 0;
                if (base422(data)) max = Math.max(max, 12);
                for (const block of records(data)) {
                    if (block.interface_bit_depth) max = Math.max(max, block.interface_bit_depth);
                    for (const [key, suffix] of [["dc_", "bit"], ["dc_420_", "bit"], ["dsc_", "bpc"]]) {
                        for (const n of [10, 12, 16]) {
                            if (block[key + (suffix === "bit" ? n * 3 : n) + suffix]) max = Math.max(max, n);
                        }
                    }
                    if (isDolbyVision(block)) {
                        max = Math.max(max, 12, block.profile?.rgb_444_depth || 0);
                    }
                }
                for (const ext of data.extensions) {
                    const block = ext.decoded;
                    if (!block) continue;
                    if (cta422(ext)) max = Math.max(max, 12);
                    if (ext.tag === 0x40) {
                        for (const d of [...(block.bgr_depths || []), ...(block.component_depths || [])]) {
                            if (d) max = Math.max(max, d);
                        }
                    }
                    if (block.display_params?.color_depth) max = Math.max(max, block.display_params.color_depth);
                    const ifaceList = block.interfaces?.length
                        ? block.interfaces
                        : (block.interface_features ? [block.interface_features] : []);
                    for (const f of ifaceList) {
                        for (const arr of [f.rgb, f.ycbcr444, f.ycbcr422, f.ycbcr420]) {
                            for (const d of arr || []) max = Math.max(max, d);
                        }
                    }
                }
                return max;
            }

            function findConflicts(targetBpc) {
                const warnings = [];
                for (const ext of doc.extensions) {
                    const block = ext.decoded;
                    if (!block || ext.error) continue;
                    if (ext.tag === 0x40) {
                        const declared = Math.max(
                            0,
                            ...(block.bgr_depths || []).map(d => d || 0),
                            ...(block.component_depths || []).map(d => d || 0),
                        );
                        if (declared > targetBpc) {
                            warnings.push("DI-EXT block " + ext.index + " preserves " + declared
                                + " bpc input depths, which conflicts with a " + targetBpc
                                + " bpc limit. Choose at least " + declared + " bpc or edit/remove DI-EXT in Expert → Extensions.");
                        } else {
                            const mappingLimit = ({0x24: 8, 0x48: 8, 0x49: 16})[block.data_format_code] || 0;
                            const hasUnspecifiedBgr = (block.bgr_depths || []).some(d => d == null);
                            if ((block.data_format_code === 0x49 && targetBpc <= 8)
                                || (hasUnspecifiedBgr && targetBpc < mappingLimit)) {
                                warnings.push("DI-EXT block " + ext.index + " (" + block.data_format
                                    + ") cannot confirm a " + targetBpc + " bpc limit. Choose a higher depth or inspect DI-EXT in Expert → Extensions.");
                            }
                        }
                    }
                    if (ext.tag === 0x70) {
                        const ifaceList = block.interfaces?.length
                            ? block.interfaces
                            : (block.interface_features ? [block.interface_features] : []);
                        for (let idx = 0; idx < ifaceList.length; idx++) {
                            const f = ifaceList[idx];
                            const prefix = ifaceList.length > 1
                                ? "DisplayID block " + ext.index + " interface " + (idx + 1) + " "
                                : "DisplayID block " + ext.index + " ";
                            for (const [fmtName, values] of [
                                ["RGB", f.rgb], ["YCbCr 4:4:4", f.ycbcr444],
                                ["YCbCr 4:2:2", f.ycbcr422], ["YCbCr 4:2:0", f.ycbcr420],
                            ]) {
                                if (values?.length && !values.some(d => d <= targetBpc)) {
                                    const lowest = Math.min(...values);
                                    warnings.push(prefix + fmtName
                                        + " only advertises " + values.join(", ") + " bpc, so " + targetBpc
                                        + " bpc would leave that format empty. Choose at least " + lowest + " bpc.");
                                }
                            }
                        }
                    }
                }
                return warnings;
            }

            const detected = describe(doc);
            const current = group(root, "Advertised inputs");
            list(current, detected.length ? detected : ["No explicit higher input depths were found."]);

            const box = group(root, "Choose an input limit", "This limits what the EDID advertises. The panel’s native "
                + "depth and the graphics driver’s actual output are separate.");

            const maxDetected = highestDepth(doc);
            let options = [8, 10, 12, 14, 16];
            if (!doc.six_bpc_restriction) options.unshift(6);
            if (maxDetected >= 8) {
                options = options.filter(n => n <= maxDetected);
            }
            const lowerOptions = maxDetected >= 8 ? options.filter(n => n < maxDetected) : [];
            const defaultDepth = lowerOptions.length ? lowerOptions[lowerOptions.length - 1] : "";

            const depth = select(box, "max-bpc", "Maximum bits per component", [
                ["", "Choose a limit"],
                ...options.map(n => [n, DEPTH_LABELS[n] || (n + " bpc")]),
            ], {value: defaultDepth, tip: "input_depth_limit"});

            if (doc.six_bpc_restriction) {
                add(box, "p", "6 bpc unavailable: " + doc.six_bpc_restriction, "wiz-help");
            }

            const note = base422(doc) || doc.extensions.some(cta422)
                ? add(box, "p", "Below 12 bpc, the base and CTA 4:2:2 flags are removed because they allow "
                    + "12-bit samples independently of Deep Color. DisplayID lists 4:2:2 depths separately.", "wiz-help")
                : null;

            const profiles = records(doc).filter(isDolbyVision);
            const requiresRemoval = profiles.some(block => !block.profile || block.issues?.length);
            const dolby = profiles.length
                ? check(box, "remove-dolby", "Remove Dolby Vision from this EDID", false,
                    {note: requiresRemoval
                        ? "Required at every depth because this Dolby Vision layout cannot be verified. HDR10 and HLG stay intact."
                        : "Required below 12 bpc. HDR10 and HLG stay intact."})
                : null;
            const dolbyNote = dolby ? dolby.closest(".wiz-field")?.querySelector(".wiz-help") : null;

            const conflictBox = add(box, "div", null, "wiz-warning wiz-stack");
            const conflictList = add(conflictBox, "div", null, "wiz-stack");
            if (ui.jumpToExpert) {
                const conflictActions = add(conflictBox, "div", null, "wiz-chips");
                button(conflictActions, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
            }
            conflictBox.hidden = true;

            function updateState() {
                const hasValue = depth.value !== "";
                const val = Number(depth.value);
                const below12 = hasValue && val < 12;
                if (note) note.hidden = !below12;
                if (dolbyNote && !requiresRemoval) {
                    dolbyNote.textContent = hasValue && val >= 12
                        ? "Optional at 12 bpc or higher. HDR10 and HLG stay intact."
                        : "Required below 12 bpc. HDR10 and HLG stay intact.";
                    if (dolby && hasValue && val >= 12) dolby.checked = false;
                }
                const conflicts = hasValue ? findConflicts(val) : [];
                conflictList.replaceChildren();
                for (const msg of conflicts) add(conflictList, "p", msg);
                conflictBox.hidden = !conflicts.length;
            }

            depth.addEventListener("change", updateState);
            updateState();

            return {
                collect() {
                    if (!options.some(n => String(n) === depth.value)) {
                        invalid(depth, "Choose a color depth limit.");
                    }
                    const max_bpc = Number(depth.value);
                    if (dolby && !dolby.checked && (requiresRemoval || max_bpc < 12)) {
                        invalid(dolby, requiresRemoval
                            ? 'Select "Remove Dolby Vision from this EDID" to continue, because this Dolby Vision block cannot be verified.'
                            : 'Dolby Vision requires 12-bit input. Select "Remove Dolby Vision from this EDID" (HDR10 and HLG stay intact), or choose 12 bpc or higher.');
                    }
                    return [{type: "limit_color_depth", params: {
                        max_bpc,
                        remove_dolby_vision: dolby?.checked || false,
                    }}];
                },
                summarize(parent, result, steps) {
                    const {max_bpc, remove_dolby_vision} = steps[0].params;
                    add(parent, "strong", "Advertised input limit · " + max_bpc + " bpc");
                    if (remove_dolby_vision) add(parent, "p", "Dolby Vision removed.", "wiz-warning-text");
                    const report = describe(result);
                    if (report.length) list(parent, report);
                    else add(parent, "p", "No explicit higher input depths remain.");
                },
            };
        },
    });
})();
