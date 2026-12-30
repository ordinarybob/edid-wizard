/* Include the range Linux can use on DisplayPort, separately from explicit declarations. */
(() => {
    "use strict";

    function scanCtaBlocks(doc) {
        const blocks = [];
        for (const ext of doc?.extensions || []) {
            if (ext.error || !ext.decoded) continue;
            if (ext.tag === 2 && ext.decoded.revision === 3) {
                for (const row of ext.decoded.records || []) {
                    if (row.decoded) blocks.push(row.decoded);
                }
            } else if (ext.tag === 0x70) {
                for (const row of ext.decoded.nested_cta_records || []) {
                    if (row.decoded) blocks.push(row.decoded);
                }
            }
        }
        return blocks;
    }

    function hasAnyVrr(doc) {
        if (!doc) return false;
        if (doc.drm_vrr_range) return true;
        for (const block of scanCtaBlocks(doc)) {
            if (block.vrr_enabled || block.cinema_vrr || block.qms || block.freesync_supported) return true;
        }
        for (const ext of doc.extensions || []) {
            if (ext.tag !== 0x70 || ext.error || !ext.decoded) continue;
            if (ext.decoded.adaptive_sync?.length) return true;
            if (ext.decoded.timing_ranges?.some(r => r.min_h_khz === null)) return true;
        }
        return false;
    }

    function initialBounds(doc, bounds) {
        const mins = [];
        const maxs = [];
        if (doc.drm_vrr_range) {
            if (doc.drm_vrr_range.min_hz > 0) mins.push(doc.drm_vrr_range.min_hz);
            if (doc.drm_vrr_range.max_hz > 0) maxs.push(doc.drm_vrr_range.max_hz);
        }
        for (const block of scanCtaBlocks(doc)) {
            if (block.vrr_enabled) {
                if (block.vrr_min_hz > 0) mins.push(block.vrr_min_hz);
                if (block.vrr_max_hz > 0) {
                    maxs.push(block.vrr_max_hz);
                } else if (bounds?.hdmi_base_hz > 0) {
                    maxs.push(Math.round(bounds.hdmi_base_hz));
                } else if (bounds?.hdmi_ceiling_hz > 0) {
                    maxs.push(Math.floor(bounds.hdmi_ceiling_hz));
                }
            }
            if (block.freesync_supported) {
                if (block.min_refresh_rate_hz > 0) mins.push(block.min_refresh_rate_hz);
                if (block.max_refresh_rate_hz > 0) maxs.push(block.max_refresh_rate_hz);
            }
        }
        for (const ext of doc.extensions || []) {
            if (ext.tag !== 0x70 || ext.error || !ext.decoded) continue;
            for (const band of ext.decoded.adaptive_sync || []) {
                if (band.min_hz > 0) mins.push(band.min_hz);
                if (band.max_hz > 0) maxs.push(band.max_hz);
            }
            for (const band of (ext.decoded.timing_ranges || []).filter(r => r.min_h_khz === null)) {
                if (band.min_hz > 0) mins.push(band.min_hz);
                if (band.max_hz > 0) maxs.push(band.max_hz);
            }
        }
        return {
            min: mins.length ? Math.max(...mins) : undefined,
            max: maxs.length ? Math.min(...maxs) : undefined,
        };
    }

    const formatHz = value => Number(value.toFixed(3));

    window.registerWizard({
        id: "fix-vrr-range",
        title: "Adjust variable refresh",
        reviewTitle: "variable refresh",
        description: "Narrow VRR and FreeSync ranges or turn VRR off.",
        checkEligibility(doc) {
            return hasAnyVrr(doc) ? "" : "No variable refresh range is advertised in this EDID.";
        },
        build({root, doc, ui}) {
            const {group, add, button, adaptiveRefresh, numeric, read, select, list, visible, invalid} = ui;
            const formatEntries = data => adaptiveRefresh(data).entries.map(text =>
                text.replace(/^Linux DisplayPort range \(base EDID\)/, "DisplayPort VRR range (Base EDID)"));
            const {entries: rawEntries, hasRange, hasAdaptiveSync, hasDynamicVideo} = adaptiveRefresh(doc);
            const entries = formatEntries(doc);
            if (!rawEntries.length) {
                add(root, "p", "This EDID has no enabled adaptive refresh range. A continuous frequency range alone "
                    + "does not establish VRR support.", "wiz-warning");
                if (ui.jumpToExpert) {
                    const row = add(root, "div", null, "wiz-chips");
                    button(row, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
                }
                return null;
            }

            const bounds = doc.vrr_bounds || null;
            const ctaBlocks = scanCtaBlocks(doc);
            const hdmi = Boolean(doc.limits?.vrr_min > 0 || ctaBlocks.some(b => b.vrr_enabled));
            const hasCinemaVrr = Boolean(bounds?.has_cinema_vrr || ctaBlocks.some(b => b.cinema_vrr));
            const hasQms = Boolean(bounds?.has_qms || ctaBlocks.some(b => b.qms));
            const hasHdmiVrrOrMedia = hdmi || hasCinemaVrr || hasQms;
            const initial = initialBounds(doc, bounds);

            const current = group(root, "Advertised variable refresh");
            list(current, entries);
            if (!hasRange) {
                add(current, "p", "You can disable HDMI media switching. This EDID has no adjustable range.", "wiz-help");
            }
            if (hdmi && bounds && (bounds.hdmi_ceiling_hz > 0 || bounds.hdmi_rates?.length)) {
                const parts = [];
                if (bounds.hdmi_ceiling_hz > 0) {
                    parts.push("Achievable HDMI VRR ceiling from listed timings: "
                        + formatHz(bounds.hdmi_ceiling_hz) + " Hz.");
                }
                if (bounds.hdmi_rates?.length) {
                    parts.push("Eligible progressive rates: " + bounds.hdmi_rates.join(", ") + " Hz.");
                }
                add(current, "p", parts.join(" "), "wiz-help");
            }
            if (hasAdaptiveSync) {
                const rb3 = bounds?.displayid_rb3_rates || [];
                const rb3Text = rb3.length
                    ? " Available CVT-RB3 nominal rates: " + rb3.join(", ") + " Hz."
                    : " No DisplayID CVT-RB3 timings are currently listed.";
                add(current, "p", "For DisplayID Adaptive-Sync, the maximum must match the nominal rate of "
                    + "a listed CVT-RB3 timing." + rb3Text
                    + " You can add a DisplayID Type X CVT-RB3 timing via Add or replace a resolution or Expert → Extensions.",
                "wiz-help");
            }
            if (doc.drm_vrr_range) {
                const fixedSpan = bounds?.dp_fixed_min_hz != null && bounds?.dp_fixed_max_hz != null
                    ? " (" + formatHz(bounds.dp_fixed_min_hz) + "–" + formatHz(bounds.dp_fixed_max_hz) + " Hz)"
                    : "";
                add(current, "p", "DisplayPort VRR range (Base EDID) must cover fixed timings" + fixedSpan
                    + ". Linux may use it for DisplayPort VRR even when DisplayID lists a wider range. "
                    + "Disabling it also stops Linux from inferring modes from that range.", "wiz-help");
            }
            if (doc.drm_vrr_range || hasAdaptiveSync || hasDynamicVideo) {
                add(current, "p", "On DisplayPort connections, the driver checks the receiver separately. "
                    + "Changing the advertised range cannot confirm that variable refresh is active on the link.", "wiz-help");
            }

            const settings = group(root, "Choose a restriction");
            const choices = [["off", hasRange
                ? "Disable variable refresh"
                : "Disable HDMI media switching (CinemaVRR / QMS)"]];
            if (hasRange) choices.unshift(["narrow", "Use a narrower range"]);
            const action = select(settings, "vrr-action", "Variable refresh", choices);
            const fields = add(settings, "div", null, "wiz-grid");
            const lowOpts = {
                min: 1,
                value: initial.min,
                tip: "vrr_goal_min",
                limit: hdmi && "vrr_min_hz",
            };
            if (hdmi) lowOpts.max = 48;
            const low = numeric(fields, "vrr-min", "Minimum (Hz)", lowOpts);
            const high = numeric(fields, "vrr-max", "Maximum (Hz)", {
                min: 1,
                value: initial.max,
                tip: "vrr_goal_max",
                limit: hdmi && "vrr_max_hz",
            });
            let guidance = "Enter positive whole numbers within every advertised range.";
            if (hdmi) {
                guidance += " HDMI VRR accepts a minimum up to 48 Hz. The listed progressive timings must support the "
                    + "maximum. Below 100 Hz, enter the rate of the fastest eligible progressive mode.";
            }
            if (hdmi || hasAdaptiveSync) {
                guidance += " Timing support is checked even if the saved maximum is unchanged.";
            }
            const hint = add(settings, "p", guidance, "wiz-help");

            const cinemaWarning = add(settings, "p",
                "Raising the VRR minimum above 24 Hz will also disable CinemaVRR (24p movie cadence switching).",
                "wiz-warning");
            cinemaWarning.hidden = true;

            const sub100Box = add(settings, "div", null, "wiz-warning wiz-stack");
            const sub100Text = add(sub100Box, "p");
            if (ui.switchWizard) {
                const sub100Row = add(sub100Box, "div", null, "wiz-chips");
                button(sub100Row, "Open Limit refresh rate", () => ui.switchWizard("cap_refresh"));
            }
            sub100Box.hidden = true;

            const disableBox = add(settings, "div", null, "wiz-warning wiz-stack");
            add(disableBox, "p", hasHdmiVrrOrMedia
                ? "Disabling turns off HDMI VRR, CinemaVRR (24p movie cadence switching), Quick Media Switching (QMS), "
                    + "and Negative M VRR (downward frame-rate smoothing). Fixed video modes, M Delta, and Fast VActive (FVA) stay untouched."
                : "Disabling turns off advertised variable refresh ranges in this EDID. Fixed video modes stay untouched.");
            if (hasHdmiVrrOrMedia && ui.jumpToExpert) {
                const disableRow = add(disableBox, "div", null, "wiz-chips");
                button(disableRow, "Adjust individual HDMI Forum flags in Expert → Extensions",
                    () => ui.jumpToExpert("extensions"));
            }
            disableBox.hidden = true;

            function updateWarnings() {
                const narrow = action.value === "narrow";
                const lowVal = Number(low.value);
                const highVal = Number(high.value);
                cinemaWarning.hidden = !(narrow && hasCinemaVrr && low.value !== "" && Number.isFinite(lowVal) && lowVal > 24);
                const showSub100 = narrow && hdmi && high.value !== "" && Number.isFinite(highVal)
                    && highVal > 0 && highVal < 100;
                sub100Box.hidden = !showSub100;
                if (showSub100) {
                    let msg = "HDMI VRR maximums below 100 Hz use mode-dependent timing and must match the fastest "
                        + "eligible progressive mode.";
                    if (bounds?.hdmi_base_hz > 0) {
                        msg += " Current fastest eligible mode: " + formatHz(bounds.hdmi_base_hz) + " Hz.";
                    }
                    if (bounds?.hdmi_rates?.length) {
                        msg += " Eligible progressive rates: " + bounds.hdmi_rates.join(", ") + " Hz.";
                    }
                    msg += " Remove higher modes first with Limit refresh rate if you need a lower HDMI VRR ceiling.";
                    sub100Text.textContent = msg;
                }
                disableBox.hidden = narrow;
            }

            function showRange() {
                const narrow = action.value === "narrow";
                visible(low, narrow);
                visible(high, narrow);
                hint.hidden = !narrow;
                updateWarnings();
            }

            action.addEventListener("change", showRange);
            low.addEventListener("input", updateWarnings);
            high.addEventListener("input", updateWarnings);
            showRange();

            if (hasRange) {
                add(settings, "p", "A narrower range may reduce low frame rate compensation. Support depends on the "
                    + "graphics driver and display.", "wiz-help");
            }

            return {
                collect() {
                    const enabled = action.value === "narrow";
                    const min_hz = enabled ? read(low) : 0;
                    const max_hz = enabled ? read(high) : 0;
                    if (enabled && min_hz >= max_hz) invalid(high, "The maximum must exceed the minimum.");
                    return [{type: "set_vrr_goal", params: {min_hz, max_hz}}];
                },
                summarize(parent, result, steps) {
                    const updated = formatEntries(result);
                    const disabled = steps?.[0]?.params?.min_hz === 0;
                    add(parent, "strong", updated.length
                        ? "Resulting variable refresh"
                        : "Variable refresh disabled in this EDID");
                    if (updated.length) list(parent, updated);
                    const resultCinemaVrr = Boolean(
                        result.vrr_bounds?.has_cinema_vrr || scanCtaBlocks(result).some(b => b.cinema_vrr),
                    );
                    if (hasCinemaVrr && !resultCinemaVrr) {
                        add(parent, "p", "CinemaVRR (24p movie cadence switching) was disabled.", "wiz-warning-text");
                    }
                    if (disabled && hasHdmiVrrOrMedia) {
                        add(parent, "p", window.TOOLTIPS.vrr_min.impact);
                    }
                    add(parent, "p", "Fixed video timings remain listed.");
                },
            };
        },
    });
})();
