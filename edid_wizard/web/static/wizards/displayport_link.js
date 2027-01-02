/* Guided probing task: DisplayID timing range, interface features, and Adaptive-Sync. */
(() => {
    "use strict";

    const MIN_420_STEP_KHZ = 74250;
    const MIN_420_MAX_KHZ = MIN_420_STEP_KHZ * 255;
    const MIN_420_CHIPS = [
        [0, "0 kHz (any rate)"],
        [297000, "297 MHz"],
        [594000, "594 MHz"],
        [1188000, "1188 MHz"],
    ];

    function formatDepthList(depths) {
        return Array.isArray(depths) && depths.length ? depths.join("/") + " bpc" : "none";
    }

    function describeInterface(iface, index, total, blockIndex = null) {
        const parts = [];
        if (iface.interface_type) parts.push(iface.interface_type);
        if (iface.rgb?.length) parts.push(`RGB ${formatDepthList(iface.rgb)}`);
        if (iface.ycbcr444?.length) parts.push(`4:4:4 ${formatDepthList(iface.ycbcr444)}`);
        if (iface.ycbcr422?.length) parts.push(`4:2:2 ${formatDepthList(iface.ycbcr422)}`);
        if (iface.ycbcr420?.length) {
            const minRate = iface.minimum_420_khz ? ` (min ${iface.minimum_420_khz} kHz)` : " (any rate)";
            parts.push(`4:2:0 ${formatDepthList(iface.ycbcr420)}${minRate}`);
        } else {
            parts.push("4:2:0 off");
        }
        const blockTag = blockIndex != null ? ` (block ${blockIndex})` : "";
        const prefix = total > 1 ? `Interface ${index + 1}${blockTag}: ` : `Interface${blockTag}: `;
        return prefix + (parts.length ? parts.join(" · ") : "no bit depths advertised");
    }

    function describeRange(range, index, total, blockIndex = null) {
        const blockTag = blockIndex != null ? ` (block ${blockIndex})` : "";
        const prefix = total > 1 ? `Timing range ${index + 1}${blockTag}: ` : `Timing range${blockTag}: `;
        let text = `${prefix}${range.min_clock_khz}–${range.max_clock_khz} kHz · ${range.min_hz}–${range.max_hz} Hz`;
        if (range.min_h_khz != null && range.max_h_khz != null) {
            text += ` · ${range.min_h_khz}–${range.max_h_khz} kHz H`;
        }
        return text;
    }

    function describeAdaptiveBand(band, index, total, blockIndex = null) {
        const blockTag = blockIndex != null ? ` (block ${blockIndex})` : "";
        const prefix = total > 1 ? `Adaptive-Sync ${index + 1}${blockTag}: ` : `Adaptive-Sync${blockTag}: `;
        const flags = [];
        if (band.native) flags.push("native");
        if (band.seamless) flags.push("seamless");
        let text = `${prefix}${band.min_hz}–${band.max_hz} Hz`;
        if (flags.length) text += ` (${flags.join(", ")})`;
        if (band.calculated_rates) text += ` · rates: ${band.calculated_rates}`;
        return text;
    }

    function pickCreateExtension(exts, minFree) {
        const withRoom = exts.find(ext => typeof ext.free === "number" && ext.free >= minFree);
        if (withRoom) return withRoom;
        let best = exts[0];
        let bestFree = typeof best?.free === "number" ? best.free : -1;
        for (const ext of exts.slice(1)) {
            const free = typeof ext.free === "number" ? ext.free : -1;
            if (free > bestFree) {
                best = ext;
                bestFree = free;
            }
        }
        return best;
    }

    function pickRangeEntry(entries, pf) {
        if (entries.length <= 1) return entries[0] || null;
        const preClock = Number(pf.max_clock_khz);
        const preHz = Number(pf.max_hz);
        const hasClock = pf.max_clock_khz != null && Number.isFinite(preClock) && preClock > 0;
        const hasHz = pf.max_hz != null && Number.isFinite(preHz) && preHz > 0;
        if (hasClock || hasHz) {
            const exceeded = entries.find(({record: r}) =>
                (hasClock && r.max_clock_khz > 0 && preClock > r.max_clock_khz)
                || (hasHz && r.max_hz > 0 && preHz > r.max_hz),
            );
            if (exceeded) return exceeded;
        }
        return entries[0];
    }

    function pickInterfaceEntry(entries) {
        if (entries.length <= 1) return entries[0] || null;
        return entries.find(({record: f}) => Array.isArray(f.ycbcr420) && f.ycbcr420.length > 0) || entries[0];
    }

    window.registerWizard({
        id: "displayport-link",
        title: "DisplayPort & DisplayID",
        reviewTitle: "DisplayPort and DisplayID settings",
        description: "Probe DisplayID 2.x interface bit depths, YCbCr 4:2:0 minimum rate, timing range, and Adaptive-Sync.",
        checkEligibility(doc, ui) {
            return ui.displayIdExtensions(doc).length
                ? ""
                : "Requires a DisplayID extension (or add one in Expert → Extensions).";
        },
        build({root, doc, ui, prefill}) {
            const {
                add, group, button, numeric, read, check, list, visible, invalid,
                displayIdExtensions, displayIdInterfaces, preferredTiming,
            } = ui;
            const pf = prefill && typeof prefill === "object" ? prefill : {};
            const v2Exts = displayIdExtensions(doc, {major: 2});
            const v1Exts = displayIdExtensions(doc, {major: 1});
            const didExts = v2Exts.length ? v2Exts : v1Exts;
            if (!didExts.length) {
                add(root, "p", "No readable DisplayID 1.x or 2.x extension was found.", "wiz-warning");
                if (ui.jumpToExpert) {
                    const row = add(root, "div", null, "wiz-chips");
                    button(row, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
                }
                return null;
            }

            const primaryExt = didExts[0];
            const primaryDid = primaryExt.decoded;
            const isV2 = v2Exts.length > 0;
            const multiBlock = didExts.length > 1;

            const allRanges = [];
            const allInterfaces = [];
            const allBands = [];
            const allDpBlocks = [];
            for (const ext of didExts) {
                const d = ext.decoded;
                for (const r of Array.isArray(d.timing_ranges) ? d.timing_ranges : []) {
                    allRanges.push({ext, record: r});
                }
                for (const f of displayIdInterfaces(d)) {
                    allInterfaces.push({ext, record: f});
                }
                for (const b of Array.isArray(d.adaptive_sync) ? d.adaptive_sync : []) {
                    allBands.push({ext, record: b});
                }
                for (const dp of Array.isArray(d.displayport) ? d.displayport : []) {
                    allDpBlocks.push({ext, record: dp});
                }
            }

            const rangeEntry = pickRangeEntry(allRanges, pf);
            const range = rangeEntry?.record || null;
            const rangeExtIndex = rangeEntry?.ext.index ?? null;
            const ifaceEntry = pickInterfaceEntry(allInterfaces);
            const iface = ifaceEntry?.record || null;
            const ifaceExtIndex = ifaceEntry ? ifaceEntry.ext.index : pickCreateExtension(didExts, 12).index;
            const bandEntry = allBands[0] || null;
            const band = bandEntry?.record || null;
            const asExtIndex = bandEntry ? bandEntry.ext.index : pickCreateExtension(didExts, 19).index;

            const existing420 = Array.isArray(iface?.ycbcr420) ? iface.ycbcr420 : [];
            const hasExisting420 = existing420.length > 0;
            const existingMin420 = iface?.minimum_420_khz ?? 0;

            const currentBox = group(root, "Current DisplayID configuration");
            add(currentBox, "p",
                multiBlock
                    ? `DisplayID ${primaryDid.version_major}.${primaryDid.version_minor} · blocks ${didExts.map(e => e.index).join(", ")}`
                    : `DisplayID ${primaryDid.version_major}.${primaryDid.version_minor} · block ${primaryExt.index}`,
                "wiz-value");
            const currentItems = [];
            allRanges.forEach((entry, i) => currentItems.push(
                describeRange(entry.record, i, allRanges.length, multiBlock ? entry.ext.index : null),
            ));
            if (!allRanges.length) currentItems.push("Timing range: none present.");
            allInterfaces.forEach((entry, i) => currentItems.push(
                describeInterface(entry.record, i, allInterfaces.length, multiBlock ? entry.ext.index : null),
            ));
            if (!allInterfaces.length) currentItems.push("Interface features: none present.");
            allBands.forEach((entry, i) => currentItems.push(
                describeAdaptiveBand(entry.record, i, allBands.length, multiBlock ? entry.ext.index : null),
            ));
            if (!allBands.length) currentItems.push("Adaptive-Sync: none present.");
            for (const {ext, record: dp} of allDpBlocks) {
                const targetBpp = dp.dsc_target_bpp != null ? ` · DSC target ${dp.dsc_target_bpp} bpp` : "";
                const blockTag = multiBlock ? ` (block ${ext.index})` : "";
                currentItems.push(
                    `VESA DisplayPort${blockTag}: ${dp.interface} · ${dp.default_rgb} · ${dp.streams} stream(s)` +
                    ` · overlap ${dp.overlap_pixels} px${targetBpp}`,
                );
            }
            list(currentBox, currentItems);

            // Adaptive-Sync (DisplayID 2.x only)
            const asBox = group(
                root,
                "DisplayID Adaptive-Sync",
                isV2
                    ? "Sets Adaptive-Sync descriptor 0 and syncs a paired CVT-RB3 Type X timing on DisplayID 2.x."
                    : "Adaptive-Sync (DisplayID tag 0x2B) requires a DisplayID 2.x extension.",
            );
            const defaultEnableAs = isV2 && (
                pf.enable_adaptive_sync !== undefined
                    ? Boolean(pf.enable_adaptive_sync)
                    : Boolean(band || pf.min_hz != null)
            );
            const enableAs = check(
                asBox,
                "dp-enable-as",
                band ? "Edit Adaptive-Sync range" : "Add Adaptive-Sync range",
                defaultEnableAs,
                {
                    note: isV2
                        ? band
                            ? `Targets${multiBlock ? ` block ${asExtIndex},` : ""} record ${band.record_index}, slot ${band.slot ?? 0}. Unchecking keeps the existing descriptor unchanged.`
                            : `Creates Adaptive-Sync descriptor 0${multiBlock ? ` in block ${asExtIndex}` : ""} with a paired CVT-RB3 Type X timing.`
                        : "Unavailable on DisplayID 1.x.",
                },
            );
            if (!isV2) {
                enableAs.checked = false;
                enableAs.disabled = true;
            }
            const asGrid = add(asBox, "div", null, "wiz-grid");
            const prefHz = preferredTiming(doc).hz;
            const fallbackAsMax = Math.min(
                1024,
                Math.max(48, Math.round(Number.isFinite(prefHz) && prefHz > 0 ? prefHz : 120)),
            );
            const preAsMin = Number(pf.min_hz);
            const defaultAsMin = pf.min_hz != null && pf.min_hz !== ""
                && Number.isFinite(preAsMin) && preAsMin >= 0 && preAsMin <= 255
                ? Math.round(preAsMin)
                : (band?.min_hz ?? 48);
            const preAsMax = Number(pf.max_hz);
            const rawAsMax = pf.max_hz != null && Number.isFinite(preAsMax) && preAsMax > 0
                ? Math.ceil(preAsMax)
                : (band?.max_hz ?? fallbackAsMax);
            const defaultAsMax = Math.min(1024, Math.max(1, band ? Math.max(band.max_hz, rawAsMax) : rawAsMax));
            const asMin = numeric(asGrid, "dp-as-min", "Adaptive-Sync min (Hz)", {
                min: 0,
                max: 255,
                value: defaultAsMin,
            });
            const asMax = numeric(asGrid, "dp-as-max", "Adaptive-Sync max (Hz)", {
                min: 1,
                max: 1024,
                value: defaultAsMax,
            });

            function syncAsVisibility() {
                const show = isV2 && enableAs.checked;
                visible(asMin, show);
                visible(asMax, show);
            }
            enableAs.addEventListener("change", syncAsVisibility);
            syncAsVisibility();

            // Timing range
            const rangeBox = group(
                root,
                "DisplayID timing range",
                range
                    ? `Editing timing range record ${range.record_index} in DisplayID block ${rangeExtIndex}.`
                    : `No DisplayID timing range record is present in ${multiBlock ? "these blocks" : "this block"}. Add one in Expert → Extensions if needed.`,
            );
            let rangeClock = null;
            let rangeHz = null;
            if (range) {
                const rangeGrid = add(rangeBox, "div", null, "wiz-grid");
                const maxClockCap = isV2 ? 16777216 : 167772160;
                const maxHzCap = isV2 ? 1023 : 255;
                const preClock = Number(pf.max_clock_khz);
                let defaultClock = range.max_clock_khz;
                if (pf.max_clock_khz != null && Number.isFinite(preClock) && preClock > 0) {
                    const alignedClock = isV2 ? Math.ceil(preClock) : Math.ceil(preClock / 10) * 10;
                    defaultClock = Math.min(maxClockCap, Math.max(range.max_clock_khz, alignedClock));
                }
                const preRangeHz = Number(pf.max_hz);
                let defaultRangeHz = range.max_hz;
                if (pf.max_hz != null && Number.isFinite(preRangeHz) && preRangeHz > 0) {
                    defaultRangeHz = Math.min(maxHzCap, Math.max(range.max_hz, Math.ceil(preRangeHz)));
                }
                rangeClock = numeric(rangeGrid, "dp-range-clock", "Max pixel clock (kHz)", {
                    min: isV2 ? 1 : 10,
                    max: maxClockCap,
                    value: defaultClock,
                    note: isV2 ? "1 kHz steps (DisplayID 2.x)." : "10 kHz steps (DisplayID 1.x).",
                });
                rangeHz = numeric(rangeGrid, "dp-range-hz", "Max vertical rate (Hz)", {
                    min: isV2 ? 0 : 1,
                    max: maxHzCap,
                    value: defaultRangeHz,
                    note: `Current minimum: ${range.min_hz} Hz.`,
                });
            }

            // DisplayID 2.x YCbCr 4:2:0 interface features
            const ifaceBox = group(
                root,
                "DisplayID 2.x YCbCr 4:2:0",
                isV2
                    ? "Enables YCbCr 4:2:0 output on DisplayID 2.x interfaces to cut link bandwidth for high resolution/refresh modes."
                    : "YCbCr 4:2:0 interface features (tag 0x26) require a DisplayID 2.x extension.",
            );
            const defaultEnable420 = isV2 && (pf.ycbcr420 === true ? true : hasExisting420);
            const enable420 = check(
                ifaceBox,
                "dp-enable-y420",
                hasExisting420
                    ? `Enable YCbCr 4:2:0 (${formatDepthList(existing420)})`
                    : "Enable YCbCr 4:2:0 (8 & 10 bpc)",
                defaultEnable420,
                {
                    note: isV2
                        ? iface
                            ? `Updates interface features record ${iface.record_index}${multiBlock ? ` in block ${ifaceExtIndex}` : ""}.`
                            : `Creates a DisplayID 2.x interface features record (0x26)${multiBlock ? ` in block ${ifaceExtIndex}` : ""}.`
                        : "Unavailable on DisplayID 1.x.",
                },
            );
            if (!isV2) {
                enable420.checked = false;
                enable420.disabled = true;
            }
            const min420Input = numeric(
                ifaceBox,
                "dp-min-420-khz",
                "Minimum YCbCr 4:2:0 pixel rate (kHz)",
                {
                    min: 0,
                    max: MIN_420_MAX_KHZ,
                    value: existingMin420,
                    note: `Must be 0 or a multiple of ${MIN_420_STEP_KHZ} kHz (74.25 MHz steps).`,
                },
            );
            const min420Chips = add(ifaceBox, "div", null, "wiz-chips");
            for (const [khz, label] of MIN_420_CHIPS) {
                button(min420Chips, label, () => {
                    min420Input.value = String(khz);
                    min420Input.dispatchEvent(new Event("input", {bubbles: true}));
                    ui.requestLivePreview?.();
                    min420Input.focus();
                });
            }

            function sync420Visibility() {
                const show = isV2 && enable420.checked;
                visible(min420Input, show);
                min420Chips.hidden = !show;
            }
            enable420.addEventListener("change", sync420Visibility);
            sync420Visibility();

            return {
                collect() {
                    const steps = [];

                    if (isV2 && enableAs.checked) {
                        const minVal = read(asMin);
                        const maxVal = read(asMax);
                        if (minVal > maxVal) {
                            invalid(asMax, "Adaptive-Sync maximum Hz must be greater than or equal to minimum Hz.");
                        }
                        if (!band) {
                            steps.push({
                                type: "set_displayid_adaptive_sync",
                                extension: asExtIndex,
                                params: {
                                    index: 0,
                                    create: true,
                                    min_hz: minVal,
                                    max_hz: maxVal,
                                    sync_rb3_timing: true,
                                },
                            });
                        } else if (minVal !== band.min_hz || maxVal !== band.max_hz) {
                            steps.push({
                                type: "set_displayid_adaptive_sync",
                                extension: asExtIndex,
                                params: {
                                    record_index: band.record_index,
                                    index: band.slot ?? 0,
                                    min_hz: minVal,
                                    max_hz: maxVal,
                                    sync_rb3_timing: true,
                                },
                            });
                        }
                    }

                    if (range && rangeClock && rangeHz) {
                        const maxClk = read(rangeClock);
                        const maxHzVal = read(rangeHz);
                        if (!isV2 && maxClk % 10 !== 0) {
                            invalid(rangeClock, "DisplayID 1.x max pixel clock must be a multiple of 10 kHz.");
                        }
                        if (maxClk < range.min_clock_khz) {
                            invalid(rangeClock, `Max pixel clock cannot be below the current minimum (${range.min_clock_khz} kHz).`);
                        }
                        if (maxHzVal < range.min_hz) {
                            invalid(rangeHz, `Max vertical rate cannot be below the current minimum (${range.min_hz} Hz).`);
                        }
                        const rParams = {record_index: range.record_index};
                        if (maxClk !== range.max_clock_khz) rParams.max_clock_khz = maxClk;
                        if (maxHzVal !== range.max_hz) rParams.max_hz = maxHzVal;
                        if (rParams.max_clock_khz !== undefined || rParams.max_hz !== undefined) {
                            steps.push({
                                type: "set_displayid_range",
                                extension: rangeExtIndex,
                                params: rParams,
                            });
                        }
                    }

                    if (isV2) {
                        if (enable420.checked) {
                            const min420 = read(min420Input);
                            if (min420 % MIN_420_STEP_KHZ !== 0) {
                                invalid(min420Input,
                                    `Minimum YCbCr 4:2:0 pixel rate must be a multiple of ${MIN_420_STEP_KHZ} kHz.`);
                            }
                            if (!hasExisting420 || min420 !== existingMin420) {
                                const iParams = {
                                    ycbcr420: hasExisting420 ? existing420.slice() : [8, 10],
                                    minimum_420_khz: min420,
                                };
                                if (iface) iParams.record_index = iface.record_index;
                                else iParams.create = true;
                                steps.push({
                                    type: "set_displayid_interface",
                                    extension: ifaceExtIndex,
                                    params: iParams,
                                });
                            }
                        } else if (hasExisting420 && iface) {
                            steps.push({
                                type: "set_displayid_interface",
                                extension: ifaceExtIndex,
                                params: {
                                    record_index: iface.record_index,
                                    ycbcr420: [],
                                    minimum_420_khz: 0,
                                },
                            });
                        }
                    }

                    return steps;
                },
                summarize(parent, result, steps) {
                    const afterExts = displayIdExtensions(result);
                    const byIndex = new Map(afterExts.map(e => [e.index, e]));
                    const touched = Array.from(new Set(steps.map(s => s.extension).filter(idx => idx != null)));
                    const missing = touched.filter(idx => !byIndex.has(idx));
                    if (missing.length) {
                        add(parent, "p",
                            `DisplayID block ${missing.join(", ")} could not be verified in the review.`,
                            "wiz-warning");
                        if (missing.length === touched.length) return;
                    }
                    const verifiedExts = touched.map(idx => byIndex.get(idx)).filter(Boolean);
                    const firstAfter = verifiedExts[0]?.decoded || primaryDid;
                    add(parent, "strong",
                        verifiedExts.length > 1
                            ? `DisplayID ${firstAfter.version_major}.${firstAfter.version_minor} · blocks ${verifiedExts.map(e => e.index).join(", ")}`
                            : `DisplayID ${firstAfter.version_major}.${firstAfter.version_minor} · block ${verifiedExts[0]?.index ?? primaryExt.index}`);
                    const lines = [];
                    const asStep = steps.find(s => s.type === "set_displayid_adaptive_sync");
                    if (asStep) {
                        const after = byIndex.get(asStep.extension)?.decoded;
                        const outBands = Array.isArray(after?.adaptive_sync) ? after.adaptive_sync : [];
                        if (outBands.length) {
                            outBands.forEach((b, i) => lines.push(
                                describeAdaptiveBand(b, i, outBands.length, verifiedExts.length > 1 ? asStep.extension : null),
                            ));
                        } else {
                            lines.push("Adaptive-Sync updated.");
                        }
                    }
                    const rangeStep = steps.find(s => s.type === "set_displayid_range");
                    if (rangeStep) {
                        const after = byIndex.get(rangeStep.extension)?.decoded;
                        const outRanges = Array.isArray(after?.timing_ranges) ? after.timing_ranges : [];
                        if (outRanges.length) {
                            outRanges.forEach((r, i) => lines.push(
                                describeRange(r, i, outRanges.length, verifiedExts.length > 1 ? rangeStep.extension : null),
                            ));
                        }
                    }
                    const ifaceStep = steps.find(s => s.type === "set_displayid_interface");
                    if (ifaceStep) {
                        const after = byIndex.get(ifaceStep.extension)?.decoded;
                        const outIfaces = displayIdInterfaces(after);
                        if (outIfaces.length) {
                            outIfaces.forEach((f, i) => lines.push(
                                describeInterface(f, i, outIfaces.length, verifiedExts.length > 1 ? ifaceStep.extension : null),
                            ));
                        }
                    }
                    if (lines.length) list(parent, lines);
                },
            };
        },
    });
})();
