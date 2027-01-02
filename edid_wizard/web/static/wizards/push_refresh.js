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

    window.registerWizard({
        id: "push-refresh",
        title: "Push higher refresh rate",
        reviewTitle: "the higher refresh timing",
        description: "Test a higher Hz mode with reduced blanking and optional range or VRR expansion.",
        autoPreview: true,
        checkEligibility() {
            return "";
        },
        build({root, doc, ui, prefill}) {
            const {
                add, group, button, numeric, read, select, check, invalid,
                findVendorTargets, withCtaTarget, preferredTiming, peakRefresh, estimateRangeUpdates,
            } = ui;
            const p = prefill && typeof prefill === "object" ? prefill : {};
            const pref = preferredTiming(doc);
            const currentPeak = peakRefresh(doc);
            const defaultTarget = REFRESH_CHIPS.find(hz => hz > Math.round(currentPeak) + 1)
                || Math.min(510, Math.max(144, Math.ceil(currentPeak + 24)));
            const range = doc.base?.display_range_limits || null;
            const revision = doc.base?.edid_revision ?? 3;
            const vendors = findVendorTargets(doc);
            const hfMatch = vendors.forums.find(m => m.decoded.vrr_enabled) || null;
            const hf = hfMatch?.decoded || null;
            const freesyncMatch = vendors.freesyncs.find(m =>
                m.decoded.freesync_supported
                && m.decoded.min_refresh_rate_hz > 0
                && m.decoded.max_refresh_rate_hz > 0
            ) || null;
            const freesync = freesyncMatch?.decoded || null;
            const hasExpandableVrr = Boolean((hf && hf.vrr_max_hz > 0) || freesync);

            const preWidth = Number.isInteger(Number(p.width)) && Number(p.width) > 0 ? Number(p.width) : pref.width;
            const preHeight = Number.isInteger(Number(p.height)) && Number(p.height) > 0 ? Number(p.height) : pref.height;
            const preHz = Number.isFinite(Number(p.refresh_hz)) && Number(p.refresh_hz) > 0
                ? Number(p.refresh_hz)
                : defaultTarget;
            const validMethods = new Set(TIMING_PROFILES.map(([key]) => key));
            const preMethod = validMethods.has(p.method) ? p.method : "cvt-rb2";
            const preY420 = typeof p.ycbcr420 === "boolean" ? p.ycbcr420 : false;
            const preExpandRange = typeof p.expand_range === "boolean" ? p.expand_range : Boolean(range);
            const preExpandVrr = typeof p.expand_vrr === "boolean" ? p.expand_vrr : hasExpandableVrr;

            const current = group(root, "Current display");
            add(current, "p",
                `Preferred: ${pref.width} × ${pref.height} · ${Number(Number(pref.hz || 60).toFixed(2))} Hz` +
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
            const width = numeric(dims, "push-width", "Width (pixels)", {min: 1, value: preWidth});
            const height = numeric(dims, "push-height", "Height (lines)", {min: 1, value: preHeight});
            const targetHz = numeric(dims, "push-hz", "Target refresh (Hz)", {
                exclusiveMin: 0,
                max: 1000,
                decimal: true,
                value: preHz,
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

            const profile = select(targetBox, "push-method", "Timing profile", TIMING_PROFILES, {value: preMethod});
            const y420 = check(targetBox, "push-y420", "Allow optional YCbCr 4:2:0 alongside RGB (DisplayID 2.0)", preY420, {
                note: "DisplayID 2.0 ycbcr420 marks optional 4:2:0 alongside full-rate RGB rather than 4:2:0-only. "
                    + "Experimental confirmation is still required if full-rate RGB exceeds HDMI TMDS/FRL limits, "
                    + "and a DisplayID 2.x 4:2:0 interface declaration (0x26) is required.",
            });

            const extras = group(root, "Optional limit expansion");
            const expandRange = check(
                extras,
                "push-expand-range",
                "Also expand Display Range Limits",
                Boolean(range) && preExpandRange,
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

            const skippedNotes = [];
            if (vendors.forumTooNew) skippedNotes.push("HDMI Forum v2+");
            if (vendors.freesyncTooNew) skippedNotes.push("AMD FreeSync v4+");
            const vrrNote = hasExpandableVrr
                ? "Raises explicit HDMI VRR (100+ Hz) and AMD FreeSync maximums so variable refresh covers the new rate "
                    + "(upgrades FreeSync v1/v2 to v3 above 255 Hz)."
                    + (skippedNotes.length ? ` Unsupported ${skippedNotes.join(" and ")} blocks are skipped.` : "")
                : skippedNotes.length
                    ? `${skippedNotes.join(" and ")} blocks cannot be edited in place and are skipped.`
                    : hf
                        ? "HDMI VRR already tracks the active mode refresh rate (no explicit cap to raise)."
                        : "No explicit HDMI VRR or FreeSync maximum is listed in this EDID.";

            const expandVrr = check(
                extras,
                "push-expand-vrr",
                "Also raise HDMI VRR / FreeSync max to match",
                hasExpandableVrr && preExpandVrr,
                {note: vrrNote},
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
                            }, hfMatch));
                        }
                        if (freesync && targetInt > freesync.max_refresh_rate_hz && targetInt >= freesync.min_refresh_rate_hz) {
                            const maxHz = Math.min(4095, targetInt);
                            const fsParams = {
                                min_hz: freesync.min_refresh_rate_hz,
                                max_hz: maxHz,
                            };
                            if (maxHz > 255 && (freesync.version ?? 1) < 3) {
                                fsParams.version = 3;
                                fsParams.upgrade_version = true;
                            }
                            steps.push(withCtaTarget({
                                type: "set_freesync_range",
                                params: fsParams,
                            }, freesyncMatch));
                        }
                    }
                    return steps;
                },
                summarize(parent, result, steps) {
                    const timing = steps[0].params;
                    add(parent, "strong",
                        `Add ${timing.width} × ${timing.height} @ ${Number(timing.refresh_hz.toFixed(2))} Hz (${timing.method}` +
                        (timing.ycbcr420 ? ", optional YCbCr 4:2:0" : "") + ")");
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
                        notes.push(
                            `FreeSync max raised to ${fsStep.params.max_hz} Hz` +
                            (fsStep.params.upgrade_version ? " (upgraded to FreeSync v3)" : ""),
                        );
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
