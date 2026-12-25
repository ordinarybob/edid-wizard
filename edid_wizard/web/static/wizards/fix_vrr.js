/* Include the range Linux can use on DisplayPort, separately from explicit declarations. */
window.registerWizard({
    id: "fix-vrr-range",
    title: "Adjust variable refresh",
    reviewTitle: "variable refresh",
    description: "Narrow supported VRR and FreeSync ranges together, or turn variable refresh off.",
    build({root, doc, ui}) {
        const {group, add, adaptiveRefresh, numeric, read, select, list, visible, invalid} = ui;
        const {entries, hasRange, hasAdaptiveSync, hasDynamicVideo} = adaptiveRefresh(doc);
        if (!entries.length) {
            add(root, "p", "This EDID has no enabled adaptive refresh range. A continuous frequency range alone "
                + "does not establish VRR support.", "wiz-warning");
            return null;
        }
        const current = group(root, "Advertised variable refresh");
        list(current, entries);
        if (!hasRange) {
            add(current, "p", "You can disable media switching. This EDID has no adjustable range.", "wiz-help");
        }
        if (hasAdaptiveSync) {
            add(current, "p", "For DisplayID Adaptive-Sync, the maximum must match the nominal rate of "
                + "a listed CVT-RB3 timing.", "wiz-help");
        }
        if (doc.drm_vrr_range) {
            add(current, "p", "The base EDID range must cover fixed timings. Linux may use it for "
                + "DisplayPort VRR even when DisplayID lists a wider range. Disabling it also stops Linux "
                + "from inferring modes from that range.", "wiz-help");
        }
        if (doc.drm_vrr_range || hasAdaptiveSync || hasDynamicVideo) {
            add(current, "p", "On DisplayPort connections, the driver checks the receiver separately. "
                + "Changing the advertised range cannot confirm that variable refresh is active on the link.", "wiz-help");
        }
        const settings = group(root, "Choose a restriction");
        const choices = [["off", "Disable variable refresh"]];
        if (hasRange) choices.unshift(["narrow", "Use a narrower range"]);
        const action = select(settings, "vrr-action", "Variable refresh", choices);
        const fields = add(settings, "div", null, "wiz-grid");
        const hdmi = doc.limits?.vrr_min > 0;
        const low = numeric(fields, "vrr-min", "Minimum (Hz)",
            {min: 1, tip: "vrr_goal_min", limit: hdmi && "vrr_min_hz"});
        const high = numeric(fields, "vrr-max", "Maximum (Hz)",
            {min: 1, tip: "vrr_goal_max", limit: hdmi && "vrr_max_hz"});
        let guidance = "Enter positive whole numbers within every advertised range.";
        if (hdmi) {
            guidance += " HDMI VRR accepts a minimum up to 48 Hz. The listed progressive timings must support the "
                + "maximum. Below 100 Hz, enter the rate of the fastest eligible progressive mode.";
        }
        if (hdmi || hasAdaptiveSync) {
            guidance += " Timing support is checked even if the saved maximum is unchanged.";
        }
        const hint = add(settings, "p", guidance, "wiz-help");
        function showRange() {
            const narrow = action.value === "narrow";
            visible(low, narrow);
            visible(high, narrow);
            hint.hidden = !narrow;
        }
        action.addEventListener("change", showRange);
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
            summarize(parent, result) {
                const updated = adaptiveRefresh(result).entries;
                add(parent, "strong", updated.length ? "Resulting variable refresh" : "Variable refresh disabled in this EDID");
                if (updated.length) list(parent, updated);
                if (action.value === "off" && ui.ctaGroups(doc).some(({rows}) =>
                    rows.some(({decoded}) => decoded?.vrr_enabled || decoded?.cinema_vrr || decoded?.qms))) {
                    add(parent, "p", window.TOOLTIPS.vrr_min.impact);
                }
                add(parent, "p", "Fixed video timings remain listed.");
            },
        };
    },
});
