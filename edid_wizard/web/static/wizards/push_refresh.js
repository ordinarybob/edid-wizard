/* Guided probing task: add a higher refresh timing and optionally expand range/VRR limits. */
(() => {
    "use strict";

    const REFRESH_CHIPS = [75, 100, 120, 144, 165, 180, 240];
    const TIMING_PROFILES = [
        ["cvt-rb2", "VESA CVT-RB2 — compact blanking (default)"],
        ["cvt-rb3", "VESA CVT-RB3 — DisplayID Adaptive-Sync"],
        ["exact-reduced", "Exact reduced blanking"],
        ["cvt-rb", "VESA CVT-RB"],
    ];

    function preferredMode(doc) {
        const dtd = doc?.base?.detailed_timings?.[0];
        if (dtd) {
            return {
                width: dtd.h_active,
                height: dtd.frame_v_active ?? dtd.v_active,
                hz: dtd.refresh_rate,
            };
        }
        const first = doc?.modes?.[0]?.signal;
        if (first) {
            return {
                width: first.width,
                height: first.height,
                hz: first.rate ?? first.hz,
            };
        }
        return {width: 1920, height: 1080, hz: 60};
    }

    function peakRefresh(doc) {
        const modes = Array.isArray(doc?.modes) ? doc.modes : [];
        return modes.reduce((max, row) => Math.max(max, Number(row?.signal?.ceiling_hz || 0)), 0);
    }

    function findAdaptiveBlocks(doc, ctaGroups) {
        let hf = null;
        let hfTarget = null;
        let freesync = null;
        let freesyncTarget = null;
        for (const group of ctaGroups(doc)) {
            for (const row of group.rows) {
                const d = row?.decoded;
                if (!d) continue;
                if (!hf && d.max_frl_rate !== undefined && d.vrr_enabled) {
                    hf = d;
                    hfTarget = {extension: group.extension, collection: group.collection};
                }
                if (!freesync && d.freesync_supported && d.min_refresh_rate_hz > 0 && d.max_refresh_rate_hz > 0) {
                    freesync = d;
                    freesyncTarget = {extension: group.extension, collection: group.collection};
                }
            }
        }
        return {hf, hfTarget, freesync, freesyncTarget};
    }

    function withCtaTarget(op, target) {
        if (target?.extension !== undefined) op.extension = target.extension;
        if (target?.collection !== undefined) op.collection = target.collection;
        return op;
    }

    function estimateRangeUpdates(range, revision, width, height, targetHz) {
        if (!range) return null;
        const cap = revision === 4 ? 510 : 255;
        const updates = {};
        const wantedV = Math.min(cap, Math.ceil(targetHz));
        if (wantedV > range.max_v_rate_hz) updates.max_v_rate_hz = wantedV;

        const estH = Math.min(cap, Math.ceil((height * targetHz * 1.08) / 1000));
        if (estH > range.max_h_rate_khz) updates.max_h_rate_khz = estH;

        const estClockMhz = Math.min(2550, Math.ceil(((width + 160) * height * targetHz * 1.08) / 1e7) * 10);
        if (estClockMhz > range.max_pixel_clock_mhz) updates.max_pixel_clock_mhz = estClockMhz;

        return Object.keys(updates).length ? updates : null;
    }

    window.registerWizard({
        id: "push-refresh",
        title: "Push higher refresh rate",
        reviewTitle: "the higher refresh timing",
        description: "Test a higher Hz mode with reduced blanking and optional range or VRR expansion.",
        checkEligibility() {
            return "";
        },
        build({root, doc, ui}) {
            const {add, group, button, numeric, read, select, check, ctaGroups, invalid} = ui;
            const pref = preferredMode(doc);
            const currentPeak = peakRefresh(doc);
            const defaultTarget = REFRESH_CHIPS.find(hz => hz > Math.round(currentPeak) + 1)
                || Math.min(510, Math.max(144, Math.ceil(currentPeak + 24)));
            const range = doc.base?.display_range_limits || null;
            const revision = doc.base?.edid_revision ?? 3;
            const {hf, hfTarget, freesync, freesyncTarget} = findAdaptiveBlocks(doc, ctaGroups);
            const hasExpandableVrr = Boolean((hf && hf.vrr_max_hz > 0) || freesync);

            const current = group(root, "Current display");
            add(current, "p",
                `Preferred: ${pref.width} × ${pref.height} · ${Number(pref.hz.toFixed(2))} Hz` +
                (currentPeak ? ` · Highest listed: ${Number(currentPeak.toFixed(2))} Hz` : ""),
                "wiz-value");
            if (range) {
                add(current, "p",
                    `Display Range Limits: ${range.min_v_rate_hz}–${range.max_v_rate_hz} Hz · ` +
                    `${range.min_h_rate_khz}–${range.max_h_rate_khz} kHz · ${range.max_pixel_clock_mhz} MHz`,
                    "wiz-help");
            }
            if (hf) {
                add(current, "p",
                    `HDMI VRR: ${hf.vrr_min_hz}–${hf.vrr_max_hz ? hf.vrr_max_hz + " Hz" : "active mode"}`,
                    "wiz-help");
            }
            if (freesync) {
                add(current, "p",
                    `AMD FreeSync: ${freesync.min_refresh_rate_hz}–${freesync.max_refresh_rate_hz} Hz`,
                    "wiz-help");
            }

            const targetBox = group(root, "Target refresh mode",
                "Adds a new timing automatically (uses DisplayID 2.0 when needed). If the mode exceeds normal EDID limits, you can still confirm and test it with the 15-second auto-revert watchdog.");
            const dims = add(targetBox, "div", null, "wiz-grid");
            const width = numeric(dims, "push-width", "Width (pixels)", {min: 1, value: pref.width});
            const height = numeric(dims, "push-height", "Height (lines)", {min: 1, value: pref.height});
            const targetHz = numeric(dims, "push-hz", "Target refresh (Hz)", {
                exclusiveMin: 0,
                max: 1000,
                decimal: true,
                value: defaultTarget,
            });
            const chips = add(targetBox, "div", null, "wiz-chips");
            for (const hz of REFRESH_CHIPS) {
                button(chips, hz + " Hz", () => {
                    targetHz.value = String(hz);
                    targetHz.dispatchEvent(new Event("input", {bubbles: true}));
                    ui.requestLivePreview?.();
                    targetHz.focus();
                });
            }

            const profile = select(targetBox, "push-method", "Timing profile", TIMING_PROFILES, {value: "cvt-rb2"});
            const y420 = check(targetBox, "push-y420", "Use YCbCr 4:2:0 (DisplayID 2.0)", false, {
                note: "Cuts link bandwidth roughly in half so higher refresh rates can fit over limited cables or adapters.",
            });

            const extras = group(root, "Optional limit expansion");
            const expandRange = check(
                extras,
                "push-expand-range",
                "Also expand Display Range Limits",
                Boolean(range),
                {
                    note: range
                        ? `Raises max vertical, horizontal, and pixel clock limits only where needed (up to ${revision === 4 ? 510 : 255} Hz for EDID 1.${revision} and 2550 MHz).`
                        : "This EDID has no Display Range Limits descriptor to expand.",
                },
            );
            if (!range) {
                expandRange.checked = false;
                expandRange.disabled = true;
            }

            const expandVrr = check(
                extras,
                "push-expand-vrr",
                "Also raise HDMI VRR / FreeSync max to match",
                hasExpandableVrr,
                {
                    note: hasExpandableVrr
                        ? "Raises explicit HDMI VRR (100+ Hz) and AMD FreeSync maximums so variable refresh covers the new rate."
                        : hf
                            ? "HDMI VRR already tracks the active mode refresh rate (no explicit cap to raise)."
                            : "No explicit HDMI VRR or FreeSync maximum is listed in this EDID.",
                },
            );
            if (!hasExpandableVrr) {
                expandVrr.checked = false;
                expandVrr.disabled = true;
            }

            return {
                collect() {
                    const w = read(width);
                    const h = read(height);
                    const hz = read(targetHz);
                    if (!(hz > 0)) invalid(targetHz, "Enter a positive target refresh rate.");
                    const timingParams = {
                        target: "auto",
                        method: profile.value,
                        width: w,
                        height: h,
                        refresh_hz: hz,
                        interlaced: false,
                    };
                    if (y420.checked) timingParams.ycbcr420 = true;
                    const steps = [{type: "program_timing", params: timingParams}];

                    if (range && expandRange.checked) {
                        const updates = estimateRangeUpdates(range, revision, w, h, hz);
                        if (updates) steps.push({type: "set_display_range_limits", params: updates});
                    }
                    if (expandVrr.checked) {
                        const targetInt = Math.ceil(hz);
                        if (hf && hf.vrr_max_hz > 0 && targetInt >= 100 && targetInt > hf.vrr_max_hz) {
                            steps.push(withCtaTarget({
                                type: "set_hdmi_forum_features",
                                params: {vrr_max_hz: Math.min(1023, targetInt)},
                            }, hfTarget));
                        }
                        if (freesync && targetInt > freesync.max_refresh_rate_hz) {
                            steps.push(withCtaTarget({
                                type: "set_freesync_range",
                                params: {
                                    min_hz: freesync.min_refresh_rate_hz,
                                    max_hz: Math.min(4095, targetInt),
                                },
                            }, freesyncTarget));
                        }
                    }
                    return steps;
                },
                summarize(parent, result, steps) {
                    const timing = steps[0].params;
                    add(parent, "strong",
                        `Add ${timing.width} × ${timing.height} @ ${Number(timing.refresh_hz.toFixed(2))} Hz (${timing.method}` +
                        (timing.ycbcr420 ? ", YCbCr 4:2:0" : "") + ")");
                    const notes = [];
                    const rangeStep = steps.find(s => s.type === "set_display_range_limits");
                    if (rangeStep) {
                        const r = rangeStep.params;
                        const parts = [];
                        if (r.max_v_rate_hz != null) parts.push(`V max ${r.max_v_rate_hz} Hz`);
                        if (r.max_h_rate_khz != null) parts.push(`H max ${r.max_h_rate_khz} kHz`);
                        if (r.max_pixel_clock_mhz != null) parts.push(`clock ${r.max_pixel_clock_mhz} MHz`);
                        notes.push("Display Range Limits expanded: " + parts.join(", "));
                    }
                    const vrrStep = steps.find(s => s.type === "set_hdmi_forum_features");
                    if (vrrStep?.params?.vrr_max_hz != null) {
                        notes.push(`HDMI VRR max raised to ${vrrStep.params.vrr_max_hz} Hz`);
                    }
                    const fsStep = steps.find(s => s.type === "set_freesync_range");
                    if (fsStep?.params?.max_hz != null) {
                        notes.push(`FreeSync max raised to ${fsStep.params.max_hz} Hz`);
                    }
                    if (notes.length) {
                        for (const line of notes) add(parent, "p", line);
                    }
                    const outRange = result.base?.display_range_limits;
                    if (outRange) {
                        add(parent, "p",
                            `Resulting range limits: ${outRange.min_v_rate_hz}–${outRange.max_v_rate_hz} Hz · ` +
                            `${outRange.min_h_rate_khz}–${outRange.max_h_rate_khz} kHz · ${outRange.max_pixel_clock_mhz} MHz`,
                            "wiz-help");
                    }
                },
            };
        },
    });
})();
