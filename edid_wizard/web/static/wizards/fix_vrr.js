/* Include the range Linux can use on DisplayPort, separately from explicit declarations. */
(() => {
    "use strict";

    function isForumRow(row) {
        if (row?.decoded?.max_frl_rate !== undefined) return true;
        const payload = typeof row?.payload === "string" ? row.payload.toLowerCase() : "";
        return (row?.tag === 3 && payload.startsWith("d85dc4"))
            || (row?.tag === 7 && payload.startsWith("79"));
    }

    function isFreeSyncRow(row) {
        if (row?.decoded?.freesync_supported !== undefined || row?.decoded?.min_refresh_rate_hz !== undefined) {
            return true;
        }
        const payload = typeof row?.payload === "string" ? row.payload.toLowerCase() : "";
        return row?.tag === 3 && payload.startsWith("1a0000");
    }

    function isInvertedHdmiVrr(decoded) {
        return Boolean(
            decoded && decoded.vrr_min_hz > 0 && decoded.vrr_max_hz > 0 && decoded.vrr_min_hz > decoded.vrr_max_hz,
        );
    }

    function findDisplayIdV2(doc, ui) {
        const exts = ui.displayIdExtensions(doc, {major: 2});
        if (!exts.length) return null;
        const withAdaptive = exts.find(ext => ext.decoded?.adaptive_sync?.length > 0);
        const chosen = withAdaptive || exts[0];
        return {
            extension: chosen.index,
            existingAdaptive: chosen.decoded?.adaptive_sync?.[0] || null,
        };
    }

    function vrrGoalRestriction(doc, ui) {
        return ui.unresolvedReason(doc) || ui.limitRestrictions(doc).set_vrr_goal || "";
    }

    function hasBrokenCtaRecord(doc) {
        for (const ext of doc?.extensions || []) {
            const rows = ext?.decoded?.records || ext?.decoded?.nested_cta_records || [];
            if (rows.some(row => Boolean(row?.error))) return true;
        }
        return false;
    }

    function vrrCapabilities(doc, ui) {
        if (hasBrokenCtaRecord(doc)) {
            return {
                ctaTargets: null,
                forum: null,
                legacyForAdd: null,
                freesync: null,
                freeSyncAddTarget: null,
                didV2: null,
                canHdmi: false,
                canFreeSync: false,
                canExpand: false,
            };
        }
        const groups = ui.ctaGroups(doc);
        const ctaTargets = ui.findVendorTargets(doc);
        const sectionFor = target => groups.find(
            g => g.extension === target?.extension && g.collection === target?.collection,
        );
        const forum = ctaTargets.forums.find(f => isInvertedHdmiVrr(f.decoded))
            || ctaTargets.forums.find(f => f.decoded?.vrr_enabled)
            || ctaTargets.forum;
        const legacyForAdd = forum
            ? null
            : (ctaTargets.legacies.find(leg => {
                const sec = sectionFor(leg.target);
                return sec && !sec.rows.some(isForumRow);
            }) || null);
        const editableFreesyncs = ctaTargets.freesyncs.filter(f => !f.oversized);
        const freesync = editableFreesyncs.find(f => f.decoded?.freesync_supported)
            || editableFreesyncs[0]
            || null;
        const freeSyncAddSection = (!freesync && !ctaTargets.freesyncTooNew && !ctaTargets.forumTooNew)
            ? (groups.find(g => !g.rows.some(isFreeSyncRow)) || null)
            : null;
        const freeSyncAddTarget = freeSyncAddSection
            ? (freeSyncAddSection.collection !== undefined
                ? {extension: freeSyncAddSection.extension, collection: freeSyncAddSection.collection}
                : {extension: freeSyncAddSection.extension})
            : null;
        const didV2 = findDisplayIdV2(doc, ui);
        const canHdmi = Boolean(forum || legacyForAdd);
        const canFreeSync = Boolean(freesync || freeSyncAddTarget);
        const canExpand = Boolean(canHdmi || canFreeSync || didV2);
        return {
            ctaTargets,
            forum,
            legacyForAdd,
            freesync,
            freeSyncAddTarget,
            didV2,
            canHdmi,
            canFreeSync,
            canExpand,
        };
    }

    function initialBounds(doc, bounds, ui) {
        const mins = [];
        const maxs = [];
        if (doc.drm_vrr_range) {
            if (doc.drm_vrr_range.min_hz > 0) mins.push(doc.drm_vrr_range.min_hz);
            if (doc.drm_vrr_range.max_hz > 0) maxs.push(doc.drm_vrr_range.max_hz);
        }
        for (const {decoded: block} of ui.scanCtaBlocks(doc)) {
            if (!block) continue;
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
        for (const ext of ui.displayIdExtensions(doc)) {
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

    const HDMI_FLAG_DEFS = [
        ["allm", "vrr-flag-allm", "ALLM (Auto Low-Latency Mode)"],
        ["qms", "vrr-flag-qms", "QMS (Quick Media Switching)"],
        ["cinema_vrr", "vrr-flag-cinema-vrr", "CinemaVRR (24p movie cadence switching)"],
        ["fva", "vrr-flag-fva", "FVA (Fast VActive)"],
    ];

    window.registerWizard({
        id: "fix-vrr-range",
        title: "Adjust variable refresh",
        reviewTitle: "variable refresh",
        description: "Narrow, expand, or disable VRR, FreeSync, Adaptive-Sync, and HDMI gaming flags.",
        checkEligibility(doc, ui) {
            const {entries} = ui.adaptiveRefresh(doc);
            const {canExpand} = vrrCapabilities(doc, ui);
            const goalRestriction = vrrGoalRestriction(doc, ui);
            if (canExpand) return "";
            if (goalRestriction) return goalRestriction;
            if (entries.length) return "";
            return "Requires an existing variable refresh range or an editable CTA-861 or DisplayID 2.x extension.";
        },
        build({root, doc, ui, prefill}) {
            const {
                group, add, button, adaptiveRefresh, numeric, read, select, check, list, visible, invalid,
                scanCtaBlocks, withCtaTarget, peakRefresh,
            } = ui;
            const formatEntries = data => adaptiveRefresh(data).entries.map(text =>
                text.replace(/^Linux DisplayPort range \(base EDID\)/, "DisplayPort VRR range (Base EDID)"));
            const {entries: rawEntries, hasRange, hasAdaptiveSync, hasDynamicVideo} = adaptiveRefresh(doc);
            const entries = formatEntries(doc);
            const {
                forum, legacyForAdd, freesync, freeSyncAddTarget, didV2, canHdmi, canFreeSync, canExpand,
            } = vrrCapabilities(doc, ui);
            const goalRestriction = vrrGoalRestriction(doc, ui);
            const allowGoalModes = !goalRestriction;
            if (!canExpand && (!rawEntries.length || !allowGoalModes)) {
                add(root, "p", goalRestriction
                    ? goalRestriction
                    : "This EDID has no enabled adaptive refresh range and no editable CTA-861 or DisplayID 2.x "
                        + "extension. Add an extension in Expert → Extensions first.",
                "wiz-warning");
                if (goalRestriction && doc.unresolved?.length) {
                    list(root, doc.unresolved);
                }
                if (ui.jumpToExpert) {
                    const row = add(root, "div", null, "wiz-chips");
                    button(row, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
                }
                return null;
            }

            const bounds = doc.vrr_bounds || null;
            const ctaEntries = scanCtaBlocks(doc);
            const hdmi = Boolean(doc.limits?.vrr_min > 0 || ctaEntries.some(e => e.decoded?.vrr_enabled));
            const hasCinemaVrr = Boolean(bounds?.has_cinema_vrr || ctaEntries.some(e => e.decoded?.cinema_vrr));
            const hasQms = Boolean(bounds?.has_qms || ctaEntries.some(e => e.decoded?.qms));
            const hasHdmiVrrOrMedia = hdmi || hasCinemaVrr || hasQms;
            const initial = initialBounds(doc, bounds, ui);

            const current = group(root, "Advertised variable refresh");
            if (entries.length) {
                list(current, entries);
                if (!hasRange) {
                    add(current, "p", "You can disable HDMI media switching or expand variable refresh below.", "wiz-help");
                }
            } else {
                add(current, "p", "No variable refresh range is currently enabled in this EDID. "
                    + "You can add or expand VRR, FreeSync, or Adaptive-Sync below.", "wiz-help");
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

            const settings = group(root, "Choose a variable refresh action");
            if (goalRestriction && rawEntries.length) {
                const restrictBox = add(settings, "div", null, "wiz-warning wiz-stack");
                add(restrictBox, "p",
                    (hasRange
                        ? "Narrow and Disable modes are unavailable for this EDID: "
                        : "Disable mode is unavailable for this EDID: ")
                    + goalRestriction
                    + " You can still expand individual blocks or adjust HDMI gaming flags below.");
                if (doc.unresolved?.length) list(restrictBox, doc.unresolved);
                if (ui.jumpToExpert) {
                    const row = add(restrictBox, "div", null, "wiz-chips");
                    button(row, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
                }
            }
            const choices = [];
            if (hasRange && allowGoalModes) choices.push(["narrow", "Use a narrower range"]);
            if (canExpand) choices.push(["expand", "Expand or add VRR / FreeSync / Adaptive-Sync"]);
            if (rawEntries.length && allowGoalModes) {
                choices.push(["off", hasRange
                    ? "Disable variable refresh"
                    : "Disable HDMI media switching (CinemaVRR / QMS)"]);
            }
            const defaultAction = (hasRange && allowGoalModes)
                ? "narrow"
                : (canExpand ? "expand" : "off");
            const requestedAction = prefill?.action && choices.some(([val]) => val === prefill.action)
                ? prefill.action
                : defaultAction;
            const action = select(settings, "vrr-action", "Variable refresh", choices, {value: requestedAction});

            const fields = add(settings, "div", null, "wiz-grid");
            const lowOpts = {
                min: 1,
                value: action.value === "narrow" && prefill?.min_hz != null ? prefill.min_hz : initial.min,
                tip: "vrr_goal_min",
            };
            if (hdmi) lowOpts.max = 48;
            const low = numeric(fields, "vrr-min", "Minimum (Hz)", lowOpts);
            const high = numeric(fields, "vrr-max", "Maximum (Hz)", {
                min: 1,
                value: action.value === "narrow" && prefill?.max_hz != null ? prefill.max_hz : initial.max,
                tip: "vrr_goal_max",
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

            const expandBox = add(settings, "div", null, "wiz-stack");
            const expandGrid = add(expandBox, "div", null, "wiz-grid");
            const fallbackMax = Math.min(1023, Math.max(60, Math.round(peakRefresh(doc) || 120)));
            const hdmiAlreadyOn = Boolean(forum?.decoded?.vrr_enabled);
            const hdmiInverted = isInvertedHdmiVrr(forum?.decoded);
            const fsAlreadyOn = Boolean(freesync?.decoded?.freesync_supported);
            const didAlreadyOn = Boolean(didV2?.existingAdaptive);
            const anyTargetOn = hdmiAlreadyOn || fsAlreadyOn || didAlreadyOn;
            const hasMediaOnly = !hasRange && (hasCinemaVrr || hasQms);
            const isPrefillExpand = prefill?.action === "expand";
            const wantDefaultCheck = !anyTargetOn
                && (!hasMediaOnly || isPrefillExpand || prefill?.min_hz != null || prefill?.max_hz != null);

            const defaultCheckHdmi = hdmiAlreadyOn
                || hdmiInverted
                || (isPrefillExpand && Boolean(forum))
                || (wantDefaultCheck && canHdmi);
            const defaultCheckFs = fsAlreadyOn
                || (wantDefaultCheck && !canHdmi && (Boolean(freesync) || !didV2));
            const defaultCheckDid = didAlreadyOn
                || (wantDefaultCheck && !canHdmi && !freesync);
            const initialDidOnly = Boolean(didV2 && defaultCheckDid && !defaultCheckHdmi && !defaultCheckFs);
            const defaultExpandMin = prefill?.min_hz != null
                ? prefill.min_hz
                : (initial.min ?? (initialDidOnly && didV2?.existingAdaptive ? didV2.existingAdaptive.min_hz : 48));
            const defaultExpandMax = prefill?.max_hz != null
                ? prefill.max_hz
                : (initial.max ?? fallbackMax);
            const expandMin = numeric(expandGrid, "vrr-expand-min", "Minimum (Hz)", {
                min: initialDidOnly ? 0 : 1,
                max: 255,
                value: defaultExpandMin,
            });
            const expandMax = numeric(expandGrid, "vrr-expand-max", "Maximum (Hz)", {
                min: 1,
                max: initialDidOnly ? 1024 : 1023,
                value: defaultExpandMax,
            });
            add(expandBox, "p",
                "Push the minimum lower (for example 48 Hz down to 40 or 36 Hz for LFC) or raise the maximum "
                + "to match your target refresh rate. Hardware support depends on the display.",
                "wiz-help");

            const targetFields = add(expandBox, "div", null, "wiz-stack");
            const targetHdmi = canHdmi
                ? check(targetFields, "vrr-target-hdmi",
                    forum
                        ? "HDMI Forum VRR"
                        : "HDMI Forum VRR (adds an HF-VSDB block)",
                    defaultCheckHdmi)
                : null;
            const targetFs = canFreeSync
                ? check(targetFields, "vrr-target-freesync",
                    freesync
                        ? "AMD FreeSync"
                        : "AMD FreeSync (adds an AMD FreeSync block)",
                    defaultCheckFs)
                : null;
            const targetDid = didV2
                ? check(targetFields, "vrr-target-did",
                    didV2.existingAdaptive
                        ? "DisplayID 2.x Adaptive-Sync"
                        : "DisplayID 2.x Adaptive-Sync (creates descriptor and pairs CVT-RB3 timing)",
                    defaultCheckDid)
                : null;

            const expandHdmiMinWarn = add(expandBox, "p",
                "HDMI Forum VRR accepts a minimum up to 48 Hz. Lower the minimum or uncheck HDMI Forum VRR.",
                "wiz-warning");
            expandHdmiMinWarn.hidden = true;
            const expandHdmiSub100 = add(expandBox, "p",
                "Below 100 Hz, HDMI Forum VRR encodes max as 0 (follows the active mode refresh rate).",
                "wiz-help");
            expandHdmiSub100.hidden = true;
            const expandFsUpgrade = add(expandBox, "p",
                "Above 255 Hz, AMD FreeSync uses version 3 (upgrades v1/v2 blocks automatically).",
                "wiz-help");
            expandFsUpgrade.hidden = true;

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

            const initialFlags = {};
            const flagControls = {};
            if (canHdmi) {
                const flagDetails = add(settings, "details", null, "wiz-advanced");
                add(flagDetails, "summary", "HDMI gaming & media flags");
                const flagBody = add(flagDetails, "div", null, "wiz-stack");
                add(flagBody, "p",
                    forum
                        ? "Only flags you change are sent to the HDMI Forum block."
                        : "Changing an HDMI gaming/media flag automatically adds a minimal HDMI Forum block "
                            + "(without enabling VRR unless HDMI Forum VRR is checked in Expand mode).",
                    "wiz-help");
                const flagGrid = add(flagBody, "div", null, "wiz-grid");
                for (const [key, idKey, label] of HDMI_FLAG_DEFS) {
                    const initialVal = Boolean(forum?.decoded?.[key]);
                    initialFlags[key] = initialVal;
                    flagControls[key] = check(flagGrid, idKey, label, initialVal);
                }
            }

            function changedHdmiFlags() {
                const changed = {};
                for (const [key] of HDMI_FLAG_DEFS) {
                    const ctrl = flagControls[key];
                    if (ctrl && ctrl.checked !== initialFlags[key]) {
                        changed[key] = ctrl.checked;
                    }
                }
                return changed;
            }

            function isNarrowRangeUnchanged() {
                const lowText = low.value.trim();
                const highText = high.value.trim();
                const lowNum = lowText === "" ? undefined : Number(lowText);
                const highNum = highText === "" ? undefined : Number(highText);
                return !low.validity?.badInput
                    && !high.validity?.badInput
                    && (initial.min == null ? lowText === "" : lowNum === initial.min)
                    && (initial.max == null ? highText === "" : highNum === initial.max);
            }

            function syncExpandBounds() {
                const didOnly = Boolean(targetDid?.checked && !targetHdmi?.checked && !targetFs?.checked);
                expandMin.min = didOnly ? "0" : "1";
                expandMin.max = "255";
                expandMax.min = "1";
                expandMax.max = didOnly ? "1024" : "1023";
            }

            function pushHdmiFlagOps(steps, flagsToSet) {
                if (forum) {
                    steps.push(withCtaTarget({
                        type: "set_hdmi_forum_features",
                        params: flagsToSet,
                    }, forum));
                    return;
                }
                if (legacyForAdd) {
                    steps.push(withCtaTarget(
                        {type: "add_hdmi_forum", params: {cru_defaults: false}},
                        legacyForAdd.target,
                    ));
                    steps.push(withCtaTarget({
                        type: "set_hdmi_forum_features",
                        params: flagsToSet,
                    }, legacyForAdd.target));
                }
            }

            function updateWarnings() {
                const mode = action.value;
                const narrow = mode === "narrow";
                const expand = mode === "expand";
                const lowVal = Number(low.value);
                const highVal = Number(high.value);
                const flagOnlyNarrow = narrow
                    && Object.keys(changedHdmiFlags()).length > 0
                    && isNarrowRangeUnchanged();
                cinemaWarning.hidden = !(
                    narrow && !flagOnlyNarrow && hasCinemaVrr && low.value !== ""
                    && Number.isFinite(lowVal) && lowVal > 24
                );
                const showSub100 = narrow && !flagOnlyNarrow && hdmi && high.value !== "" && Number.isFinite(highVal)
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
                syncExpandBounds();
                const exMin = Number(expandMin.value);
                const exMax = Number(expandMax.value);
                expandHdmiMinWarn.hidden = !(expand && targetHdmi?.checked && expandMin.value !== ""
                    && Number.isFinite(exMin) && exMin > 48);
                expandHdmiSub100.hidden = !(expand && targetHdmi?.checked && expandMax.value !== ""
                    && Number.isFinite(exMax) && exMax > 0 && exMax < 100);
                expandFsUpgrade.hidden = !(expand && targetFs?.checked && expandMax.value !== ""
                    && Number.isFinite(exMax) && exMax > 255);
                disableBox.hidden = mode !== "off";
            }

            function showRange() {
                const mode = action.value;
                const narrow = mode === "narrow";
                const expand = mode === "expand";
                visible(low, narrow);
                visible(high, narrow);
                hint.hidden = !narrow;
                expandBox.hidden = !expand;
                visible(expandMin, expand);
                visible(expandMax, expand);
                if (targetHdmi) visible(targetHdmi, expand);
                if (targetFs) visible(targetFs, expand);
                if (targetDid) visible(targetDid, expand);
                updateWarnings();
            }

            action.addEventListener("change", showRange);
            low.addEventListener("input", updateWarnings);
            high.addEventListener("input", updateWarnings);
            expandMin.addEventListener("input", updateWarnings);
            expandMax.addEventListener("input", updateWarnings);
            targetHdmi?.addEventListener("change", updateWarnings);
            targetFs?.addEventListener("change", updateWarnings);
            targetDid?.addEventListener("change", updateWarnings);
            for (const ctrl of Object.values(flagControls)) {
                ctrl.addEventListener("change", updateWarnings);
            }
            showRange();

            const narrowNote = (hasRange && allowGoalModes)
                ? add(settings, "p", "A narrower range may reduce low frame rate compensation. Support depends on the "
                    + "graphics driver and display.", "wiz-help")
                : null;
            function syncNarrowNote() {
                if (narrowNote) narrowNote.hidden = action.value !== "narrow";
            }
            action.addEventListener("change", syncNarrowNote);
            syncNarrowNote();

            return {
                collect() {
                    const mode = action.value;
                    const changedFlags = changedHdmiFlags();
                    const hasFlagChanges = Object.keys(changedFlags).length > 0;
                    if (mode === "expand") {
                        syncExpandBounds();
                        const wantHdmi = Boolean(targetHdmi?.checked);
                        const wantFs = Boolean(targetFs?.checked);
                        const wantDid = Boolean(targetDid?.checked);
                        if (!wantHdmi && !wantFs && !wantDid && !hasFlagChanges) {
                            invalid(targetHdmi || targetFs || targetDid || expandMin,
                                "Select at least one variable refresh target or toggle an HDMI gaming/media flag.");
                        }
                        const steps = [];
                        if (wantHdmi || wantFs || wantDid) {
                            const min_hz = read(expandMin);
                            const max_hz = read(expandMax);
                            const didOnly = wantDid && !wantHdmi && !wantFs;
                            if (didOnly) {
                                if (min_hz > max_hz) {
                                    invalid(expandMax, "The maximum must be greater than or equal to the minimum.");
                                }
                            } else {
                                if (min_hz < 1) {
                                    invalid(expandMin, "Minimum (Hz) must be at least 1 for HDMI Forum VRR or AMD FreeSync.");
                                }
                                if (max_hz > 1023) {
                                    invalid(expandMax, "Maximum (Hz) cannot exceed 1023 for HDMI Forum VRR or AMD FreeSync.");
                                }
                                if (min_hz >= max_hz) {
                                    invalid(expandMax, "The maximum must exceed the minimum.");
                                }
                            }
                            if (wantHdmi) {
                                if (min_hz > 48) {
                                    invalid(expandMin, "HDMI Forum VRR accepts a minimum up to 48 Hz. "
                                        + "Lower the minimum or uncheck HDMI Forum VRR.");
                                }
                                pushHdmiFlagOps(steps, {
                                    vrr_min_hz: min_hz,
                                    vrr_max_hz: max_hz < 100 ? 0 : max_hz,
                                    ...changedFlags,
                                });
                            } else if (hasFlagChanges) {
                                pushHdmiFlagOps(steps, changedFlags);
                            }
                            if (wantFs) {
                                const fsTarget = freesync || freeSyncAddTarget;
                                const fsParams = {min_hz, max_hz, enabled: true};
                                if (max_hz > 255) {
                                    fsParams.upgrade_version = true;
                                    fsParams.version = 3;
                                }
                                steps.push(withCtaTarget({type: "set_freesync_range", params: fsParams}, fsTarget));
                            }
                            if (wantDid && didV2) {
                                const didParams = {
                                    index: didV2.existingAdaptive ? (didV2.existingAdaptive.slot ?? 0) : 0,
                                    min_hz,
                                    max_hz,
                                    sync_rb3_timing: true,
                                };
                                if (didV2.existingAdaptive) {
                                    if (didV2.existingAdaptive.record_index != null) {
                                        didParams.record_index = didV2.existingAdaptive.record_index;
                                    }
                                } else {
                                    didParams.create = true;
                                }
                                steps.push({
                                    type: "set_displayid_adaptive_sync",
                                    extension: didV2.extension,
                                    params: didParams,
                                });
                            }
                        } else if (hasFlagChanges) {
                            pushHdmiFlagOps(steps, changedFlags);
                        }
                        return steps;
                    }
                    if (!allowGoalModes) {
                        invalid(action, goalRestriction);
                    }
                    const enabled = mode === "narrow";
                    if (enabled && hasFlagChanges && isNarrowRangeUnchanged()) {
                        const steps = [];
                        pushHdmiFlagOps(steps, changedFlags);
                        return steps;
                    }
                    if (!enabled) {
                        if (changedFlags.qms === true) {
                            invalid(flagControls.qms,
                                "Cannot enable QMS while disabling variable refresh (disabling VRR clears QMS).");
                        }
                        if (changedFlags.cinema_vrr === true) {
                            invalid(flagControls.cinema_vrr,
                                "Cannot enable CinemaVRR while disabling variable refresh (disabling VRR clears CinemaVRR).");
                        }
                    }
                    const min_hz = enabled ? read(low) : 0;
                    const max_hz = enabled ? read(high) : 0;
                    if (enabled && min_hz >= max_hz) invalid(high, "The maximum must exceed the minimum.");
                    if (enabled && min_hz > 24 && changedFlags.cinema_vrr === true) {
                        invalid(flagControls.cinema_vrr,
                            "CinemaVRR cannot be enabled while raising the VRR minimum above 24 Hz in Narrow mode.");
                    }
                    const steps = [{type: "set_vrr_goal", params: {min_hz, max_hz}}];
                    if (hasFlagChanges) {
                        pushHdmiFlagOps(steps, changedFlags);
                    }
                    return steps;
                },
                summarize(parent, result, steps) {
                    const updated = formatEntries(result);
                    const goalStep = steps?.find(s => s.type === "set_vrr_goal");
                    const disabled = goalStep?.params?.min_hz === 0;
                    const isExpand = (steps || []).some(s =>
                        s.type === "set_hdmi_forum_features"
                        || s.type === "set_freesync_range"
                        || s.type === "set_displayid_adaptive_sync"
                        || s.type === "add_hdmi_forum");
                    add(parent, "strong", updated.length
                        ? "Resulting variable refresh"
                        : (disabled
                            ? "Variable refresh disabled in this EDID"
                            : (isExpand ? "HDMI gaming & media flags updated" : "Variable refresh disabled in this EDID")));
                    if (updated.length) list(parent, updated);
                    const hfStep = steps?.find(s => s.type === "set_hdmi_forum_features");
                    if (hfStep?.params) {
                        const flagNotes = HDMI_FLAG_DEFS
                            .filter(([key]) => hfStep.params[key] !== undefined)
                            .map(([key, , label]) => label.split(" (")[0] + (hfStep.params[key] ? " on" : " off"));
                        if (flagNotes.length) {
                            add(parent, "p", "HDMI flags updated: " + flagNotes.join(", ") + ".");
                        }
                    }
                    const resultCta = scanCtaBlocks(result);
                    const resultCinemaVrr = Boolean(
                        result.vrr_bounds?.has_cinema_vrr || resultCta.some(e => e.decoded?.cinema_vrr),
                    );
                    const resultQms = Boolean(
                        result.vrr_bounds?.has_qms || resultCta.some(e => e.decoded?.qms),
                    );
                    if (hasCinemaVrr && !resultCinemaVrr && goalStep) {
                        add(parent, "p", "CinemaVRR (24p movie cadence switching) was disabled.", "wiz-warning-text");
                    }
                    if (disabled && hasHdmiVrrOrMedia && !resultCinemaVrr && !resultQms) {
                        add(parent, "p", window.TOOLTIPS.vrr_min.impact);
                    }
                    add(parent, "p", "Fixed video timings remain listed.");
                },
            };
        },
    });
})();
