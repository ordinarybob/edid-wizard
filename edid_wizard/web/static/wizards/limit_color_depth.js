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
        title: "Color depth & RGB",
        reviewTitle: "color depth & pixel format",
        description: "Limit or unlock advertised color depth, or force RGB 4:4:4.",
        checkEligibility(doc, ui) {
            if (!doc?.base?.features?.video_input?.is_digital) {
                return "Requires a digital display input.";
            }
            const restricted = ui?.limitRestrictions?.(doc)?.limit_color_depth || "";
            if (restricted) return restricted;
            return "";
        },
        build({root, doc, ui, prefill}) {
            const {
                group, add, button, ctaGroups, displayIdExtensions, displayIdInterfaces,
                limitRestrictions, unresolvedReason, select, check, list, visible, invalid,
            } = ui;
            const input = doc.base.features?.video_input;
            if (!input?.is_digital) {
                add(root, "p", "Color depth and RGB controls require a digital display input. "
                    + "Check Video input in Expert → Base → Video input.", "wiz-warning");
                if (ui.jumpToExpert) {
                    const row = add(root, "div", null, "wiz-chips");
                    button(row, "Open Expert → Base", () => ui.jumpToExpert("base"));
                }
                return null;
            }
            const limitRestricted = limitRestrictions(doc).limit_color_depth;
            if (limitRestricted) {
                add(root, "p", limitRestricted, "wiz-warning");
                if (ui.jumpToExpert) {
                    const actions = add(root, "div", null, "wiz-chips");
                    button(actions, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
                }
                return null;
            }

            const records = data => ctaGroups(data).flatMap(g => g.rows.map(r => r.decoded).filter(Boolean));
            const base444 = data => data.base.edid_revision === 4
                && /Y(?:CrCb|CbCr)\s*4:4:4/.test(data.base.features?.color_type || "");
            const base422 = data => data.base.edid_revision === 4
                && (data.base.features?.color_type || "").includes("4:2:2");
            const cta444 = ext => ext.tag === 2 && ext.decoded?.ycbcr444;
            const cta422 = ext => ext.tag === 2 && ext.decoded?.ycbcr422;
            const isDolbyVision = block => block.profile !== undefined && block.version !== undefined;

            function formatVicList(vics) {
                if (!vics.length) return "";
                const shown = vics.slice(0, 8).map(v => "VIC " + v).join(", ");
                return vics.length > 8 ? shown + ", …" : shown;
            }

            function scanY420Blocks(data) {
                const vdbGroups = [];
                const vdbModes = [];
                const capMaps = [];
                for (const grp of ctaGroups(data)) {
                    for (const row of grp.rows || []) {
                        if (row?.tag !== 7 || typeof row.payload !== "string" || row.payload.length < 2) continue;
                        const extTag = parseInt(row.payload.slice(0, 2), 16);
                        if (extTag === 0x0e) {
                            const svds = Array.isArray(row.decoded) ? row.decoded : [];
                            const vics = svds.map(s => s?.vic).filter(v => Number.isInteger(v));
                            const count = svds.length || Math.max(0, Math.floor(row.payload.length / 2) - 1);
                            if (count > 0) {
                                vdbGroups.push({label: grp.label, count, vics});
                                for (const vic of vics) vdbModes.push({label: grp.label, vic});
                            }
                        } else if (extTag === 0x0f) {
                            const map = row.decoded;
                            const allModes = Boolean(map?.all_modes);
                            const count = Array.isArray(map?.svd_indices) ? map.svd_indices.length : 0;
                            capMaps.push({label: grp.label, allModes, count});
                        }
                    }
                }
                const totalVdbModes = vdbGroups.reduce((sum, g) => sum + g.count, 0);
                return {vdbGroups, vdbModes, totalVdbModes, capMaps};
            }

            function formatY420StripWarning(info) {
                const n = info.totalVdbModes;
                const noun = n === 1 ? "4:2:0-only video mode" : "4:2:0-only video modes";
                const vicText = formatVicList(info.vdbModes.map(m => m.vic));
                return `Warning: stripping YCbCr 4:2:0 deletes CTA 0x0E Video Data Blocks and removes ${n} ${noun}`
                    + (vicText ? ` (${vicText})` : "")
                    + " (such as 4K60 on HDMI 2.0). Uncheck this option to keep those modes.";
            }

            function describe(data) {
                const report = [];
                const depth = data.base.features.video_input.bit_depth;
                if (depth) report.push("Base digital input · " + depth + " bpc");
                if (base444(data)) report.push("Base YCbCr 4:4:4");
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
                            const extra = key === "dc_" && block.dc_y444
                                ? " (including YCbCr 4:4:4)"
                                : key === "dsc_" && block.dsc_native_420
                                    ? " (including Native 4:2:0)"
                                    : "";
                            report.push(name + " · " + values.join(", ") + " bpc" + extra);
                        } else if (key === "dc_" && block.dc_y444) {
                            report.push("HDMI Deep Color · YCbCr 4:4:4 flag");
                        } else if (key === "dsc_" && block.dsc_native_420) {
                            report.push("Display Stream Compression · Native 4:2:0 flag");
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
                const y420Info = scanY420Blocks(data);
                for (const grp of y420Info.vdbGroups) {
                    const noun = grp.count === 1 ? "4:2:0-only VIC mode" : "4:2:0-only VIC modes";
                    const vicText = formatVicList(grp.vics);
                    report.push(
                        `${grp.label} YCbCr 4:2:0 Video Data Block (0x0E) · ${grp.count} ${noun}`
                        + (vicText ? ` (${vicText})` : ""),
                    );
                }
                for (const map of y420Info.capMaps) {
                    const detail = map.allModes
                        ? "all regular SVDs"
                        : (map.count === 1 ? "1 SVD" : `${map.count} SVDs`);
                    report.push(`${map.label} YCbCr 4:2:0 Capability Map (0x0F) · ${detail}`);
                }
                for (const ext of data.extensions || []) {
                    const block = ext.decoded;
                    if (!block) continue;
                    if (cta444(ext)) {
                        report.push("CTA block " + ext.index + " YCbCr 4:4:4");
                    }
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
                }
                for (const ext of displayIdExtensions(data)) {
                    const block = ext.decoded;
                    const p = block.display_params;
                    if (p?.color_depth) report.push("DisplayID input · " + p.color_depth + " bpc");
                    const tagLabel = block.version_major === 1 ? "DisplayID 1.x 0x0F" : "DisplayID 2.x 0x26";
                    const ifaceList = displayIdInterfaces(block);
                    for (let idx = 0; idx < ifaceList.length; idx++) {
                        const f = ifaceList[idx];
                        const prefix = ifaceList.length > 1
                            ? "DisplayID interface " + (idx + 1) + " "
                            : "DisplayID ";
                        for (const [name, values] of [
                            ["RGB", f.rgb], ["YCbCr 4:4:4", f.ycbcr444],
                            ["YCbCr 4:2:2", f.ycbcr422], ["YCbCr 4:2:0", f.ycbcr420],
                        ]) {
                            if (values?.length) {
                                report.push(prefix + name + " · " + values.join(", ") + " bpc (" + tagLabel + ")");
                            }
                        }
                        if (f.minimum_420_khz) {
                            report.push(
                                prefix + "YCbCr 4:2:0 min pixel clock · "
                                + Number((f.minimum_420_khz / 1000).toFixed(2)) + " MHz (" + tagLabel + ")",
                            );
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
                for (const ext of data.extensions || []) {
                    const block = ext.decoded;
                    if (!block) continue;
                    if (cta422(ext)) max = Math.max(max, 12);
                    if (ext.tag === 0x40) {
                        for (const d of [...(block.bgr_depths || []), ...(block.component_depths || [])]) {
                            if (d) max = Math.max(max, d);
                        }
                    }
                }
                for (const ext of displayIdExtensions(data)) {
                    const block = ext.decoded;
                    if (block.display_params?.color_depth) max = Math.max(max, block.display_params.color_depth);
                    for (const f of displayIdInterfaces(block)) {
                        for (const arr of [f.rgb, f.ycbcr444, f.ycbcr422, f.ycbcr420]) {
                            for (const d of arr || []) max = Math.max(max, d);
                        }
                    }
                }
                return max;
            }

            function findConflicts(targetBpc) {
                const warnings = [];
                for (const ext of doc.extensions || []) {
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
                }
                for (const ext of displayIdExtensions(doc)) {
                    const ifaceList = displayIdInterfaces(ext.decoded);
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
                return warnings;
            }

            const limitUnresolved = unresolvedReason(doc);
            const limitBlockReason = limitUnresolved || "";
            const initialY420 = scanY420Blocks(doc);

            const detected = describe(doc);
            const current = group(root, "Advertised inputs");
            list(current, detected.length ? detected : ["No explicit higher input depths or YCbCr declarations were found."]);

            const VALID_MODES = ["limit", "unlock", "force-rgb"];
            const initialMode = VALID_MODES.includes(prefill?.mode) ? prefill.mode : "limit";
            const mode = select(root, "depth-mode", "Color mode", [
                ["limit", "Limit maximum color depth (default)"],
                ["unlock", "Unlock higher color depth (8 / 10 / 12 bpc)"],
                ["force-rgb", "Force RGB 4:4:4 (strip YCbCr subsampling)"],
            ], {value: initialMode});

            const box = group(root, "Choose an input limit", "This limits what the EDID advertises. The panel’s native "
                + "depth and the graphics driver’s actual output are separate.");

            let limitBlockedBox = null;
            if (limitBlockReason) {
                limitBlockedBox = add(box, "div", null, "wiz-warning wiz-stack");
                add(limitBlockedBox, "p", limitBlockReason);
                if (limitUnresolved && doc.unresolved?.length) list(limitBlockedBox, doc.unresolved);
                add(limitBlockedBox, "p",
                    "You can still switch Color mode above to Unlock higher color depth or Force RGB 4:4:4.",
                    "wiz-help");
                if (ui.jumpToExpert) {
                    const actions = add(limitBlockedBox, "div", null, "wiz-chips");
                    button(actions, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
                }
            }

            const maxDetected = highestDepth(doc);
            let options = [8, 10, 12, 14, 16];
            if (!doc.six_bpc_restriction) options.unshift(6);
            if (maxDetected >= 8) {
                options = options.filter(n => n <= maxDetected);
            }
            const lowerOptions = maxDetected >= 8 ? options.filter(n => n < maxDetected) : [];
            const prefillLimit =
                prefill?.target_bpc !== undefined &&
                prefill?.target_bpc !== null &&
                options.includes(Number(prefill.target_bpc))
                    ? Number(prefill.target_bpc)
                    : null;
            const defaultDepth = prefillLimit ?? (lowerOptions.length ? lowerOptions[lowerOptions.length - 1] : "");

            const depth = select(box, "max-bpc", "Maximum bits per component", [
                ["", "Choose a limit"],
                ...options.map(n => [n, DEPTH_LABELS[n] || (n + " bpc")]),
            ], {value: defaultDepth, tip: "input_depth_limit"});

            const sixBpcNote = doc.six_bpc_restriction
                ? add(box, "p", "6 bpc unavailable: " + doc.six_bpc_restriction, "wiz-help")
                : null;
            const noLowerLimitNote = !lowerOptions.length
                ? add(box, "p",
                    "No input depth above the available limit options was detected. "
                    + "Switch Color mode above to Unlock higher color depth or Force RGB 4:4:4 if you want to raise depth or strip YCbCr.",
                    "wiz-help")
                : null;

            const note = base422(doc) || (doc.extensions || []).some(cta422)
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

            const unlockBox = group(root, "Unlock higher color depth",
                "Raise advertised digital bit-depth flags so drivers can offer 8, 10, or 12 bpc when the panel and link support it.");
            const prefillUnlock = [8, 10, 12].includes(Number(prefill?.target_bpc))
                ? Number(prefill.target_bpc)
                : (maxDetected >= 10 ? 12 : 10);
            const unlockBpc = select(unlockBox, "unlock-bpc", "Target color depth", [
                [8, "8 bpc — standard SDR"],
                [10, "10 bpc — standard HDR10"],
                [12, "12 bpc — deep color"],
            ], {value: prefillUnlock});
            const unlockY444 = check(unlockBox, "unlock-y444", "Include YCbCr 4:4:4 deep color flags", true);
            const unlockDid = check(unlockBox, "unlock-displayid", "Update DisplayID 1.x / 2.x interface bit depths", true);
            if (doc.base.edid_revision < 4) {
                const hasEditableDepthBlocks = records(doc).some(b =>
                    b.max_tmds_clock_mhz !== undefined
                    || b.source_physical_address !== undefined
                    || b.physical_address !== undefined
                    || (b.max_frl_rate !== undefined && (b.version == null || b.version === 1))
                ) || displayIdExtensions(doc).some(ext =>
                    Boolean(ext.decoded.display_params?.color_depth) || displayIdInterfaces(ext.decoded).length > 0
                );
                add(
                    unlockBox,
                    "p",
                    hasEditableDepthBlocks
                        ? "EDID 1.3 base header byte 20 is left unchanged; HDMI Deep Color and DisplayID declarations are still updated where present."
                        : "EDID 1.3 base header byte 20 is left unchanged, and no HDMI Deep Color or DisplayID depth blocks were found to update. Add an HDMI/DisplayID extension or upgrade to EDID 1.4 in Expert mode first.",
                    "wiz-help",
                );
            }

            const rgbBox = group(root, "Force RGB 4:4:4",
                "Strip advertised YCbCr subsampling flags so drivers prefer full-chroma RGB 4:4:4 output.");
            const stripY422 = check(rgbBox, "strip-y422", "Strip YCbCr 4:2:2 declarations", true);
            const stripY420 = check(rgbBox, "strip-y420", "Strip YCbCr 4:2:0 declarations and video blocks", true);
            const y420ModeWarning = initialY420.totalVdbModes > 0
                ? add(rgbBox, "p", formatY420StripWarning(initialY420), "wiz-warning")
                : null;
            const stripY444 = check(rgbBox, "strip-y444", "Strip YCbCr 4:4:4 declarations", false);

            function updateState() {
                if (limitBlockReason) {
                    if (note) note.hidden = true;
                    conflictBox.hidden = true;
                    return;
                }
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

            function updateRgbState() {
                if (y420ModeWarning) {
                    y420ModeWarning.hidden = mode.value !== "force-rgb" || !stripY420.checked;
                }
            }

            function syncMode() {
                const currentMode = mode.value;
                const isLimit = currentMode === "limit";
                const isLimitAllowed = isLimit && !limitBlockReason;
                const isUnlock = currentMode === "unlock";
                const isRgb = currentMode === "force-rgb";

                box.hidden = !isLimit;
                if (limitBlockedBox) limitBlockedBox.hidden = !isLimit || !limitBlockReason;
                visible(depth, isLimitAllowed);
                if (sixBpcNote) sixBpcNote.hidden = !isLimitAllowed;
                if (noLowerLimitNote) noLowerLimitNote.hidden = !isLimitAllowed;
                if (dolby) visible(dolby, isLimitAllowed);

                unlockBox.hidden = !isUnlock;
                visible(unlockBpc, isUnlock);
                visible(unlockY444, isUnlock);
                visible(unlockDid, isUnlock);

                rgbBox.hidden = !isRgb;
                visible(stripY422, isRgb);
                visible(stripY420, isRgb);
                visible(stripY444, isRgb);

                if (isLimit) updateState();
                updateRgbState();
            }

            mode.addEventListener("change", syncMode);
            depth.addEventListener("change", updateState);
            stripY420.addEventListener("change", updateRgbState);
            syncMode();

            return {
                collect() {
                    if (mode.value === "unlock") {
                        const target_bpc = Number(unlockBpc.value);
                        if (![8, 10, 12].includes(target_bpc)) {
                            invalid(unlockBpc, "Choose 8, 10, or 12 bpc.");
                        }
                        return [{type: "unlock_color_depth", params: {
                            target_bpc,
                            include_y444: unlockY444.checked,
                            include_displayid: unlockDid.checked,
                        }}];
                    }
                    if (mode.value === "force-rgb") {
                        if (!stripY422.checked && !stripY420.checked && !stripY444.checked) {
                            invalid(stripY422, "Select at least one YCbCr format to strip.");
                        }
                        return [{type: "force_rgb_444", params: {
                            strip_y422: stripY422.checked,
                            strip_y420: stripY420.checked,
                            strip_y444: stripY444.checked,
                        }}];
                    }
                    if (limitBlockReason) {
                        invalid(mode, limitBlockReason);
                    }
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
                    const step = steps?.[0];
                    if (step?.type === "unlock_color_depth") {
                        add(parent, "strong", "Advertised input depth unlocked · " + step.params.target_bpc + " bpc");
                        const report = describe(result);
                        if (report.length) list(parent, report);
                        else add(parent, "p", "No explicit higher input depths or YCbCr declarations were found.");
                        return;
                    }
                    if (step?.type === "force_rgb_444") {
                        const stripped = [];
                        if (step.params.strip_y422) stripped.push("YCbCr 4:2:2");
                        if (step.params.strip_y420) stripped.push("YCbCr 4:2:0");
                        if (step.params.strip_y444) stripped.push("YCbCr 4:4:4");
                        add(parent, "strong", "Force RGB 4:4:4 · stripped " + stripped.join(", "));
                        if (step.params.strip_y420 && initialY420.totalVdbModes > 0) {
                            const afterY420 = scanY420Blocks(result);
                            const removedCount = Math.max(0, initialY420.totalVdbModes - afterY420.totalVdbModes);
                            if (removedCount > 0) {
                                const noun = removedCount === 1 ? "4:2:0-only video mode" : "4:2:0-only video modes";
                                const vicText = formatVicList(initialY420.vdbModes.map(m => m.vic));
                                add(
                                    parent,
                                    "p",
                                    `Removed ${removedCount} CTA 0x0E ${noun}${vicText ? ` (${vicText})` : ""}.`,
                                    "wiz-warning-text",
                                );
                            }
                        }
                        const report = describe(result);
                        if (report.length) list(parent, report);
                        else add(parent, "p", "No explicit YCbCr declarations or higher input depths remain.");
                        return;
                    }
                    const {max_bpc, remove_dolby_vision} = step.params;
                    add(parent, "strong", "Advertised input limit · " + max_bpc + " bpc");
                    if (remove_dolby_vision) add(parent, "p", "Dolby Vision removed.", "wiz-warning-text");
                    const report = describe(result);
                    if (report.length) list(parent, report);
                    else add(parent, "p", "No explicit higher input depths or YCbCr declarations remain.");
                },
            };
        },
    });
})();
